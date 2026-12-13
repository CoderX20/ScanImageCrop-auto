using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
namespace ScanImageCrop;

public sealed class PreviewPane : Grid
{
    readonly Canvas surface=new();
    readonly Image image=new(){Stretch=Stretch.Fill};
    readonly Rectangle crop=new(){Stroke=Brushes.Cyan,StrokeThickness=2,Fill=new SolidColorBrush(Color.FromArgb(32,0,190,215))};
    readonly Rectangle first=new(){Stroke=Brushes.OrangeRed,StrokeThickness=4};
    readonly Rectangle box=new(){Stroke=Brushes.LimeGreen,StrokeThickness=2};
    readonly Rectangle expanded=new(){Stroke=Brushes.Gold,StrokeDashArray=new DoubleCollection{4,3},StrokeThickness=2};
    Point down,origin,offset;
    double scale=1,zoom=1;
    int width,height;
    int[]? candidate,render,initial;
    public bool Selecting;
    public bool ShowBox=true,ShowInitial=true,ShowFinal=true;
    public event Action<int[]>? Selected;
    public event Action<double,Point>? Moved;
    public PreviewPane()
    {
        Background=new SolidColorBrush(Color.FromRgb(36,48,56));
        ClipToBounds=true;
        Children.Add(surface);
        foreach(var el in new UIElement[]{image,first,box,expanded,crop})surface.Children.Add(el);
        SizeChanged+=(_,_)=>Layout();
        MouseWheel+=(_,e)=>{
            var p=e.GetPosition(this);
            var center=new Point(ActualWidth/2,ActualHeight/2);
            var next=Math.Clamp(zoom*(e.Delta>0?1.2:1/1.2),.1,40);
            offset=(Point)((p-center)-(p-center-(Vector)offset)*(next/zoom));
            SetZoom(next,offset,true);
        };
        MouseLeftButtonDown+=(_,e)=>{
            if(image.Source==null)return;
            down=e.GetPosition(this);origin=offset;
            CaptureMouse();
        };
        MouseMove+=(_,e)=>{
            if(!IsMouseCaptured)return;
            var p=e.GetPosition(this);
            if(Selecting) Draw(crop,new Rect(down,p));
            else SetZoom(zoom,origin+(p-down),true);
        };
        MouseLeftButtonUp+=(_,e)=>{
            if(!IsMouseCaptured)return;
            ReleaseMouseCapture();
            if(!Selecting)return;
            Selecting=false;crop.Visibility=Visibility.Hidden;
            Rect rect=new(Pixel(down),Pixel(e.GetPosition(this)));
            if(rect.Width>=1 && rect.Height>=1)
                Selected?.Invoke([(int)rect.Left,(int)rect.Top,(int)Math.Ceiling(rect.Right),(int)Math.Ceiling(rect.Bottom)]);
        };
    }
    Point Pixel(Point p)=>new(Math.Clamp((p.X-Canvas.GetLeft(image))/scale,0,width),Math.Clamp((p.Y-Canvas.GetTop(image))/scale,0,height));
    static void Draw(Rectangle shape,Rect rect){
        Canvas.SetLeft(shape,rect.Left);Canvas.SetTop(shape,rect.Top);
        shape.Width=rect.Width;shape.Height=rect.Height;shape.Visibility=Visibility.Visible;
    }
    public void Layout(){
        first.Visibility=box.Visibility=expanded.Visibility=crop.Visibility=Visibility.Hidden;
        if(width<=0||height<=0||ActualWidth<=0||ActualHeight<=0)return;
        scale=zoom*Math.Min(ActualWidth/width,ActualHeight/height);
        image.Width=width*scale;image.Height=height*scale;
        double x=(ActualWidth-image.Width)/2+offset.X,y=(ActualHeight-image.Height)/2+offset.Y;
        Canvas.SetLeft(image,x);Canvas.SetTop(image,y);
        void Mark(Rectangle line,int[]? q){
            if(q is {Length:4})Draw(line,new Rect(x+q[0]*scale,y+q[1]*scale,(q[2]-q[0])*scale,(q[3]-q[1])*scale));
        }
        if(ShowInitial)Mark(first,initial);if(ShowBox)Mark(box,candidate);if(ShowFinal)Mark(expanded,render);
    }
    public void SetZoom(double value,Point pos,bool notify=false){
        zoom=value;offset=pos;Layout();if(notify)Moved?.Invoke(zoom,pos);
    }
    public void Actual(){if(width>0 && ActualWidth>0)SetZoom(1/Math.Min(ActualWidth/width,ActualHeight/height),new());}
    public void Set(BitmapSource? source,int w=0,int h=0,int[]? b=null,int[]? e=null,int[]? b1=null){
        image.Source=source;width=w;height=h;candidate=b;render=e;
        initial=b1;Selecting=false;SetZoom(1,new());
    }
    public static BitmapImage Load(string path){
        using var stream=File.OpenRead(path);
        var bitmap=new BitmapImage();
        bitmap.BeginInit();bitmap.CacheOption=BitmapCacheOption.OnLoad;bitmap.StreamSource=stream;
        bitmap.EndInit();bitmap.Freeze();return bitmap;
    }
}
