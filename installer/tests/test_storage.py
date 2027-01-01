import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bootstrap'))
import storage


class StorageTests(unittest.TestCase):
 def disk(self):
  return dict(device='/dev/sdb',model='ExternalDisk',serial='stable-id',wwid='',transport='usb',sectors=storage.MIN_SECTORS,dev_id='8:16',sys_path='/sys/devices/usb/block/sdb',sys_inode=123,diskseq='',xfs=True)
 def reply(self,**changes):
  value=dict(request_id='a'*32,device='/dev/sdb',initialize=False);value.update(changes)
  return io.StringIO('PHOENIX_STORAGE '+base64.b64encode(json.dumps(value).encode()).decode()+'\n')
 def receive(self,stream):
  with patch.object(storage,'discover',return_value=[self.disk()]),patch.object(storage.secrets,'token_hex',return_value='a'*32),patch.object(storage,'recheck'):
   return storage.receive('/dev/sda1',lambda *a,**k:None,stream)
 def test_selected_external_disk_requires_no_internal_sata(self):
  disk,erase=self.receive(self.reply());self.assertEqual(disk['device'],'/dev/sdb');self.assertFalse(erase)
 def test_prepared_disk_without_serial_still_advertises_available_formatting(self):
  disk=self.disk();disk['serial']='';events=[]
  with patch.object(storage,'discover',return_value=[disk]),patch.object(storage.secrets,'token_hex',return_value='a'*32),patch.object(storage,'recheck'),patch.object(storage,'formatting_available',return_value=True):
   selected,erase=storage.receive('/dev/sda1',lambda *a,**k:events.append(k),self.reply())
  self.assertEqual(selected,disk);self.assertFalse(erase);self.assertTrue(events[0]['can_initialize'])
 def test_erase_needs_exact_disk_confirmation_and_available_tools(self):
  for value in ('','ERASE /dev/sda','erase /dev/sdb'):
   with self.assertRaisesRegex(ValueError,'confirmation'):self.receive(self.reply(initialize=True,erase_confirmation=value))
  with patch.object(storage.Path,'read_text',return_value='PHOENIX_SETUP_RAM_V1'),patch.object(storage,'formatting_available',return_value=False):
   with self.assertRaisesRegex(ValueError,'unavailable'):self.receive(self.reply(initialize=True,erase_confirmation='ERASE /dev/sdb'))

 def test_gpt_layout_has_protective_mbr_and_matching_crc_headers(self):
  import struct,zlib
  sectors=storage.MIN_SECTORS
  blocks=dict(storage.gpt_layout(sectors))
  self.assertEqual(blocks[0][510:],b'\x55\xaa')
  for offset in (512,(sectors-1)*512):
   header=bytearray(blocks[offset]);expected=struct.unpack_from('<I',header,16)[0]
   struct.pack_into('<I',header,16,0)
   self.assertEqual(zlib.crc32(header[:92]),expected)
  first,last=struct.unpack_from('<QQ',blocks[1024],32)
  self.assertEqual((first,last),(2048,sectors-34))
  self.assertEqual(blocks[1024],blocks[(sectors-33)*512])
 def test_stale_or_unoffered_approval_rejected(self):
  for value in ({'request_id':'b'*32},{'device':'/dev/sdc'},{'initialize':'true'}):
   with self.assertRaises(ValueError):self.receive(self.reply(**value))
 def test_blank_drive_is_not_implicitly_formatted(self):
  disk=self.disk();disk['xfs']=False
  with patch.object(storage,'discover',return_value=[disk]),patch.object(storage.secrets,'token_hex',return_value='a'*32),patch.object(storage,'recheck'):
   with self.assertRaisesRegex(ValueError,'Prepare this drive separately'):storage.receive('/dev/sda1',lambda *a,**k:None,self.reply())
 def test_installer_usb_never_offered_even_when_it_is_sda(self):
  with patch.object(storage.SYS.__class__,'glob',return_value=[Path('/sys/class/block/sda'),Path('/sys/class/block/sdb'),Path('/sys/class/block/mmcblk0'),Path('/sys/class/block/sdb1')]),patch.object(storage,'disk_info',side_effect=lambda n,**kw:dict(self.disk(),device='/dev/'+n,eligible=True)),patch.object(storage,'readonly_mounts',return_value=[]),patch.object(Path,'is_block_device',return_value=False):
   self.assertEqual([d['device'] for d in storage.discover('/dev/sda1')],['/dev/sdb'])
 def test_usb_exclusion_is_rechecked_before_writes(self):
  with patch.object(storage,'disk_info') as probe:
   with self.assertRaisesRegex(ValueError,'installer USB'):storage.recheck(self.disk(),'/dev/sdb1')
   probe.assert_not_called()
 def test_inventory_filters_small_drives_and_keeps_readonly_mount_option(self):
  mounts=[dict(id='50',target='/mnt/recording-disk')]
  def probe(name,**kw):return dict(self.disk(),device='/dev/'+name,sectors=storage.MIN_SECTORS-(name=='sdc'),eligible=True)
  with patch.object(storage.SYS.__class__,'glob',return_value=[Path('/sys/class/block/sdb'),Path('/sys/class/block/sdc')]),patch.object(storage,'disk_info',side_effect=probe),patch.object(storage,'readonly_mounts',return_value=mounts),patch.object(Path,'is_block_device',return_value=False):
   drives=storage.discover('/dev/sda1')
   self.assertEqual(len(drives),1);self.assertTrue(drives[0]['requires_unmount']);self.assertEqual(drives[0]['mountpoints'],['/mnt/recording-disk'])
 @unittest.skipIf(os.name=='nt','Linux sysfs uses POSIX transport paths')
 def test_kernel_inventory_does_not_require_serial_or_wwid(self):
  with tempfile.TemporaryDirectory() as temporary:
   root=Path(temporary)/'usb-controller';node=root/'sdb'
   for relative,value in {'device/model':'External Disk','size':str(storage.MIN_SECTORS),'ro':'0','queue/logical_block_size':'512','dev':'8:16'}.items():
    p=node/relative;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(value)
   with patch.object(storage,'SYS',root),patch.object(Path,'is_block_device',return_value=True):
    info=storage.disk_info('sdb',review=True)
    self.assertTrue(info['eligible']);self.assertEqual(info['serial'],'');self.assertEqual(info['wwid'],'');self.assertTrue(info['sys_inode'])
 def test_hot_swapped_serial_is_rejected(self):
  disk=self.disk();actual={k:v for k,v in disk.items() if k!='xfs'};actual['serial']='other'
  with patch.object(storage,'disk_info',return_value=actual),patch.object(storage,'unused') as unused:
   with self.assertRaisesRegex(ValueError,'identity changed'):storage.recheck(disk,'/dev/sda1')
   unused.assert_not_called()
 def test_formatting_without_kernel_snapshot_is_rejected_before_tools(self):
  disk=dict(self.disk(),sys_inode=0)
  with patch.object(storage,'formatting_available') as tools:
   with self.assertRaisesRegex(ValueError,'scanned again'):
    storage.initialize_drive(disk,'/dev/sda1','ERASE /dev/sdb')
   tools.assert_not_called()


