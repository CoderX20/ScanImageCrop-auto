using System.Collections.Concurrent;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using Microsoft.Win32;

namespace ScanImageCrop;

public partial class MainWindow : Window
{
    readonly MainViewModel vm=new();
    readonly EditSession edits=new();
    readonly ConcurrentQueue<string> messages=new();
    readonly List<string> logs=new();
    readonly DispatcherTimer timer=new(){Interval=TimeSpan.FromMilliseconds(120)};
    readonly SemaphoreSlim init=new(1,1);
    WorkerClient? client;
    JsonObject config=new();
    string source="",target="";
    PageItem? current;
    bool active,stop,ignore,ready,exiting,closed,saving;
    int generation;
    string? task,inputHash,outputHash;
    bool missingModels;
    PageItem? displayed;
    int Option(string group,string key,int fallback)=>(int?)config[group]?[key]??fallback;
    string Src(PageItem p)=>Path.Combine(source,p.Name);
    string Dst(PageItem p)=>Path.Combine(target,p.Name);

    public MainWindow(){
        InitializeComponent();
        DataContext=vm;
        Files.Items.Filter=Match;
        FilterState.ItemsSource=new[]{"全部状态"}.Concat(PageItem.Labels.Values);
        FilterReview.ItemsSource=new[]{"全部复核","已复核","未复核"};
        FilterNeed.ItemsSource=new[]{"全部页面","仅看待复核"};
        FilterBatch.ItemsSource=new[]{"全部批次"};
        Level.ItemsSource=new[]{"全部日志","INFO","WARN","ERROR"};
        foreach(var combo in new[]{FilterState,FilterReview,FilterNeed,FilterBatch,Level})combo.SelectedIndex=0;
        LeftPane.Moved+=(z,p)=>{if(Linked.IsChecked==true)RightPane.SetZoom(z,p);};
        RightPane.Moved+=(z,p)=>{if(Linked.IsChecked==true)LeftPane.SetZoom(z,p);};
        RightPane.Selected+=async q=>await Add(new JsonObject{["crop"]=JsonSerializer.SerializeToNode(q)});
        LeftPane.Selected+=async q=>await Add(new JsonObject{["crop"]=JsonSerializer.SerializeToNode(q)},true);
        timer.Tick+=(_,_)=>Flush();timer.Start();
        Loaded+=async (_,_)=>await Guard(async()=>{await Connect();ready=true;if(missingModels)Settings(this,new());});
        Closing+=OnClosing;
    }

