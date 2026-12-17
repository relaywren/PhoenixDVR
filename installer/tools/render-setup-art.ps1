param([string]$Output=(Join-Path $PSScriptRoot '../artwork/setup'),[string]$Source=(Join-Path $PSScriptRoot '../src/SetupArtData.cs'))
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @"
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
public static class SetupAssetRenderer {
 static Color C(string s){return ColorTranslator.FromHtml(s);}
 static GraphicsPath Round(float x,float y,float w,float h,float r){var p=new GraphicsPath();p.AddArc(x,y,r,r,180,90);p.AddArc(x+w-r,y,r,r,270,90);p.AddArc(x+w-r,y+h-r,r,r,0,90);p.AddArc(x,y+h-r,r,r,90,90);p.CloseFigure();return p;}
 static void Box(Graphics g,float x,float y,float w,float h,float r,string a,string b,string line){using(var p=Round(x,y,w,h,r))using(var fill=new LinearGradientBrush(new RectangleF(x,y,w,h),C(a),C(b),90)){g.FillPath(fill,p);if(line!=null)using(var pen=new Pen(C(line),1.8f))g.DrawPath(pen,p);}}
 static void Line(Graphics g,string c,float width,params PointF[] points){using(var p=new Pen(C(c),width)){p.StartCap=p.EndCap=LineCap.Round;p.LineJoin=LineJoin.Round;g.DrawLines(p,points);}}
 static void Shadow(Graphics g,float x,float y,float w,float h){for(int i=8;i>0;i--)using(var b=new SolidBrush(Color.FromArgb(5,0,0,0)))g.FillEllipse(b,x-i,y-i/2,w+i*2,h+i);}
 static void Usb(Graphics g,float x,float y,float scale){var saved=g.Save();g.TranslateTransform(x,y);g.ScaleTransform(scale,scale);Shadow(g,10,73,200,15);Box(g,152,18,61,51,5,"#f1e8dc","#8d9397","#e6ddd0");for(int i=0;i<2;i++)Box(g,169+i*22,29,11,15,2,"#302b28","#15120f",null);Box(g,2,7,159,75,17,"#62534b","#211b17","#a18a73");Box(g,8,12,148,27,12,"#837160","#51443a",null);Box(g,11,61,143,13,6,"#f5bb46","#c26116",null);using(var pen=new Pen(C("#e0d0b7"),2))g.DrawEllipse(pen,23,29,25,25);Line(g,"#a8b2ba",2,new PointF(87,21),new PointF(139,21));g.Restore(saved);}
 static void Plug(Graphics g,float x,float y){Box(g,x-25,y-25,50,56,9,"#c1d6df","#6b8e9c","#d9edf1");Box(g,x-17,y-34,34,13,3,"#d5e3e7","#97b3bd","#d5e3e7");for(int k=-12;k<=12;k+=6)Box(g,x+k-2,y-21,4,18,1,"#fbe6a2","#c9a34b",null);Box(g,x-25,y+9,50,38,10,"#44bcff","#0872c7","#57bafa");Line(g,"#075087",3,new PointF(x-13,y+23),new PointF(x+13,y+23));Line(g,"#075087",3,new PointF(x-13,y+31),new PointF(x+13,y+31));}
 static void Cable(Graphics g){using(var path=new GraphicsPath()){path.AddBezier(90,86,64,231,337,231,310,86);using(var p=new Pen(C("#052b50"),23)){p.StartCap=p.EndCap=LineCap.Round;g.DrawPath(p,path);}using(var p=new Pen(C("#148de0"),17)){g.DrawPath(p,path);}using(var p=new Pen(C("#55c4ff"),4)){g.DrawPath(p,path);}}Plug(g,90,55);Plug(g,310,55);}
 static void Dvr(Graphics g,bool rear){Shadow(g,95,173,375,30);Box(g,80,63,399,34,15,"#a18a73","#4a3d32","#b9a28b");Box(g,64,82,432,98,18,"#66564a","#211b17","#a48b73");Box(g,76,95,408,64,10,"#302821","#15120f","#57473b");Box(g,86,178,46,12,5,"#161311","#080706",null);Box(g,426,178,46,12,5,"#161311","#080706",null);if(rear){for(int i=0;i<3;i++)using(var pen=new Pen(C("#b9aa96"),4))g.DrawEllipse(pen,100+i*42,116,18,18);Box(g,252,112,65,26,3,"#8b8f90","#373b40","#c5c4bb");Box(g,350,108,51,35,4,"#181a1b","#080a0c","#a9b1b4");for(int i=0;i<4;i++)Line(g,"#817060",2,new PointF(430+i*9,108),new PointF(430+i*9,145));}else{using(var b=new SolidBrush(C("#f5b731")))g.FillEllipse(b,93,118,11,11);Box(g,132,111,127,31,5,"#070b0e","#101d27","#405363");Line(g,"#38a9e8",3,new PointF(153,126),new PointF(236,126));for(int i=0;i<5;i++)Line(g,"#6a5b4d",2,new PointF(373+i*15,112),new PointF(373+i*15,140));}}
 static void Badge(Graphics g,string kind){float x=620,y=114;using(var p=new Pen(Color.FromArgb(16,245,183,49),14))g.DrawEllipse(p,x-61,y-61,122,122);using(var b=new SolidBrush(C("#211b16")))g.FillEllipse(b,x-55,y-55,110,110);using(var p=new Pen(C(kind=="done"?"#81d7ad":"#f5b731"),3))g.DrawEllipse(p,x-55,y-55,110,110);if(kind=="power"){using(var p=new Pen(C("#f9c44f"),7)){p.StartCap=p.EndCap=LineCap.Round;g.DrawArc(p,x-27,y-25,54,54,-53,286);g.DrawLine(p,x,y-37,x,y);}}else if(kind=="checking"){using(var p=new Pen(C("#61c0fa"),6)){g.DrawEllipse(p,x-25,y-26,39,39);g.DrawLine(p,x+9,y+8,x+30,y+29);}}else if(kind=="done"){Line(g,"#81d7ad",7,new PointF(x-28,y),new PointF(x-7,y+21),new PointF(x+30,y-23));}else{using(var p=new Pen(C("#50b6f4"),6)){p.StartCap=p.EndCap=LineCap.Round;g.DrawArc(p,x-29,y-29,58,58,42,292);}Line(g,"#50b6f4",5,new PointF(x+14,y-36),new PointF(x+29,y-15),new PointF(x+7,y-14));}}
 public static void Render(string kind,string output){int w=kind=="usb"||kind=="cable"?400:800,h=kind=="usb"||kind=="cable"?240:250;using(var b=new Bitmap(w*2,h*2,PixelFormat.Format32bppArgb))using(var g=Graphics.FromImage(b)){g.Clear(Color.Transparent);g.ScaleTransform(2,2);g.SmoothingMode=SmoothingMode.AntiAlias;g.CompositingQuality=CompositingQuality.HighQuality;if(kind=="usb")Usb(g,53,60,1.4f);else if(kind=="cable")Cable(g);else if(kind=="pc-usb"){Shadow(g,212,210,330,25);Box(g,242,14,178,202,17,"#7a6a5c","#29221c","#a48c76");Box(g,258,27,145,173,11,"#342a23","#161311","#665243");Box(g,269,43,123,22,4,"#777570","#2b2c2c","#8a8b83");Box(g,273,89,55,19,3,"#0f1216","#070a0d","#55b8f0");using(var brush=new SolidBrush(C("#f5b731")))g.FillEllipse(brush,371,86,10,10);for(int i=0;i<5;i++)Line(g,"#6b5b4b",3,new PointF(275,145+i*9),new PointF(386,145+i*9));var saved=g.Save();g.TranslateTransform(450,65);g.ScaleTransform(-.7f,.7f);Usb(g,0,0,1);g.Restore(saved);}else if(kind=="done"){g.TranslateTransform(-220,0);Badge(g,kind);}else{Dvr(g,kind=="dvr-usb");if(kind=="dvr-usb"){var saved=g.Save();g.TranslateTransform(560,96);g.ScaleTransform(-.75f,.75f);Usb(g,0,0,1);g.Restore(saved);}else Badge(g,kind);}b.Save(output,ImageFormat.Png);}}
}
"@
New-Item -ItemType Directory -Path $Output -Force | Out-Null
$Output=(Resolve-Path -LiteralPath $Output).ProviderPath
$Source=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Source)
$parts=New-Object Collections.Generic.List[string]
$parts.Add('using System;using System.IO;using System.Drawing;namespace PhoenixSetup { internal static class SetupArtData { public static Image Create(string kind){string data;switch(kind){')
foreach($kind in @('usb','cable','pc-usb','power','checking','dvr-usb','install','reboot','done')){
 $file=Join-Path $Output ($kind+'.png');[SetupAssetRenderer]::Render($kind,$file)
 # Keep only pixel-critical PNG chunks. No text, EXIF, time, profile or provenance chunks.
 $data=[IO.File]::ReadAllBytes($file);$clean=New-Object IO.MemoryStream;$clean.Write($data,0,8);$offset=8
 while($offset -lt $data.Length){$length=[int64]$data[$offset]*16777216+[int64]$data[$offset+1]*65536+[int64]$data[$offset+2]*256+[int64]$data[$offset+3];$type=[Text.Encoding]::ASCII.GetString($data,$offset+4,4);if($type -in @('IHDR','IDAT','IEND')){$clean.Write($data,$offset,[int]($length+12))};$offset+=[int]($length+12)}
 [IO.File]::WriteAllBytes($file,$clean.ToArray());$clean.Dispose()
 $base64=[Convert]::ToBase64String([IO.File]::ReadAllBytes($file));$chunks=New-Object Collections.Generic.List[string]
 for($i=0;$i -lt $base64.Length;$i+=8000){$chunks.Add('"'+$base64.Substring($i,[Math]::Min(8000,$base64.Length-$i))+'"')}
 $parts.Add('case "'+$kind+'":data='+($chunks -join '+')+';break;')
}
$parts.Add('default:throw new ArgumentException("Unknown setup illustration");}using(var s=new MemoryStream(Convert.FromBase64String(data)))using(var image=Image.FromStream(s))return new Bitmap(image);}}}')
[IO.File]::WriteAllText($Source,($parts -join "`n"),(New-Object Text.UTF8Encoding($false)))
Write-Output 'Generated metadata-free PNG illustrations and embedded C# assets.'