class MountedStorageTests(unittest.TestCase):
 disk=StorageTests.disk
 reply=StorageTests.reply
 def mount(self,target='/mnt/recording-disk',ident='50'):
  return dict(id=ident,device_id='8:17',target=target,options='ro,relatime',super_options='ro',filesystem='xfs')
 def test_readonly_mount_requires_separate_approval(self):
  disk=dict(self.disk(),requires_unmount=True,read_only_mounts=[self.mount()])
  with patch.object(storage,'discover',return_value=[disk]),patch.object(storage.secrets,'token_hex',return_value='a'*32),patch.object(storage,'unmount_readonly') as unmount,patch.object(storage,'initialize_drive') as initialize:
   with self.assertRaisesRegex(ValueError,'Confirm unmounting'):storage.receive('/dev/sda1',lambda *a,**k:None,self.reply(initialize=True,erase_confirmation='ERASE /dev/sdb'))
   unmount.assert_not_called();initialize.assert_not_called()
 def test_busy_unmount_prevents_formatting(self):
  import subprocess
  row=self.mount();disk=dict(self.disk(),requires_unmount=True,read_only_mounts=[row])
  with patch.object(storage,'discover',return_value=[disk]),patch.object(storage.secrets,'token_hex',return_value='a'*32),patch.object(storage,'recheck_identity'),patch.object(storage,'readonly_mounts',return_value=[row]),patch.object(storage.subprocess,'run',side_effect=subprocess.CalledProcessError(1,['umount'],stderr='target is busy')),patch.object(storage,'initialize_drive') as initialize:
   with self.assertRaisesRegex(ValueError,'target is busy'):storage.receive('/dev/sda1',lambda *a,**k:None,self.reply(initialize=True,erase_confirmation='ERASE /dev/sdb',unmount_readonly=True))
   initialize.assert_not_called()
 def test_nested_readonly_mounts_unmounted_deepest_first(self):
  outer=self.mount();inner=self.mount('/mnt/recording-disk/sub','51');disk=dict(self.disk(),read_only_mounts=[outer,inner])
  with patch.object(storage,'recheck_identity'),patch.object(storage,'readonly_mounts',side_effect=[[outer,inner],[outer]]),patch.object(storage,'recheck') as check,patch.object(storage.subprocess,'run') as run:
   storage.unmount_readonly(disk,'/dev/sda1')
   self.assertEqual([c.args[0] for c in run.call_args_list],[['umount',inner['target']],['umount',outer['target']]])
   check.assert_called_once_with(disk,'/dev/sda1',filesystem=False)
 def test_changed_mount_snapshot_prevents_unmount(self):
  disk=dict(self.disk(),read_only_mounts=[self.mount()])
  with patch.object(storage,'recheck_identity'),patch.object(storage,'readonly_mounts',return_value=[self.mount(ident='99')]),patch.object(storage.subprocess,'run') as run:
   with self.assertRaisesRegex(ValueError,'mounts changed'):storage.unmount_readonly(disk,'/dev/sda1')
   run.assert_not_called()
 def test_writable_bind_and_system_mounts_are_rejected(self):
  for row in (dict(self.mount(),options='rw'),dict(self.mount(),super_options='rw'),self.mount('/'),self.mount('/mnt/phoenix-usb'),self.mount('/var/lib/data')):
   with self.subTest(row=row),patch.object(storage,'inactive'),patch.object(storage,'drive_mounts',return_value=[row]):
    with self.assertRaises(ValueError):storage.readonly_mounts(self.disk())
 def test_kernel_generation_change_rejected_without_serial(self):
  disk=dict(self.disk(),serial='',wwid='')
  for field,value in (('sys_inode',124),('sys_path','/sys/devices/another'),('diskseq','2')):
   with patch.object(storage,'disk_info',return_value=dict(disk,**{field:value})),patch.object(storage,'unused') as unused:
    with self.assertRaisesRegex(ValueError,'identity changed'):storage.recheck(disk,'/dev/sda1')
    unused.assert_not_called()