    void Log(string msg)=>messages.Enqueue($"{DateTime.Now:HH:mm:ss}  {msg}");
    void Flush(){
        if(messages.IsEmpty)return;
        int limit=Option("batch","log_view_limit",2000);
        for(int n=0;n<200&&messages.TryDequeue(out var msg);n++){
            logs.Add(msg);
            if(logs.Count>limit)logs.RemoveAt(0);
            if(Level.SelectedIndex<=0||msg.Contains(Level.Text))Logs.Items.Add(msg);
            while(Logs.Items.Count>limit)Logs.Items.RemoveAt(0);
        }
        if(Follow.IsChecked==true&&Logs.Items.Count>0)Logs.ScrollIntoView(Logs.Items[Logs.Items.Count-1]);
    }
    void LogFilter(object sender,SelectionChangedEventArgs e){
        if(Logs==null)return;
        Logs.Items.Clear();
        foreach(var line in logs)if(Level.SelectedIndex<=0||line.Contains(Level.SelectedItem.ToString()!))Logs.Items.Add(line);
    }
    void CopyLogs(object sender,RoutedEventArgs e){
        var lines=Logs.SelectedItems.Count>0?Logs.SelectedItems.Cast<string>():Logs.Items.Cast<string>();
        Clipboard.SetText(string.Join(Environment.NewLine,lines));
    }
    void ClearLogs(object sender,RoutedEventArgs e){logs.Clear();messages.Clear();Logs.Items.Clear();}
    void Collapse(object sender,RoutedEventArgs e){
        var row=((Grid)Content).RowDefinitions[5];
        row.Height=new GridLength(row.ActualHeight>44?40:165);
    }
    async Task Guard(Func<Task> action){
        try{await action();}
        catch(Exception ex){
            Log("ERROR "+ex.Message);vm.Summary=ex.Message;
            if(client?.Alive!=true)WorkerState.Text="Worker 已退出，下一次操作重启";
            if(!exiting&&!active)MessageBox.Show(this,ex.Message,"ScanImageCrop",MessageBoxButton.OK,MessageBoxImage.Warning);
        }
    }
    void UpdateMode(){
        vm.Mode=(bool)config["vlm"]!["stage2"]!["enabled"]!?"双阶段定位":"仅初裁";
        var g=config["geometry"]!;
        var missing=new List<string>();
        void Check(JsonNode? path,string label){
            var full=Path.Combine(App.Root,path?.ToString()??"");
            if(!File.Exists(full))missing.Add(label);
        }
        {
            var v=config["vlm"]!;
            Check("runtime/llama/llama-server.exe","llama-server");
            foreach(var key in new[]{"model","mmproj"})Check(Path.Combine(v["model_dir"]!.ToString(),v[key]!.ToString()),key);
        }
        foreach(var key in new[]{"det","line_ori"}){
            if((bool)g["enable_direction"]!||key=="det" && (bool)g["enable_deskew"]!)
                foreach(var ext in new[]{"json","pdiparams","yml"})Check(Path.Combine(config["ocr"]![key+"_model_dir"]!.ToString(),"inference."+ext),key+"."+ext);
        }
        missingModels=missing.Count>0;
        WorkerState.Text=missing.Count>0?"缺少模型 "+string.Join(", ",missing):"Worker 就绪 · 模型按需加载";
    }
    async Task Connect(){
        await init.WaitAsync();
        try{
            if(client?.Alive==true)return;
            client?.Dispose();
            WorkerState.Text="正在启动 Worker…";
            client=new WorkerClient(App.Root,Log);
            var r=await client.Ready;
            config=r["config"]!.AsObject();UpdateMode();
            if(r["notices"] is JsonArray notices)foreach(var notice in notices)MessageBox.Show(this,notice!.ToString(),"配置已升级");
            Log("INFO "+vm.Mode+"　"+WorkerState.Text);
            ready=true;
        }finally{init.Release();}
    }
    async Task<JsonObject> Call(object req,int timeout=120){
        await Connect();
        return await client!.Call(req,timeout);
    }
    async void OnClosing(object? sender,CancelEventArgs e){
        if(closed)return;
        e.Cancel=true;
        if(exiting||saving)return;
        exiting=true;
        try{
            if(!await Leave())return;
            IsEnabled=false;stop=true;generation++;
            if(client!=null){
                if(active)await client.Cancel(task,Option("batch","cancel_grace_sec",3));
                await client.Shutdown();
            }
            timer.Stop();closed=true;_ = Dispatcher.BeginInvoke(Close);
        } catch{client?.Dispose();closed=true;_ = Dispatcher.BeginInvoke(Close);}
        finally{exiting=false;}
    }
    async Task<bool> Leave(){
        if(!edits.Dirty)return true;
        var choice=MessageBox.Show(this,"当前图片有未保存的编辑。保存后继续吗？\n选择“否”只放弃本次未保存的操作。","未保存编辑",MessageBoxButton.YesNoCancel);
        if(choice==MessageBoxResult.Cancel)return false;
        if(choice==MessageBoxResult.Yes)return await Persist(false);
        edits.Reset("input");return true;
    }
    async void Browse(object sender,RoutedEventArgs e){
        if(active)return;
        bool input=(string)((Button)sender).Tag=="in";
        var dlg=new OpenFolderDialog{Title=input?"选择原始文件夹":"选择结果文件夹"};
        if(dlg.ShowDialog(this)==true){
            (input?InputDir:OutputDir).Text=dlg.FolderName;
            if(InputDir.Text.Length>0&&OutputDir.Text.Length>0)await Guard(LoadCatalog);
        }
    }
    async void Refresh(object sender,RoutedEventArgs e)=>await Guard(LoadCatalog);
    async Task LoadCatalog(){
        if(active||saving||!await Leave())return;
        var a=Path.GetFullPath(InputDir.Text.Trim());var b=Path.GetFullPath(OutputDir.Text.Trim());
        var data=await Call(new{action="query_tasks",input_dir=a,output_dir=b});
        source=a;target=b;
        ignore=true;
        try{
            current=displayed=null;generation++;edits.Reset("input");LeftPane.Set(null);RightPane.Set(null);
            vm.Pages.Clear();
            var items=data["items"]!.AsArray().Select(q=>new PageItem{Name=q!["name"]!.ToString(),Data=q.AsObject()}).ToList();
            items.Sort((x,y)=>PageItem.StrCmpLogicalW(x.Name,y.Name));
            foreach(var p in items)vm.Pages.Add(p);
            FilterBatch.ItemsSource=new[]{"全部批次"}.Concat(items.Select(p=>p.Data["batch_id"]?.ToString()).Where(t=>t!=null).Distinct());
            ResetFilters();vm.Summary=$"共 {items.Count} 张　·　待复核 {items.Count(p=>p.NeedsReview)} 张　·　按文件名自然排序";
        }finally{ignore=false;}
        Files.SelectedIndex=Files.Items.Count>0?0:-1;
    }
    void ResetFilters(){
        Search.Text="";FilterState.SelectedIndex=FilterNeed.SelectedIndex=FilterBatch.SelectedIndex=FilterReview.SelectedIndex=0;
        Files.Items.Refresh();
    }
    bool Match(object obj){
        if(obj is not PageItem p||!ready)return true;
        return p.Name.Contains(Search.Text,StringComparison.OrdinalIgnoreCase)
            &&(FilterState.SelectedIndex<=0||PageItem.Labels.GetValueOrDefault(p.Status)==FilterState.SelectedItem?.ToString())
            &&(FilterNeed.SelectedIndex<=0||p.NeedsReview)
            &&(FilterBatch.SelectedIndex<=0||p.Data["batch_id"]?.ToString()==FilterBatch.SelectedItem?.ToString())
            &&(FilterReview.SelectedIndex<=0||(p.Data["review"]!=null)==(FilterReview.SelectedIndex==1));
    }
    void Filter(object sender,RoutedEventArgs e){if(ready&&!ignore&&!active&&!edits.Dirty)Files.Items.Refresh();}
    async void SelectPage(object sender,SelectionChangedEventArgs e){
        if(!ready||ignore||active||Files.SelectedItem is not PageItem item||item==current)return;
        await Guard(async()=>{
            if(!await Leave()){ignore=true;Files.SelectedItem=current;ignore=false;return;}
            current=item;await Display(item);
        });
    }
    async Task Display(PageItem p,bool full=false){
        int g=++generation;
        displayed=null;AdoptBtn.IsEnabled=false;LeftPane.Set(null);RightPane.Set(null);
        string src=Src(p),dst=Dst(p);
        bool exists=File.Exists(dst);
        edits.Reset(exists?"output":"input");
        vm.Heading=p.Name+"　·　"+(exists?p.StatusText:"未生成，显示原图工作副本");
        AdoptBtn.IsEnabled=p.Status=="rejected" && p.Data["ocr_executed"]?.GetValue<bool>()==true && p.Data["box_px"]!=null;
        int index=vm.Pages.IndexOf(p);
        var adjacent=active?Array.Empty<string>():new[]{index+1,index-1}.Where(i=>i>=0&&i<vm.Pages.Count).Select(i=>vm.Pages[i].Name).ToArray();
        var meta=await Call(new{action="preview",input=src,output=dst,adjacent,@base="input",side=full?100000000:2000});
        var bmp=await LoadBitmap(meta);
        if(g!=generation)return;
        inputHash=meta["input_sha256"]?.ToString();outputHash=meta["output_sha256"]?.ToString();
        var box=p.Data["box_px"]?.Deserialize<int[]>();
        var ext=p.Data["render_box"]?.Deserialize<int[]>();
        LeftPane.Set(bmp,(int)meta["width"]!,(int)meta["height"]!,box,ext,p.Data["B1"]?.Deserialize<int[]>());
        LeftInfo.Text=$"{meta["width"]} × {meta["height"]}　"+StageSummary(p.Data);
        if(exists)await ShowEdit(p,g,full);
        else{
            RightPane.Set(bmp,(int)meta["width"]!,(int)meta["height"]!);
            RightInfo.Text="未生成";
        }
        if(g==generation)displayed=p;
    }
    static string StageSummary(JsonObject d){
        if(d["stages"] is not JsonNode stages)
            return d["reason_code"]?.ToString() switch{
                "POOR_GEOMETRY"=>"历史记录 · 面积或矩形度不足",
                "NO_BACKGROUND_OR_PAGE"=>"历史记录 · 无法识别背景或纸张",
                "NO_PAGE"=>"历史记录 · 未识别到纸张",
                _=>"阶段信息未知　"+d["reason_code"]};
        var side=d["adjacent_side"]?.ToString() switch{"left"=>"左侧","right"=>"右侧","top"=>"上方","bottom"=>"下方","multiple"=>"多侧",_=>""};
        var result=d["stage2_action"]?.ToString() switch{
            "KEEP"=>"保持初裁","CROP"=>"排除"+side+"残页","FALLBACK_B1"=>"保留初裁，待复核","STOP"=>"中断",_=>"跳过"};
        var first=stages["stage1"]?["effective_action"]?.ToString() switch{"CROP"=>"定位完成","COPY_ORIGINAL"=>"未通过","STOP"=>"中断",_=>"跳过"};
        var reasons=d["review_reasons"] is JsonArray a?string.Join("、",a.Select(x=>x?.ToString())):"";
        return $"初裁 {stages["stage1"]?["elapsed_ms"]} ms {first} · 二裁 {stages["stage2"]?["elapsed_ms"]} ms {result} · OCR {d["ocr_ms"]?.ToString()??"—"} ms　{reasons} {d["reason_detail"]}";
    }
    static Task<System.Windows.Media.Imaging.BitmapImage> LoadBitmap(JsonObject meta)=>Task.Run(()=>{
        string path=meta["path"]!.ToString();
        try{return PreviewPane.Load(path);}finally{File.Delete(path);}
    });
    async Task ShowEdit(PageItem p,int g,bool full=false){
        var state=edits.Current;
        var meta=await Call(new{action="preview",input=Src(p),output=Dst(p),@base=state.Base,operations=state.Ops,input_sha256=inputHash,side=full?100000000:2000});
        var bmp=await LoadBitmap(meta);
        if(g!=generation)return;
        RightPane.Set(bmp,(int)meta["width"]!,(int)meta["height"]!);
        var title=edits.Dirty?"未保存":p.Data["output_action"]?.ToString()=="copy_original"&&p.Data["output_committed"]?.GetValue<bool>()==true?
            "已复制原图"+(p.NeedsReview?" · 待复核，候选框仅供参考":""):p.StatusText;
        var timing=p.Data["encode_ms"]!=null?$"　渲染 {p.Data["render_ms"]?.ToString()??"—"} ms · 写出 {p.Data["encode_ms"]} ms · 清理 {p.Data["cleanup_ms"]?.ToString()??"—"} ms":"";
        RightInfo.Text=$"{meta["width"]} × {meta["height"]}　{title}　{p.Data["reason_code"]}"+timing;
        RightInfo.ToolTip=RightInfo.Text;
        vm.Heading=p.Name+"　·　"+title;
    }

