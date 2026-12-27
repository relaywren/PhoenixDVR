"""Persistent first-run gate; RF work starts only after an explicit user action."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from xmltv import Store, EXTRA_FEEDS, read, write

class InitialSetup:
    def __init__(self, base=Path('/mnt/recording-disk/phoenix-pvr/settings'), launcher=None):
        self.base = Path(base)
        self.status = self.base/'setup-status.json'
        self.pending = self.base/'firstboot-pending'
        self.accepted = self.base/'setup-accepted'
        self.launcher = launcher or self._launch
        self.lock = threading.Lock()
        self.process = None
        self.epg = self.base/'setup-epg.json'
        self.message = ''
        self.rescan = False
        self.finishing = False
        self.selection = 0
        self.stopping = False

    def begin_rescan(self):
        if self._alive(self._read()):
            raise ValueError('A channel scan is already running')
        self.rescan, self.finishing, self.selection = True, False, 0
        write(self.status, {'state': 'waiting'})

    def stop(self):
        if self.stopping: return
        self.stopping = True
        def stop_job():
            try:
                subprocess.run([sys.executable, '-I', '/data/phoenix/tvheadend/setup.py', 'stop'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            finally: self.stopping = False
        threading.Thread(target=stop_job, daemon=True).start()

    def _read(self):
        try:
            value = json.loads(self.status.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _alive(self, state):
        if self.process is not None and self.process.poll() is None:
            return True
        try:
            pid = int(state.get('pid', 0))
            return pid > 1 and b'/data/phoenix/tvheadend/setup.py' in (Path('/proc')/str(pid)/'cmdline').read_bytes().split(bytes([0]))
        except (OSError, ValueError, TypeError):
            return False

    def view(self):
        state = self._read()
        if not self.rescan and not self.pending.exists() and (not state or self.accepted.exists()):
            return None
        if state.get('state') == 'complete' and not self.pending.exists():
            if self.rescan:
                return dict(state, button='Done', heading='Channel scan complete')
            choice = read(self.epg, {'stage': 'choice', 'selection': 0})
            stage, selection = choice['stage'], choice.get('selection', 0)
            if stage != 'complete':
                items = ([('Enable XMLTV', 'enable'), ('Use only the over the air guide', 'aerial')]
                         if stage == 'choice' else [(label, key) for key, (label, _) in EXTRA_FEEDS.items()])
                selection = max(0, min(len(items)-1, selection))
                start = selection // 6 * 6
                return dict(state, state='epg-choice', stage=stage, button='OK',
                    heading='Programme guide' if stage == 'choice' else 'Select your XMLTV region',
                    message=self.message or ('Should I enable an XMLTV feed for more accurate programme guide information, or use only the over the air guide?'
                        if stage == 'choice' else 'Select your region. XMLTV will supplement the over the air guide.'),
                    detail='Use Up/Down to select, then press OK. Back returns to the guide choice.' if stage != 'choice' else 'Use Up/Down to select, then press OK.',
                    choices=[label for label, _ in items[start:start+6]], selected=selection-start,
                    position=selection+1, count=len(items))
            return dict(state, button='OK', heading='Configuration is complete !',
                message=choice.get('message', '') + ' Press OK to open the main menu.')
        if state.get('state') == 'running':
            if self._alive(state):
                return dict(state, button='Stop scan', choices=['Stop scan'], selected=0,
                            heading='Scanning channels' if self.rescan else 'Setting up Phoenix')
            # A reboot or failed process must never leave a permanent spinner.
            state = dict(state, state='error', message='Setup was interrupted. Check your antenna connection and press Retry.', error='Setup was interrupted.')
        if state.get('state') == 'error':
            return dict(state, button='Save found channels and exit' if self.selection else 'Retry', heading='Scan needs attention',
                        choices=['Retry', 'Save found channels and exit'], selected=self.selection,
                        detail='You can keep the channels found so far, even if reception prevented a complete scan.')
        return {'state':'waiting', 'stage':'welcome', 'heading':'Welcome to Phoenix',
                'message':'Press Start to begin scanning for channels.',
                'detail':'Connect your antenna before you start. You can leave this screen open until you are ready.', 'button':'Start', 'current':0, 'total':0}

    def _launch(self):
        log = (self.base/'firstboot.log').open('a')
        try:
            return subprocess.Popen(['/bin/sh', '/usr/local/sbin/channel-setup',
                                     'finish-found' if self.finishing else 'rescan' if self.rescan else 'firstboot'],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        finally:
            log.close()

    def action(self, command='OK'):
        with self.lock:
            state = self.view()
            if state is None:
                return
            if state.get('state') == 'running':
                if command in ('OK', 'STOP'): self.stop()
                return
            if state.get('state') == 'error':
                if command in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                    self.selection = 0 if command in ('UP', 'LEFT') else 1
                    return
                if command == 'BACK':
                    self.selection = 1
                    return
                self.finishing = self.selection == 1
            if state.get('state') == 'epg-choice':
                choice = read(self.epg, {'stage': 'choice', 'selection': 0})
                stage, selection = choice['stage'], choice.get('selection', 0)
                items = [('Enable XMLTV', 'enable'), ('Use only the over the air guide', 'aerial')] if stage == 'choice' else [
                    (label, key) for key, (label, _) in EXTRA_FEEDS.items()]
                self.message = ''
                if command in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                    selection = max(0, min(len(items)-1, selection + {'UP': -1, 'DOWN': 1, 'LEFT': -6, 'RIGHT': 6}[command]))
                    write(self.epg, {'stage': stage, 'selection': selection})
                elif command == 'BACK' and stage != 'choice':
                    write(self.epg, {'stage': 'choice', 'selection': 0})
                elif command == 'OK':
                    key = items[selection][1]
                    if key == 'enable':
                        write(self.epg, {'stage': 'regions', 'selection': 0})
                    else:
                        try:
                            store = Store(self.base)
                            config = store.config()
                            if key == 'aerial':
                                config['mode'] = 'off'
                                message = 'Using the over the air programme guide.'
                            else:
                                config.update(mode='supplement', url=EXTRA_FEEDS[key][1], mapping={})
                                message = 'XMLTV enabled. Guide information will update in the background.'
                            store.save(config)
                            write(self.epg, {'stage': 'complete', 'message': message})
                        except (OSError, ValueError):
                            self.message = 'Could not save guide settings. Press OK to retry.'
                return
            if command != 'OK':
                return
            if state.get('state') == 'complete':
                if self.rescan:
                    self.rescan = False
                    self.accepted.touch()
                    return
                self.accepted.touch()
                return
            # The setup shell has a separate exclusive lock as well.
            self.base.mkdir(parents=True, exist_ok=True)
            self.accepted.unlink(missing_ok=True)
            initial = dict(self._read()) if self.finishing else {'stage':'configuring','current':0,'total':0}
            initial.update(state='running', message='Saving found channels…' if self.finishing else 'Configuring TV Headend…',updated=time.time())
            tmp = self.status.with_suffix('.new')
            tmp.write_text(json.dumps(initial)); tmp.replace(self.status)
            try:
                self.process = self.launcher()
            except Exception:
                initial.update(state='error', message='Could not start setup. Press Retry to try again.')
                tmp.write_text(json.dumps(initial)); tmp.replace(self.status)
