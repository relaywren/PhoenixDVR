using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Text;

namespace PhoenixSetup.Learning {
 public static class Discovery {
  public static string Host(string authority){
   if(String.IsNullOrEmpty(authority)||authority.Length>259||authority.IndexOfAny(new[]{'\r','\n','/','\\','@','#','?',' ','\t'})>=0)return null;
   Uri uri;if(!Uri.TryCreate("http://"+authority,UriKind.Absolute,out uri)||uri.Port<1||uri.Port>65535||uri.UserInfo!="")return null;
   string host=uri.Host.TrimEnd('.').ToLowerInvariant();
   if(host.Length==0||host.Length>253||(Uri.CheckHostName(host)!=UriHostNameType.Dns&&Uri.CheckHostName(host)!=UriHostNameType.IPv4))return null;
   return host;
  }
  static int U16(byte[] b,int p){if(p<0||p+2>b.Length)throw new IOException("Truncated TLS ClientHello");return b[p]*256+b[p+1];}
  static void Need(byte[] b,int p,int n,int end){if(p<0||n<0||p+n>end||end>b.Length)throw new IOException("Invalid TLS ClientHello length");}
  public static string ServerName(byte[] b){
   if(b.Length<4||b[0]!=1)throw new IOException("Expected TLS ClientHello");
   int end=4+(b[1]<<16)+(b[2]<<8)+b[3];Need(b,4,34,end);int p=38;
   Need(b,p,1,end);int session=b[p++];Need(b,p,session+2,end);p+=session;
   int ciphers=U16(b,p);p+=2;Need(b,p,ciphers+1,end);p+=ciphers;
   int compression=b[p++];Need(b,p,compression,end);p+=compression;
   if(p==end)return null;Need(b,p,2,end);int extensions=U16(b,p);p+=2;Need(b,p,extensions,end);int extEnd=p+extensions;if(extEnd!=end)throw new IOException("Invalid TLS extensions");
   while(p<extEnd){Need(b,p,4,extEnd);int type=U16(b,p),length=U16(b,p+2);p+=4;Need(b,p,length,extEnd);int next=p+length;
    if(type==0){Need(b,p,2,next);int names=U16(b,p);p+=2;Need(b,p,names,next);int namesEnd=p+names;if(namesEnd!=next)throw new IOException("Invalid TLS SNI list");
     while(p<namesEnd){Need(b,p,3,namesEnd);int kind=b[p++],size=U16(b,p);p+=2;Need(b,p,size,namesEnd);
      if(kind==0){string name=Encoding.ASCII.GetString(b,p,size),host=Host(name);if(host==null||name.IndexOf(':')>=0)throw new IOException("Invalid TLS hostname");return host;}p+=size;
     }
    }p=next;
   }return null;
  }
  static byte[] Exact(Stream s,int n){var b=new byte[n];for(int p=0;p<n;){int got=s.Read(b,p,n-p);if(got==0)throw new EndOfStreamException();p+=got;}return b;}
  // Consume complete TLS records, then replay them to SslStream. This supports
  // both TCP fragmentation and ClientHello split across multiple TLS records.
  public static Stream ReadHello(Stream stream,out string hostname){
   using(var original=new MemoryStream())using(var handshake=new MemoryStream()){
    for(int records=0;records<16;records++){
     byte[] header=Exact(stream,5);int length=header[3]*256+header[4];
     if(header[0]!=22||header[1]!=3||length==0||length>18432||original.Length+length+5>70000)throw new IOException("Unsupported TLS ClientHello record");
     byte[] data=Exact(stream,length);original.Write(header,0,5);original.Write(data,0,data.Length);handshake.Write(data,0,data.Length);
     byte[] all=handshake.ToArray();if(all.Length>=4){int wanted=4+(all[1]<<16)+(all[2]<<8)+all[3];if(wanted>65536||all[0]!=1)throw new IOException("Invalid TLS ClientHello");
      if(all.Length>=wanted){hostname=ServerName(all);return new ReplayStream(stream,original.ToArray());}
     }
    }throw new IOException("TLS ClientHello exceeded record limit");
   }
  }
  sealed class ReplayStream:Stream {
   readonly Stream inner;readonly byte[] prefix;int at;
   public ReplayStream(Stream inner,byte[] prefix){this.inner=inner;this.prefix=prefix;}
   public override int Read(byte[] b,int offset,int count){if(at<prefix.Length){int n=Math.Min(count,prefix.Length-at);Array.Copy(prefix,at,b,offset,n);at+=n;return n;}return inner.Read(b,offset,count);}
   public override void Write(byte[] b,int offset,int count){inner.Write(b,offset,count);}
   public override void Flush(){inner.Flush();}public override bool CanRead{get{return true;}}public override bool CanWrite{get{return true;}}public override bool CanSeek{get{return false;}}
   public override bool CanTimeout{get{return inner.CanTimeout;}}public override int ReadTimeout{get{return inner.ReadTimeout;}set{inner.ReadTimeout=value;}}public override int WriteTimeout{get{return inner.WriteTimeout;}set{inner.WriteTimeout=value;}}
   public override long Length{get{throw new NotSupportedException();}}public override long Position{get{throw new NotSupportedException();}set{throw new NotSupportedException();}}
   public override long Seek(long o,SeekOrigin origin){throw new NotSupportedException();}public override void SetLength(long n){throw new NotSupportedException();}
   protected override void Dispose(bool disposing){if(disposing)inner.Dispose();base.Dispose(disposing);}
  }
 }
}
