using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

namespace PhoenixSetup.Learning {
 // One temporary lease on one explicitly selected physical Ethernet interface.
 // Packet parsing is separate from sockets so malformed requests and interface
 // isolation can be exercised without starting a DHCP service on a real network.
 public sealed class DhcpLease {
  readonly AddressPlan plan;readonly int index;readonly byte[] ownMac;
  byte[] client;DateTime expires;bool declined,observed;
  public string Message{get;private set;}
  public string ClientMac{get{return client==null?null:BitConverter.ToString(client);}}
  public bool HasLease{get{return !declined&&client!=null&&expires>DateTime.UtcNow;}}
  public bool HasConnection{get{return !declined&&client!=null&&(HasLease||observed);}}
  public DhcpLease(AddressPlan plan,int index,byte[] ownMac){
   if(index<=0||ownMac==null||ownMac.Length!=6)throw new ArgumentException("A physical Ethernet interface identity is required");
   this.plan=plan;this.index=index;this.ownMac=(byte[])ownMac.Clone();Message="Waiting for the DVR to request automatic network settings. If needed, restart the DVR normally.";
  }
  static bool Zero(byte[] b,int offset){return b[offset]==0&&b[offset+1]==0&&b[offset+2]==0&&b[offset+3]==0;}
  static bool Equal(byte[] a,byte[] b){return a!=null&&b!=null&&a.SequenceEqual(b);}
  static void Option(List<byte> b,byte code,byte[] value){b.Add(code);b.Add((byte)value.Length);b.AddRange(value);}
  static byte[] Seconds(int value){return new[]{(byte)(value>>24),(byte)(value>>16),(byte)(value>>8),(byte)value};}
  public bool ObserveConnectedPeer(IPAddress address,byte[] mac){
   // This is evidence of an already configured direct peer, NOT a DHCP ACK.
   // The caller must first receive this session's bootstrap report and resolve
   // its MAC through the selected interface. Preserve the same single-MAC pin.
   if(declined||!plan.Dvr.Equals(address)||mac==null||mac.Length!=6||(mac[0]&1)!=0||mac.All(v=>v==0)||Equal(mac,ownMac)||(client!=null&&!Equal(client,mac)))return false;
   if(client==null)client=(byte[])mac.Clone();observed=true;
   if(!HasLease)Message="DVR reached Phoenix using existing network settings. Checking its terminal connection.";
   return true;
  }
  public byte[] Handle(byte[] packet,int incomingInterface,int sourcePort){
   if(incomingInterface!=index||sourcePort!=68||packet==null||packet.Length<241||packet.Length>1500)return null;
   if(packet[0]!=1||packet[1]!=1||packet[2]!=6||packet[3]!=0||!Zero(packet,24))return null; // No BOOTP/relays.
   if(packet[236]!=99||packet[237]!=130||packet[238]!=83||packet[239]!=99)return null;
   byte[] mac=packet.Skip(28).Take(6).ToArray();
   if((mac[0]&1)!=0||mac.All(v=>v==0)||Equal(mac,ownMac))return null;
   var options=new Dictionary<byte,byte[]>();bool ended=false;
   for(int p=240;p<packet.Length;){
    byte code=packet[p++];if(code==255){ended=true;break;}if(code==0)continue;
    if(p>=packet.Length)return null;int size=packet[p++];if(p+size>packet.Length||options.ContainsKey(code))return null;
    options.Add(code,packet.Skip(p).Take(size).ToArray());p+=size;
   }
   byte[] type;if(!ended||!options.TryGetValue(53,out type)||type.Length!=1||options.ContainsKey(52))return null;
   foreach(byte code in new byte[]{50,54})if(options.ContainsKey(code)&&options[code].Length!=4)return null;
   if(options.ContainsKey(61)&&(options[61].Length<2||options[61].Length>128))return null;
   byte[] server;if(options.TryGetValue(54,out server)&&!Equal(server,plan.Pc.GetAddressBytes()))return null;
   int kind=type[0];if(kind!=1&&kind!=3&&kind!=4&&kind!=7)return null;
   if(client!=null&&!Equal(client,mac))return null; // Never switch devices mid-session.
   if(kind==4||kind==7){
    if(client==null)return null;
    if(kind==4){
     if(!options.ContainsKey(50)||!Equal(options[50],plan.Dvr.GetAddressBytes()))return null;
     declined=true;observed=false;expires=DateTime.MinValue;Message="The DVR reported an address conflict. Stop, check the isolated cable and begin again.";
    }else{
     if(!Equal(packet.Skip(12).Take(4).ToArray(),plan.Dvr.GetAddressBytes()))return null;
     observed=false;expires=DateTime.MinValue;Message="The DVR released its network address. Waiting for another automatic request from the same device.";
    }return null;
   }
   if(declined)return null;
   // A Discover has no configured address or selected server. A Request must
   // identify its wanted/current address; do not ACK ambiguous malformed input.
   if(kind==1&&(!Zero(packet,12)||options.ContainsKey(54)))return null;
   if(kind==3&&options.ContainsKey(50)&&!Zero(packet,12))return null;
   if(kind==3&&!options.ContainsKey(50)&&Zero(packet,12))return null;
   byte reply=2;
   if(kind==3){
    byte[] wanted=options.ContainsKey(50)?options[50]:packet.Skip(12).Take(4).ToArray();
    reply=(byte)(Equal(wanted,plan.Dvr.GetAddressBytes())?5:6);
   }
   if(client==null){client=mac;Message="Ethernet device detected. Offering automatic network settings; waiting for the DVR to connect.";}
   if(reply==5){expires=DateTime.UtcNow.AddHours(1);Message="Network settings assigned to the DVR. Waiting for the DVR to connect.";}
   if(reply==6){observed=false;expires=DateTime.MinValue;Message="The DVR requested an old address. Asking it to request fresh automatic settings.";}
   var result=new byte[240];result[0]=2;result[1]=1;result[2]=6;
   Array.Copy(packet,4,result,4,4);Array.Copy(packet,28,result,28,16);
   result[10]=0x80; // Broadcast replies work before the DVR configures its IP.
   if(reply!=6)Array.Copy(plan.Dvr.GetAddressBytes(),0,result,16,4);
   Array.Copy(plan.Pc.GetAddressBytes(),0,result,20,4);
   result[236]=99;result[237]=130;result[238]=83;result[239]=99;
   var bytes=new List<byte>(result);Option(bytes,53,new[]{reply});Option(bytes,54,plan.Pc.GetAddressBytes());
   if(reply!=6){
    Option(bytes,51,Seconds(3600));Option(bytes,58,Seconds(1800));Option(bytes,59,Seconds(3150));
    Option(bytes,1,IPAddress.Parse(plan.Mask).GetAddressBytes());Option(bytes,3,plan.Pc.GetAddressBytes());Option(bytes,6,plan.Pc.GetAddressBytes());
   }
   if(options.ContainsKey(61))Option(bytes,61,options[61]);
   bytes.Add(255);while(bytes.Count<300)bytes.Add(0);return bytes.ToArray();
  }
 }

