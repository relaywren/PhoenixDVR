import importlib.util
import http.client
import json
import shlex
from pathlib import Path
import sys
import tempfile
import unittest
import threading
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bootstrap'))
import setup_display
import stage2


class DisplayTests(unittest.TestCase):
 def test_shell_cursor_queries_and_line_editing_are_not_printed(self):
  replies=[];screen=setup_display.TerminalScreen(replies.append)
  screen.feed(b'phoenix-setup# \x1b[')
  self.assertEqual(screen.feed(b'6n'), 'phoenix-setup#')
  self.assertEqual(replies,[b'\x1b[1;16R'])
  self.assertEqual(screen.feed(b'ls\r\nfile\r\nphoenix-setup# cd /mnt/\x1b[4D\x1b[Jtmp/'),
                   'phoenix-setup# ls\nfile\nphoenix-setup# cd /tmp/')
  self.assertNotIn('[6n',screen.feed(b'\x1b[6n'))
 def test_terminal_decodes_split_utf8_and_handles_erase_and_backspace(self):
  screen=setup_display.TerminalScreen(lambda reply:None)
  self.assertEqual(screen.feed(b'caf\xc3'),'caf')
  self.assertEqual(screen.feed(b'\xa9'),'caf\u00e9')
  self.assertEqual(screen.feed(b'\rnew\x1b[K'),'new')
  self.assertEqual(screen.feed(b'X\bY'),'newY')
  self.assertEqual(screen.feed(b'\x1b[2J\x1b[H\x1b[31mOK\x1b[0m'),'OK')
 def test_terminal_consumes_title_sequences_and_bounds_scrollback(self):
  screen=setup_display.TerminalScreen(lambda reply:None)
  self.assertEqual(screen.feed(b'\x1b]0;hidden title\x1b\\visible'),'visible')
  for i in range(1000):screen.feed(b'\r\nline')
  self.assertLessEqual(len(screen.history),200)
  self.assertLessEqual(len(screen.feed(b'')),24000)
 @unittest.skipUnless(sys.platform.startswith('linux'),'Linux PTY required')
 def test_real_pty_shell_can_query_cursor_without_leaking_control_codes(self):
  terminal=setup_display.Terminal(True)
  try:
   # Exercise the actual reader/reply path with the PTY in raw mode, as ash
   # uses it during line editing. Preserve/restore tty settings afterwards.
   code="import os,tty,termios; saved=termios.tcgetattr(0); tty.setraw(0); os.write(1,b'\\x1b[6n'); reply=b''\nwhile not reply.endswith(b'R'): reply+=os.read(0,1)\ntermios.tcsetattr(0,termios.TCSANOW,saved); print('REPLY:'+reply.hex()+':END',flush=True)"
   terminal.send((shlex.quote(sys.executable)+' -c '+shlex.quote(code)+'\n').encode())
   deadline=time.monotonic()+5
   while time.monotonic()<deadline:
    if 'REPLY:1b5b' in terminal.output:break
    time.sleep(.02)
   # The response is a valid cursor-position report and is consumed when
   # printed back by the command; no bare CSI text reaches the screen.
   self.assertRegex(terminal.output,r'REPLY:1b5b(?:3[0-9])+3b(?:3[0-9])+52:END')
   self.assertNotIn('[6n',terminal.output.split('REPLY:')[-1])
  finally:terminal.close()
 def http_request(self,terminal,host,token,path='/input',body=b'whoami\n'):
  server=setup_display.ThreadingHTTPServer(('127.0.0.1',0),setup_display.handler(terminal,'a'*64))
  worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
  try:
   client=http.client.HTTPConnection(*server.server_address,timeout=3)
   client.request('POST',path,body,headers={'Host':host,'X-Phoenix-Token':token})
   response=client.getresponse();response.read();code=response.status;client.close();return code
  finally:server.shutdown();server.server_close();worker.join(3)
 def test_terminal_input_rejects_missing_token_and_foreign_host(self):
  terminal=setup_display.Terminal(True)
  with patch.object(terminal,'send') as send:
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982',''),403)
   self.assertEqual(self.http_request(terminal,'foreign.example:19982','a'*64),403)
   send.assert_not_called()
 def test_terminal_input_accepts_only_local_authorized_request(self):
  terminal=setup_display.Terminal(True)
  with patch.object(terminal,'send') as send:
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64),200)
   send.assert_called_once_with(b'whoami\n')
 def test_http_input_cannot_enable_a_disabled_terminal(self):
  terminal=setup_display.Terminal(False)
  with patch.object(setup_display.subprocess,'Popen') as spawn:
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64),400);spawn.assert_not_called()
 def test_terminal_can_be_explicitly_enabled_on_hdmi_without_boot_flag(self):
  terminal=setup_display.Terminal(False)
  with patch.object(setup_display.subprocess,'Popen') as spawn:
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64,'/enable-terminal',b''),200)
   self.assertTrue(terminal.enabled);spawn.assert_not_called()
 def test_terminal_enable_rejects_foreign_host_and_missing_token(self):
  terminal=setup_display.Terminal(False)
  self.assertEqual(self.http_request(terminal,'foreign.example:19982','a'*64,'/enable-terminal',b''),403)
  self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','','/enable-terminal',b''),403)
  self.assertFalse(terminal.enabled)
 def test_browser_open_uses_the_same_confirmation_and_view_state_as_physical_keys(self):
  terminal=setup_display.Terminal(False)
  with patch.object(terminal,'send') as send:
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64,'/open-terminal',b''),200)
   self.assertTrue(terminal.confirm_pending);self.assertFalse(terminal.active);send.assert_not_called()
   self.assertEqual(self.http_request(terminal,'foreign.example:19982','a'*64,'/open-terminal',b''),403);send.assert_not_called()
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64,'/open-terminal',b''),200)
   self.assertTrue(terminal.active and terminal.enabled);send.assert_called_once_with(b'\n')
   self.assertEqual(self.http_request(terminal,'127.0.0.1:19982','a'*64,'/close-terminal',b''),200)
   self.assertFalse(terminal.active or terminal.confirm_pending)
 def test_terminal_option_is_visible_before_it_has_been_enabled(self):
  self.assertIn('id="terminal">Enable local terminal (F2)',setup_display.PAGE)
  self.assertIn('Press F2 again to enable it, or F3 to cancel.',setup_display.PAGE)
 def test_worker_provisions_keyboard_input_before_terminal_activation(self):
  with patch.object(Path,'read_text',return_value=''),patch.object(Path,'mkdir') as mkdir,patch.object(Path,'write_text'),patch.object(Path,'glob',return_value=[Path('chrome.1')]),patch.object(setup_display,'ThreadingHTTPServer'),patch.object(setup_display.threading,'Thread'),patch.object(setup_display.subprocess,'run') as run,patch.object(setup_display.subprocess,'Popen'):
   setup_display.worker()
   self.assertIn(unittest.mock.call(['mount','-o','bind','/dev/input',str(setup_display.BASE/'runtime/dev/input')],check=True),run.call_args_list)
   self.assertTrue(mkdir.called)
 def test_only_status_messages_are_written_to_hdmi(self):
  with tempfile.TemporaryDirectory() as d,patch.object(setup_display,'STATUS',Path(d)/'status.json'):
   setup_display.report('progress','Checking storage')
   self.assertEqual(json.loads(setup_display.STATUS.read_text())['message'],'Checking storage')
   for kind in ('need-recovery-key','configuration','credentials'):
    setup_display.report(kind,'secret')
    self.assertNotIn('secret',setup_display.STATUS.read_text())
 def test_event_redacts_secrets_on_hdmi(self):
  with patch.object(stage2,'SECRETS',['test-password']),patch.object(setup_display,'report') as report,patch('builtins.print'):
   stage2.event('failed',message='Failure with test-password')
   report.assert_called_once_with('failed','Failure with [redacted]')
 def test_display_write_failure_cannot_stop_installation(self):
  with patch.object(setup_display,'report',side_effect=OSError('RAM full')),patch('builtins.print'):
   stage2.event('progress',message='Continuing setup')
 def test_terminal_disabled_by_default_and_never_spawns(self):
  terminal=setup_display.Terminal(False)
  with patch.object(setup_display.subprocess,'Popen') as spawn:
   with self.assertRaisesRegex(ValueError,'not enabled'):terminal.send(b'whoami\n')
   spawn.assert_not_called()
 def test_status_screen_does_not_interpret_status_as_html(self):
  self.assertIn('.textContent=s.message',setup_display.PAGE)
  self.assertNotIn('innerHTML',setup_display.PAGE)
 def test_completion_message_and_phoenix_palette(self):
  with tempfile.TemporaryDirectory() as folder,patch.object(setup_display,'STATUS',Path(folder)/'status.json'):
   setup_display.report('complete','Old completion details')
   value=json.loads(setup_display.STATUS.read_text())
   self.assertEqual(value['phase'],'Installation is complete!')
   self.assertIn('USB stick must remain',value['message'])
   self.assertIn('power off the DVR',value['message'])
  self.assertIn('#120d0b',setup_display.PAGE)
  self.assertIn('#f5b731',setup_display.PAGE)
  self.assertNotIn('Keep the DVR switched on',setup_display.PAGE)
  self.assertNotIn('temporary Alpine',setup_display.PAGE)
 def test_optional_display_skips_when_disabled(self):
  with patch.object(Path,'exists',return_value=True),patch.object(setup_display.shutil,'copyfile') as copy:
   setup_display.start(Path('package'),[],{},False);copy.assert_not_called()


if __name__=='__main__':unittest.main()