class SharedStorageTests(unittest.TestCase):
 def setUp(self):
  path=ROOT.parent/'dvr/source/boot/rootfs/usr/local/lib/phoenix_storage.py'
  if not path.is_file():path=ROOT/'runtime/project/source/boot/rootfs/usr/local/lib/phoenix_storage.py'
  spec=importlib.util.spec_from_file_location('shared_storage',path);self.rules=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.rules)
 def test_xfs_uuid_is_read_without_mounting(self):
  with tempfile.TemporaryDirectory() as d:
   path=Path(d)/'partition';header=bytearray(64);header[:4]=b'XFSB';header[32:48]=bytes(range(16));path.write_bytes(header)
   self.assertEqual(self.rules.xfs_uuid(path),bytes(range(16)).hex())
   path.write_bytes(b'other filesystem')
   with self.assertRaisesRegex(ValueError,'XFS'):self.rules.xfs_uuid(path)
 def test_same_geometry_different_uuid_or_transport_is_rejected(self):
  actual=dict(model='D',sectors=100,partition=90,uuid='a'*32,serial='S',transport='usb')
  expected=dict(DISK_MODEL='D',DISK_SECTORS='100',PART_SECTORS='90',DISK_UUID='a'*32,DISK_SERIAL='S',DISK_TRANSPORT='usb')
  self.rules.verify(actual,expected)
  for field in ('uuid','serial','transport'):
   with self.assertRaisesRegex(ValueError,field):self.rules.verify(dict(actual,**{field:'different'}),expected)
 def test_legacy_policy_never_silently_adopts_external_storage(self):
  actual=dict(device='/dev/sdb1',model='D',sectors=100,partition=90)
  with self.assertRaisesRegex(ValueError,'Legacy'):self.rules.verify(actual,{'DISK_MODEL':'D'})
