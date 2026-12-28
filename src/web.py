"""The live page, for his own devices only, and the socket the `wachhund` command talks to.

The page listens on this laptop only; Tailscale brings it to his phone (never to the internet, never to the Wi-Fi).
A request must have come through Tailscale as him, and orders need a header that other websites can't send.
"""
import http.server
import json
import os
import queue
import re
import socketserver
import urllib.parse
from pathlib import Path

import cv2
import numpy as np

from bot import Order
from util import short

MEDIA = re.compile(r'\d{4}-\d\d-\d\d/\d{6}(-\d+)?(-alarm)?\.(mp4|jpg)')
ORDERS = {'arm', 'disarm', 'look', 'siren', 'quiet', 'warn', 'mute', 'status', 'events', 'backup', 'ring', 'auto',
          'coming'}
BY_TELEGRAM = {'photo', 'clip', 'phone'}         # their answer is more than a line of text
TYPES = {'mp4': 'video/mp4', 'jpg': 'image/jpeg'}


class Handler(http.server.BaseHTTPRequestHandler):
    # HTTP/1.0 on purpose: one request per connection, so nothing can hide a second one behind the first
    server_version, sys_version = 'Wachhund', ''
    timeout = 60

    def address_string(self):
        return 'local'

    def log_message(self, *args):
        pass

    def allowed(self):
        if self.server.local:           # the socket file: only this user can open it
            return True
        app = self.server.app
        return (self.headers.get('Host') == app.web_host
                and app.owner and self.headers.get('Tailscale-User-Login') == app.owner)

    def answer(self, code, body=b'', kind='text/plain; charset=utf-8', **headers):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        for k, v in headers.items():
            self.send_header(k.replace('_', '-'), v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return self.answer(403, b'no')
        url = urllib.parse.urlsplit(self.path)
        app = self.server.app
        if url.path == '/':
            if not self.server.local:                   # he looks, so the loud alarm may end
                app.orders.put(Order('', data=app.reacted))
            return self.answer(200, Path(__file__).with_name('page.html').read_bytes(), 'text/html; charset=utf-8',
                               Content_Security_Policy="default-src 'none'; img-src 'self' blob:; media-src 'self'; "
                                                       "connect-src 'self'; style-src 'unsafe-inline'; "
                                                       "script-src 'unsafe-inline'; frame-ancestors 'none'")
        if self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
            return self.answer(403, b'no')              # another website must not even learn whether the camera is on
        if url.path == '/icon.svg':
            return self.answer(200, Path(__file__).with_name('icon.svg').read_bytes(), 'image/svg+xml')
        if url.path == '/state':
            return self.answer(200, json.dumps(app.state()).encode(), 'application/json')
        if url.path == '/now.jpg':
            return self.picture(app, 'small' in url.query)
        if url.path.startswith('/media/') and MEDIA.fullmatch(name := url.path[7:]):
            return self.media(app.recordings / name)
        self.answer(404, b'nothing here')

    do_HEAD = do_GET

    def picture(self, app, small):
        frame = app.viewed()
        if not frame:
            return self.answer(503, b'camera off')
        jpeg = frame.jpeg
        if small:                       # a quarter of the pixels: quick on a mobile connection
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
            if img is not None:
                jpeg = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 72])[1].tobytes()
        self.answer(200, jpeg, 'image/jpeg', X_Taken=f'{frame.wall:.1f}')

    def media(self, file):
        """A clip or photo; phones ask for videos in pieces (Range)."""
        try:
            size = file.stat().st_size
            with open(file, 'rb') as f:
                kind, span = TYPES[file.suffix[1:]], re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))
                if not span or span[0] == 'bytes=-':
                    return self.answer(200, f.read(), kind, Accept_Ranges='bytes')
                first = int(span[1]) if span[1] else max(0, size - int(span[2]))
                last = min(int(span[2]), size - 1) if span[1] and span[2] else size - 1
                if first > last:
                    return self.answer(416, b'', kind, Content_Range=f'bytes */{size}')
                f.seek(first)
                self.answer(206, f.read(last - first + 1), kind, Accept_Ranges='bytes',
                            Content_Range=f'bytes {first}-{last}/{size}')
        except OSError:
            self.answer(404, b'gone')

    def do_POST(self):
        size = min(int(self.headers.get('Content-Length') or 0), 1000)
        arg = self.rfile.read(size).decode('utf-8', 'replace').strip()
        name = self.path.lstrip('/')
        if not self.allowed() or self.headers.get('X-Wachhund') != '1':
            return self.answer(403, b'no')
        by = 'the laptop' if self.server.local else 'the live page'
        if name in BY_TELEGRAM:
            self.server.app.orders.put(Order(name, arg, self.server.app.bot.send, by=by))
            return self.answer(200, b'It comes on Telegram.')
        if name not in ORDERS:
            return self.answer(404, b'no such order')
        back = queue.Queue()
        device = None if self.server.local else self.headers.get('X-Forwarded-For')     # Tailscale's proxy sets it
        self.server.app.orders.put(Order(name, arg, lambda text, **more: back.put(text), device, by))
        try:
            self.answer(200, back.get(timeout=15).encode())
        except queue.Empty:
            self.answer(504, b'no answer')


class Local(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads, local = True, True


class Page(http.server.ThreadingHTTPServer):
    daemon_threads, local = True, False


def control(app, file):
    """The socket for the `wachhund` command."""
    file.unlink(missing_ok=True)
    old = os.umask(0o177)
    try:
        server = Local(short(file), Handler)
    finally:
        os.umask(old)
    server.app = app
    return server


def page(app, port):
    server = Page(('127.0.0.1', port), Handler)
    server.app = app
    return server
