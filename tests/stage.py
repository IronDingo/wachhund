"""The stage for the rehearsals: scenes made from a public sample video, and stand-ins for Telegram, ntfy, Proton and
the laptop's own programs. Importing it is enough: from then on nothing that a test starts finds the real desktop,
speaker, Tailscale or home folder, and the tests pass where there are none.

walk.mp4 is an excerpt of Intel's open sample videos (github.com/intel-iot-devkit/sample-videos); dachshund.jpg is cut
out of "Animals 002.jpg" by Albert Jankowski on Wikimedia Commons (public domain).
"""
import atexit
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
sys.path.insert(0, str(CODE / 'src'))

import util                         # noqa: E402

W, H, FPS = 1280, 720, 10


# --- the laptop -----------------------------------------------------------------------------------------------------

ME, HOST = 'him@example.com', 'laptop.example.ts.net'
PHONE = '100.64.0.7'

PROGRAMS = {
    # logind, and a desktop that obeys and tells it (or not, if there is a file "silent")
    'loginctl': r'''case "$1" in
    show-session) [ -e "$STAGE/locked" ] || exit 1
        printf 'Id=2\nActive=%s\nLockedHint=%s\n' "$(cat "$STAGE/active")" "$(cat "$STAGE/locked")" ;;
    lock-session) [ -e "$STAGE/silent" ] || echo yes > "$STAGE/locked" ;;
esac''',
    # his phone answers by the way that stands in the file "phone", or not at all
    'tailscale': f'''case "$1" in
    status) echo '{json.dumps({
        "User": {"7": {"LoginName": ME}}, "Self": {"UserID": 7, "DNSName": f"{HOST}."},
        "Peer": {"key": {"UserID": 7, "DNSName": "phone.example.ts.net.", "OS": "iOS", "Online": True,
                         "TailscaleIPs": [PHONE, "fd7a:115c:a1e0::7"]}}})}' ;;
    ping) [ ! -s "$STAGE/phone" ] || echo "pong from phone ({PHONE}) via $(cat "$STAGE/phone") in 22ms" ;;
esac''',
    'ip': r'''case "$*" in
    "-j route get 192.168.1.23" | "-j route get 2001:db8::5") echo '[{"dst":"x","dev":"wlan0","flags":[]}]' ;;
    "-j route get 10.9.9.9") echo '[{"dst":"x","dev":"wg0","flags":[]}]' ;;
    "-j route get 10.8.8.8") echo '[{"dst":"x","dev":"wwan0","flags":[]}]' ;;
    "-j route get 172.17.0.5") echo '[{"dst":"x","dev":"docker0","flags":[]}]' ;;
    "-j route get 203.0.113.9") echo '[{"dst":"x","via":{"family":"inet6","host":"fe80::1"},"dev":"wlan0"}]' ;;
    "-j route get "*) echo '[{"dst":"x","gateway":"192.168.1.1","dev":"wlan0","flags":[]}]' ;;
    "-j route show default") echo '[{"dst":"default","dev":"wg0"},
                                    {"dst":"default","gateway":"192.168.1.1","dev":"wlan0"}]' ;;
    "-j neigh show 192.168.1.1 dev wlan0") echo '[{"dst":"192.168.1.1","lladdr":"02:00:00:00:00:01"}]' ;;
    *) exit 2 ;;
esac''',
    'espeak-ng': 'while [ "$1" != -w ]; do shift; done; cat > "$2"',        # the "sound" is the text
    'systemd-run': 'exit 1', 'sudo': 'exit 1',
    'notify-send': '', 'systemctl': '', 'pactl': '', 'pw-play': '', 'paplay': '', 'aplay': '',
}
# where the real one doesn't work: it only waits, like that one, until its pipe closes
INHIBIT = '''while [ "${1#--}" != "$1" ]; do shift; done
"$@"'''


def program(path, script=''):
    """A small program that writes down how it was called, and then does what the script says."""
    path.write_text(f'#!/bin/sh\necho "{path.name} $*" >> "$STAGE/calls"\n{script}\n')
    path.chmod(0o755)


