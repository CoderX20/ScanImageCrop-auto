using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Text.Json.Nodes;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
namespace ScanImageCrop;

public abstract class Observable : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler? PropertyChanged;
    protected void Changed([CallerMemberName]string? key=null)=>PropertyChanged?.Invoke(this,new(key));
}
public sealed class PageItem : Observable
{
    [DllImport("shlwapi",CharSet=CharSet.Unicode)] public static extern int StrCmpLogicalW(string x,string y);
    public static readonly Dictionary<string,string> Labels=new(){
        ["pending"]="待处理",["processing"]="处理中",["edited"]="已编辑",["unchanged"]="无需修改",["rejected"]="拒绝",
        ["error"]="异常",["skipped"]="跳过",["manual_original"]="使用原图",["manual_edited"]="人工编辑",
        ["cancelled"]="取消",["interrupted"]="中断",["external_modified"]="待核验"};
    public required string Name{get;init;}
    public required JsonObject Data{get;set;}
    public string? Id=>Data["task_id"]?.ToString();
    public string Status{get=>Data["status"]?.ToString()??"pending";set{Data["status"]=value;Changed();Changed(nameof(StatusText));Changed(nameof(Color));}}
    public bool NeedsReview=>Data["needs_review"]?.GetValue<bool>()==true;
    public string StatusText=>NeedsReview && Status is ("edited" or "unchanged")?"待复核":Labels.GetValueOrDefault(Status,Status);
    public string Color=>StatusText=="待复核"?"#9A560A":Status switch{"error" or "interrupted"=>"#B2312E","rejected" or "external_modified"=>"#9A560A","pending"=>"#61747D",_=>"#00675E"};
}
public sealed class MainViewModel : Observable
{
    public ObservableCollection<PageItem> Pages{get;}=new();
    string mode="",batch="",heading="结果图片",summary="选择原始文件夹和结果文件夹";
    public string Mode{get=>mode;set{mode=value;Changed();}}
    public string Batch{get=>batch;set{batch=value;Changed();}}
    public string Heading{get=>heading;set{heading=value;Changed();}}
    public string Summary{get=>summary;set{summary=value;Changed();}}
}
public sealed class EditSession
{
    public record State(string Base,JsonArray Ops);
    public State Current{get;private set;}=new("input",[]);
    readonly List<State> undo=new(),redo=new();
    public bool Dirty=>Current.Ops.Count>0;
    public void Reset(string source){Current=new(source,[]);undo.Clear();redo.Clear();}
    public void Add(JsonObject op,bool useInput=false){
        undo.Add(Current);if(undo.Count>10)undo.RemoveAt(0);redo.Clear();
        var ops=useInput?new JsonArray():Current.Ops.DeepClone().AsArray();
        ops.Add(op);Current=new(useInput?"input":Current.Base,ops);
    }
    public bool Move(bool forward){
        var src=forward?redo:undo;var dest=forward?undo:redo;
        if(src.Count==0)return false;
        dest.Add(Current);Current=src[^1];src.RemoveAt(src.Count-1);return true;
    }
}
