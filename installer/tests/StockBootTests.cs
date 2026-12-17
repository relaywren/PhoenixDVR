using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace PhoenixSetup {
 public static class StockBootTests {
  sealed class Shell:IDeviceShell {
   public string Cid=new string('a',32);public byte[] File=new byte[]{1};public readonly List<string> Commands=new List<string>();public Action<string> OnWrite;
   public string Run(string command,int seconds=30,bool privateOutput=false){
    Commands.Add(command);
    if(command.StartsWith("cat /sys/"))return Cid;
    if(command.StartsWith("wc -c"))return File.Length.ToString();
    if(command.StartsWith("dd if=")){int skip=Int32.Parse(Regex.Match(command,@"skip=([0-9]+)").Groups[1].Value);byte[] block=File.Skip(skip*16384).Take(16384).ToArray();var text=new StringBuilder();for(int n=0;n<block.Length;n+=16){text.Append(Convert.ToString(n,8).PadLeft(7,'0'));for(int j=n;j<Math.Min(n+16,block.Length);j++)text.Append(' ').Append(Convert.ToString(block[j],8).PadLeft(3,'0'));text.Append('\n');}return text.ToString();}
    if(command.Contains("-env STARTUP")){if(OnWrite!=null)OnWrite(command);return "congratulation, ok.";}
    return "";
   }
   public byte[] ReadFile(string path){return File;}
  }
  static NvramMap Map(string kernel="0",string root="0"){
   var map=new NvramMap();map.Set("KERNEL",kernel);map.Set("ROOTFS",root);map.Set("RUNLEVEL","1");map.Set("MEMCONFIG",DeviceReview.MemoryLayout);map.Set("OTHER","keep");map.Records["OTHER"].Flags=7;return map;
  }
  static DeviceReview Review(NvramMap map){return new DeviceReview{Identity=DeviceReview.RequiredBoard,Kernel=map.Get("KERNEL"),Rootfs=map.Get("ROOTFS"),Runlevel="1",StartupAbsent=map.Get("STARTUP")==null};}
  static string CidHash(Shell shell){return EthernetInstallLink.Hash(Encoding.ASCII.GetBytes(shell.Cid));}
  static void Reject(Action work){try{work();}catch(IOException){return;}throw new Exception("Expected refusal");}
  public static void Run(Action<string,Action> test,Action<bool> assert){
   test("Short board-family label does not broaden the exact device allowlist",()=>{
    assert(DeviceReview.BoardFamily=="BCM9725"&&DeviceReview.SupportedBoard(DeviceReview.RequiredBoard));
    assert(!DeviceReview.SupportedBoard(DeviceReview.BoardFamily)&&!DeviceReview.SupportedBoard("BCM97259999")&&!DeviceReview.SupportedBoard(null));
    assert(!new DeviceReview{Identity=DeviceReview.BoardFamily,Kernel="0",Rootfs="0"}.Compatible);
    Reject(()=>StockBoot.Validate(Map(),"flash0.kernel0 root=0 runlevel=1 "+DeviceReview.MemoryLayout,DeviceReview.BoardFamily,"4.1.20-1.9","armv7l"));
   });
   DhcpTests.Run(test,assert);
   test("Learning stock review preserves every selected slot pair",()=>{foreach(string k in new[]{"0","1"})foreach(string r in new[]{"0","1"}){var map=Map(k,r);var review=StockBoot.Validate(map,"HYBROAD_7252 flash0.kernel"+k+" root="+r+" runlevel=1 "+DeviceReview.MemoryLayout,DeviceReview.RequiredBoard,"4.1.20-1.9","armv7l");assert(review.Kernel==k&&review.Rootfs==r&&review.Compatible);}});
   test("Learning review refuses running and saved slot mismatch",()=>{Reject(()=>StockBoot.Validate(Map(),"flash0.kernel1 root=0 runlevel=1 "+DeviceReview.MemoryLayout,DeviceReview.RequiredBoard,"4.1.20-1.9","armv7l"));});
   test("Learning boot write saves reconnect first and verifies all saved fields",()=>{
    var shell=new Shell();var original=Map();var before=original.Copy();bool saved=false;int checks=0;
    shell.OnWrite=c=>{assert(saved);assert(c.Contains(StockBoot.LibraryPath));assert(!c.Contains("-env KERNEL")&&!c.Contains("-env ROOTFS")&&!c.Contains("-env RUNLEVEL"));};
    var wanted=StockBoot.Configure(shell,original,Review(original),CidHash(shell),()=>saved=true,(map,label)=>{checks++;assert(map.Get("KERNEL")=="0"&&map.Get("ROOTFS")=="0"&&map.Get("RUNLEVEL")=="1"&&map.Get("OTHER")=="keep"&&map.Records["OTHER"].Flags==7);});
    assert(saved&&checks==2&&original.Same(before)&&wanted.Get("STARTUP")==BootSlots.Startup("0","0"));assert(shell.Commands.Count(c=>c.Contains("-env"))==1);assert(!shell.Commands.Any(c=>c.Contains("reboot")));
   });
   test("Learning boot refuses changed device before writing",()=>{var shell=new Shell();Reject(()=>StockBoot.Configure(shell,Map(),Review(Map()),new string('0',64),()=>{throw new Exception("Must not save");},(m,l)=>{}));assert(!shell.Commands.Any(c=>c.Contains("-env")));});
   test("Learning boot refuses changed environment before writing",()=>{var shell=new Shell();Reject(()=>StockBoot.Configure(shell,Map(),Review(Map()),CidHash(shell),()=>{},(m,l)=>{throw new IOException("copy differs");}));assert(shell.Commands.Count==0);});
   test("Learning boot cannot write if recovery save fails",()=>{var shell=new Shell();Reject(()=>StockBoot.Configure(shell,Map(),Review(Map()),CidHash(shell),()=>{throw new IOException("disk full");},(m,l)=>{}));assert(!shell.Commands.Any(c=>c.Contains("-env")));});
   test("Learning boot readback mismatch cannot become success",()=>{var shell=new Shell();Reject(()=>StockBoot.Configure(shell,Map(),Review(Map()),CidHash(shell),()=>{},(m,l)=>{if(l=="stock-boot-verified")throw new IOException("readback differs");}));assert(!shell.Commands.Any(c=>c.Contains("reboot")));});
   test("Learning already selected boot entry is verified without another write",()=>{var shell=new Shell();var map=Map();map.Set("STARTUP",BootSlots.Startup("0","0"));StockBoot.Configure(shell,map,Review(map),CidHash(shell),()=>{},(m,l)=>{});assert(!shell.Commands.Any(c=>c.Contains("-env")));});
   test("Learning helper verification hashes complete chunks and rejects corruption",()=>{
    var shell=new Shell{File=Enumerable.Range(0,40001).Select(i=>(byte)(i%251)).ToArray()};string sha=EthernetInstallLink.Hash(shell.File);StockBoot.VerifyFile(shell,"/tmp/helper",shell.File.Length,sha);assert(shell.Commands.Count(c=>c.StartsWith("dd if="))==3);shell.File[20000]^=1;Reject(()=>StockBoot.VerifyFile(shell,"/tmp/helper",shell.File.Length,sha));
   });
   test("Learning helper verification rejects wrong length before reading",()=>{var shell=new Shell();Reject(()=>StockBoot.VerifyFile(shell,"/tmp/helper",2,new string('0',64)));assert(!shell.Commands.Any(c=>c.StartsWith("dd if=")));});
   test("Learning UI preview opens without discovery or USB enumeration",()=>{using(var form=new LearningSetupForm(true)){form.ShowInTaskbar=false;form.StartPosition=System.Windows.Forms.FormStartPosition.Manual;form.Location=new System.Drawing.Point(-4000,-4000);form.Show();form.PreviewStage(1);System.Windows.Forms.Application.DoEvents();assert(form.Text=="Phoenix Setup");form.Close();}});
  }
 }
}
