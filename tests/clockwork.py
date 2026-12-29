"""Hours in seconds: the real program with a clock that can be turned, a painted room, and recorders around it.
No camera, no lock, no sound, no network."""
import collections
import shutil
import tempfile
import time as real
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import stage  # noqa: F401  (first: it keeps the real laptop out)
import camera
import detect
import home as signs
import util
import wachhund
from bot import Order
from camera import Frame

CONFIG = ((stage.CODE / 'config.toml').read_text(encoding='utf-8')
          + '\n[test]\ncredentials = "{home}/telegram.env"\ntelegram = "http://127.0.0.1:9"\nntfy = "http://127.0.0.1:9"\n')
W, H = 1280, 720


class Clock:
    """Stands in for the module `time` inside wachhund.py."""

    def __init__(self, start):
        self.t = 1000.0
        self.shift = real.mktime(real.strptime(start, '%Y-%m-%d %H:%M')) - self.t

    def monotonic(self):
        return self.t

    def time(self):
        return self.shift + self.t

    def sleep(self, seconds):
        self.t += seconds

    def localtime(self, t=None):
        return real.localtime(self.time() if t is None else t)

    def strftime(self, form, t=None):
        return real.strftime(form, t or self.localtime())


class Cam:
    def __init__(self, clock):
        self.clock, self.ring, self.errors = clock, collections.deque(maxlen=135), []
        self.wanted, self.wanted_at, self.seq, self.restarts = False, 0.0, 0, 0

    def on(self):
        if not self.wanted:
            self.wanted, self.wanted_at = True, self.clock.t
            self.ring.clear()

    def off(self):
        self.wanted = False
        self.ring.clear()

    def last(self):
        return self.ring[-1] if self.ring else None

    def frames(self, after=0, timeout=0.0):
        return [f for f in self.ring if f.seq > after]

    def silent_for(self):
        return self.clock.t - (self.ring[-1].t if self.ring else self.wanted_at) if self.wanted else 0.0

    def users(self):
        return []

    def restart(self):
        self.restarts += 1

    def push(self, jpeg):
        self.seq += 1
        self.ring.append(Frame(self.seq, self.clock.t, self.clock.time(), jpeg))


class Clip:
    """Like camera.Clip, but ready at once."""

    def __init__(self, folder, first, fps, done):
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f'{first.seq:06}.mp4'
        self.path.write_bytes(b'x' * 1000)
        self.step, self.done, self.due, self.count = 1 / fps, done, first.t, 0
        self.error, self.start_wall = '', first.wall

    @property
    def seconds(self):
        return self.count * self.step

    def gap(self, frame):
        return frame.t - self.due

    def add(self, frame):
        while self.due <= frame.t + 1e-6:
            self.due += self.step
            self.count += 1

    def finish(self):
        self.done(self)

    def join(self, timeout=None):
        pass


class Chat:
    """Stands in for the bot: remembers what was said, and when."""

    def __init__(self, clock):
        self.clock, self.said, self.lost_at, self.buttons = clock, [], None, []

    def send(self, text, loud=False, buttons=None, **more):
        self.said.append((self.clock.t - 1000, text, loud, more.get('photo')))
        self.buttons.append([order for row in buttons or [] for _, order in row])

    def waiting(self, *lanes):
        return 0

    def held(self):
        return set()

    def well(self):
        return True


class Awake:
    held = True

    def hold(self, on):
        pass


def ask(him, question, then):
    """Him.ask without a thread."""
    answer = question()
    him.app.orders.put(Order('', data=lambda: then(answer)))


def structure(seed):
    """A painted view with light and dark places, always the same for a seed."""
    small = np.random.default_rng(seed).integers(40, 215, (9, 16, 3), dtype=np.uint8)
    return cv2.resize(small, (W, H), interpolation=cv2.INTER_CUBIC)


NOISE = [np.random.default_rng(k).normal(0, 2, (H, W, 1)) for k in range(6)]
ROOM, WALL = structure(3), structure(8)


def beam(x, y, reach):
    """Light on one part of the view, soft at its edges: for run(light=...)."""
    down, right = np.mgrid[0:H, 0:W].astype(np.float32)
    return np.exp(-(((right / W - x) / reach) ** 2 + ((down / H - y) / reach / 1.4) ** 2))[..., None]


WINDOW = beam(0.7, 0.4, 0.4)