class Laptop:
    """What the program finds on the laptop: its lock screen, its home folder, and which programs were called."""

    def __init__(self, folder):
        self.folder, self.home = folder, folder / 'home'
        self.link = folder / 'systemd/units/invocation:systemd-logind.service'
        for d in (self.home, self.link.parent, folder / 'run'):
            d.mkdir(parents=True, mode=0o700)
        for card, kind, real in (('wlan0', 1, 1), ('wwan0', 65534, 1), ('wg0', 65534, 0), ('docker0', 1, 0)):
            (folder / 'net' / card / 'device' if real else folder / 'net' / card).mkdir(parents=True)
            (folder / 'net' / card / 'type').write_text(f'{kind}\n')
        (folder / 'active').write_text('yes')
        self.lock()
        self.start_logind()
        self.env = {**os.environ, 'STAGE': str(folder), 'HOME': str(self.home),
                    'XDG_CONFIG_HOME': str(self.home / '.config'), 'XDG_CACHE_HOME': str(self.home / '.cache'),
                    'XDG_RUNTIME_DIR': str(folder / 'run'),
                    'WACHHUND_SYSTEMD': str(folder / 'systemd'), 'WACHHUND_NET': str(folder / 'net')}

    def lock(self, closed=True):
        (self.folder / 'locked').write_text('yes' if closed else 'no')

    def start_logind(self):
        """systemd gives every run of a service a new number."""
        self.link.unlink(missing_ok=True)
        self.link.symlink_to(os.urandom(16).hex())

    def calls(self, start=''):
        file = self.folder / 'calls'
        return [line for line in (file.read_text().splitlines() if file.exists() else []) if line.startswith(start)]


def set_up():
    props = Path(tempfile.mkdtemp(prefix='wachhund-test-stage-'))
    atexit.register(shutil.rmtree, props, ignore_errors=True)
    (props / 'bin').mkdir()
    for name, script in PROGRAMS.items():
        program(props / 'bin' / name, script)
    blocker = ['systemd-inhibit', '--what=sleep:handle-lid-switch', '--who=Wachhund', '--mode=block', 'true']
    if not shutil.which(blocker[0]) or subprocess.run(blocker, capture_output=True).returncode:
        program(props / 'bin' / blocker[0], INHIBIT)
    os.environ.update(Laptop(props / 'laptop').env, PATH=f"{props / 'bin'}:{os.environ['PATH']}",
                      PULSE_SERVER='/nowhere', PIPEWIRE_REMOTE='/nowhere', ALSA_CONFIG_PATH='/dev/null')
    return props


PROPS = set_up()


