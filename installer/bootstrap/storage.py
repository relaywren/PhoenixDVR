"""Explicit storage selection and destructive replacement-drive preparation in RAM."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import subprocess
import time
import uuid
import zlib

FORMAT_ROOT=Path('/opt/phoenix-storage-tools')
FORMAT_ARGS=['-f','-K','-m','crc=0,finobt=0,reflink=0,rmapbt=0,inobtcount=0,bigtime=0',
             '-i','sparse=0','-n','ftype=0']


def formatting_available():
    return (FORMAT_ROOT/'sbin/mkfs.xfs').is_file() and (FORMAT_ROOT/'lib/ld-musl-armhf.so.1').is_file()


def gpt_layout(sectors):
    if sectors < MIN_SECTORS: raise ValueError('Drive is too small')
    entries=bytearray(128*128)
    struct.pack_into('<16s16sQQQ72s',entries,0,
        uuid.UUID('0fc63daf-8483-4772-8e79-3d69d8477de4').bytes_le,uuid.uuid4().bytes_le,
        2048,sectors-34,0,'Phoenix storage'.encode('utf-16le'))
    disk_guid=uuid.uuid4().bytes_le
    def header(current,backup,array):
        raw=bytearray(512)
        struct.pack_into('<8sIIIIQQQQ16sQIII',raw,0,b'EFI PART',0x10000,92,0,0,current,backup,34,sectors-34,
                         disk_guid,array,128,128,zlib.crc32(entries))
        struct.pack_into('<I',raw,16,zlib.crc32(raw[:92]))
        return bytes(raw)
    mbr=bytearray(512);mbr[446:462]=struct.pack('<B3sB3sII',0,b'\0\2\0',0xee,b'\xff'*3,1,min(sectors-1,0xffffffff));mbr[510:]=b'\x55\xaa'
    return [(0,bytes(mbr)),(512,header(1,sectors-1,2)),(1024,bytes(entries)),
            ((sectors-33)*512,bytes(entries)),((sectors-1)*512,header(sectors-1,1,sectors-33))]


def initialize_drive(info,usbdev,confirmation):
    if confirmation != 'ERASE '+info['device']: raise ValueError('Missing explicit drive erase confirmation')
    if not info.get('sys_path') or not info.get('sys_inode'):raise ValueError('The selected kernel device must be scanned again before formatting')
    if Path('/run/phoenix-setup-mode').read_text().strip()!='PHOENIX_SETUP_RAM_V1':raise ValueError('Formatting is only permitted in the temporary RAM installer')
    if not formatting_available():raise ValueError('XFS formatting tools are unavailable')
    recheck(info,usbdev,filesystem=False)
    import fcntl
    with Path(info['device']).open('r+b',buffering=0) as stream:
        opened=os.fstat(stream.fileno())
        if not stat.S_ISBLK(opened.st_mode) or f'{os.major(opened.st_rdev)}:{os.minor(opened.st_rdev)}'!=info['dev_id']:
            raise ValueError('Opened storage device differs from the selection')
        if stream.seek(0,os.SEEK_END)!=info['sectors']*512:raise ValueError('Opened storage capacity changed')
        recheck(info,usbdev,filesystem=False)
        for offset,data in gpt_layout(info['sectors']):
            stream.seek(offset);stream.write(data)
        os.fsync(stream.fileno())
        fcntl.ioctl(stream.fileno(),0x125f)  # Linux BLKRRPART
    partition=Path(info['device']+'1')
    deadline=time.monotonic()+10
    while not partition.is_block_device() and time.monotonic()<deadline:time.sleep(.2)
    if not partition.is_block_device():raise ValueError('New first partition did not appear')
    recheck(info,usbdev,filesystem=False)
    subprocess.run([str(FORMAT_ROOT/'lib/ld-musl-armhf.so.1'),'--library-path',str(FORMAT_ROOT/'lib'),
                    str(FORMAT_ROOT/'sbin/mkfs.xfs'),*FORMAT_ARGS,str(partition)],check=True,
                   stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    with partition.open('rb',buffering=0) as stream:header=stream.read(128)
    if header[:4]!=b'XFSB' or int.from_bytes(header[100:102],'big')&15!=4:raise ValueError('Expected Linux 4.1-compatible XFS v4 filesystem')
    info=dict(info,xfs=True,uuid=header[32:48].hex())
    recheck(info,usbdev)
    return info

SYS=Path('/sys/class/block')
MIN_SECTORS=250_000_000_000//512  # Marketed 250 GB, not 250 GiB.
IDENTITY_FIELDS=('device','model','serial','wwid','transport','sectors','dev_id','sys_path','sys_inode','diskseq')


def parent(partition):
    if not re.fullmatch('/dev/sd[a-z]+1',str(partition)): raise ValueError('Unsupported installer USB partition')
    return str(partition)[:-1]


def disk_info(name,review=False):
    if not re.fullmatch('sd[a-z]+',name): raise ValueError('Unsupported storage device; eMMC and virtual devices are excluded')
    node=SYS/name; device=Path('/dev')/name
    if not device.is_block_device(): raise ValueError('Storage is not a block device')
    physical=str((node/'device').resolve())
    transport='usb' if '/usb' in physical else 'sata' if '/ata' in physical else None
    def optional(relative):
        path=node/relative
        return ''.join(path.read_text().split()) if path.is_file() else ''
    sectors=int((node/'size').read_text())
    model=optional('device/model')
    reason=('Storage must be at least 250 GB' if sectors<MIN_SECTORS else
            'Storage is read-only' if (node/'ro').read_text().strip()!='0' else
            'Only 512-byte logical sectors are supported' if (node/'queue/logical_block_size').read_text().strip()!='512' else
            'Unsupported storage connection' if transport is None else
            'Storage model is unavailable' if not model else '')
    info=dict(device=str(device),model=model or name,serial=optional('device/serial'),wwid=optional('device/wwid'),
              transport=transport or 'unknown',sectors=sectors,dev_id=(node/'dev').read_text().strip(),
              sys_path=str(node.resolve()),sys_inode=node.stat().st_ino,diskseq=optional('diskseq'))
    if review:return dict(info,eligible=not bool(reason),reason=reason)
    if reason:raise ValueError(reason)
    return info


def drive_mounts(info):
    name=Path(info['device']).name; nodes=[SYS/name]+list((SYS/name).glob(name+'*'))
    ids={n.joinpath('dev').read_text().strip() for n in nodes if (n/'dev').is_file()}
    rows=[]
    for row in Path('/proc/self/mountinfo').read_text().splitlines():
        fields=row.split()
        if len(fields)>6 and fields[2] in ids:
            sep=fields.index('-')
            target=re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),fields[4])
            rows.append({'id':fields[0],'device_id':fields[2],'target':target,'options':fields[5],
                         'super_options':fields[sep+3],'filesystem':fields[sep+1]})
    return rows


def inactive(info):
    name=Path(info['device']).name;nodes=[SYS/name]+list((SYS/name).glob(name+'*'))
    ids={n.joinpath('dev').read_text().strip() for n in nodes if (n/'dev').is_file()}
    try:swaps=Path('/proc/swaps').read_text().splitlines()[1:]
    except FileNotFoundError:swaps=[]  # Kernels built without swap have no file.
    for row in swaps:
        path=Path(row.split()[0])
        if path.exists() and stat.S_ISBLK(path.stat().st_mode):
            value=path.stat().st_rdev
            if f'{os.major(value)}:{os.minor(value)}' in ids: raise ValueError('Selected storage is used for swap')
    if any(any((n/'holders').iterdir()) for n in nodes if (n/'holders').is_dir()):
        raise ValueError('Selected storage has active device holders')


def readonly_mounts(info):
    inactive(info)
    mounts=drive_mounts(info)
    protected=('/','/boot','/usr','/etc','/var','/run','/dev','/proc','/sys','/mnt/phoenix-usb','/mnt/phoenix-stock-root')
    for row in mounts:
        if 'ro' not in row['options'].split(',') or 'rw' in row['super_options'].split(','):
            raise ValueError('Selected storage has a writable mount: '+row['target'])
        if any(row['target']==p or (p!='/' and row['target'].startswith(p+'/')) for p in protected):
            raise ValueError('Selected storage contains a protected system mount: '+row['target'])
    return mounts


def unused(info):
    inactive(info)
    if drive_mounts(info):raise ValueError('Selected storage or a partition is mounted')


def unmount_readonly(info,usbdev):
    offered=info.get('read_only_mounts') or []
    if not offered:raise ValueError('No read-only mounts were offered for unmounting')
    remaining=list(offered)
    for row in sorted(offered,key=lambda m:len(m['target']),reverse=True):
        recheck_identity(info,usbdev)
        current=readonly_mounts(info)
        if sorted(current,key=lambda m:m['id'])!=sorted(remaining,key=lambda m:m['id']):
            raise ValueError('Storage mounts changed; scan and select the drive again')
        try:subprocess.run(['umount',row['target']],check=True,capture_output=True,text=True)
        except subprocess.CalledProcessError as error:
            raise ValueError('Could not unmount '+row['target']+': '+(error.stderr or str(error)).strip()[:500]) from error
        remaining.remove(row)
    recheck(info,usbdev,filesystem=False)


def discover(usbdev):
    excluded=parent(usbdev); found=[]
    for node in sorted(SYS.glob('sd*')):
        if not re.fullmatch('sd[a-z]+',node.name):continue  # No partitions or eMMC.
        if '/dev/'+node.name==excluded: continue
        try:
            info=disk_info(node.name,review=True)
            if info['sectors']<MIN_SECTORS:continue
            try:
                mounts=readonly_mounts(info)
                info.update(read_only_mounts=mounts,requires_unmount=bool(mounts),mountpoints=[m['target'] for m in mounts])
            except ValueError as error:info.update(eligible=False,reason=str(error))
            part=Path(info['device']+'1');header=b''
            if info['eligible'] and part.is_block_device():
                with part.open('rb',buffering=0) as stream: header=stream.read(64)
            info['xfs']=header[:4]==b'XFSB';info['uuid']=header[32:48].hex() if info['xfs'] else '';found.append(info)
        except (OSError,ValueError): continue
    return found


def receive(usbdev,event,stdin):
    candidates=discover(usbdev)
    if not candidates: raise OSError('No storage drive of at least 250 GB detected. The setup USB, eMMC and virtual devices are excluded.')
    request=secrets.token_hex(16)
    event('need-storage',protocol_version=1,request_id=request,disks=candidates,can_initialize=formatting_available(),
          message='Choose a drive of at least 250 GB. The setup USB and eMMC are excluded; unavailable drives show the reason.')
    line=stdin.readline(16384)
    if not line.startswith('PHOENIX_STORAGE '): raise ValueError('Expected explicit storage selection; use the updated PC app')
    choice=json.loads(base64.b64decode(line[16:].strip(),validate=True))
    if choice.get('request_id')==request and choice.get('cancel') is True:raise ValueError('Storage selection cancelled; return to Ready to install when you want to continue')
    if choice.get('request_id')!=request or not isinstance(choice.get('initialize'),bool): raise ValueError('Invalid storage approval')
    selected=next((v for v in candidates if v['device']==choice.get('device')),None)
    if selected is None: raise ValueError('Storage selection was not offered')
    if not selected.get('eligible',True):raise ValueError(selected.get('reason') or 'Selected storage is unavailable')
    approval=choice.get('unmount_readonly',False)
    if not isinstance(approval,bool):raise ValueError('Invalid unmount approval')
    if selected.get('requires_unmount'):
        if not approval:raise ValueError('Confirm unmounting the selected drive read-only partitions before continuing')
        unmount_readonly(selected,usbdev)
    if choice['initialize']:
        selected=initialize_drive(selected,usbdev,choice.get('erase_confirmation'))
        return selected,True
    if not selected['xfs']:raise ValueError('Prepare this drive separately with an XFS first partition compatible with the DVR Linux 4.1 kernel, then return to Ready to install')
    recheck(selected,usbdev)
    return selected,False


def recheck_identity(info,usbdev):
    if info['device']==parent(usbdev): raise ValueError('The installer USB cannot be used as Phoenix storage')
    current=disk_info(Path(info['device']).name)
    if any(current.get(k)!=info.get(k) for k in IDENTITY_FIELDS): raise ValueError('Selected storage identity changed; scan the drives again')


def recheck(info,usbdev,filesystem=True):
    recheck_identity(info,usbdev)
    unused(info)
    if filesystem and info.get('uuid'):
        with Path(info['device']+'1').open('rb',buffering=0) as stream:header=stream.read(64)
        if header[:4]!=b'XFSB' or header[32:48].hex()!=info['uuid']:raise ValueError('Selected storage filesystem identity changed')