class House:
    """h = House('2026-12-28 08:00'); h.order('arm', 'now'); h.run(30); h.chat.said"""

    def __init__(self, start='2026-12-28 08:00', home=None):
        self.home = Path(home or tempfile.mkdtemp(prefix='wachhund-test-'))
        (self.home / 'telegram.env').write_text('TELEGRAM_TOKEN=TEST:TOKEN\nTELEGRAM_CHAT=42\n')
        (self.home / 'config.toml').write_text(CONFIG.replace('{home}', str(self.home)))
        self.clock, self.seen, self.n, self.person, self.score = Clock(start), 0, 0, None, 0.95
        self.lock, self.power, self.disk_password, self.ordered = ('Hyprland a', True), (True, 80), True, 0
        self.phone, self.phones, self.router, self.looks = '', {}, 'his router', []     # phone: 'here', 'out' or ''
        self.patches = [mock.patch.object(wachhund, 'time', self.clock), mock.patch.object(camera, 'Clip', Clip),
                        mock.patch.object(wachhund, 'tailscale', lambda: (None, 'unknown')),
                        mock.patch.object(signs, 'time', self.clock), mock.patch.object(signs.Him, 'ask', ask),
                        mock.patch.multiple(signs, look=self.look, router=lambda: self.router,
                                            phones=lambda: self.phones),
                        mock.patch.object(detect, 'Detector', lambda: self.detect),
                        mock.patch.multiple(util, power=lambda: self.power, lid_closed=lambda: False,
                                            locked=lambda: self.lock, lock_screen=lambda: None,
                                            lock_session=self.order_lock, tell_systemd=lambda t: None,
                                            disk_password=lambda: self.disk_password)]
        for p in self.patches:
            p.start()
        self.w, self.ram = wachhund.Wachhund(self.home), util.ram(self.home)
        self.w.cam, self.w.bot, self.w.awake = Cam(self.clock), Chat(self.clock), Awake()
        self.chat, self.view = self.w.bot, ROOM

    def order_lock(self):
        self.ordered += 1

    def look(self, address, tries):
        self.looks.append(self.clock.t)
        return self.phone

    def close(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.ram, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def detect(self, img, floor=0.35):
        return [detect.Hit('person', self.score, self.person)] if self.person else []

    def picture(self, light=1.0, ball=False):
        """The view as a JPEG, with new noise each time; a person or a small moving ball in it."""
        self.n += 1
        img = self.view.copy()
        if ball:
            cv2.circle(img, (90 + 12 * (self.n % 60), 90), 60, (0, 0, 255), -1)
        if self.person:
            x1, y1, x2, y2 = (int(v * s) for v, s in zip(self.person, (W, H, W, H), strict=True))
            img[y1:y2, x1 + self.n % 2 * 25:x2 + self.n % 2 * 25] = (20, 20, 20)
        img = np.clip(img * light + NOISE[self.n % 6], 0, 255).astype(np.uint8)
        return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()

    def order(self, name, arg=''):
        self.w.orders.put(Order(name, arg, self.chat.send))

    def flash(self, light, power=0.5, seconds=4, where=WINDOW, fades=5):
        """Fireworks outside: for a moment light falls in through a window, then it is as dark as before."""
        for k in range(8 * seconds):
            self.run(0.125, light=light + power * np.exp(-k / fades) * where)

    def run(self, seconds, jpeg=None, light=1.0, ball=False, camera=True):
        """Turn the loop of the program for so long. jpeg = always this picture; camera = False: none at all."""
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.clock.t += 0.125
            w = self.w
            if w.mode == 'armed':
                w.cam.on()
                if camera:
                    w.cam.push(jpeg or self.picture(light, ball))
                if frames := w.cam.frames(self.seen):
                    self.seen = frames[-1].seq
                    w.see(frames)
            else:
                w.cam.off()
            while w.take():
                pass
            w.second()

    def heard(self, words):
        """(seconds, rings?) of every message with these words."""
        return [(t, loud) for t, text, loud, _ in self.chat.said if words in text]

    def rang(self):
        """What the loud alarm got to do since the last call: (words, again?), or None for “he has reacted”."""
        got = []
        while not self.w.loud.mail.empty():
            got.append(self.w.loud.mail.get())
        return got

    def texts(self):
        return [(t, text.split('\n')[0][:80], loud) for t, text, loud, _ in self.chat.said]
