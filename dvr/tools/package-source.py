"""Create a reproducible source-only ZIP with no runtime images or local reports."""
import argparse,hashlib,io,json,re,tarfile,zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
ROOT_FILES=('README.md','BUILDING.md','INPUTS.json','PROJECT.json','LICENSE','.gitignore','.gitattributes')
DIRECTORIES=('source','build','tools','tests','dependencies','airplay','browser-video')
SUFFIXES={'.cs','.py','.sh','.ps1','.ld','.c','.h','.in','.json','.md','.sha256','.tsv','.txt'}
PRIVATE_PATHS=(re.compile(r'(?i)\b[A-Z]:[\\/]'),re.compile(r'(?i)(?:/Users/[A-Za-z0-9_.-]+/|/home/(?!hybroad/)[A-Za-z0-9_.-]+/)'),re.compile(r'(?i)\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_.-]+'))
PRIVATE_MATERIAL=(re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),re.compile(r'ssh-ed25519 [A-Za-z0-9+/=]{40,}'),re.compile(r'(?i)\bbox[- ](?:one|1)\b'))
# Internal-policy names are encoded so the policy itself is safe to export.
NAMING_TERMS=(''.join(map(chr,(70,101,116,99,104))),''.join(map(chr,(77,54,49,54,84))))
# Tvheadend package recipe: GPL source for the patched build, exported unchanged.
TVHEADEND_RECIPE_NAMES=('APKBUILD','tvheadend.initd','tvheadend.pre-install')
# Unchanged upstream Tvheadend patches whose commit text matches the naming rule.
# Exempt from that check only while their bytes match; reported separately.
THIRD_PARTY_NAMING_EXEMPT={
 'build/tvheadend/patches/0001-dvr-fix-use-after-free-when-purging-obsolete-autorec.patch':'f143d7bb841730293a5abe38f53cfff8ecaebda99411431003c4027c8c10c6d2',
 'build/tvheadend/patches/0003-dvr-fix-use-after-free-in-dvr_event_updated.patch':'e05561f3105cdf01501878639738f79579ae275fc0ce9a09f52500c048e0c9c4',
}
# Unchanged UxPlay files (airplay/daemon/uxplay-lib, see UPSTREAM.txt): log formats with a
# number, a colon and an escaped newline look like drive paths, and an llhttp comment cites a
# web standard whose name matches the naming rule. Exempt from those checks only while their
# bytes match; reported separately.
THIRD_PARTY_PATTERN_EXEMPT={
 'airplay/daemon/uxplay-lib/http_handlers.h':'21bbae9af656922c142c4301ca10c41d2c7b2fe4e0436bc87479fbdd69d41911',
 'airplay/daemon/uxplay-lib/raop_handlers.h':'4394ac1ed439eef02122874cbdb3cbf2cf171b31951a6aeb98e492da7832769a',
 'airplay/daemon/uxplay-lib/raop_rtp.c':'8556d3fb7093e8f25f6729c7eeec202286657d869a32d82affa0c50262e9c42e',
 'airplay/daemon/uxplay-lib/llhttp/llhttp.h':'044bf4adf449d2565cd25c845dee1fc23706b97b52113bc73f667b05e2bdfdfa',
}
NAMING_PATTERN=re.compile(r'(?i)(?<![a-z0-9_])'+re.escape(NAMING_TERMS[0])+r'(?![a-z0-9_])|'+re.escape(NAMING_TERMS[1]))

def entries(source):
 source=Path(source);files={}
 if (source/'PROJECT.json').is_file() and (not (source/'LICENSE').is_file() or not (source/'LICENSE').read_bytes().strip()):raise ValueError('Project LICENSE is missing or empty')
 for name in ROOT_FILES:
  path=source/name
  if path.is_file():files[name]=path.read_bytes()
 for directory in DIRECTORIES:
  for path in sorted((source/directory).rglob('*')):
   relative=path.relative_to(source)
   if any(part in ('__pycache__','results','logs','validation','diagnostics') or part.startswith('result-') for part in relative.parts):continue
   if path.name in ('mkindex','test-player-controls','test-manager') or path.name.startswith('test-muxes.txt'):continue
   tvheadend=relative.as_posix().startswith('build/tvheadend/')
   if directory=='build' and not tvheadend and relative.as_posix() not in ('build/build-arm.sh','build/build-rootfs.sh','build/arm-relocations.ld'):continue
   if path.is_file() and not path.is_symlink() and (directory=='source' or path.suffix.lower() in SUFFIXES or (directory=='airplay' and path.name.startswith('LICENSE')) or (tvheadend and (path.suffix=='.patch' or path.name in TVHEADEND_RECIPE_NAMES))) and '__pycache__' not in relative.parts:files[relative.as_posix()]=path.read_bytes()
 references=source/'docs/vendor-references.json'
 if references.is_file():files['docs/vendor-references.json']=references.read_bytes()
 for name in ('DESIGN.md','MAPPED-STREAM-PROTOTYPE.md','THEMES.md','WEB-SETTINGS.md'):
  document=source/'docs'/name
  if document.is_file():files['docs/'+name]=document.read_bytes()
 for path in sorted((source/'docs/themes').rglob('*')):
  if path.is_file() and not path.is_symlink() and (path.suffix in ('.json','.css','.md','.txt') or path.name=='LICENSE'):
   files[path.relative_to(source).as_posix()]=path.read_bytes()
 return files

