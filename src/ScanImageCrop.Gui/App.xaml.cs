using System.IO;
using System.Windows;
using System.Security.Cryptography;
using System.Text;
namespace ScanImageCrop;

public partial class App : Application
{
    public static string Root=AppContext.BaseDirectory.TrimEnd('\\');
    Mutex? mutex;
    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        if(e.Args.Contains("--dev"))Root=Directory.GetCurrentDirectory();
        if(e.Args.Contains("--self-test")||e.Args.Contains("--job-test"))
        {
            ShutdownMode=ShutdownMode.OnExplicitShutdown;
            var log=Path.Combine(Root,"logs");
            Directory.CreateDirectory(log);
            var report=Path.Combine(log,"gui-self-test.txt");
            try {
                var win=new MainWindow();
                var session=new EditSession();
                for(int i=0;i<12;i++)session.Add(new System.Text.Json.Nodes.JsonObject{["rotate"]=90});
                for(int i=0;i<10;i++)if(!session.Move(false))throw new Exception("撤回次数不足");
                if(session.Move(false)||!session.Move(true))throw new Exception("撤回重做边界错误");
                session.Add(new System.Text.Json.Nodes.JsonObject{["rotate"]=180});
                if(session.Move(true))throw new Exception("新编辑没有清空重做");
                using var c=new WorkerClient(Root,_=>{});
                var ready=await c.Ready;
                var settings=await c.Call(new{action="settings"});
                var dialog=new SettingsWindow(settings,_=>Task.FromResult(new System.Text.Json.Nodes.JsonObject()));
                if((int)settings["config"]!["schema_version"]! != 4 || settings["prompts"]?["stage2"]==null)
                    throw new InvalidDataException("双阶段设置缺失");
                var item=new PageItem{Name="review", Data=new System.Text.Json.Nodes.JsonObject{["status"]="edited",["needs_review"]=true}};
                if(!item.NeedsReview||item.StatusText!="待复核")throw new InvalidDataException("复核状态错误");
                if(e.Args.Contains("--job-test")){
                    await c.Call(new{action="begin_batch",input_dir=Path.Combine(Root,"engine"),output_dir=Path.Combine(Root,"cache","job-check")},180);
                    File.WriteAllText(report,$"RUNNING {Environment.ProcessId} {c.Pid}");
                    await Task.Delay(90000);
                }
                await c.Shutdown();
                File.WriteAllText(report,"OK "+ready.ToJsonString());
                GC.KeepAlive(win);GC.KeepAlive(dialog);
                Shutdown(0);
            } catch(Exception ex){File.WriteAllText(report,ex.ToString());Shutdown(1);}
            return;
        }
        var id=Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(Root.ToUpperInvariant())));
        mutex=new Mutex(true,@"Local\ScanImageCrop-"+id,out bool created);
        if(!created){MessageBox.Show("此目录已有 ScanImageCrop 实例。");Shutdown();return;}
        var window=new MainWindow();
        MainWindow=window;
        window.Show();
    }
}