 public static class DirectPeer {
  [DllImport("iphlpapi.dll",ExactSpelling=true)]static extern uint SendARP(uint destination,uint source,[Out]byte[] mac,ref int length);
  public static byte[] Resolve(Adapter adapter,AddressPlan plan){
   var current=Adapter.List().Find(a=>a.Id==adapter.Id&&a.Index==adapter.Index);
   if(current==null||!current.Mac.SequenceEqual(adapter.Mac))throw new IOException("The selected Ethernet interface identity changed. Stop and refresh the adapters.");
   var mac=new byte[8];int length=mac.Length; // Native API documents two ULONGs.
   uint result=SendARP(BitConverter.ToUInt32(plan.Dvr.GetAddressBytes(),0),BitConverter.ToUInt32(plan.Pc.GetAddressBytes(),0),mac,ref length);
   if(result!=0||length!=6)throw new IOException("The DVR reached Phoenix, but its Ethernet identity could not be checked on the selected port (Windows "+result+"). Check the direct cable and selected adapter.");
   return mac.Take(6).ToArray();
  }
 }

 public sealed class DhcpServer:IDisposable {
  readonly Adapter adapter;readonly AddressPlan plan;readonly Action<string> log;readonly DhcpLease lease;
  readonly object gate=new object();Socket socket;Task worker;volatile bool stopped;string fault;
  public bool HasLease{get{lock(gate)return !stopped&&fault==null&&lease.HasLease;}}
  public bool HasConnection{get{lock(gate)return !stopped&&fault==null&&lease.HasConnection;}}
  public string Message{get{lock(gate)return fault??lease.Message;}}
  public void RequireHealthy(){lock(gate){if(stopped)throw new IOException("The automatic network service has stopped.");if(fault!=null)throw new IOException(fault);if(!lease.HasConnection)throw new IOException("The DVR's network connection is not verified. Stop and reconnect before configuring boot.");}}
  public void ObserveConnectedPeer(){
   byte[] mac=DirectPeer.Resolve(adapter,plan);
   lock(gate){
    if(stopped||fault!=null)throw new IOException(fault??"The automatic network service has stopped.");
    if(!lease.ObserveConnectedPeer(plan.Dvr,mac))throw new IOException("The connected Ethernet peer differs from the DHCP candidate or has reported an address conflict. Stop and review the direct connection.");
   }
   log("Current-session bootstrap reached from "+plan.Dvr+"; selected-interface ARP identity verified as "+BitConverter.ToString(mac)+". A fresh DHCP ACK is not required for this existing connection.");
  }
  public DhcpServer(Adapter adapter,AddressPlan plan,Action<string> log){if(adapter.Wireless)throw new IOException("DHCP setup is only available on a direct Ethernet connection.");this.adapter=adapter;this.plan=plan;this.log=log;lease=new DhcpLease(plan,adapter.Index,adapter.Mac);}
  public void Start(){
   try{
    socket=new Socket(AddressFamily.InterNetwork,SocketType.Dgram,ProtocolType.Udp);
    socket.ExclusiveAddressUse=true;socket.EnableBroadcast=true;socket.SendTimeout=3000;
    socket.SetSocketOption(SocketOptionLevel.IP,SocketOptionName.PacketInformation,true);
    // Windows IP_UNICAST_IF uses an interface index in NETWORK byte order.
    // Pin all outgoing IPv4 traffic to this interface, including DHCP broadcasts.
    socket.SetSocketOption(SocketOptionLevel.IP,(SocketOptionName)31,IPAddress.HostToNetworkOrder(adapter.Index));
    // Initial DHCP requests target 255.255.255.255, so the receive socket must
    // bind ANY. ReceiveMessageFrom supplies the actual arrival interface; every
    // packet is filtered on it before parsing, recording a MAC, or replying.
    socket.Bind(new IPEndPoint(IPAddress.Any,67));worker=Task.Run((Action)Loop);
    log("DHCP ready on selected Ethernet interface "+adapter.Index+"; one temporary lease "+plan.Dvr+", gateway/DNS "+plan.Pc+". Other interfaces are ignored.");
   }catch(SocketException e){Dispose();throw new IOException("Could not start automatic network setup on DHCP UDP port 67. Check whether another service is using that port. "+e.Message,e);}catch{Dispose();throw;}
  }
  void Loop(){
   var buffer=new byte[1501];int ignored=0;
   while(!stopped)try{
    EndPoint peer=new IPEndPoint(IPAddress.Any,0);SocketFlags flags=SocketFlags.None;IPPacketInformation info;
    int count=socket.ReceiveMessageFrom(buffer,0,buffer.Length,ref flags,ref peer,out info);
    if((flags&SocketFlags.Truncated)!=0)continue;
    byte[] reply;string before,after;lock(gate){before=lease.Message;reply=lease.Handle(buffer.Take(count).ToArray(),info.Interface,((IPEndPoint)peer).Port);after=lease.Message;}
    if(reply==null){if(before!=after)log(after);else if(ignored++<8)log("DHCP datagram ignored: arrival interface "+info.Interface+" (selected "+adapter.Index+"), client port "+((IPEndPoint)peer).Port+", "+count+" bytes.");continue;}
    socket.SendTo(reply,new IPEndPoint(IPAddress.Broadcast,68));
    if(before!=after)log(after);
    log("DHCP "+(reply[242]==2?"OFFER":reply[242]==5?"ACK":"NAK")+" for "+lease.ClientMac+" on Ethernet interface "+info.Interface);
   }catch(SocketException e){
    if(stopped)return;if(e.SocketErrorCode==SocketError.MessageSize)continue;Fail(e);return;
   }catch(Exception e){
    if(stopped)return;
    Fail(e);return;
   }
  }
  void Fail(Exception e){lock(gate)fault="Automatic network service stopped: "+e.Message+". Stop and begin again.";log(Message);}
  public void Dispose(){stopped=true;var s=socket;if(s!=null)s.Close();if(worker!=null)try{worker.Wait(5000);}catch(AggregateException){} }
 }
}
