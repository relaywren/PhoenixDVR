using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Security.Cryptography;

namespace PhoenixSetup {
 public interface IDeviceShell {
  string Run(string command,int seconds=30,bool privateOutput=false);
  byte[] ReadFile(string path);
 }
 public static class StockBoot {
  public const string LibraryPath="/lib:/usr/lib:/home/hybroad/lib:/usr/hybroad/lib:/usr/local/lib";
  public const string Utility="/home/hybroad/bin/yuxing-utility.elf";
  public static string UtilityCommand(string arguments){return "LD_PRELOAD= LD_LIBRARY_PATH="+LibraryPath+" "+Utility+" "+arguments;}
  public static void VerifyFile(IDeviceShell shell,string path,long bytes,string expected){
   long actual;if(!Int64.TryParse(shell.Run("wc -c < "+FactoryTerminal.Quote(path)).Trim(),out actual)||actual!=bytes)throw new IOException("USB helper length differs: "+path);
   using(var hash=SHA256.Create()){
    for(long offset=0;offset<bytes;offset+=16384){byte[] block=NvramMap.Octal(shell.Run("dd if="+FactoryTerminal.Quote(path)+" bs=16384 skip="+(offset/16384)+" count=1 2>/dev/null | od -v -b",60,true));
     if(block.Length!=Math.Min(16384,bytes-offset))throw new IOException("USB helper readback was incomplete: "+path);hash.TransformBlock(block,0,block.Length,block,0);
    }hash.TransformFinalBlock(new byte[0],0,0);
    if(BitConverter.ToString(hash.Hash).Replace("-","").ToLowerInvariant()!=expected)throw new IOException("USB helper checksum differs: "+path);
   }
  }
  public static DeviceReview Validate(NvramMap saved,string command,string model,string kernel,string architecture){
   if(!DeviceReview.SupportedBoard(model)||kernel!="4.1.20-1.9"||architecture!="armv7l"||!Regex.IsMatch(command,@"\brunlevel=1\b")||command.Contains("HYBROAD_PARTITION")||command.Contains("HYBROAD_WAYLAND_PARTITION"))throw new IOException("The DVR is not running a supported system. No boot setting was changed.");
   if(saved.Get("RUNLEVEL")!="1"||!BootSlots.Valid(saved.Get("KERNEL"))||!BootSlots.Valid(saved.Get("ROOTFS"))||saved.Get("MEMCONFIG")!=DeviceReview.MemoryLayout)throw new IOException("Unsupported saved firmware slots or memory layout. No boot setting was changed.");
   if(!Regex.IsMatch(command,@"\bflash0\.kernel"+saved.Get("KERNEL")+@"\b")||!Regex.IsMatch(command,@"\broot="+saved.Get("ROOTFS")+@"\b")||!command.Contains(DeviceReview.MemoryLayout))throw new IOException("Running stock firmware differs from the saved firmware selection. Review recovery before installing.");
   return new DeviceReview{Identity=model.Trim()+" / DVR",Kernel=saved.Get("KERNEL"),Rootfs=saved.Get("ROOTFS"),Memory=saved.Get("MEMCONFIG"),Runlevel="1",Startup=saved.Get("STARTUP"),StartupAbsent=saved.Get("STARTUP")==null};
  }
  public static NvramMap Configure(IDeviceShell shell,NvramMap original,DeviceReview review,string cidSha,Action saveRecovery,Action<NvramMap,string> verify){
   if(review==null||!review.Compatible||review.Runlevel!="1")throw new IOException("Stock device review is required");
   verify(original,"stock-before-boot");
   string actual=EthernetInstallLink.Hash(Encoding.ASCII.GetBytes(shell.Run("cat /sys/class/block/mmcblk0/device/cid").Trim()));
   if(actual!=cidSha)throw new IOException("Device identity changed. Boot settings were not changed.");
   EthernetInstallLink.RequireFactoryUtility(shell.ReadFile(Utility));
   saveRecovery(); // Durable session identity/token MUST precede the boot write.
   var wanted=original.Copy();wanted.Set("STARTUP",BootSlots.Startup(review.Kernel,review.Rootfs));
   if(original.Get("STARTUP")!=wanted.Get("STARTUP"))shell.Run(UtilityCommand("-env STARTUP "+FactoryTerminal.Quote(wanted.Get("STARTUP"))));
   verify(wanted,"stock-boot-verified"); // Both environment copies, every field.
   return wanted;
  }
 }
}
