"""Small helpers: the log, threads that never die quietly, state files, and what the laptop knows about itself."""
import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path


def log(text):
    print(text, file=sys.stderr, flush=True)        # systemd keeps it: journalctl --user -u wachhund


def forever(name, work, say=log):
    """A thread for a loop that must keep going: if it breaks, that is logged and it starts again."""
    def run():
        while True:
            try:
                work()
                return
            except Exception:
                say(f'{name} broke and starts again:\n{traceback.format_exc(limit=4)}')
                time.sleep(2)
    t = threading.Thread(target=run, name=name, daemon=True)
    t.start()
    return t


@contextlib.contextmanager
def survive(what):
    """For writing that may fail on a full disk but must never stop the watch."""
    try:
        yield
    except OSError as e:
        log(f'{what}: {e}')


def ram(home):
    """A folder in memory that belongs to this home: it works on a full disk and outlives a restart of the program."""
    path = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')) / f'wachhund-{home.stat().st_ino}'
    path.mkdir(exist_ok=True, mode=0o700)
    return path


def short(file):
    """The same file under a short name: a socket's name may have 107 letters, however deep the folder lies."""
    return f'/proc/self/fd/{os.open(file.parent, os.O_PATH)}/{file.name}'


def load(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def save(path, data):
    """Write a state file so that it is either the old one or the new one, never half of it."""
    part = path.with_suffix('.part')
    part.write_text(json.dumps(data), encoding='utf-8')
    part.replace(path)


def tell_systemd(text):
    """READY=1 when up, WATCHDOG=1 as a sign of life: if that stops, systemd restarts the program."""
    if address := os.environ.get('NOTIFY_SOCKET'):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect('\0' + address[1:] if address[0] == '@' else address)
            s.sendall(text.encode())


# --- the laptop -----------------------------------------------------------------------------------------------------

def _word(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def boot_id():
    return _word(Path('/proc/sys/kernel/random/boot_id'))


def power(root=Path('/sys/class/power_supply')):
    """(plugged in?, battery percent or None)"""
    plugged, level = False, None
    for d in root.iterdir():
        kind = _word(d / 'type')
        if kind == 'Battery' and _word(d / 'scope') != 'Device':        # not a mouse's or a headset's battery
            level = int(_word(d / 'capacity') or 0)
        elif kind in ('Mains', 'USB'):
            plugged |= _word(d / 'online') == '1'
    return plugged, level


def lid_closed():
    return any('closed' in _word(p) for p in Path('/proc/acpi/button/lid').glob('*/state'))


def locked():
    """Is the screen locked? Asked from Hyprland itself; None if it can't say."""
    run = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/1000'))
    try:
        newest = max((run / 'hypr').glob('*/.socket.sock'), key=lambda p: p.stat().st_mtime, default=None)
        if not newest:
            return None
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect(str(newest))
            s.sendall(b'j/locked')
            return json.loads(s.recv(200)).get('locked')
    except (OSError, ValueError, AttributeError):
        return None


def lock_screen():
    """Omarchy's own lock, started by systemd so that it gets the desktop's current environment."""
    r = subprocess.run(['systemd-run', '--user', '--quiet', '--collect', '-p', 'KillMode=process',
                        'omarchy-system-lock'], capture_output=True, text=True, timeout=10)
    if r.returncode:
        log(f'locking failed: {r.stderr.strip()}')


class StayAwake:
    """While held, neither the lid nor anything else can put the laptop to sleep. It ends with this program, however
    that dies: `cat` waits at a pipe that closes then."""

    def __init__(self):
        self.proc = None

    def hold(self, on):
        running = self.proc and self.proc.poll() is None
        if on and not running:
            self.proc = subprocess.Popen(['systemd-inhibit', '--what=sleep:handle-lid-switch', '--who=Wachhund',
                                          '--why=guards the flat', '--mode=block', 'cat'], stdin=subprocess.PIPE)
        elif not on and running:
            self.proc.stdin.close()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
