using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;
namespace PhoenixSetup {
 public sealed class SetupArt:Control {
  string kind;Image artwork;
  public string Kind{get{return kind;}set{if(kind==value)return;var next=SetupArtData.Create(value);var previous=artwork;artwork=next;kind=value;if(previous!=null)previous.Dispose();Invalidate();}}
  public SetupArt(string kind,int width,int height){Size=new Size(width,height);BackColor=Theme.Bg;TabStop=false;AccessibleName=kind=="pc-usb"?"USB stick inserted into the PC front USB port":kind=="cable"?"Blue Ethernet cable":kind=="usb"?"USB stick":"DVR setup";SetStyle(ControlStyles.AllPaintingInWmPaint|ControlStyles.UserPaint|ControlStyles.OptimizedDoubleBuffer,true);Kind=kind;}
  protected override void OnPaint(PaintEventArgs e){base.OnPaint(e);if(artwork==null)return;e.Graphics.InterpolationMode=InterpolationMode.HighQualityBicubic;e.Graphics.PixelOffsetMode=PixelOffsetMode.HighQuality;float scale=Math.Min(Width/(float)artwork.Width,Height/(float)artwork.Height);int w=(int)(artwork.Width*scale),h=(int)(artwork.Height*scale);e.Graphics.DrawImage(artwork,(Width-w)/2,(Height-h)/2,w,h);}
  protected override void Dispose(bool disposing){if(disposing&&artwork!=null){artwork.Dispose();artwork=null;}base.Dispose(disposing);}
 }
}