class Case(unittest.TestCase):
    """A laptop of its own for every test; self.has(...) = only these programs are installed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='wachhund-test-')
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.laptop = Laptop(self.dir / 'laptop')
        self.set(mock.patch.dict(os.environ, self.laptop.env))
        self.set(mock.patch.object(util, 'SYSTEMD', self.laptop.folder / 'systemd'))

    def set(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def has(self, **programs):
        """Only these are installed: name=script."""
        folder = Path(tempfile.mkdtemp(dir=self.dir))
        for name, script in programs.items():
            program(folder / name.replace('_', '-'), script)
        os.environ['PATH'] = str(folder)


def clone(folder):
    """The code in another folder, like a fresh clone. The packages and the model are links to ours."""
    shutil.copytree(CODE, folder, ignore=shutil.ignore_patterns('.*', 'models', 'recordings', 'state', 'tests',
                                                                '__pycache__', 'proton-drive'))
    for name in ('.venv', 'models'):
        (folder / name).symlink_to(CODE / name)
    return folder


# --- the scenes -----------------------------------------------------------------------------------------------------

def walk():
    """The sample: an empty room for 6 seconds, then someone walks through it."""
    cap, out = cv2.VideoCapture(str(HERE / 'walk.mp4')), []
    while (got := cap.read())[0]:
        out.append(cv2.resize(got[1], (W, H)))
    return out


GRAIN = [np.random.default_rng(k).normal(0, 2, (H, W, 3)).astype(np.int16) for k in range(8)]


def grain(img, k):
    """Sensor noise."""
    return np.clip(img + GRAIN[k % 8], 0, 255).astype(np.uint8)


def dim(img, factor):
    return (img * factor).astype(np.uint8)


def scenes(folder):
    """Writes the scenes as videos; returns ({name: path}, a picture with a person in it)."""
    frames = walk()
    room, someone = frames[5], frames[60:185]
    dog = cv2.imread(str(HERE / 'dachshund.jpg'))
    person = frames[90][:, 300:900]

    def still(seconds, img=room):
        return [img] * int(seconds * FPS)

    def with_dog(k):
        img, x = room.copy(), 200 + 9 * k
        img[H - dog.shape[0] - 10:H - 10, x:x + dog.shape[1]] = dog
        return img

    def coat():
        """A person-like thing that is there from the start and never moves; something else moves beside it."""
        base = frames[90]
        ball = []
        for k in range(60):
            img = base.copy()
            cv2.circle(img, (60 + 4 * k, 80), 40, (30, 30, 200), -1)
            ball.append(img)
        return [base] * 120 + ball + [base] * 200

    def ball(k):
        """Something small that never stops moving: a curtain, a pet, a television."""
        img = room.copy()
        cv2.circle(img, (80 + 6 * (k % 40), 90), 45, (30, 30, 200), -1)
        return img

    parts = {
        'visits': still(8) + someone + [ball(k) for k in range(700)] + someone + still(20),
        'burglar': still(9) + someone + still(30),
        'quiet': [dim(room, 1 - 0.35 * np.sin(np.pi * k / 300)) for k in range(300)],       # clouds before the sun
        'dog': still(9) + [with_dog(k) for k in range(70)] + still(30),
        'coat': coat(),
        'dark': still(9) + [dim(room, 0.05)] * 80 + [dim(f, 0.09) for f in someone[:50]] + someone[50:] + still(30),
        'dusk': [dim(room, 0.35)] * 60 + [dim(room, 0.35 - 0.3 * k / 160) for k in range(160)]
                + [dim(room, 0.05)] * 300,
    }
    out = {}
    for name, imgs in parts.items():
        path = folder / f'{name}.mkv'
        v = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), FPS, (W, H))
        for k, img in enumerate(imgs):
            v.write(grain(img, 3 * k + k // 8))
        v.release()
        out[name] = path
    return out, person


def form(headers, body):
    """The fields and files of a request, whichever way they were encoded."""
    kind = headers.get('Content-Type', '')
    if 'json' in kind:
        return json.loads(body or b'{}'), {}
    if 'multipart' not in kind:
        return dict(urllib.parse.parse_qsl(body.decode())), {}
    fields, files = {}, {}
    for part in body.split(b'--' + kind.split('boundary=')[1].encode())[1:-1]:
        head, _, data = part.strip(b'\r\n').partition(b'\r\n\r\n')
        name = re.search(rb'name="([^"]+)"', head)[1].decode()
        (files if b'filename=' in head else fields)[name] = data if b'filename=' in head else data.decode()
    return fields, files


class World(http.server.ThreadingHTTPServer):
    """Telegram and ntfy in one: remembers everything that arrives, and can be switched off."""
    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), Hand)
        self.url = f'http://127.0.0.1:{self.server_port}'
        self.bots = {'TEST:TOKEN': 'rehearsal_bot'}         # token: name
        self.sent, self.ntfy, self.inbox = [], [], []       # (time, method, fields, files); (time, verb, path, headers)
        self.down, self.refuse, self.choke, self.number = False, None, None, 100
        self.stale = None                                   # a connection idle for so many seconds is dead
        self.telegram_down = False                          # ... while ntfy still answers
        self.batch = 0                                      # ntfy: see rang()
        self.left = None                                    # ntfy: (messages left today, seconds until tomorrow)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def say(self, text, chat=42, sender=None, age=0, press=False, name='Ada'):
        """He (or a stranger) writes to the bot, or presses a button."""
        self.number += 1
        who = {'id': sender or chat, 'first_name': name}
        msg = {'message_id': self.number, 'date': int(time.time()) - age, 'from': who, 'text': text,
               'chat': {'id': chat, 'type': 'private' if chat > 0 else 'group'}}
        self.inbox.append({'update_id': self.number, 'callback_query': {'id': 'x', 'from': who, 'message': msg,
                                                                        'data': text}}
                          if press else {'update_id': self.number, 'message': msg})

    def rang(self, at=None):
        """What ntfy has sent to the phone by then: (when, words, headers). What still waits there is dropped when a
        DELETE or another one with its name comes. But the real server writes in batches: too soon, neither helps."""
        rings = []
        for now, verb, path, headers, text in list(self.ntfy):
            topic, _, name = path[1:].partition('/')
            rings = [r for r in rings if not (name and r[3] == name and r[0] > now and now - r[4] >= self.batch)]
            if verb == 'POST' and not topic.endswith('-seen'):
                rings.append((now + int(headers.get('In', '0s')[:-1]), text, headers, name, now))
        return sorted((r[:3] for r in rings if r[0] <= (at or time.time())), key=lambda r: r[0])

    def to_come(self):
        """How many rings lie at ntfy for the next minutes. The outage alarm is later, and not among them."""
        now = time.time()
        return sum(at > now for at, *_ in self.rang(now + 700))

    def press(self, ring):
        """He presses the button under a ring in the ntfy app, which then sends what the button says."""
        kind, _, url = (part.strip() for part in ring[2]['Actions'].split(',')[:3])
        assert kind == 'http', kind
        urllib.request.urlopen(url, data=b'').close()

    def wait(self, test, seconds, what=''):
        """The first message that passes the test."""
        end = time.time() + seconds
        while time.time() < end:
            for m in list(self.sent):
                if test(m):
                    return m
            time.sleep(0.05)
        raise AssertionError(f'did not arrive within {seconds} s: {what}\ngot: {self.texts()}')

    def texts(self):
        return [(m[1], (m[2].get('text') or m[2].get('caption') or '')[:90], m[2].get('disable_notification'))
                for m in self.sent]


class Hand(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    used = None                                             # when this connection was last of use

    def log_message(self, *args):
        pass

    def answer(self, code, data, **headers):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        try:
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k.replace('_', '-'), str(v))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True                # the program was stopped while it waited
        self.used = time.time()

    def handle_any(self):
        world, now = self.server, time.time()
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if world.down or (world.stale and self.used and now - self.used > world.stale):
            self.close_connection = True
            return self.connection.close()
        path = urllib.parse.urlsplit(self.path)
        if not (bot := re.fullmatch(r'/bot([^/]+)/(\w+)', path.path)):
            return self.ntfy(world, now, path, body.decode())
        if world.telegram_down:
            self.close_connection = True
            return self.connection.close()
        token, method = bot.groups()
        if token not in world.bots:
            return self.answer(401, {'ok': False, 'error_code': 401, 'description': 'Unauthorized'})
        if method == 'getMe':
            return self.answer(200, {'ok': True, 'result': {'id': 1, 'is_bot': True, 'username': world.bots[token]}})
        fields, files = form(self.headers, body)
        if method == 'getUpdates':
            asked = fields or dict(urllib.parse.parse_qsl(path.query))
            after, end = int(asked['offset']), time.time() + min(5, int(asked['timeout']))
            while world.inbox and world.inbox[0]['update_id'] < after:
                del world.inbox[0]                      # confirmed: Telegram forgets them, too
            while not (new := list(world.inbox)) and time.time() < end and not world.down:
                time.sleep(0.05)
            return self.answer(200, {'ok': True, 'result': new})
        if world.choke and world.choke in (fields.get('caption') or ''):
            return self.answer(502, {})                 # this one message breaks something at Telegram's end
        if world.refuse == method:
            return self.answer(400, {'ok': False, 'description': 'Bad Request: rehearsal'})
        world.sent.append((now, method, fields, files))
        self.answer(200, {'ok': True, 'result': {}})

    def ntfy(self, world, now, path, text):
        if path.path.endswith('/json'):                     # what came into a channel since then
            since = int(dict(urllib.parse.parse_qsl(path.query))['since'])
            return self.answer(200, b''.join(b'{"event": "message"}\n' for t, _, where, *_ in world.ntfy
                                             if where == path.path[:-5] and int(t) >= since))
        if 0 < int(self.headers.get('In', '0s')[:-1]) < 10:
            return self.answer(400, {'code': 40004, 'error': 'invalid delay parameter: too small'})
        limit = {}
        if world.left:                                      # a DELETE counts, too
            left, until = world.left
            if not left:
                return self.answer(429, {'code': 42908, 'error': 'limit reached'}, Retry_After=until)
            world.left = left - 1, until
            limit['RateLimit'] = f'"requests";r=50;t=5, "messages";r={left - 1};t={until}'
        world.ntfy.append((now, self.command, path.path, dict(self.headers), text))
        self.answer(200, {'id': 'x', 'time': int(now), 'event': 'message'}, **limit)

    do_GET = do_POST = do_DELETE = do_PUT = handle_any


PROTON = '''#!/usr/bin/env python3
"""Stands in for Proton's tool: the "cloud" is a folder."""
import json, pathlib, shutil, sys
cloud = pathlib.Path(__file__).with_name('cloud')
args = [a for a in sys.argv[2:] if a != '--json']
if (cloud.parent / 'signed-out').exists():
    sys.exit('You need to login first')
real = lambda p: cloud / p.removeprefix('/my-files').lstrip('/')
if args[0] == 'list':
    if not real(args[1]).is_dir():
        sys.exit('Node not found')
    print(json.dumps([{'name': p.name} for p in real(args[1]).iterdir()]))
elif args[0] == 'create-folder':
    (real(args[1]) / args[2]).mkdir()
elif args[0] == 'upload':
    shutil.copy(args[-2], real(args[-1]))
elif args[0] == 'trash':
    p = real(args[1]); p.rename(cloud.parent / 'trash' / p.name)
'''
