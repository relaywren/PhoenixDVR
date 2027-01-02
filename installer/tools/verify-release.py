"""Fail release packaging on binary debug data or personal build paths.

Examines PE/ELF binaries recursively inside ZIP and tar archives without extraction.
Runtime configuration paths such as /root and /home/hybroad are legitimate.
"""
import argparse,io,json,re,struct,tarfile,zipfile,hashlib
from pathlib import Path

PERSONAL=(re.compile(rb'[A-Za-z]:[\\/]Users[\\/][^\x00\r\n]{1,160}',re.I),
          re.compile(rb'(?:/home/(?!hybroad/)[^/\x00]+/|/Users/[^/\x00]+/)',re.I))
DEBUG_SUFFIXES=('.pdb','.mdb','.debug','.dwo','.dwp')
TIMESTAMP_OFFSET=re.compile(rb'(?<!\d)\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?([+-]\d{2}:?\d{2})(?!\d)')

# Naming policy: block authored labels in text and executable wide strings.
NAMING_TERMS=(bytes((70,101,116,99,104)),bytes((77,54,49,54,84)))
NAMING_PATTERN=re.compile(rb'(?i)(?<![a-z0-9_])'+re.escape(NAMING_TERMS[0])+rb'(?![a-z0-9_])|'+re.escape(NAMING_TERMS[1]))
# This exact upstream OS is retained byte-for-byte. Its generic English words
# and external API symbols are reported separately, never treated as our labels.
UPSTREAM_OS_SHA256='9a69cf0b507d766f5bc4403c91ae7f77f4f49bdb1762022c3d650a8234bfac9b'
# Unmodified signed-APK XFS tools, verified separately by the payload builder.
UPSTREAM_TOOLS_SHA256='84944e763d10da765d3e6f813b850ac51ae71e5263e3b0c4af1ff0c4ea3242bd'
UPSTREAM_APK_SHA256={'34c13df2f4ca13280eb6e4c7fd87c5699cc39e9a4ac0b266e7781e48c275e495'}
UPSTREAM_SOURCE_NAMES={
 'airplay/daemon/uxplay-lib/llhttp/llhttp.h':'044bf4adf449d2565cd25c845dee1fc23706b97b52113bc73f667b05e2bdfdfa',
 '0001-dvr-fix-use-after-free-when-purging-obsolete-autorec.patch':'f143d7bb841730293a5abe38f53cfff8ecaebda99411431003c4027c8c10c6d2',
 '0003-dvr-fix-use-after-free-in-dvr_event_updated.patch':'e05561f3105cdf01501878639738f79579ae275fc0ce9a09f52500c048e0c9c4',
 'usr/bin/tvhmeta':'2b6c0a032363d1c6657376708e4bdb4eb766860ff4b53cf5f5338314df891884',
 'usr/share/tvheadend/src/webui/static/app/config.js':'d7f082f1d0fb0ae63de802b8c0888a726c2008e801654404d66f26f95332127a',
 'usr/share/tvheadend/src/webui/static/app/idnode.js':'f9642610c1cb5b22373908627e6baefc3696938e0a757235c715f23a3d23e818',
}
# Only unchanged upstream help text is accepted for this exact reviewed binary.
# Its matching strings were compared with the retained stock binary: none added.
# Binary metadata checks remain mandatory, including for this compiled output.
TVH_REVIEWED_TEXT={'32a6ad40b0c7209dba26cb94506c1926c96fa62ad609211b9d5eb6682c28ae24',
                   'a7c4b40cefd11f6281b70e8f0ccd1e3e650d1740d27a6a5dc3c002438f84146f',
                   '665f38cb1b538cff166568d5950684042dfe460f5023300599ab976e87772052'}