    void Busy(bool value){
        active=value;
        Catalog.IsEnabled=Paths.IsEnabled=EditBar.IsEnabled=SettingsButton.IsEnabled=StartBtn.IsEnabled=!value;
        StopBtn.IsEnabled=value;
    }
    async void Start(object sender,RoutedEventArgs e)=>await Guard(Batch);
    async Task Batch(){
        if(active||saving||!await Leave())return;
        UpdateMode();if(missingModels){Settings(this,new());return;}
        if(source!=InputDir.Text.Trim()||target!=OutputDir.Text.Trim()||vm.Pages.Count==0)await LoadCatalog();
        if(vm.Pages.Count==0)return;
        if(config["batch"]?["existing_output"]?.ToString()=="overwrite" && MessageBox.Show(this,"本批可能覆盖已有结果，包括人工编辑。确定覆盖吗？","确认",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
        stop=false;Busy(true);ResetFilters();
        var watch=Stopwatch.StartNew();
        Progress.Maximum=vm.Pages.Count;Progress.Value=0;
        int review=0,success=0,rejected=0,errors=0,skipped=0;
        string? batch=null;
        try{
            WorkerState.Text="加载模型…";
            var response=await Call(new{action="begin_batch",input_dir=source,output_dir=target},Option("batch","startup_timeout_sec",180));
            batch=response["batch_id"]!.ToString();
            vm.Batch="批次 "+batch[..10];
            WorkerState.Text=$"VLM {response["vlm_ready"]}　OCR {response["ocr_ready"]}";
            foreach(var p in vm.Pages){
                if(stop||exiting)break;
                current=p;Files.SelectedItem=p;Files.ScrollIntoView(p);
                p.Status="processing";task=Guid.NewGuid().ToString("N");
                try{
                    await Display(p);
                    if(stop||exiting){p.Status="cancelled";break;}
                    var r=await Call(new{action="process",task_id=task,input=Src(p),output=Dst(p)},3*Option("batch","timeout_sec",120)+15);
                    if(r["status"]?.ToString()!="skipped")p.Data=r;
                    p.Status=r["status"]!.ToString();
                    switch(p.Status){
                        case "edited":case "unchanged":if(p.NeedsReview)review++;else success++;break;
                        case "skipped":skipped++;break;
                        case "rejected":rejected++;break;
                        case "cancelled":stop=true;break;
                        default:errors++;break;
                    }
                    Log($"{(p.Status=="error"?"ERROR":p.NeedsReview?"WARN":"INFO")} {p.Name} {p.StatusText} {r["reason_code"]} {r["reason_detail"]} {r["elapsed_ms"]} ms");
                    if(!exiting)await Display(p);
                }catch(Exception ex){
                    p.Status=client?.Alive==true?"error":"interrupted";errors++;
                    Log("ERROR "+p.Name+" "+ex.Message);
                    if(client?.Alive!=true)stop=true;
                }
                task=null;Progress.Value++;
                vm.Summary=$"{Progress.Value}/{vm.Pages.Count}　完成 {success}　保留待复核 {review}　拒绝 {rejected}　异常 {errors}　跳过 {skipped}　{watch.Elapsed:hh\\:mm\\:ss}";
            }
        }finally{
            task=null;
            try{
                if(batch!=null&&client?.Alive==true&&!exiting)
                    await client.Call(new{action="end_batch",status=stop?"cancelled":"completed"});
                if(!exiting&&client?.Alive!=true){
                    await Connect();
                    if(current!=null)await Display(current);
                }
                if(batch!=null){
                    var missing=vm.Pages.Where(p=>!File.Exists(Dst(p))).Select(p=>p.Name).ToList();
                    Log("INFO 未生成 "+missing.Count+" 张 "+string.Join(", ",missing));
                    vm.Summary+=(stop?"　已停止":"　批次结束")+"　未生成 "+missing.Count;
                    FilterBatch.ItemsSource=new[]{"全部批次"}.Concat(vm.Pages.Select(p=>p.Data["batch_id"]?.ToString()).Where(x=>x!=null).Distinct());
                    FilterBatch.SelectedIndex=0;
                }
            }finally{Busy(false);}
        }
    }
    async void Stop(object sender,RoutedEventArgs e){
        stop=true;StopBtn.IsEnabled=false;
        await Guard(async()=>{if(client!=null)await client.Cancel(task,Option("batch","cancel_grace_sec",3));});
    }

    bool CanEdit=>!active&&!saving&&current!=null&&current==displayed;
    async Task Add(JsonObject op,bool useInput=false,bool adopt=false){
        if(!CanEdit)return;
        var p=current!;
        if(adopt&&p.Data["input_sha256"]?.ToString()!=inputHash){
            MessageBox.Show(this,"原文件与定位时不同，无法采用候选框。");return;
        }
        edits.Add(op,useInput);
        await Guard(async()=>{
            try{await ShowEdit(p,++generation);}
            catch{if(current==p)edits.Move(false);throw;}
        });
    }
    void Crop(object sender,RoutedEventArgs e){
        if(!CanEdit)return;
        LeftPane.Selecting=false;RightPane.Selecting=true;RightInfo.Text="在右侧图片上拖动框选，Esc 取消";
    }
    void Recrop(object sender,RoutedEventArgs e){
        if(!CanEdit)return;
        RightPane.Selecting=false;
        LeftPane.Selecting=true;LeftInfo.Text="在左侧原图框选，Esc 取消";
    }
    async void Edit(object sender,RoutedEventArgs e)=>await Add(new JsonObject{["rotate"]=int.Parse((string)((Button)sender).Tag)});
    async void Angle(object sender,RoutedEventArgs e){
        if(!CanEdit)return;
        var text=Microsoft.VisualBasic.Interaction.InputBox("输入角度，正数为顺时针，负数为逆时针。","任意角旋转","0");
        if(double.TryParse(text,out var value)&&double.IsFinite(value)&&value!=0)await Add(new JsonObject{["rotate"]=value%360});
    }
    async void Adopt(object sender,RoutedEventArgs e){
        if(CanEdit&&current!.Data["box_px"] is JsonArray box)await Add(new JsonObject{["crop"]=box.DeepClone()},true,true);
    }
    async Task History(bool forward){
        if(CanEdit&&edits.Move(forward))await Guard(()=>ShowEdit(current!,++generation));
    }
    async void Undo(object sender,RoutedEventArgs e)=>await History(false);
    async void Redo(object sender,RoutedEventArgs e)=>await History(true);
    async Task<bool> Persist(bool original){
        if(!CanEdit||!original&&!edits.Dirty)return false;
        saving=true;
        var p=current!;
        try{
            var r=await Call(new{action=original?"copy_original":"manual_save",input=Src(p),output=Dst(p),
                @base=edits.Current.Base,operations=original?new JsonArray():edits.Current.Ops,
                input_sha256=inputHash,output_sha256=outputHash,parent_task_id=p.Id});
            if(r["output_committed"]?.GetValue<bool>()!=true)throw new IOException(r["reason_detail"]?.ToString()??"保存未提交");
            p.Data=r;p.Status=r["status"]!.ToString();
            Log("INFO "+p.Name+" "+p.StatusText);
            await Display(p);
            return true;
        }finally{saving=false;}
    }
    async void Save(object sender,RoutedEventArgs e)=>await Guard(()=>Persist(false));
    async void Original(object sender,RoutedEventArgs e){
        if(CanEdit&&MessageBox.Show(this,"以原文件的逐字节副本覆盖当前结果并清空编辑历史？","使用原图",MessageBoxButton.YesNo)==MessageBoxResult.Yes)
            await Guard(()=>Persist(true));
    }
    void Fit(object sender,RoutedEventArgs e){LeftPane.SetZoom(1,new());RightPane.SetZoom(1,new());}
    async void Actual(object sender,RoutedEventArgs e){
        if(!CanEdit)return;
        await Guard(async()=>{
            var p=current!;int g=++generation;
            var meta=await Call(new{action="preview",input=Src(p),output=Dst(p),@base="input",side=100000000});
            var bmp=await LoadBitmap(meta);
            if(g!=generation)return;
            LeftPane.Set(bmp,(int)meta["width"]!,(int)meta["height"]!,p.Data["box_px"]?.Deserialize<int[]>(),p.Data["render_box"]?.Deserialize<int[]>(),p.Data["B1"]?.Deserialize<int[]>());
            await ShowEdit(p,g,true);LeftPane.Actual();RightPane.Actual();
        });
    }
    void Boxes(object sender,RoutedEventArgs e){LeftPane.ShowInitial=FirstToggle.IsChecked==true;LeftPane.ShowFinal=FinalToggle.IsChecked==true;LeftPane.ShowBox=BoxToggle.IsChecked==true;LeftPane.Layout();}
    async void Settings(object sender,RoutedEventArgs e){
        if(active||saving)return;
        await Guard(async()=>{
            var state=await Call(new{action="settings"});
            var win=new SettingsWindow(state,async req=>await Call(req,Option("batch","startup_timeout_sec",180)+3*Option("batch","timeout_sec",120)+15),edits.Dirty){Owner=this};
            if(win.ShowDialog()==true){
                config=win.Saved!;
                UpdateMode();Log("INFO 配置已保存　"+vm.Mode);
            }
        });
    }
    async void Export(object sender,RoutedEventArgs e){
        var ids=Files.Items.Cast<PageItem>().Select(p=>p.Id).Where(id=>id!=null).ToArray();
        if(ids.Length==0){MessageBox.Show(this,"当前列表没有可导出的任务。");return;}
        var dlg=new OpenFolderDialog{Title="选择清单目录（导出筛选范围内有任务记录的文件）"};
        if(dlg.ShowDialog(this)!=true)return;
        if(string.Equals(dlg.FolderName,source,StringComparison.OrdinalIgnoreCase)){MessageBox.Show(this,"不能写入原始目录。");return;}
        await Guard(async()=>{
            var result=await Call(new{action="export",directory=dlg.FolderName,ids});
            MessageBox.Show(this,$"已导出 {result["total"]} 条任务记录。\n{result["csv"]}","处理清单");
        });
    }
    async void Details(object sender,RoutedEventArgs e){
        if(current?.Id==null)return;
        await Guard(async()=>{
            var r=await Call(new{action="details",task_id=current.Id});
            var text=new TextBox{IsReadOnly=true,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,TextWrapping=TextWrapping.Wrap,
                Text=string.Join(Environment.NewLine,
                    "任务 "+current.Id, current.StatusText,StageSummary(current.Data),
                    "方向校正 "+current.Data["rotation_clockwise"]+"°　纠偏 "+current.Data["deskew_cw"]+"°",
                    "有效文字块 "+current.Data["valid_count"]+"　方向占比 "+current.Data["direction_ratio"],
                    "清理 "+current.Data["cleanup_status"],
                    "初裁框 "+current.Data["B1"],"主体框 "+current.Data["box_px"],"输出框 "+current.Data["render_box"],
                    "历史任务 "+string.Join("、",r["previous_tasks"]!.AsArray().Select(x=>x!["id"]+" "+x["status"])))};
            new Window{Owner=this,Width=910,Height=720,Title="任务详情  "+current.Name,Content=text,WindowStartupLocation=WindowStartupLocation.CenterOwner}.ShowDialog();
        });
    }
    async void Review(object sender,RoutedEventArgs e){
        if(current?.Id==null)return;
        var p=current;
        var panel=new StackPanel{Margin=new Thickness(20)};
        var win=new Window{Owner=this,Width=355,SizeToContent=SizeToContent.Height,Title="复核 "+p.Name,Content=panel,WindowStartupLocation=WindowStartupLocation.CenterOwner};
        var options=new[]{"合格","选错页","裁掉内容","残留邻页","背景过多","方向错误","需人工判断"};
        var checks=options.Select(s=>new CheckBox{Content=s,IsChecked=p.Data["review"]?.AsArray().Any(v=>v?.ToString()==s)==true}).ToList();
        foreach(var c in checks)panel.Children.Add(c);
        var save=new Button{Content="保存复核"};
        save.Click+=(_,_)=>{
            int n=checks.Count(c=>c.IsChecked==true);
            if(n==0||n>1&&checks[0].IsChecked==true){MessageBox.Show(win,"请选择合格或一项以上缺陷。");return;}
            win.DialogResult=true;
        };
        panel.Children.Add(save);
        if(win.ShowDialog()!=true)return;
        await Guard(async()=>{
            var verdict=checks.Where(c=>c.IsChecked==true).Select(c=>c.Content.ToString()).ToArray();
            await Call(new{action="review",task_id=p.Id,verdict});
            p.Data["review"]=JsonSerializer.SerializeToNode(verdict);
            Log("INFO "+p.Name+" 复核 "+string.Join("、",verdict));
        });
    }
    void Keys(object sender,KeyEventArgs e){
        if(active||Keyboard.FocusedElement is TextBox or ComboBox)return;
        if(e.Key==Key.Escape){RightPane.Selecting=LeftPane.Selecting=false;return;}
        if(RightPane.Selecting||LeftPane.Selecting)return;
        if(Keyboard.Modifiers==ModifierKeys.Control){
            switch(e.Key){case Key.Z:Undo(this,e);break;case Key.Y:Redo(this,e);break;case Key.S:Save(this,e);break;default:return;}
            e.Handled=true;
        }else if(e.Key is Key.Up or Key.Down && Files.Items.Count>0){
            e.Handled=true;
            Files.SelectedIndex=Math.Clamp(Files.SelectedIndex+(e.Key==Key.Up?-1:1),0,Files.Items.Count-1);
            Files.ScrollIntoView(Files.SelectedItem);
        }
    }
    void Help(object sender,RoutedEventArgs e)=>MessageBox.Show(this,
        "选择两个不同的文件夹，点击加载后开始批处理。只读取当前目录，默认跳过已有结果。\n\n初裁排除扫描环境，二裁排除相邻残页。红框为初裁，绿框为主体，黄框为输出。请逐页核对纸边、页码、批注和方向。\n\n滚轮缩放，拖动平移，上下键翻页。点击裁剪后在右图框选。Ctrl+Z 撤回，Ctrl+Y 重做，Ctrl+S 保存。方向拒绝时可采用候选框，手工校正后保存。","ScanImageCrop 2.1");
}
