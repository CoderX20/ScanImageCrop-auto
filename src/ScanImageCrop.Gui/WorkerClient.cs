using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Collections.Concurrent;
using Microsoft.Win32.SafeHandles;

namespace ScanImageCrop;

sealed class WorkerClient : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    struct Startup
    {
        public int Size;
        public nint Reserved, Desktop, Title;
        public int X, Y, XSize, YSize, XChars, YChars, Fill, Flags;
        public short Show, Reserved2;
        public nint Reserved3, Input, Output, Error, Attributes;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Proc { public nint Process, Thread; public int Id, ThreadId; }
    [DllImport("kernel32", SetLastError=true)] static extern SafeFileHandle CreateJobObjectW(nint security,nint name);
    [DllImport("kernel32", SetLastError=true)] static extern bool SetInformationJobObject(SafeFileHandle job,int type,nint data,int size);
    [DllImport("kernel32", SetLastError=true)] static extern bool InitializeProcThreadAttributeList(nint list,int n,int flags,ref nuint bytes);
    [DllImport("kernel32", SetLastError=true)] static extern bool UpdateProcThreadAttribute(nint list,int flags,nuint key,nint value,nuint bytes,nint prev,nint ret);
    [DllImport("kernel32")] static extern void DeleteProcThreadAttributeList(nint list);
    [DllImport("kernel32")] static extern bool CloseHandle(nint handle);
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool CreateProcessW(string file,StringBuilder cmd,nint ps,nint ts,bool inherit,uint flags,nint env,string cwd,ref Startup startup,out Proc process);

    readonly SafeFileHandle job=CreateJobObjectW(0,0);
    readonly AnonymousPipeServerStream input=new(PipeDirection.Out,HandleInheritability.Inheritable);
    readonly AnonymousPipeServerStream output=new(PipeDirection.In,HandleInheritability.Inheritable);
    readonly AnonymousPipeServerStream error=new(PipeDirection.In,HandleInheritability.Inheritable);
    readonly ConcurrentDictionary<string,TaskCompletionSource<JsonObject>> pending=new();
    readonly TaskCompletionSource<JsonObject> ready=new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly TaskCompletionSource closed=new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly Action<string> log;
    StreamWriter writer=null!;
    bool disposed;
    public bool Alive => !disposed && !closed.Task.IsCompleted;
    public Task<JsonObject> Ready => ready.Task.WaitAsync(TimeSpan.FromSeconds(30));
    public int Pid {get;private set;}
    static void Check(bool ok){if(!ok) throw new Win32Exception(Marshal.GetLastWin32Error());}

    public WorkerClient(string root,Action<string> logger)
    {
        log=logger;
        try
        {
            Launch(root);
            writer=new(input,new UTF8Encoding(false)){AutoFlush=true,NewLine="\n"};
            _=Task.Run(ReadEvents);
            _=Task.Run(async ()=>{
                try {
                    using var reader=new StreamReader(error,Encoding.UTF8);
                    while(await reader.ReadLineAsync() is string line) log("STDERR "+line);
                } catch(IOException){} catch(ObjectDisposedException){}
            });
        }
        catch { Dispose();throw; }
    }

    void Launch(string root)
    {
        Check(!job.IsInvalid);
        // JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Windows x64
        var limits=Marshal.AllocHGlobal(144);
        var values=Marshal.AllocHGlobal(32);
        nint list=0;
        bool initialized=false;
        try
        {
            Marshal.Copy(new byte[144],0,limits,144);
            Marshal.WriteInt32(limits,16,0x2000);
            Check(SetInformationJobObject(job,9,limits,144));
            nuint bytes=0;
            InitializeProcThreadAttributeList(0,2,0,ref bytes);
            list=Marshal.AllocHGlobal((int)bytes);
            Check(InitializeProcThreadAttributeList(list,2,0,ref bytes));
            initialized=true;
            var si=new Startup{Size=Marshal.SizeOf<Startup>(),Attributes=list,Flags=0x100,
                Input=input.ClientSafePipeHandle.DangerousGetHandle(),Output=output.ClientSafePipeHandle.DangerousGetHandle(),
                Error=error.ClientSafePipeHandle.DangerousGetHandle()};
            Marshal.Copy(new nint[]{si.Input,si.Output,si.Error,job.DangerousGetHandle()},0,values,4);
            Check(UpdateProcThreadAttribute(list,0,0x20002,values,24,0,0));
            Check(UpdateProcThreadAttribute(list,0,0x2000D,values+24,8,0,0));
            string exe=Path.Combine(root,"ScanImageCrop.CLI.exe");
            string prefix="";
            if(!File.Exists(exe)){
                exe=Path.Combine(root,"runtime","python","python.exe");
                prefix="-B -X utf8 -m scanimagecrop ";
            }
            var cmd=new StringBuilder($"\"{exe}\" {prefix}worker --protocol ndjson --parent-pid {Environment.ProcessId}");
            Check(CreateProcessW(exe,cmd,0,0,true,0x08080000,0,root,ref si,out var proc));
            Pid=proc.Id;
            CloseHandle(proc.Process);CloseHandle(proc.Thread);
            input.DisposeLocalCopyOfClientHandle();output.DisposeLocalCopyOfClientHandle();error.DisposeLocalCopyOfClientHandle();
        }
        finally
        {
            if(initialized) DeleteProcThreadAttributeList(list);
            Marshal.FreeHGlobal(list);Marshal.FreeHGlobal(values);Marshal.FreeHGlobal(limits);
        }
    }

    async Task ReadEvents()
    {
        Exception failure=new IOException("Worker 连接中断");
        try
        {
            using var reader=new StreamReader(output,new UTF8Encoding(false,true));
            int seq=0;
            while(await reader.ReadLineAsync() is string line)
            {
                var e=JsonNode.Parse(line)!.AsObject();
                if((int)e["v"]! !=1 || (int)e["seq"]! <=seq) throw new InvalidDataException("Worker 协议错误");
                seq=(int)e["seq"]!;
                switch(e["event"]?.ToString())
                {
                    case "ready": ready.TrySetResult(e);break;
                    case "heartbeat": break;
                    case "log": case "progress":
                        var fields=e["data"] is JsonObject data
                            ?string.Join("  ",data.Select(kv=>kv.Key+"="+(kv.Value is JsonArray a?string.Join(", ",a.Select(v=>v?.ToString())):kv.Value is JsonObject?"":kv.Value?.ToString()))):"";
                        log($"{e["level"]} {e["file"]} {e["stage"]}  {fields}  {e["elapsed_ms"]} ms");break;
                    case "error": throw new InvalidDataException((e["reason_detail"]??e["message"])?.ToString());
                    case "result":
                        if(pending.TryRemove(e["request_id"]!.ToString(),out var t)){
                            if((bool)e["ok"]!)t.TrySetResult(e);
                            else t.TrySetException(new InvalidOperationException(e["reason_detail"]?.ToString()));
                        }
                        break;
                    case "shutdown_ack": return;
                    default: throw new InvalidDataException("未知 Worker 事件");
                }
            }
        }
        catch(Exception ex){failure=ex;}
        finally
        {
            job.Dispose();
            closed.TrySetResult();
            ready.TrySetException(failure);
            foreach(var p in pending.Values)p.TrySetException(failure);
        }
    }

    void Send(JsonObject req)
    {
        req["v"]=1;
        lock(writer)writer.WriteLine(req.ToJsonString());
    }

    public async Task<JsonObject> Call(object request,int seconds=120)
    {
        var req=JsonSerializer.SerializeToNode(request)!.AsObject();
        string id=Guid.NewGuid().ToString("N");
        req["request_id"]=id;
        var t=new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        pending[id]=t;
        try
        {
            if(!Alive)throw new IOException("Worker 已退出");
            await Task.Run(()=>Send(req));
            return await t.Task.WaitAsync(TimeSpan.FromSeconds(seconds));
        }
        catch(TimeoutException){ Dispose(); throw new TimeoutException("任务超时，已关闭 Worker 进程树"); }
        finally { pending.TryRemove(id,out _); }
    }

    public async Task Cancel(string? task,int grace)
    {
        var active=pending.Values.Select(p=>p.Task).ToArray();
        if(!Alive || active.Length==0)return;
        await Task.Run(()=>Send(new JsonObject{["action"]="cancel",["task_id"]=task}));
        var all=Task.WhenAll(active);
        if(await Task.WhenAny(all,Task.Delay(TimeSpan.FromSeconds(grace)))!=all)Dispose();
    }

    public async Task Shutdown()
    {
        try {
            if(Alive){
                await Task.Run(()=>Send(new JsonObject{["action"]="shutdown"}));
                await Task.WhenAny(closed.Task,Task.Delay(1800));
            }
        } catch(IOException){} finally {Dispose();}
    }

    public void Dispose()
    {
        if(disposed)return;
        disposed=true;
        job.Dispose();
        input.Dispose();output.Dispose();error.Dispose();
    }
}