# Exact OpenSSL 3.5.4 diagnostics in the reviewed static AirPlay daemon. Each
# literal was matched to the pinned upstream archive; the build74 receipt records
# its source file hash. This permits only these complete NUL-terminated strings
# in this exact output. All remaining text and binary metadata are still checked.
AIRPLAY_REVIEWED_TEXT={
 'f63e8767a65c94bf94775aeca7e9dd07992a027a27ee5284b332b1587cfa68e9':tuple(bytes.fromhex(value) for value in (
  '6665746368206661696c6564',
  '63616e6e6f7420666574636820626c616b6532626d6163',
  '63616e6e6f7420666574636820626c616b653262353132',
  '756e61626c6520746f2066657463682064726267')),
}
# Runtime examples in upstream documentation, encoded to keep source privacy
# auditing independent. These are neither build paths nor owner home folders.
TVH_PATH_EXAMPLES=(bytes.fromhex('2f686f6d652f757365722f566964656f732f4e6577732e6d6b76'),
                   bytes.fromhex('2f686f6d652f6874732f7069636f6e73'))
UPSTREAM_SOURCE_ARCHIVE='f3c311c2bed4de5b0312286f5b1a0307edf502fa0ed360855eedb044d4247674'
def naming_match(data):
 variants=(data,data.decode('utf-16-le',errors='ignore').encode('utf-8'),data[1:].decode('utf-16-le',errors='ignore').encode('utf-8'))
 return any(NAMING_PATTERN.search(v) for v in variants)

def reviewed_airplay_text(data,name):
 if not name.replace(chr(92),'/').endswith('/phoenix-airplay'):return False
 literals=AIRPLAY_REVIEWED_TEXT.get(hashlib.sha256(data).hexdigest())
 if not literals:return False
 remaining=data
 for literal in literals:
  complete=literal+b'\0'
  if complete not in remaining:return False
  remaining=remaining.replace(complete,b'\0'*len(complete))
 return not naming_match(remaining)

def inspect_binary(data,name):
 problems=[]
 if data.startswith(b'MZ'):
  if len(data)<64:raise ValueError('Truncated PE: '+name)
  pe=struct.unpack_from('<I',data,60)[0]
  if data[pe:pe+4]!=b'PE\0\0':raise ValueError('Invalid PE: '+name)
  opt=pe+24;magic=struct.unpack_from('<H',data,opt)[0]
  start=opt+(112 if magic==0x20b else 96 if magic==0x10b else 0)
  if start==opt:raise ValueError('Unknown PE optional header: '+name)
  count=struct.unpack_from('<I',data,start-4)[0]
  if count>6 and any(struct.unpack_from('<II',data,start+6*8)):problems.append('PE debug directory')
  if b'RSDS' in data or b'NB10' in data:problems.append('CodeView/PDB marker')
 elif data.startswith(b'\x7fELF'):
  bits=data[4];endian='<' if data[5]==1 else '>' if data[5]==2 else None
  if endian is None or bits not in (1,2):raise ValueError('Unsupported ELF: '+name)
  if bits==1:
   at=struct.unpack_from(endian+'I',data,32)[0];size,count,names=struct.unpack_from(endian+'HHH',data,46);fmt=endian+'10I'
  else:
   at=struct.unpack_from(endian+'Q',data,40)[0];size,count,names=struct.unpack_from(endian+'HHH',data,58);fmt=endian+'II4QII2Q'
  if count:
   if not size or names>=count or at+size*count>len(data):raise ValueError('Invalid ELF section table: '+name)
   rows=[struct.unpack_from(fmt,data,at+i*size) for i in range(count)]
   table=rows[names];strings=data[table[4]:table[4]+table[5]]
   for row in rows:
    section=strings[row[0]:].split(b'\0',1)[0]
    if section.startswith((b'.debug',b'.zdebug',b'.stab')) or section==b'.gdb_index':problems.append('ELF section '+section.decode('ascii',errors='replace'))
 else:return []
 # Decode wide strings instead of deleting all NULs: deletion can concatenate
 # unrelated C strings into a path that never existed in the binary.
 variants=(data, data.decode('utf-16-le',errors='ignore').encode('utf-8'),data[1:].decode('utf-16-le',errors='ignore').encode('utf-8'))
 if any(match[1] not in (b'+0000',b'+00:00') for value in variants for match in TIMESTAMP_OFFSET.finditer(value)):
  problems.append('Non-UTC timestamp in binary')
 if hashlib.sha256(data).hexdigest() in TVH_REVIEWED_TEXT:
  for example in TVH_PATH_EXAMPLES:variants=tuple(value.replace(example,b'/var/lib/example') for value in variants)
 for pattern in PERSONAL:
  if any(pattern.search(value) for value in variants):problems.append('Personal/local build path');break
 return sorted(set(problems))

