using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace PhoenixSetup.Learning {
 public sealed class TestServer:IDisposable {
  public readonly string Token=Guid.NewGuid().ToString("N");
  public readonly AddressPlan Plan;public readonly int DnsPort,HttpPort,HttpsPort;
  public int DnsCount,AuthCount,PageCount,ReportCount,TlsCount;
  public string PageStage="Waiting",PageMessage="";
  public volatile bool ShellAttempted;
  readonly Action<string> log;readonly string html;readonly string mode;
  readonly List<TcpClient> clients=new List<TcpClient>();readonly List<Task> tasks=new List<Task>();readonly List<Task> workers=new List<Task>();
  readonly HashSet<string> learned=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
  readonly Dictionary<string,X509Certificate2> certificates=new Dictionary<string,X509Certificate2>();
  public int HostnameCount{get{lock(learned)return learned.Count;}}
  public string LastHostname="";
  TcpListener dnsTcp,http,https;UdpClient udp;volatile bool stopped;
  public TestServer(AddressPlan plan,string mode,string html,Action<string> log,int dnsPort=53,int httpPort=80,int httpsPort=443){
   if(mode!="hotplug"&&mode!="direct")throw new ArgumentException("Unknown bootstrap mode");
   Plan=plan;this.mode=mode;this.html=html;this.log=log;DnsPort=dnsPort;HttpPort=httpPort;HttpsPort=httpsPort;
  }
  public static X509Certificate2 Certificate(IEnumerable<string> names,IPAddress address){
   using(var rsa=RSA.Create()){
    rsa.KeySize=2048;
    var request=new CertificateRequest("CN=Phoenix Connection Test",rsa,HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1);
    var san=new SubjectAlternativeNameBuilder();san.AddIpAddress(address);foreach(string name in names){IPAddress ip;if(IPAddress.TryParse(name,out ip))san.AddIpAddress(ip);else san.AddDnsName(name);}
    request.CertificateExtensions.Add(san.Build());
    request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false,false,0,true));
    request.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.DigitalSignature|X509KeyUsageFlags.KeyEncipherment,true));
    var usage=new OidCollection();usage.Add(new Oid("1.3.6.1.5.5.7.3.1"));request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(usage,false));
    // The captured stock browser clock starts in 1970. Trust is deliberately
    // unchanged; broad dates only avoid introducing a separate date failure.
    using(var c=request.CreateSelfSigned(new DateTimeOffset(1970,1,1,0,0,0,TimeSpan.Zero),new DateTimeOffset(2045,1,1,0,0,0,TimeSpan.Zero)))
     return new X509Certificate2(c.Export(X509ContentType.Pfx),"",X509KeyStorageFlags.UserKeySet);
   }
  }
  void Learn(string name,string source){
   string host=Discovery.Host(name);if(host==null)return;
   lock(learned){if(learned.Count>=128||!learned.Add(host))return;LastHostname=host;}
   log("Learned hostname ["+source+"]: "+host);
  }
  X509Certificate2 SelectCertificate(string sni){
   if(sni!=null)Learn(sni,"TLS SNI");string[] names;
   lock(learned)names=sni!=null?new[]{sni}:learned.OrderBy(n=>n,StringComparer.Ordinal).ToArray();
   string key=String.Join(",",names);lock(certificates){X509Certificate2 found;if(certificates.TryGetValue(key,out found))return found;
    if(certificates.Count>=64)throw new IOException("Certificate limit reached; stop and restart this isolated test.");
    found=Certificate(names,Plan.Pc);certificates.Add(key,found);log("Temporary certificate for "+(names.Length==0?Plan.Pc.ToString():String.Join(", ",names)));return found;
   }
  }
  TcpListener Listen(int port){var listener=new TcpListener(Plan.Pc,port);listener.Server.ExclusiveAddressUse=true;listener.Start(16);return listener;}
  public void Start(){
   try{
    udp=new UdpClient(AddressFamily.InterNetwork);udp.ExclusiveAddressUse=true;udp.Client.Bind(new IPEndPoint(Plan.Pc,DnsPort));
    dnsTcp=Listen(DnsPort);http=Listen(HttpPort);https=Listen(HttpsPort);
    tasks.Add(Task.Run((Action)DnsLoop));tasks.Add(Task.Run(()=>AcceptLoop(dnsTcp,0)));tasks.Add(Task.Run(()=>AcceptLoop(http,1)));tasks.Add(Task.Run(()=>AcceptLoop(https,2)));
    log("Ready: catch-all DNS UDP/TCP :"+DnsPort+", HTTP :"+HttpPort+", HTTPS :"+HttpsPort+" on "+Plan.Pc+". Hostnames learned from the DVR; no trust store changed.");
   }catch{Dispose();throw;}
  }
  bool Allowed(IPAddress address){return address.Equals(Plan.Dvr);}
  void DnsLoop(){
   while(!stopped)try{IPEndPoint peer=new IPEndPoint(IPAddress.Any,0);byte[] q=udp.Receive(ref peer);if(!Allowed(peer.Address))continue;string name;byte[] reply=DnsReply(q,Plan.Pc,out name);if(reply!=null){Interlocked.Increment(ref DnsCount);Learn(name,"DNS");log("DNS "+name);udp.Send(reply,reply.Length,peer);}}
   catch(Exception e){if(!stopped)log("DNS: "+e.Message);}
  }
  public static byte[] DnsReply(byte[] q,IPAddress pc,out string name){
   name="";if(q.Length<17||q.Length>4096||(q[2]&0xf8)!=0||q[4]!=0||q[5]!=1)return null;
   int p=12;var labels=new List<string>();
   while(p<q.Length){int n=q[p++];if(n==0)break;if(n>63||p+n>q.Length)return null;labels.Add(Encoding.ASCII.GetString(q,p,n));p+=n;if(p-12>254)return null;}
   if(p+4>q.Length||q[p-1]!=0)return null;int type=q[p]*256+q[p+1],cls=q[p+2]*256+q[p+3];p+=4;name=String.Join(".",labels).ToLowerInvariant();
   if(name.Length==0||name.Any(c=>!(c>='a'&&c<='z')&&!(c>='0'&&c<='9')&&c!='.'&&c!='-'&&c!='_'))return null;
   bool answer=type==1&&cls==1;
   using(var m=new MemoryStream()){
    m.Write(q,0,p);byte[] b=m.GetBuffer();b[2]=(byte)(0x84|(q[2]&1));b[3]=(byte)(cls==1?0:4);b[4]=0;b[5]=1;b[6]=0;b[7]=(byte)(answer?1:0);b[8]=b[9]=b[10]=b[11]=0;
    if(answer){byte[] tail={0xc0,0x0c,0,1,0,1,0,0,0,5,0,4};m.Write(tail,0,tail.Length);byte[] ip=pc.GetAddressBytes();m.Write(ip,0,4);}return m.ToArray();
   }
  }
  void AcceptLoop(TcpListener listener,int kind){
   while(!stopped)try{
    var c=listener.AcceptTcpClient();if(!Allowed(((IPEndPoint)c.Client.RemoteEndPoint).Address)){c.Close();continue;}
    lock(clients){if(stopped||clients.Count>=12){c.Close();continue;}clients.Add(c);}
    var worker=Task.Run(()=>Handle(c,kind));lock(workers)workers.Add(worker);
    worker.ContinueWith(t=>{lock(workers)workers.Remove(t);});
   }catch(Exception e){if(!stopped)log("Listener: "+e.Message);}
  }
  static byte[] Exact(Stream stream,int length){var b=new byte[length];for(int p=0;p<length;){int n=stream.Read(b,p,length-p);if(n==0)throw new EndOfStreamException();p+=n;}return b;}
  void Handle(TcpClient client,int kind){
   try{
    client.ReceiveTimeout=6000;client.SendTimeout=6000;Stream stream=client.GetStream();
    if(kind==0){byte[] size=Exact(stream,2);int length=size[0]*256+size[1];if(length>4096)return;string name;byte[] reply=DnsReply(Exact(stream,length),Plan.Pc,out name);if(reply!=null){Interlocked.Increment(ref DnsCount);Learn(name,"DNS/TCP");log("DNS/TCP "+name);stream.Write(new[]{(byte)(reply.Length>>8),(byte)reply.Length},0,2);stream.Write(reply,0,reply.Length);}return;}
    if(kind==2){
     try{string sni;stream=Discovery.ReadHello(stream,out sni);log("TLS ClientHello: "+(sni??"no SNI; using learned DNS names"));var certificate=SelectCertificate(sni);var tls=new SslStream(stream,false);stream=tls;tls.AuthenticateAsServer(certificate,false,SslProtocols.Tls12,false);Interlocked.Increment(ref TlsCount);log("HTTPS handshake accepted.");}
     catch(Exception e){log("HTTPS handshake failed: "+e.Message+" (check device certificate acceptance)");return;}
    }
    using(stream)Http(stream);
   }catch(Exception e){if(!stopped)log("Client: "+e.Message);}finally{client.Close();lock(clients)clients.Remove(client);}
  }
  void Http(Stream stream){
   var bytes=new List<byte>();int tail=0;
   while(bytes.Count<16384){int b=stream.ReadByte();if(b<0)return;bytes.Add((byte)b);tail=(tail<<8)|b;if(tail==0x0d0a0d0a)break;}
   if(tail!=0x0d0a0d0a){Respond(stream,431,"text/plain","Headers too large",false);return;}
   string[] lines=Encoding.ASCII.GetString(bytes.ToArray()).Split(new[]{"\r\n"},StringSplitOptions.None);string[] first=lines[0].Split(' ');if(first.Length!=3){Respond(stream,400,"text/plain","Bad request",false);return;}
   string method=first[0],path=first[1].Split('?')[0],host=null;int size=0,contentLengths=0,hostHeaders=0;
   foreach(string line in lines.Skip(1)){
    if(line.StartsWith("Host:",StringComparison.OrdinalIgnoreCase)){hostHeaders++;host=Discovery.Host(line.Substring(5).Trim());}
    if(line.StartsWith("Transfer-Encoding:",StringComparison.OrdinalIgnoreCase)){Respond(stream,400,"text/plain","Transfer encoding unsupported",false);return;}
    if(line.StartsWith("Content-Length:",StringComparison.OrdinalIgnoreCase)){contentLengths++;if(!Int32.TryParse(line.Substring(15).Trim(),out size)||size<0||size>32768||contentLengths!=1){Respond(stream,400,"text/plain","Bad body size",false);return;}}
   }
   if(hostHeaders!=1||host==null){Respond(stream,400,"text/plain","A valid Host header is required",false);return;}
   Learn(host,"HTTP Host");byte[] body=Exact(stream,size);log((stream is SslStream?"HTTPS ":"HTTP ")+host+" "+method+" "+(path.StartsWith("/report/")?"/report/[session]":path));
   if(method=="POST"&&(path=="/v2/authenticate"||path=="/v4/subscribers/release")){
    Interlocked.Increment(ref AuthCount);
    string bootstrapHost=host;
    // The stock parent may send its cached release. Preserve that observed UI
    // hostname when available, without logging account fields or the POST body.
    try{foreach(string field in Encoding.UTF8.GetString(body).Split('&')){int eq=field.IndexOf('=');if(eq<0||field.Substring(0,eq)!="release")continue;
     var cached=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(Uri.UnescapeDataString(field.Substring(eq+1).Replace("+"," ")));object value;
     if(cached!=null&&cached.TryGetValue("sui_url",out value)){Uri url;if(Uri.TryCreate(Convert.ToString(value),UriKind.Absolute,out url)&&(url.Scheme=="https"||url.Scheme=="http")){string candidate=Discovery.Host(url.Authority);if(candidate!=null){bootstrapHost=candidate;Learn(candidate,"cached UI release");}}}
    }}catch(ArgumentException){}catch(InvalidOperationException){}
    string origin="https://"+bootstrapHost+(HttpsPort==443?"":":"+HttpsPort);
    log("Bootstrap origin: "+origin);
    // Never retain the POST body: it can contain device/account identifiers.
    Respond(stream,200,"application/json","{\"release\":{\"sui_url\":\""+origin+"/bootstrap.htm\"}}",false);return;
   }
   if(method=="POST"&&path=="/report/"+Token){
    try{var r=new JavaScriptSerializer{MaxJsonLength=32768}.Deserialize<Dictionary<string,object>>(Encoding.UTF8.GetString(body));
     string stage=Convert.ToString(r["stage"]),message=Convert.ToString(r["message"]);
     if(stage.Length>40||message.Length>1200)throw new FormatException();PageStage=stage;PageMessage=message;if(stage=="attempted")ShellAttempted=true;Interlocked.Increment(ref ReportCount);log("DVR ["+stage+"] "+message);Respond(stream,200,"text/plain","ok",false);
    }catch{Respond(stream,400,"text/plain","Invalid report",false);}return;
   }
   if(method=="GET"||method=="HEAD"){
    bool head=method=="HEAD";
    if(path=="/v2/alive"||path=="/healthz"){Respond(stream,200,"text/plain","ok",head);return;}
    if(path=="/"||path=="/bootstrap.htm"||path.EndsWith("/sui_redirect.htm")||path.EndsWith("/sui_redirect_nocache.htm")){
     Interlocked.Increment(ref PageCount);Respond(stream,200,"text/html; charset=utf-8",html.Replace("{{TOKEN}}",Token).Replace("{{MODE}}",mode),head);return;
    }
   }
   Respond(stream,404,"text/plain","Not found",method=="HEAD");
  }
  static void Respond(Stream stream,int code,string type,string body,bool head){
   byte[] b=Encoding.UTF8.GetBytes(body),h=Encoding.ASCII.GetBytes("HTTP/1.1 "+code+" "+(code==200?"OK":"Error")+"\r\nContent-Type: "+type+"\r\nContent-Length: "+b.Length+"\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n");stream.Write(h,0,h.Length);if(!head)stream.Write(b,0,b.Length);stream.Flush();
  }
  public void Dispose(){
   stopped=true;if(udp!=null)udp.Close();foreach(var l in new[]{dnsTcp,http,https})if(l!=null)l.Stop();lock(clients){foreach(var c in clients)c.Close();}
   try{Task.WaitAll(tasks.ToArray(),7000);}catch(AggregateException){}
   Task[] active;lock(workers)active=workers.ToArray();bool done=false;try{done=Task.WaitAll(active,7000);}catch(AggregateException){done=active.All(t=>t.IsCompleted);}
   if(done)lock(certificates){foreach(var certificate in certificates.Values)certificate.Dispose();certificates.Clear();}
  }
 }
}
