"""The stage for the rehearsals: scenes made from a public sample video, and stand-ins for Telegram, ntfy and Proton.

walk.mp4 is an excerpt of Intel's open sample videos (github.com/intel-iot-devkit/sample-videos); dog.jpg is the
sample picture of the Darknet project.
"""
import http.server
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
W, H, FPS = 1280, 720, 10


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
    dog = cv2.imread(str(HERE / 'dog.jpg'))[215:545, 125:320]
    dog = cv2.resize(dog, None, fx=0.9, fy=0.9)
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
        self.sent, self.ntfy, self.inbox = [], [], []       # (time, method, fields, files); (time, verb, path, headers)
        self.down, self.refuse, self.choke, self.number = False, None, None, 100
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def say(self, text, chat=42, sender=None, age=0, press=False):
        """He (or a stranger) writes to the bot, or presses a button."""
        self.number += 1
        who = {'id': sender or chat}
        msg = {'message_id': self.number, 'date': int(time.time()) - age, 'chat': {'id': chat}, 'from': who,
               'text': text}
        self.inbox.append({'update_id': self.number, 'callback_query': {'id': 'x', 'from': who, 'message': msg,
                                                                        'data': text}}
                          if press else {'update_id': self.number, 'message': msg})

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

    def log_message(self, *args):
        pass

    def answer(self, code, data):
        body = json.dumps(data).encode()
        try:
            self.send_response(code)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True                # the program was stopped while it waited

    def handle_any(self):
        world, now = self.server, time.time()
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if world.down:
            self.close_connection = True
            return self.connection.close()
        path = urllib.parse.urlsplit(self.path)
        if not path.path.startswith('/botTEST:TOKEN/'):
            world.ntfy.append((now, self.command, path.path, dict(self.headers), body.decode()))
            return self.answer(200, {})
        method = path.path.rsplit('/', 1)[1]
        if method == 'getUpdates':
            after, end = int(dict(urllib.parse.parse_qsl(path.query))['offset']), time.time() + 5
            while time.time() < end and not world.down:
                if new := [u for u in world.inbox if u['update_id'] >= after]:
                    return self.answer(200, {'ok': True, 'result': new})
                time.sleep(0.05)
            return self.answer(200, {'ok': True, 'result': []})
        fields, files = form(self.headers, body)
        if world.choke and world.choke in (fields.get('caption') or ''):
            return self.answer(502, {})                 # this one message breaks something at Telegram's end
        if world.refuse == method:
            return self.answer(400, {'ok': False, 'description': 'Bad Request: rehearsal'})
        world.sent.append((now, method, fields, files))
        self.answer(200, {'ok': True, 'result': {}})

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
