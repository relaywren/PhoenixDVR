using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;

namespace PhoenixSetup.Learning {
 public sealed class Adapter {
  public string Id,Name; public int Index;public byte[] Mac;public bool Wireless;
  public override string ToString(){return Name;}
  public static List<Adapter> List(bool includeWireless=false){
   var result=new List<Adapter>();
   foreach(var n in NetworkInterface.GetAllNetworkInterfaces()){
    string d=n.Description.ToLowerInvariant();
    bool wireless=n.NetworkInterfaceType==NetworkInterfaceType.Wireless80211;
    if((n.NetworkInterfaceType!=NetworkInterfaceType.Ethernet&&!(includeWireless&&wireless))||n.GetPhysicalAddress().GetAddressBytes().Length!=6||new[]{"virtual","hyper-v","vpn","tap-","wintun","wireguard","loopback"}.Any(d.Contains))continue;
    if(wireless&&n.OperationalStatus!=OperationalStatus.Up)continue;
    var v=n.GetIPProperties().GetIPv4Properties();if(v!=null)result.Add(new Adapter{Id=n.Id,Name=n.Name,Index=v.Index,Mac=n.GetPhysicalAddress().GetAddressBytes(),Wireless=wireless});
   }return result;
  }
 }
 public sealed class AddressPlan {
  public IPAddress Pc,Dvr;public string Mask="255.255.255.0";
  public static AddressPlan Choose(){
   foreach(int subnet in new[]{77,78,79,173,174,175,231,232}){
    var plan=new AddressPlan{Pc=IPAddress.Parse("192.168."+subnet+".1"),Dvr=IPAddress.Parse("192.168."+subnet+".2")};
    if(!Conflicts(plan.Pc))return plan;
   }throw new IOException("No unused test subnet found. Disconnect overlapping VPN/network connections and refresh.");
  }
  public static bool Conflicts(IPAddress candidate){
   byte[] b=candidate.GetAddressBytes();
   foreach(var n in NetworkInterface.GetAllNetworkInterfaces())foreach(var u in n.GetIPProperties().UnicastAddresses){
    if(u.Address.AddressFamily!=AddressFamily.InterNetwork)continue;
    byte[] a=u.Address.GetAddressBytes(),m=u.IPv4Mask.GetAddressBytes();bool match=true;
    for(int i=0;i<4;i++)if((a[i]&m[i])!=(b[i]&m[i]))match=false;
    if(match)return true;
   }return false;
  }
 }
 public sealed class TemporaryAddress:IDisposable {
  [DllImport("iphlpapi.dll")]static extern uint AddIPAddress(uint address,uint mask,uint index,out uint context,out uint instance);
  [DllImport("iphlpapi.dll")]static extern uint DeleteIPAddress(uint context);
  uint context;bool owned;readonly Action<string> log;
  public TemporaryAddress(Adapter adapter,AddressPlan plan,Action<string> log){
   this.log=log;
   var current=Adapter.List(adapter.Wireless).Find(a=>a.Id==adapter.Id&&a.Index==adapter.Index&&a.Wireless==adapter.Wireless);if(current==null)throw new IOException("The selected network adapter changed. Refresh the list.");
   if(AddressPlan.Conflicts(plan.Pc))throw new IOException("The test subnet is now in use. Refresh the network settings before starting.");
   uint instance;uint code=AddIPAddress(BitConverter.ToUInt32(plan.Pc.GetAddressBytes(),0),BitConverter.ToUInt32(IPAddress.Parse(plan.Mask).GetAddressBytes(),0),(uint)adapter.Index,out context,out instance);
   if(code!=0)throw new Win32Exception((int)code,"Could not add temporary PC address");owned=true;
   try{
    for(int i=0;i<150;i++){
     bool ready=false;
     foreach(var n in NetworkInterface.GetAllNetworkInterfaces())if(n.Id==adapter.Id)foreach(var u in n.GetIPProperties().UnicastAddresses)if(u.Address.Equals(plan.Pc)){
      if(u.DuplicateAddressDetectionState==DuplicateAddressDetectionState.Duplicate)throw new IOException("Duplicate PC address detected.");
      ready=u.DuplicateAddressDetectionState==DuplicateAddressDetectionState.Preferred;
     }
     if(ready){using(var s=new Socket(AddressFamily.InterNetwork,SocketType.Stream,ProtocolType.Tcp)){s.Bind(new IPEndPoint(plan.Pc,0));}log("Temporary PC address ready: "+plan.Pc);return;}
     Thread.Sleep(100);
    }throw new TimeoutException("Windows did not activate the temporary PC address. Check the Ethernet cable.");
   }catch{Dispose();throw;}
  }
  public void Dispose(){if(!owned)return;uint code=DeleteIPAddress(context);if(code==0){owned=false;log("Temporary PC address removed.");}else throw new Win32Exception((int)code,"Could not remove temporary PC address; restart Windows to clear it");}
 }
 public sealed class Firewall:IDisposable {
  readonly List<string> names=new List<string>();readonly Action<string> log;
  static void Run(params string[] args){
   var info=new ProcessStartInfo("netsh.exe",String.Join(" ",args.Select(a=>"\""+a.Replace("\"","")+"\""))){UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true};
   using(var p=Process.Start(info)){var stdout=p.StandardOutput.ReadToEndAsync();var stderr=p.StandardError.ReadToEndAsync();if(!p.WaitForExit(12000)){p.Kill();throw new TimeoutException("Windows Firewall command timed out");}if(p.ExitCode!=0)throw new IOException("Windows Firewall: "+stdout.Result+stderr.Result);}
  }
  public Firewall(Adapter adapter,AddressPlan plan,string executable,Action<string> log,bool dhcp=false){
   this.log=log;
   try{foreach(string protocol in new[]{"TCP","UDP"}){
    string name="Phoenix Stock Test "+Guid.NewGuid().ToString("N");names.Add(name);
    Run("advfirewall","firewall","add","rule","name="+name,"dir=in","action=allow","protocol="+protocol,"localport="+(protocol=="TCP"?"53,80,443":"53"),"localip="+plan.Pc,"remoteip="+plan.Dvr,"program="+executable,"profile=any","enable=yes");
   }
   if(dhcp){
    string name="Phoenix DHCP Test "+Guid.NewGuid().ToString("N");names.Add(name);
    // Unconfigured clients send from 0.0.0.0 to the limited broadcast address.
    // DHCP arrival-interface filtering is enforced by the service before reply.
    Run("advfirewall","firewall","add","rule","name="+name,"dir=in","action=allow","protocol=UDP","localport=67","remoteport=68","interfacetype=lan","program="+executable,"profile=any","enable=yes");
   }
   log("Temporary firewall rules added for this app, PC address and DVR address"+(dhcp?", plus DHCP broadcasts checked against the selected Ethernet interface":"")+" (including unidentified networks).");}catch{Dispose();throw;}
  }
  public void Dispose(){foreach(var name in names.ToArray()){try{Run("advfirewall","firewall","delete","rule","name="+name);names.Remove(name);}catch(Exception e){log("Firewall cleanup: "+e.Message);}}}
 }
}