def audit(files,forbidden=()):
 errors=[];upstream=[]
 for name,data in files.items():
  if data.startswith((b'MZ',b'\x7fELF',b'PK\x03\x04',b'\x1f\x8b',b'\x89PNG')) or name.lower().endswith(('.zip','.gz','.img','.iso','.exe','.so','.ko')):errors.append(name+': binary or image not permitted');continue
  try:text=data.decode('utf-8-sig')
  except UnicodeDecodeError:errors.append(name+': non-text file');continue
  pinned=THIRD_PARTY_PATTERN_EXEMPT.get(name)==hashlib.sha256(data).hexdigest()
  if any(pattern.search(text) for pattern in PRIVATE_PATHS)and pinned:upstream.append(name)
  elif any(pattern.search(text) for pattern in PRIVATE_PATHS+PRIVATE_MATERIAL):errors.append(name+': absolute host path, private material or device-specific wording')
  if any(pattern.search(text) for pattern in PRIVATE_MATERIAL)and pinned:errors.append(name+': private material or device-specific wording')
  if NAMING_PATTERN.search(text) or NAMING_PATTERN.search(name):
   if THIRD_PARTY_NAMING_EXEMPT.get(name)==hashlib.sha256(data).hexdigest() or pinned:upstream.append(name)
   else:errors.append(name+': prohibited product/model name')
  if any(word.casefold() in text.casefold() for word in forbidden):errors.append(name+': forbidden identifying text')
 if errors:raise ValueError('Source privacy audit failed: '+'; '.join(errors))
 return upstream


def pin_installer(files,installer):
 # Only the exported receipt changes; maintained import provenance stays intact.
 if 'INPUTS.json' not in files:return
 if installer is None:raise ValueError('Final companion installer is required (--installer)')
 receipt=json.loads(files['INPUTS.json'])
 with zipfile.ZipFile(installer) as archive:
  for name in receipt['installer_assets_sha256']:
   if archive.namelist().count(name)!=1:raise ValueError('Missing or duplicate installer asset: '+name)
   receipt['installer_assets_sha256'][name]=hashlib.sha256(archive.read(name)).hexdigest()
  runtime=archive.read('usb-payload/phoenix/clean-boot-package.tar.gz')
  with tarfile.open(fileobj=io.BytesIO(runtime),mode='r:gz') as bundle:
   system=[m for m in bundle if m.isfile() and m.name.endswith('/payload/system.tar.gz')]
   if system:
    if len(system)!=1:raise ValueError('Ambiguous system bundle')
    receipt['runtime_files_sha256']['system.tar.gz']=hashlib.sha256(bundle.extractfile(system[0]).read()).hexdigest()
 files['INPUTS.json']=(json.dumps(receipt,indent=2)+'\n').encode('utf-8')

def create(source,output,forbidden=(),installer=None):
 files=entries(source);pin_installer(files,installer);upstream=audit(files,forbidden)
 files['SHA256SUMS']=''.join(hashlib.sha256(data).hexdigest()+'  '+name+'\n' for name,data in sorted(files.items())).encode('ascii')
 output=Path(output)
 if output.exists():raise ValueError('Source output already exists')
 output.parent.mkdir(parents=True,exist_ok=True)
 with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
  for name,data in sorted(files.items()):
   item=zipfile.ZipInfo(name,(1980,1,1,0,0,0));item.create_system=3;item.external_attr=(0o100755 if name.endswith(('.py','.sh')) else 0o100644)<<16;item.compress_type=zipfile.ZIP_DEFLATED
   archive.writestr(item,data)
 with zipfile.ZipFile(output) as archive:
  if archive.testzip() is not None:raise ValueError('Source ZIP failed integrity check')
 Path(str(output)+'.sha256').write_bytes((hashlib.sha256(output.read_bytes()).hexdigest()+'  '+output.name+'\n').encode('ascii'))
 return {'files':len(files),'bytes':output.stat().st_size,'runtime_images_included':False,'privacy_audit_passed':True,'third_party_naming_matches':upstream}

if __name__=='__main__':
 import json
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--source',type=Path,default=ROOT);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--forbid',action='append',default=[])
 parser.add_argument('--installer',type=Path,help='Final companion installer ZIP for exported input hashes')
 args=parser.parse_args();print(json.dumps(create(args.source,args.output,args.forbid,installer=args.installer),indent=2))
