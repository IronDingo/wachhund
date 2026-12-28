"""The second copy away from home: clips and photos of alerts go to Proton Drive, end-to-end encrypted.

What still has to go up is one line per file in state/backup.txt, so a restart or a day without internet loses nothing.
"""
import json
import re
import subprocess
import threading
import time
from pathlib import Path

from util import forever, survive

DAY = re.compile(r'\d{4}-\d\d-\d\d$')


class SignedOut(Exception):
    pass


class Backup:
    def __init__(self, home, tool, folder, keep_days, log, tell):
        self.home, self.tool, self.folder, self.keep_days = home, str(tool), folder, keep_days
        self.log, self.tell = log, tell
        self.list = home / 'state' / 'backup.txt'
        self.on = home / 'state' / 'proton-on'      # there once he has signed in
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.problem, self.failures, self.since = '', 0, 0.0        # the trouble, how often in a row, since when
        self.made = set()                           # folders known to exist in Drive

    def start(self):
        forever('backup', self.run)

    # --- the list ---------------------------------------------------------------------------------------------------

    def _read(self):
        return self.list.read_text(encoding='utf-8').splitlines() if self.list.exists() else []

    def add(self, *paths):
        """Queue files from recordings/<day>/."""
        with survive('backup list'), self.lock, open(self.list, 'a', encoding='utf-8') as f:
            f.writelines(f'{p.relative_to(self.home)}\n' for p in paths)
        self.wake.set()

    def _done(self, line, again=False):
        """Take a file off the list, or put it at the end: the others get their turn first."""
        with self.lock:
            rest = self._read()
            rest.remove(line)
            rest += [line] * again
            part = self.list.with_suffix('.part')       # on a full disk the old list stays whole
            part.write_text(''.join(f'{x}\n' for x in rest), encoding='utf-8')
            part.replace(self.list)

    def waiting(self):
        with self.lock:
            return self._read()

    def held(self):
        """Files that still wait for their copy."""
        return {str(self.home / line) for line in self.waiting()} if self.on.exists() else set()

    def status(self):
        if not self.on.exists():
            return 'Proton Drive not connected yet'
        n = len(self.waiting())
        return f"Proton Drive {self.problem or 'OK'}{f', {n} waiting' if n else ''}"

    # --- Proton Drive -----------------------------------------------------------------------------------------------

    def drive(self, *args, timeout=300):
        """Run Proton's own command-line tool; returns what it printed."""
        r = subprocess.run([self.tool, 'filesystem', *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=timeout)
        said = (r.stderr.strip() or r.stdout.strip())[-300:]
        if r.returncode:
            raise SignedOut(said) if 'login' in said.lower() else OSError(said or f'exit code {r.returncode}')
        return r.stdout

    def names(self, path):
        """The names in a Drive folder."""
        found = json.loads(self.drive('list', path, '--json') or '[]')
        items = found if isinstance(found, list) else next((v for v in found.values() if isinstance(v, list)), [])
        return [n if isinstance(n, str) else n.get('value', '') for n in (i.get('name', '') for i in items)]

    def folder_for(self, day):
        root = f'/my-files/{self.folder}'
        for parent, name in (('/my-files', self.folder), (root, day)):
            path = f'{parent}/{name}'
            if path not in self.made:
                if name not in self.names(parent):
                    self.drive('create-folder', parent, name)
                self.made.add(path)
        return f'{root}/{day}'

    def upload(self, file):
        self.drive('upload', '-f', 'skip', '-t', str(file), self.folder_for(file.parent.name), timeout=900)

    def tidy(self):
        """Day folders older than keep_days go to Drive's trash. Nothing else in Drive is ever touched."""
        limit = time.strftime('%Y-%m-%d', time.localtime(time.time() - self.keep_days * 86400))
        for name in self.names(f'/my-files/{self.folder}'):
            if DAY.match(name) and name < limit:
                self.drive('trash', f'/my-files/{self.folder}/{name}')
                self.log(f'backup: {name} moved to the trash in Proton Drive')

    def run(self):
        tidied = 0.0
        while True:
            jobs = self.waiting() if self.on.exists() else []
            if not jobs:
                self.wake.wait(600)
                self.wake.clear()
                continue
            line = jobs[0]
            file = Path(self.home / line)
            try:
                if file.exists():
                    self.upload(file)
                else:
                    self.log(f'backup: {line} was gone before it was copied')
                self._done(line)
                self.problem, self.failures = '', 0
                if time.time() - tidied > 86400:
                    self.tidy()
                    tidied = time.time()
            except SignedOut:
                if self.problem != 'signed out':
                    self.tell('☁️ The Proton backup is paused: it needs a new sign-in. On the laptop, run: '
                              'wachhund proton')
                self.problem = 'signed out'
                self._pause(600)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                now, self.failures = time.time(), self.failures + 1
                if self.failures == 1:
                    self.log(f'backup: {e}')
                    self.since = now
                elif self.since and now - self.since > 3600:
                    self.since = 0.0                    # told once
                    self.tell(f'☁️ The Proton backup has had trouble for an hour; {len(jobs)} files wait. I keep trying.'
                              f'\nIts last words: {str(e)[-150:]}')
                self.problem = 'has trouble, trying again'
                self.made.clear()
                with survive('backup list'):
                    self._done(line, again=True)
                self._pause(min(120, 5 * 3 ** min(self.failures, 4)))

    def _pause(self, seconds):
        self.wake.wait(seconds)
        self.wake.clear()
