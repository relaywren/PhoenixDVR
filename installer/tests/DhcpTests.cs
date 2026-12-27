using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.IO;
using System.Text;
using System.Windows.Forms;
using PhoenixSetup.Learning;

namespace PhoenixSetup {
 public static class DhcpTests {
  static readonly byte[] Own={2,0,0,0,0,1},Client={2,0,0,0,0,2};
  static AddressPlan Plan(){return new AddressPlan{Pc=IPAddress.Parse("192.168.77.1"),Dvr=IPAddress.Parse("192.168.77.2")};}
  static byte[] Request(byte type,params byte[][] extra){
   var p=new byte[240];p[0]=1;p[1]=1;p[2]=6;p[4]=1;p[5]=2;p[6]=3;p[7]=4;p[10]=0x80;
   Array.Copy(Client,0,p,28,6);p[236]=99;p[237]=130;p[238]=83;p[239]=99;
   var b=new List<byte>(p);b.AddRange(new byte[]{53,1,type});foreach(var option in extra)b.AddRange(option);b.Add(255);return b.ToArray();
  }
  static byte[] Ip(byte code,string ip){return new[]{code,(byte)4}.Concat(IPAddress.Parse(ip).GetAddressBytes()).ToArray();}
  static byte[] Option(byte[] packet,byte code){for(int i=240;i<packet.Length;){byte c=packet[i++];if(c==255)break;if(c==0)continue;int n=packet[i++];if(c==code)return packet.Skip(i).Take(n).ToArray();i+=n;}return null;}
  static DhcpLease Lease(){return new DhcpLease(Plan(),12,Own);}
  static byte[] Handle(DhcpLease lease,byte[] packet){return lease.Handle(packet,12,68);}
  static byte[] Ack(DhcpLease lease){return Handle(lease,Request(3,Ip(50,"192.168.77.2"),Ip(54,"192.168.77.1")));}
  public static void Run(Action<string,Action> test,Action<bool> assert){
   test("DHCP service refuses a Wi-Fi adapter before opening sockets",()=>{
    bool refused=false;try{using(var server=new DhcpServer(new Adapter{Wireless=true},Plan(),s=>{})){} }catch(IOException){refused=true;}assert(refused);
   });
   test("Only this session bootstrap attempt report enables shell detection",()=>{
    var first=new TcpListener(IPAddress.Loopback,0);var second=new TcpListener(IPAddress.Loopback,0);var third=new TcpListener(IPAddress.Loopback,0);first.Start();second.Start();third.Start();
    int http=((IPEndPoint)first.LocalEndpoint).Port,https=((IPEndPoint)second.LocalEndpoint).Port,dns=((IPEndPoint)third.LocalEndpoint).Port;first.Stop();second.Stop();third.Stop();
    var plan=new AddressPlan{Pc=IPAddress.Loopback,Dvr=IPAddress.Loopback};
    using(var server=new TestServer(plan,"direct","test",s=>{},dns,http,https)){
     server.Start();assert(!server.ShellAttempted);
     PostReport(http,"old-session","attempted");assert(!server.ShellAttempted&&server.ReportCount==0);
     PostReport(http,server.Token,"page");assert(!server.ShellAttempted&&server.ReportCount==1);
     PostReport(http,server.Token,"attempted");assert(server.ShellAttempted&&server.ReportCount==2);
    }
   });
   test("A verified existing peer can connect without fabricating a DHCP lease",()=>{
    var lease=Lease();assert(!lease.HasConnection&&!lease.HasLease);
    assert(lease.ObserveConnectedPeer(Plan().Dvr,Client));assert(lease.HasConnection&&!lease.HasLease);
    assert(lease.Message.Contains("existing network settings"));assert(Ack(lease)!=null&&lease.HasLease&&lease.HasConnection);
   });
   test("Existing peer cannot replace a different DHCP candidate or use the PC identity",()=>{
    var lease=Lease();Handle(lease,Request(1));var other=(byte[])Client.Clone();other[5]=9;
    assert(!lease.ObserveConnectedPeer(Plan().Dvr,other)&&!lease.HasConnection);
    assert(!lease.ObserveConnectedPeer(Plan().Pc,Client));assert(!lease.ObserveConnectedPeer(Plan().Dvr,Own));
    assert(!lease.ObserveConnectedPeer(Plan().Dvr,new byte[6]));assert(!lease.ObserveConnectedPeer(Plan().Dvr,new byte[]{255,255,255,255,255,255}));
    assert(lease.ObserveConnectedPeer(Plan().Dvr,Client)&&lease.HasConnection);
   });
   test("Release and decline revoke an observed existing connection",()=>{
    var lease=Lease();lease.ObserveConnectedPeer(Plan().Dvr,Client);var release=Request(7);Array.Copy(Plan().Dvr.GetAddressBytes(),0,release,12,4);
    Handle(lease,release);assert(!lease.HasConnection&&!lease.HasLease);
    lease.ObserveConnectedPeer(Plan().Dvr,Client);Handle(lease,Request(4,Ip(50,"192.168.77.2")));
    assert(!lease.HasConnection&&!lease.ObserveConnectedPeer(Plan().Dvr,Client));
   });
   test("Windows DHCP socket APIs report the arrival interface on loopback",()=>{
    var adapter=NetworkInterface.GetAllNetworkInterfaces().First(n=>n.NetworkInterfaceType==NetworkInterfaceType.Loopback);
    int index=adapter.GetIPProperties().GetIPv4Properties().Index;
    using(var receiver=new Socket(AddressFamily.InterNetwork,SocketType.Dgram,ProtocolType.Udp))using(var sender=new Socket(AddressFamily.InterNetwork,SocketType.Dgram,ProtocolType.Udp)){
     receiver.ReceiveTimeout=2000;receiver.SetSocketOption(SocketOptionLevel.IP,SocketOptionName.PacketInformation,true);receiver.Bind(new IPEndPoint(IPAddress.Loopback,0));
     sender.SetSocketOption(SocketOptionLevel.IP,(SocketOptionName)31,IPAddress.HostToNetworkOrder(index));sender.Bind(new IPEndPoint(IPAddress.Loopback,0));
     sender.SendTo(new byte[]{1,2,3},receiver.LocalEndPoint);var bytes=new byte[16];EndPoint source=new IPEndPoint(IPAddress.Any,0);SocketFlags flags=SocketFlags.None;IPPacketInformation info;
     int count=receiver.ReceiveMessageFrom(bytes,0,bytes.Length,ref flags,ref source,out info);
     assert(count==3&&bytes[0]==1&&info.Interface==index&&info.Address.Equals(IPAddress.Loopback));
    }
   });
   test("DHCP only handles the chosen interface and client UDP port",()=>{
    var lease=Lease();var request=Request(1);assert(lease.Handle(request,13,68)==null&&lease.Handle(request,12,67)==null&&lease.ClientMac==null);
    assert(Handle(lease,request)!=null&&lease.ClientMac!=null&&!lease.HasLease);
   });
   test("DHCP offer preserves transaction and MAC and supplies mask gateway DNS",()=>{
    var lease=Lease();var response=Handle(lease,Request(1,new byte[]{61,7,1,2,0,0,0,0,2}));
    assert(response!=null&&response.Length>=300&&response[0]==2&&response[10]==0x80);
    assert(response.Skip(4).Take(4).SequenceEqual(new byte[]{1,2,3,4})&&response.Skip(28).Take(6).SequenceEqual(Client));
    assert(response.Skip(16).Take(4).SequenceEqual(Plan().Dvr.GetAddressBytes()));
    assert(Option(response,53)[0]==2&&Option(response,54).SequenceEqual(Plan().Pc.GetAddressBytes()));
    assert(Option(response,1).SequenceEqual(IPAddress.Parse("255.255.255.0").GetAddressBytes()));
    assert(Option(response,3).SequenceEqual(Plan().Pc.GetAddressBytes())&&Option(response,6).SequenceEqual(Plan().Pc.GetAddressBytes()));
    assert(Option(response,51).SequenceEqual(new byte[]{0,0,14,16})&&Option(response,61).SequenceEqual(new byte[]{1,2,0,0,0,0,2}));
    assert(!lease.HasLease);
   });
   test("DHCP ACK activates one lease including direct INIT-REBOOT requests",()=>{
    var lease=Lease();assert(Option(Ack(lease),53)[0]==5&&lease.HasLease);
    var reboot=Lease();assert(Option(Handle(reboot,Request(3,Ip(50,"192.168.77.2"))),53)[0]==5&&reboot.HasLease);
   });
   test("DHCP renewal ACK keeps the original device and address",()=>{
    var lease=Lease();Ack(lease);var request=Request(3);Array.Copy(Plan().Dvr.GetAddressBytes(),0,request,12,4);
    assert(Option(Handle(lease,request),53)[0]==5&&lease.HasLease);
   });
   test("DHCP does not answer selection of another server",()=>{
    var lease=Lease();assert(Handle(lease,Request(3,Ip(50,"192.168.77.2"),Ip(54,"192.168.77.99")))==null);
    assert(lease.ClientMac==null&&!lease.HasLease);
   });
   test("DHCP NAK prompts an old cached address to be replaced",()=>{
    var lease=Lease();byte[] response=Handle(lease,Request(3,Ip(50,"10.0.0.10")));
    assert(Option(response,53)[0]==6&&!lease.HasLease&&response.Skip(16).Take(4).All(v=>v==0));
    assert(Option(response,51)==null&&Option(response,6)==null);
    assert(Handle(lease,Request(1))!=null&&Ack(lease)!=null&&lease.HasLease);
   });
   test("DHCP never hands the candidate lease to a second MAC",()=>{
    var lease=Lease();Handle(lease,Request(1));var other=Request(1);other[33]=3;
    assert(Handle(lease,other)==null);other=Request(3,Ip(50,"192.168.77.2"));other[33]=3;assert(Handle(lease,other)==null&&!lease.HasLease);
    assert(Ack(lease)!=null&&lease.HasLease);
   });
   test("DHCP release expires lease and decline blocks reuse until restart",()=>{
    var lease=Lease();Ack(lease);var release=Request(7);Array.Copy(Plan().Dvr.GetAddressBytes(),0,release,12,4);Handle(lease,release);
    assert(!lease.HasLease&&Ack(lease)!=null&&lease.HasLease);
    Handle(lease,Request(4,Ip(50,"192.168.77.2"),Ip(54,"192.168.77.1")));
    assert(!lease.HasLease&&Handle(lease,Request(1))==null&&Ack(lease)==null&&lease.Message.Contains("conflict"));
   });
   test("DHCP rejects relays multicast own MAC and non-Ethernet BOOTP",()=>{
    foreach(int offset in new[]{0,1,2,3,24,28}){var lease=Lease();var p=Request(1);p[offset]=offset==0?(byte)2:offset==1?(byte)6:offset==2?(byte)16:(byte)1;assert(Handle(lease,p)==null&&lease.ClientMac==null);}
    var own=Request(1);Array.Copy(Own,0,own,28,6);assert(Handle(Lease(),own)==null);
    var zero=Request(1);Array.Clear(zero,28,6);assert(Handle(Lease(),zero)==null);
   });
   test("DHCP malformed options cookie truncation and oversize are ignored",()=>{
    var p=Request(1);for(int n=0;n<241;n++)assert(Handle(Lease(),p.Take(n).ToArray())==null);
    var cookie=Request(1);cookie[236]=0;assert(Handle(Lease(),cookie)==null);
    assert(Handle(Lease(),Request(1,new byte[]{53,1,1}))==null);
    assert(Handle(Lease(),Request(3,new byte[]{50,3,1,2,3}))==null);
    assert(Handle(Lease(),Request(1,new byte[]{52,1,1}))==null);
    assert(Handle(Lease(),Request(1,new byte[]{61,1,1}))==null);
    assert(Handle(Lease(),Request(1).Take(243).ToArray())==null);
    assert(Handle(Lease(),Request(1).Concat(new byte[1500]).ToArray())==null);
    var broken=Request(1);broken[241]=255;assert(Handle(Lease(),broken)==null);
   });
   test("DHCP cannot ACK missing or contradictory address fields",()=>{
    assert(Handle(Lease(),Request(3))==null);var p=Request(3,Ip(50,"192.168.77.2"));p[12]=192;assert(Handle(Lease(),p)==null);
    p=Request(1);p[12]=192;assert(Handle(Lease(),p)==null);
   });
   test("Automatic setup hides manual addresses while the manual path remains available",()=>{
    foreach(bool manual in new[]{false,true})using(var form=new LearningSetupForm(true,manual)){
     form.ShowInTaskbar=false;form.StartPosition=FormStartPosition.Manual;form.Location=new System.Drawing.Point(-4000,-4000);form.Show();form.PreviewStage(1);Application.DoEvents();
     var fields=Descendants(form).OfType<TextBox>().Where(t=>t.Text.Contains("DNS Server 1:")).ToArray();
     assert(fields.Length==1&&fields[0].Visible==manual);
     assert(Descendants(form).OfType<Label>().Any(t=>t.Visible&&t.Text.Contains(manual?"Update your DVR Network Settings":"Connect your DVR")));
     if(!manual)assert(Descendants(form).OfType<Label>().Any(t=>t.Visible&&t.Text.Contains("Ensure the DVR is powered off")));
     form.Close();
    }
   });
  }
  static void PostReport(int port,string token,string stage){
   string body=Json.Write(new{stage=stage,message="test"});
   using(var client=new TcpClient(AddressFamily.InterNetwork)){
    client.ReceiveTimeout=3000;client.SendTimeout=3000;client.Connect(IPAddress.Loopback,port);
    using(var stream=client.GetStream()){
     byte[] packet=Encoding.UTF8.GetBytes("POST /report/"+token+" HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: "+Encoding.UTF8.GetByteCount(body)+"\r\n\r\n"+body);
     stream.Write(packet,0,packet.Length);using(var reader=new StreamReader(stream))reader.ReadToEnd();
    }
   }
  }
  static IEnumerable<Control> Descendants(Control root){foreach(Control child in root.Controls){yield return child;foreach(Control nested in Descendants(child))yield return nested;}}
 }
}
