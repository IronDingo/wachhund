"""Small helpers: the log, threads that never die quietly, state files, and what the laptop knows about itself."""
import contextlib
import http.client
import json
import os
import re
import shutil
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


def ask(home, path, arg=None):
    """Asks the running service through its socket, or gives it an order (with arg). None if it doesn't run."""
    class Socket(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(20)
            self.sock.connect(short(home / 'state/control.sock'))
    try:
        c = Socket('wachhund')
        c.request('GET' if arg is None else 'POST', path, None if arg is None else arg.encode(), {'X-Wachhund': '1'})
        return c.getresponse().read().decode()
    except OSError:
        return None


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


def output(*command, timeout=2):
    """What a small command prints, or '' if it fails. The watch waits for it, so it may not take long."""
    try:
        r = subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=timeout)
        return '' if r.returncode else r.stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def boot_id():
    return _word(Path('/proc/sys/kernel/random/boot_id'))


def power(root=Path('/sys/class/power_supply')):
    """(plugged in?, battery percent or None). Without a battery it can only be plugged in."""
    plugged, levels = False, []
    for d in root.iterdir() if root.is_dir() else ():
        kind = _word(d / 'type')
        if kind == 'Battery' and _word(d / 'scope') != 'Device':        # not a mouse's or a headset's battery
            levels.append(int(_word(d / 'capacity') or 0))              # some laptops have two
        elif kind in ('Mains', 'USB'):
            plugged |= _word(d / 'online') == '1'
    return plugged or not levels, max(levels, default=None)


def lid_closed():
    return any('closed' in _word(p) for p in Path('/proc/acpi/button/lid').glob('*/state'))


def disk_password():
    """Does starting this laptop take a password? Yes if this program lies on an encrypted disk that doesn't open itself
    with the laptop's own chip (TPM)."""
    disk = output('findmnt', '-no', 'SOURCE', '--target', str(Path(__file__).resolve().parent)).split('[')[0].strip()
    itself = shutil.which('clevis') or re.search('tpm2|snapd_recovery', _word(Path('/proc/cmdline'))
                                                 + _word(Path('/etc/crypttab')))
    return bool(disk) and not itself and 'crypt' in output('lsblk', '-sno', 'TYPE', disk).split()


# --- the lock screen ------------------------------------------------------------------------------------------------

SYSTEMD = Path(os.environ.get('WACHHUND_SYSTEMD', '/run/systemd'))      # the tests have one of their own


def locked():
    """(which lock screen, is it closed?), or ('', None) if nobody can say. The name matters: who sees one lock close
    and another one open knows nothing. After a crash, for example, a desktop may come back without a password."""
    run = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    try:
        newest = max((run / 'hypr').glob('*/.socket.sock'), key=lambda p: p.stat().st_mtime)
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect(str(newest))
            s.sendall(b'j/locked')
            return f'Hyprland {newest.parent.name}', bool(json.loads(s.recv(200))['locked'])
    except (OSError, ValueError, KeyError, TypeError):
        return _logind()


def _logind():
    """GNOME and KDE Plasma tell logind when they lock and unlock. If a desktop doesn't, it always says "open"."""
    if _opens_without_password():
        return '', None
    lines = output('loginctl', 'show-session', 'auto', '-p', 'Id', '-p', 'Active', '-p', 'LockedHint').splitlines()
    said = dict(line.split('=', 1) for line in lines if '=' in line)
    try:
        # A restarted logind has forgotten every lock and says "open". So the name says which run of it speaks.
        which = f"logind {os.readlink(SYSTEMD / 'units/invocation:systemd-logind.service')} {said['Id']}"
    except (OSError, KeyError):
        return '', None
    if said.get('LockedHint') == 'yes':
        return which, True
    return (which, False) if said.get('Active') == 'yes' else ('', None)        # somebody else is at the screen


def _opens_without_password():
    """KDE can be told never to ask for the password. Then any touch opens the lock, and that says nothing."""
    own = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return any(re.search(r'^RequirePassword\b.*=\s*(false|no|off|0)$', _word(d / 'kscreenlockerrc'), re.I | re.M)
               for d in (own, Path('/etc/xdg')))


def lock_screen():
    """Omarchy's own lock where there is one, started by systemd so that it gets the desktop's current environment."""
    if shutil.which('omarchy-system-lock') and _done('systemd-run', '--user', '--quiet', '--collect', '-p',
                                                     'KillMode=process', 'omarchy-system-lock'):
        return
    lock_session()


def notify(text):
    """A note on the desktop, for whoever sits at it."""
    try:
        subprocess.run(['notify-send', '--app-name=Wachhund', '--urgency=critical', 'Wachhund', text], timeout=5,
                       capture_output=True)
    except (OSError, subprocess.SubprocessError) as e:
        log(f'no note on the desktop: {e}')


def lock_session():
    """logind asks the desktop to lock. GNOME, KDE Plasma and many others obey."""
    _done('loginctl', 'lock-session', 'auto')


def _done(*command):
    try:
        subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=10, check=True)
        return True
    except (OSError, subprocess.SubprocessError) as e:
        log(f"locking failed: {getattr(e, 'stderr', '') or e}")
        return False


class StayAwake:
    """While held, neither the lid nor anything else can put the laptop to sleep. It ends with this program, however
    that dies: `cat` waits at a pipe that closes then."""

    def __init__(self):
        self.proc = None

    @property
    def held(self):
        return bool(self.proc and self.proc.poll() is None)

    def hold(self, on):
        if on and not self.held:
            try:
                self.proc = subprocess.Popen(['systemd-inhibit', '--what=sleep:handle-lid-switch', '--who=Wachhund',
                                              '--why=guards the flat', '--mode=block', 'cat'], stdin=subprocess.PIPE)
            except OSError as e:                        # the watch works without it
                log(f'staying awake: {e}')
        elif not on and self.held:
            self.proc.stdin.close()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
