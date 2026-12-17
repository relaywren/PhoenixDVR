"""Validate PNG chunk CRCs and retain only RGBA pixel chunks when requested."""
import argparse,base64,json,re,struct,zlib
from pathlib import Path
SIGNATURE=b"\x89PNG\r\n\x1a\n"
ALLOWED={b"IHDR",b"IDAT",b"IEND"}
def inspect(data,strip=False):
 if not data.startswith(SIGNATURE):raise ValueError("Invalid PNG signature")
 offset=8;chunks=[];clean=bytearray(SIGNATURE);ended=False
 while offset<len(data):
  if offset+12>len(data):raise ValueError("Truncated PNG chunk")
  length=struct.unpack_from(">I",data,offset)[0];end=offset+length+12
  if end>len(data):raise ValueError("Truncated PNG data")
  kind=data[offset+4:offset+8];body=data[offset+8:offset+8+length]
  crc=struct.unpack_from(">I",data,offset+8+length)[0]
  if zlib.crc32(kind+body)&0xffffffff!=crc:raise ValueError("PNG CRC mismatch")
  if not chunks and (kind!=b"IHDR" or length!=13 or body[9] not in (2,6)):raise ValueError("Expected RGB/RGBA PNG")
  chunks.append(kind.decode("ascii"))
  if kind in ALLOWED:clean.extend(data[offset:end])
  elif not strip:raise ValueError("Unexpected PNG metadata chunk: "+kind.decode("ascii"))
  offset=end
  if kind==b"IEND":ended=True;break
 if not ended or offset!=len(data) or "IDAT" not in chunks:raise ValueError("Invalid PNG end/data")
 return bytes(clean),chunks
if __name__=="__main__":
 p=argparse.ArgumentParser(description=__doc__);p.add_argument("paths",nargs="+",type=Path);p.add_argument("--strip",action="store_true");p.add_argument("--report",type=Path);args=p.parse_args();results=[]
 for path in args.paths:
  for file in sorted(path.rglob("*.png")) if path.is_dir() else [path]:
   if file.suffix==".cs":
    text=file.read_text(encoding="utf-8");assets=re.findall(r'case "([a-z-]+)":data=(.*?);break;',text,re.S)
    if not assets:raise ValueError("Embedded PNG assets missing")
    for name,expression in assets:
     data=base64.b64decode("".join(re.findall(r'"([A-Za-z0-9+/=]+)"',expression)));_,chunks=inspect(data)
     results.append({"file":file.name,"asset":name,"chunks":chunks})
   else:
    data=file.read_bytes();clean,chunks=inspect(data,args.strip)
    if args.strip:file.write_bytes(clean)
    inspect(clean);results.append({"file":file.name,"pixel_only":True})
 report={"passed":True,"files_or_assets":len(results),"results":results}
 if args.report:args.report.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
 print(json.dumps({"passed":True,"files_or_assets":len(results)}))
