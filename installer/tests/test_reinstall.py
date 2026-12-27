import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
import subprocess
from contextlib import contextmanager
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bootstrap'))
spec=importlib.util.spec_from_file_location('reinstall_stage2',ROOT/'bootstrap/stage2.py')
stage=importlib.util.module_from_spec(spec);spec.loader.exec_module(stage)


@contextmanager
def selected_disk(disk,fail_rw=False,fail_unmount=False,after_rw=None):
 state={'mode':'ro,norecovery'}
 def record():
  return ['/dev/sdb1',str(disk),'xfs',state['mode']] if state['mode'] else None
 def command(*args,**kwargs):
  if args[0]=='umount':
   if fail_unmount:raise subprocess.CalledProcessError(255,list(args),stderr='target is busy')
   state['mode']=None
  elif args[0]=='mount':
   mode=args[args.index('-o')+1]
   if mode.startswith('rw') and fail_rw:raise subprocess.CalledProcessError(255,list(args),stderr='XFS log recovery could not complete')
   state['mode']=mode
   if mode.startswith('rw') and after_rw:after_rw()
 with patch.object(stage,'DISK',disk),patch.object(stage,'TARGET',{'device':'/dev/sdb1'}),patch.object(stage,'verify_storage') as verify,patch.object(stage,'disk_mount_record',side_effect=record),patch.object(stage,'run',side_effect=command) as run,patch.object(stage,'event'),patch.object(stage,'check_cleanup_mounts'),patch.object(stage.shutil.rmtree,'avoids_symlink_attacks',True):
  yield state,run,verify


class ReinstallTests(unittest.TestCase):
 def setUp(self):
  temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)

 def test_unapproved_folder_is_refused_before_remount_or_delete(self):
  (self.root/'unrelated').mkdir()
  with patch.object(stage,'DISK',self.root),patch.object(stage,'require_readonly_disk'),patch.object(stage,'verify_storage'),patch.object(stage,'run') as run:
   with self.assertRaisesRegex(ValueError,'scope'):stage.remove_existing_folders(self.root,['unrelated'])
   run.assert_not_called()
  self.assertTrue((self.root/'unrelated').is_dir())

 @unittest.skipUnless(stage.shutil.rmtree.avoids_symlink_attacks,'Target uses Linux fd-based rmtree')
 def test_confirmed_cleanup_keeps_other_folders_and_does_not_follow_symlinks(self):
  disk=self.root/'disk';disk.mkdir();other=disk/'movies';other.mkdir();(other/'keep').write_text('keep')
  old=disk/'phoenix-pvr';old.mkdir();(old/'old-settings').write_text('old')
  outside=self.root/'outside';outside.mkdir();(outside/'keep').write_text('keep')
  (disk/'alpine-system').symlink_to(outside,target_is_directory=True)
  with selected_disk(disk) as (state,run,verify):
   stage.remove_existing_folders(disk,['phoenix-pvr','alpine-system'])
   self.assertEqual([call.args for call in run.call_args_list],[('umount',str(disk)),
    ('mount','-t','xfs','-o','rw,noatime','/dev/sdb1',str(disk)),('umount',str(disk)),
    ('mount','-t','xfs','-o','ro,norecovery','/dev/sdb1',str(disk))])
   self.assertEqual(state['mode'],'ro,norecovery')
  self.assertTrue((other/'keep').exists());self.assertTrue((outside/'keep').exists())
  self.assertFalse(old.exists());self.assertFalse((disk/'alpine-system').is_symlink())

 def test_failed_writable_mount_preserves_folders_and_restores_readonly(self):
  old=self.root/'phoenix-pvr';old.mkdir();(old/'keep').write_text('keep')
  with selected_disk(self.root,fail_rw=True) as (state,run,verify):
   with self.assertRaisesRegex(stage.RecoverableError,'XFS log recovery'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   self.assertEqual(state['mode'],'ro,norecovery')
  self.assertTrue((old/'keep').exists())

 def test_busy_inspection_mount_prevents_any_cleanup(self):
  old=self.root/'phoenix-pvr';old.mkdir()
  with selected_disk(self.root,fail_unmount=True) as (state,run,verify):
   with self.assertRaisesRegex(stage.RecoverableError,'target is busy'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   self.assertEqual(run.call_count,1);self.assertEqual(state['mode'],'ro,norecovery')
  self.assertTrue(old.exists())

 def test_identity_change_after_unmount_prevents_writable_mount_and_deletion(self):
  old=self.root/'phoenix-pvr';old.mkdir()
  with selected_disk(self.root) as (state,run,verify):
   def identity():
    if state['mode'] is None:raise ValueError('Selected storage identity changed')
   verify.side_effect=identity
   with self.assertRaisesRegex(stage.RecoverableError,'identity changed'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   self.assertEqual([c.args[0] for c in run.call_args_list],['umount'])
  self.assertTrue(old.exists())

 def test_recovered_folders_require_fresh_confirmation_before_any_deletion(self):
  old=self.root/'phoenix-pvr';old.mkdir()
  with selected_disk(self.root,after_rw=lambda:(self.root/'alpine-system').mkdir()) as (state,run,verify):
   with self.assertRaisesRegex(stage.RecoverableError,'additional Phoenix folders'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   self.assertEqual(state['mode'],'ro,norecovery')
  self.assertTrue(old.exists());self.assertTrue((self.root/'alpine-system').exists())

 def test_removal_error_still_restores_readonly_mount(self):
  old=self.root/'phoenix-pvr';old.mkdir()
  with selected_disk(self.root) as (state,run,verify),patch.object(stage.shutil,'rmtree',side_effect=OSError('removal failed')):
   with self.assertRaisesRegex(OSError,'removal failed'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   self.assertEqual(state['mode'],'ro,norecovery')
  self.assertTrue(old.exists())

 def test_changed_disk_identity_refuses_removal(self):
  with patch.object(stage,'DISK',self.root),patch.object(stage,'require_readonly_disk'),patch.object(stage,'verify_storage',side_effect=ValueError('identity changed')),patch.object(stage,'run') as run:
   with self.assertRaisesRegex(ValueError,'identity'):stage.remove_existing_folders(self.root,['phoenix-pvr'])
   run.assert_not_called()

 def test_nested_mount_prevents_cleanup(self):
  target=self.root/'phoenix-pvr'
  row='10 1 8:17 / '+str(target)+' rw - xfs /dev/sdb1 rw\n'
  with patch.object(Path,'read_text',return_value=row):
   with self.assertRaisesRegex(ValueError,'folder is mounted'):stage.check_cleanup_mounts([target])
