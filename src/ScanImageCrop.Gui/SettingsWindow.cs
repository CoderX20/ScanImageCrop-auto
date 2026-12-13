using System.Windows;
using System.Windows.Controls;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Diagnostics;
using System.Globalization;

namespace ScanImageCrop;
sealed class SettingsWindow : Window
{
    readonly TabControl tabs=new();
    readonly TextBlock status=new(){Margin=new(10),TextWrapping=TextWrapping.Wrap};
    readonly Func<object,Task<JsonObject>> call;
    readonly JsonObject defaults,storage,prompts;
    readonly Dictionary<string,Func<JsonNode?>> inputs=new();
    readonly bool dirty;
    JsonObject draft;
    bool running;
    public JsonObject? Saved;
    static readonly Dictionary<string,string> Labels=new(){
        ["backend"]="推理后端",["device"]="计算设备",["model_dir"]="模型目录",["model"]="语言权重文件",["mmproj"]="视觉投影文件",
        ["max_side"]="预览最长边",["max_new_tokens"]="最大生成长度",["do_sample"]="随机采样",
        ["det_model_dir"]="文字检测目录",["line_ori_model_dir"]="行方向模型目录",["direction_ratio"]="主方向最低占比",
        ["min_valid_blocks"]="最少有效块",["min_detection_score"]="最低检测分数",["min_orientation_score"]="最低方向分数",
        ["min_valid_fraction"]="有效块最低占比",["min_aspect_ratio"]="最小长宽比",["max_axis_deviation_deg"]="允许轴向偏差 (°)",
        ["fill_rgb"]="旋转画布 RGB",["min_deskew_deg"]="最小纠偏角 (°)",["max_deskew_deg"]="最大纠偏角 (°)",
        ["min_skew_inliers"]="最少偏角内点",["skew_tolerance_deg"]="偏角容差 (°)",["enable_deskew"]="小角度纠偏",
        ["enable_direction"]="正交方向校正",["jpeg_quality"]="JPEG 质量",["max_decoded_pixels"]="最大解码像素",
        ["timeout_sec"]="单阶段超时 (秒)",["startup_timeout_sec"]="启动超时 (秒)",["cancel_grace_sec"]="取消等待 (秒)",
        ["existing_output"]="已有结果",["log_view_limit"]="日志显示上限"};
    public SettingsWindow(JsonObject state,Func<object,Task<JsonObject>> request,bool dirty=false)
    {
        Title="全局设置";Width=810;Height=655;MinWidth=640;MinHeight=480;
        WindowStartupLocation=WindowStartupLocation.CenterOwner;
        call=request;this.dirty=dirty;
        prompts=state["prompts"]!.AsObject();draft=state["config"]!.DeepClone().AsObject();defaults=state["defaults"]!.AsObject();storage=state["storage"]!.AsObject();
        var panel=new DockPanel{Margin=new(16)};
        var commands=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,Margin=new(0,10,0,0)};
        DockPanel.SetDock(commands,Dock.Bottom);panel.Children.Add(commands);
        DockPanel.SetDock(status,Dock.Bottom);panel.Children.Add(status);
        panel.Children.Add(tabs);Content=panel;
        commands.Children.Add(Button("恢复默认",()=>{draft=defaults.DeepClone().AsObject();Build();return Task.CompletedTask;}));
        commands.Children.Add(Button("取消",()=>{DialogResult=false;return Task.CompletedTask;}));
        commands.Children.Add(Button("保存设置",async()=>{Read();await call(new{action="save_settings",config=draft});Saved=draft;DialogResult=true;}));
        Closing+=(_,e)=>{if(running&&DialogResult==null)e.Cancel=true;};
        Build();
    }
    Button Button(string caption,Func<Task> action){
        var b=new Button{Content=caption,HorizontalAlignment=HorizontalAlignment.Left};
        b.Click+=async (_,_)=>{
            if(running)return;
            running=true;IsEnabled=false;
            try{await action();}
            catch(Exception ex){status.Text=ex.Message;MessageBox.Show(this,ex.Message,"设置");}
            finally{running=false;IsEnabled=true;}
        };
        return b;
    }
    void Read(){
        var copy=draft.DeepClone().AsObject();
        foreach(var (key,read) in inputs){
            string[] keys=key.Split('.');
            try {
                JsonNode target=copy;
                foreach(var part in keys[..^1])target=target[part]!;
                target[keys[^1]]=read();
            }
            catch{throw new FormatException("参数格式错误 "+key);}
        }
        draft=copy;
    }
    StackPanel Tab(string title){
        var panel=new StackPanel{Margin=new(16)};
        tabs.Items.Add(new TabItem{Header=title,Padding=new(12,8,12,8),Content=new ScrollViewer{Content=panel,VerticalScrollBarVisibility=ScrollBarVisibility.Auto}});
        return panel;
    }
    void Build(){
        tabs.Items.Clear();inputs.Clear();
        var general=Tab("裁剪");
        general.Children.Add(ValidateButton("all","验证双阶段定位及 OCR"));
        foreach(var key in new[]{"stage1","stage2"}){
            var values=draft["vlm"]![key]!;
            var text=prompts[key]!.ToString();
            var section=new StackPanel();
            if(key=="stage2"){
                var enable=new CheckBox{Content="启用二裁，排除相邻残页",IsChecked=(bool)values["enabled"]!,Margin=new(0,16,0,8)};
                section.IsEnabled=enable.IsChecked==true;
                enable.Click+=(_,_)=>section.IsEnabled=enable.IsChecked==true;
                inputs["vlm.stage2.enabled"]=()=>enable.IsChecked==true;
                general.Children.Add(enable);
                var pct=new ComboBox{ItemsSource=Enumerable.Range(0,6),SelectedIndex=(int)values["padding_percent"]!,Width=70,HorizontalAlignment=HorizontalAlignment.Left};
                section.Children.Add(new TextBlock{Text="仅外扩二裁改变的边（%）"});
                section.Children.Add(pct);
                inputs["vlm.stage2.padding_percent"]=()=>pct.SelectedIndex;
            }
            general.Children.Add(section);
            section.Children.Add(new TextBlock{Text=key=="stage1"?"初裁 · 整体定位":"二裁 · 相邻残页",Margin=new(0,8,0,4)});
            var editor=new TextBox{Text=values["custom_prompt"]?.ToString()??text,AcceptsReturn=true,TextWrapping=TextWrapping.Wrap,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Height=150};
            section.Children.Add(editor);
            inputs["vlm."+key+".custom_prompt"]=()=>editor.Text.ReplaceLineEndings("\n")==text?null:JsonValue.Create(editor.Text);
            section.Children.Add(Button("恢复本阶段默认提示词",()=>{editor.Text=text;return Task.CompletedTask;}));
        }
        general.Children.Add(new TextBlock{Text="坐标和 JSON 规则由程序固定附加。阶段图片逐页自动清理。"});
        foreach(var (key,title) in new[]{("vlm","视觉模型"),("ocr","OCR"),("geometry","纠偏与编码"),("render","画布"),("batch","批处理")}){
            var page=Tab(title);
            foreach(var (field,value) in draft[key]!.AsObject()){
                if(!Labels.ContainsKey(field)||value==null||field=="do_sample")continue;
                var line=new DockPanel();
                line.Children.Add(new TextBlock{Text=Labels[field],Width=180});
                page.Children.Add(line);
                var path=key+"."+field;
                if(value.GetValueKind() is JsonValueKind.False or JsonValueKind.True){
                    var toggle=new CheckBox{IsChecked=(bool)value};
                    line.Children.Add(toggle);inputs[path]=()=>toggle.IsChecked==true;
                }else if(field=="existing_output"){
                    var choices=new ComboBox{ItemsSource=new[]{"skip","overwrite"},SelectedItem=value.ToString()};
                    line.Children.Add(choices);inputs[path]=()=>choices.SelectedItem.ToString();
                }else{
                    var box=new TextBox{Text=value is JsonArray?value.ToJsonString():value.ToString(),IsReadOnly=field is "backend" or "device",ToolTip=path};
                    if(field.EndsWith("_dir")){
                        var browse=Button("浏览",()=>{var d=new Microsoft.Win32.OpenFolderDialog();if(d.ShowDialog(this)==true)box.Text=d.FolderName;return Task.CompletedTask;});
                        DockPanel.SetDock(browse,Dock.Right);line.Children.Add(browse);
                    }
                    line.Children.Add(box);
                    bool str=value.GetValueKind()==JsonValueKind.String;
                    inputs[path]=()=>str?JsonValue.Create(box.Text.Trim()):JsonNode.Parse(box.Text);
                }
            }
            if(key=="vlm"||key=="ocr")page.Children.Add(ValidateButton(key,"验证模型与设备"));
        }
        var data=Tab("日志与缓存");
        foreach(var (kind,label) in new[]{("cache","预览缓存"),("logs","运行日志"),("data","长期数据库")}){
            var item=storage[kind]!;
            var path=item["path"]!.ToString();
            var info=new TextBlock{Margin=new(4,12,4,4),TextWrapping=TextWrapping.Wrap};
            void Update(long bytes)=>info.Text=$"{label}    {bytes/1048576d:F2} MB\n{path}";
            Update((long)item["bytes"]!);data.Children.Add(info);
            var line=new StackPanel{Orientation=Orientation.Horizontal};data.Children.Add(line);
            line.Children.Add(Button("打开目录",()=>{Process.Start(new ProcessStartInfo(path){UseShellExecute=true});return Task.CompletedTask;}));
            line.Children.Add(Button("清理"+label,async()=>{
                if(dirty)throw new InvalidOperationException("请先处理未保存的编辑。");
                if(MessageBox.Show(this,"确认清理"+label+"？","清理",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
                if(kind=="data"&&MessageBox.Show(this,"将永久删除处理历史、推理记录与复核。无法恢复，确定继续？","再次确认",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return;
                var r=await call(new{action="clear_data",kind,confirm=kind,confirm_long_term=kind=="data"});
                Update((long)r["bytes"]!);status.Text="已清理，请刷新文件列表。";
            }));
        }
        tabs.SelectedIndex=0;
    }
    Button ValidateButton(string part,string label)=>Button(label,async()=>{
        Read();status.Text="正在运行真实模型自检…";
        var response=await call(new{action="diagnose",part,config=draft});
        status.Text="通过 · "+(part=="ocr"?"":draft["vlm"]!["model"]+" / "+draft["vlm"]!["device"]+"   ")+(part=="vlm"?"":"PP-OCRv5 + PP-LCNet / CPU");
    });
}