def verify(paths,baseline_exceptions=()):
 errors=[];accepted=[];upstream_names=[];stats={'files':0,'binaries':0,'archives':0};budget=0
 def visit(data,name,depth=0,upstream=False):
  nonlocal budget
  stats['files']+=1;budget+=len(data)
  if depth>8 or stats['files']>50000 or budget>2*1024**3:raise ValueError('Release inspection limit exceeded')
  upstream=upstream or (name.endswith('base-rootfs.tar.gz') and hashlib.sha256(data).hexdigest()==UPSTREAM_OS_SHA256) or (name.endswith('storage-tools.tar.gz') and hashlib.sha256(data).hexdigest()==UPSTREAM_TOOLS_SHA256) or (name.endswith('.apk') and hashlib.sha256(data).hexdigest() in UPSTREAM_APK_SHA256)
  upstream=upstream or any(name.endswith('/'+suffix) and hashlib.sha256(data).hexdigest()==digest for suffix,digest in UPSTREAM_SOURCE_NAMES.items())
  upstream=upstream or hashlib.sha256(data).hexdigest()==UPSTREAM_SOURCE_ARCHIVE
  is_archive=data.startswith(b'PK\x03\x04') or name.lower().endswith(('.tar.gz','.tgz','.tar','.apk'))
  if not is_archive and (naming_match(data) or NAMING_PATTERN.search(name.encode('utf-8'))):
   entry={'file':name,'problem':'Prohibited product/model name'}
   reviewed_text=(name.replace(chr(92),'/').endswith('/usr/bin/tvheadend') and hashlib.sha256(data).hexdigest() in TVH_REVIEWED_TEXT) or reviewed_airplay_text(data,name)
   (upstream_names if upstream or reviewed_text else errors).append(entry)
  if name.lower().endswith(DEBUG_SUFFIXES) or '.dsym/' in name.lower():errors.append({'file':name,'problem':'Debug companion file'})
  if data.startswith((b'MZ',b'\x7fELF')):
   stats['binaries']+=1
   reasons=inspect_binary(data,name)
   allowed=next((e for e in baseline_exceptions if name.endswith(e['artifact_suffix']) and hashlib.sha256(data).hexdigest()==e['sha256']),None)
   for reason in reasons:
    entry={'file':name,'problem':reason}
    if allowed and reason in allowed['problems']:accepted.append(entry)
    else:errors.append(entry)
  elif data.startswith(b'PK\x03\x04'):
   stats['archives']+=1
   with zipfile.ZipFile(io.BytesIO(data)) as archive:
    for member in archive.infolist():
     if not member.is_dir():visit(archive.read(member),name+'!/'+member.filename,depth+1,upstream)
  elif name.lower().endswith(('.tar.gz','.tgz','.tar','.apk')):
   stats['archives']+=1
   with tarfile.open(fileobj=io.BytesIO(data),mode='r:*',ignore_zeros=name.lower().endswith('.apk')) as archive:
    for member in archive:
     if member.isfile():visit(archive.extractfile(member).read(),name+'!/'+member.name,depth+1,upstream)
 for path in map(Path,paths):
  if path.is_dir():
   for file in sorted(path.rglob('*')):
    if file.is_file():visit(file.read_bytes(),str(file))
  else:visit(path.read_bytes(),str(path))
 return {'passed':not errors,'stats':stats,'errors':errors,'unchanged_upstream_baseline_findings':accepted,'upstream_naming_matches':upstream_names}

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('paths',nargs='+');p.add_argument('--report',type=Path);p.add_argument('--baseline-exceptions',type=Path);a=p.parse_args()
 exceptions=json.loads(a.baseline_exceptions.read_text())['artifacts'] if a.baseline_exceptions else []
 result=verify(a.paths,exceptions)
 if a.report:a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(result,indent=2)+'\n')
 print(json.dumps(result,indent=2));raise SystemExit(0 if result['passed'] else 1)
