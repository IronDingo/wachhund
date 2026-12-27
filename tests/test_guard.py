"""Rehearsals: the real program against staged scenes, with stand-ins for Telegram, ntfy and Proton.

  .venv/bin/python -m unittest discover -s tests -v        (about five minutes; no camera, nothing leaves the laptop)
"""
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
sys.path[:0] = [str(CODE), str(HERE)]

import cv2                          # noqa: E402
import numpy as np                  # noqa: E402

import stage                        # noqa: E402
from detect import Detector         # noqa: E402

CONFIG = '''
[camera]
device = "/dev/null"
width = 1280
height = 720
fps = 15
test_video = "{video}"
[arming]
delay_seconds = {delay}
lock_screen = false
unlock_disarms = true
[alerts]
person_score = 0.6
clip_seconds = 8
clips_per_event = 6
quiet_every_minutes = 10
daily_photo_hour = 12
[storage]
max_gb = 1.0
keep_days = 30
min_free_gb = 1.0
[backup]
folder = "Wachhund"
keep_days = 30
[page]
port = {port}
[test]
credentials = "{home}/telegram.env"
telegram = "{url}"
ntfy = "{url}"
proton = "{home}/proton"
'''


def setUpModule():
    global SCENES, PERSON, STORE, DETECT
    STORE = tempfile.TemporaryDirectory(prefix='wachhund-test-')
    SCENES, PERSON = stage.scenes(Path(STORE.name))
    DETECT = Detector()


def tearDownModule():
    STORE.cleanup()


def shows(jpeg, label='person'):
    """Does a sent picture really show one?"""
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), 1)
    return any(h.label == label for h in DETECT(img, 0.6))


class Guard:
    """The program, running in a folder of its own."""

    def __init__(self, scene, delay=0, proton=True):
        self.dir = tempfile.TemporaryDirectory(prefix='wachhund-test-')
        self.home, self.world = Path(self.dir.name), stage.World()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        (self.home / 'telegram.env').write_text('TELEGRAM_TOKEN=TEST:TOKEN\nTELEGRAM_CHAT=42\n')
        (self.home / 'config.toml').write_text(CONFIG.format(video=SCENES[scene], delay=delay, port=port,
                                                             home=self.home, url=self.world.url))
        (self.home / 'proton').write_text(stage.PROTON)
        (self.home / 'proton').chmod(0o755)
        for d in ('cloud', 'trash', 'state'):
            (self.home / d).mkdir()
        if proton:
            (self.home / 'state/proton-on').touch()
        self.log = open(self.home / 'log', 'a+')
        self.proc = None

    def __enter__(self):
        self.start()
        return self

    def start(self):
        self.proc = subprocess.Popen([sys.executable, str(CODE / 'wachhund.py'), 'run'], stderr=self.log,
                                     env={**os.environ, 'WACHHUND_HOME': str(self.home)})
        end = time.time() + 20
        while 'ready' not in self.said() and time.time() < end:
            time.sleep(0.1)

    def said(self):
        return (self.home / 'log').read_text()

    def ask(self, *words):
        return subprocess.run([sys.executable, str(CODE / 'wachhund.py'), *words], capture_output=True, text=True,
                              env={**os.environ, 'WACHHUND_HOME': str(self.home)}).stdout.strip()

    def cameras(self):
        return subprocess.run(['pgrep', '-c', '-P', str(self.proc.pid), 'ffmpeg'], capture_output=True,
                              text=True).stdout.strip()

    def __exit__(self, kind, *_):
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise
        finally:
            if kind:
                print(self.said()[-3000:])
            self.log.close()
            self.world.shutdown()
            self.world.server_close()
            self.dir.cleanup()


def text(m):
    return m[2].get('text') or m[2].get('caption') or ''


def rings(m):
    return m[2].get('disable_notification') == 'false'


class Rehearsal(unittest.TestCase):

    def test_burglar(self):
        """Someone walks in: a ringing photo within seconds, then clips, both also in the backup, and one alarm only."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            armed = g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
            self.assertFalse(shows(armed[3]['photo']))
            alarm = g.world.wait(lambda m: 'Person' in text(m), 20, 'the alarm')
            self.assertTrue(rings(alarm))
            self.assertTrue(shows(alarm[3]['photo']), 'the alarm photo shows no person')
            self.assertIn('Disarm', alarm[2]['reply_markup'])
            clip = g.world.wait(lambda m: m[1] == 'sendVideo', 20, 'the first clip')
            self.assertLess(clip[0] - alarm[0], 14, 'the first clip took too long to leave the flat')
            file = g.home / 'clip.mp4'
            file.write_bytes(clip[3]['video'])
            cap, seen, n = cv2.VideoCapture(str(file)), 0, 0
            while (got := cap.read())[0]:
                n += 1
                if n % 15 == 1:
                    seen += any(h.label == 'person' for h in DETECT(got[1], 0.6))
            self.assertGreater(n / 15, 7)
            self.assertGreater(seen, 1, 'the clip shows no person')
            time.sleep(16)
            self.assertEqual(sum(rings(m) and 'Person' in text(m) for m in g.world.sent), 1)
            g.world.say('disarm', press=True)
            off = g.world.wait(lambda m: 'Disarmed' in text(m), 5, 'the answer to Disarm')
            self.assertIn('person', text(off))
            time.sleep(1.5)
            self.assertEqual(g.cameras(), '0', 'the camera is still open after disarming')
            cloud = {p.name for p in (g.home / 'cloud').rglob('*.*')}
            local = {p.name for p in (g.home / 'recordings').rglob('*.*')}
            self.assertTrue(any(n.endswith('.mp4') for n in cloud) and any(n.endswith('-alarm.jpg') for n in cloud))
            self.assertLessEqual(cloud, local)
            sums = next((g.home / 'recordings').rglob('SHA256SUMS'))
            self.assertEqual(subprocess.run(['sha256sum', '-c', '--quiet', sums.name], cwd=sums.parent).returncode, 0)

    def test_no_false_alarms(self):
        """Clouds, a coat on a hook with something moving beside it, and a dog: nothing may ring."""
        for scene in ('quiet', 'coat', 'dog'):
            with self.subTest(scene), Guard(scene) as g:
                g.world.say('/arm now')
                g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
                if scene == 'dog':
                    note = g.world.wait(lambda m: 'Dog' in text(m), 30, 'the silent photo of the dog')
                    self.assertTrue(shows(note[3]['photo'], 'dog'))
                else:
                    time.sleep(24)
                self.assertEqual([text(m) for m in list(g.world.sent) if rings(m)], [])

    def test_dark(self):
        """The light goes off at once, someone moves in the dark, a light goes on: each of them rings."""
        with Guard('dark') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'black at once' in text(m) and rings(m), 25, 'the picture went black')
            g.world.wait(lambda m: ('dark' in text(m) or 'Person' in text(m)) and rings(m) and 'black' not in text(m),
                         20, 'movement in the dark')
            g.world.wait(lambda m: 'Person' in text(m), 20, 'the person in the light')

    def test_dusk(self):
        """It gets dark slowly: a silent word, no alarm."""
        with Guard('dusk') as g:
            g.world.say('/arm now')
            note = g.world.wait(lambda m: 'too dark' in text(m), 30, 'the word about the darkness')
            self.assertFalse(rings(note))
            time.sleep(8)
            self.assertEqual([text(m) for m in list(g.world.sent) if rings(m)], [])

    def test_no_internet(self):
        """The internet is gone during a break-in: everything arrives later, nothing twice, the outage alarm is set."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
            beats = [n for n in g.world.ntfy if n[1] == 'POST' and n[2].endswith('/laptop')]
            self.assertEqual(beats[0][3]['In'], '900s')
            g.world.down = True
            time.sleep(20)
            self.assertFalse(any('Person' in text(m) for m in g.world.sent))
            g.world.down = False
            alarm = g.world.wait(lambda m: 'Person' in text(m), 20, 'the alarm after the outage')
            self.assertTrue(rings(alarm) and shows(alarm[3]['photo']))
            g.world.wait(lambda m: m[1] == 'sendVideo', 20, 'the clips after the outage')
            time.sleep(3)
            self.assertEqual(sum('🚨 Person' in text(m) for m in g.world.sent), 1)
            g.world.say('/disarm')
            g.world.wait(lambda m: 'Disarmed' in text(m), 10)
            time.sleep(1)
            self.assertTrue(any(n[1] == 'DELETE' for n in g.world.ntfy), 'the outage alarm was not taken back')

    def test_crash(self):
        """Killed in the middle of a clip: armed again after the restart, and the cut-off clip is saved and sent."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Person' in text(m), 30, 'the alarm')
            time.sleep(4)
            g.proc.send_signal(signal.SIGKILL)
            g.proc.wait()
            subprocess.run(['pkill', '-f', str(g.home)])
            self.assertTrue(list((g.home / 'recordings').rglob('*.mkv')))
            before = len(g.world.sent)
            g.start()
            g.world.wait(lambda m: 'again after a restart' in text(m), 15, 'armed again')
            g.world.wait(lambda m: 'cut off' in text(m) and len(m[3]['video']) > 20000, 15, 'the rescued clip')
            self.assertGreater(len(g.world.sent), before)
            self.assertEqual(list((g.home / 'recordings').rglob('*.broken')), [])

    def test_strangers_and_old_orders(self):
        """Nobody else is obeyed or answered, an order from hours ago isn't carried out, nonsense gets the help."""
        with Guard('quiet') as g:
            g.world.say('/arm now', chat=666)
            g.world.say('/arm now', chat=42, sender=666)
            g.world.say('/arm now', age=3600)
            g.world.wait(lambda m: 'only now' in text(m), 5, 'the question about the old order')
            g.world.say('/_clip')
            g.world.say('/__class__')
            g.world.say('/second')
            time.sleep(2)
            self.assertIn('Off', g.ask('status'))
            self.assertTrue(all(m[2]['chat_id'] == '42' for m in g.world.sent))
            self.assertEqual(sum('don’t know' in text(m) for m in g.world.sent), 3)

    def test_orders_while_off(self):
        """A photo and a clip on request open the camera briefly and close it again."""
        with Guard('quiet') as g:
            g.world.say('/photo')
            g.world.wait(lambda m: 'photo' in m[3], 12, 'the photo')
            time.sleep(1.5)
            self.assertEqual(g.cameras(), '0')
            g.world.say('/clip')
            clip = g.world.wait(lambda m: m[1] == 'sendVideo', 25, 'the clip')
            self.assertGreater(len(clip[3]['video']), 20000)
            g.world.say('/status')
            g.world.wait(lambda m: 'Proton Drive' in text(m), 5, 'the status')

    def test_countdown(self):
        """Arming leaves time to go, and can be stopped."""
        with Guard('quiet', delay=4) as g:
            g.world.say('/arm')
            g.world.wait(lambda m: 'in 4 seconds' in text(m), 5)
            self.assertEqual(g.cameras(), '0')
            g.world.say('disarm', press=True)
            g.world.wait(lambda m: 'Disarmed' in text(m), 5)
            time.sleep(5)
            self.assertIn('Off', g.ask('status'))
            g.world.say('/arm')
            armed = g.world.wait(lambda m: '🟢 Armed' in text(m), 15, 'the photo after the countdown')
            self.assertIn('This is what I see', text(armed))

    def test_refused_picture(self):
        """Telegram refuses a photo: a text comes instead, still ringing."""
        with Guard('burglar') as g:
            g.world.refuse = 'sendPhoto'
            g.world.say('/arm now')
            m = g.world.wait(lambda m: 'refused' in text(m) and 'Person' in text(m), 30, 'the text for the photo')
            self.assertTrue(rings(m))

    def test_poisoned_message(self):
        """Telegram answers everything except one photo: the others get their turn, and its words come as a text."""
        with Guard('quiet') as g:
            g.world.choke = '📷'
            g.world.say('/photo')
            time.sleep(6)
            g.world.say('/status')
            g.world.wait(lambda m: 'Proton Drive' in text(m), 240, 'the message behind the bad one')
            g.world.wait(lambda m: 'refused' in text(m) and '📷' in text(m), 5, 'the words of the bad one')
            self.assertEqual(len(list((g.home / 'state/outbox/failed').glob('*.jpg'))), 1)

    def test_late_button(self):
        """A button pressed while the laptop was offline does nothing when it is back hours later."""
        with Guard('quiet') as g:
            g.proc.terminate()
            g.proc.wait(20)
            g.world.say('arm', press=True)              # nobody listens
            g.start()
            g.world.wait(lambda m: 'only now' in text(m), 10, 'the question')
            time.sleep(1)
            self.assertIn('Off', g.ask('status'))
            g.world.say('status', press=True)
            g.world.wait(lambda m: 'Proton Drive' in text(m), 5, 'a button in time works')

    def test_full_disk(self):
        """Nothing can be written any more: alarms still ring with a picture, and he can still disarm."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
            closed = [g.home / 'recordings', g.home / 'state', *(g.home / 'state/outbox').rglob('*')]
            closed = [p for p in [*closed, g.home / 'state/outbox', *(g.home / 'recordings').glob('*')] if p.exists()]
            modes = {p: p.stat().st_mode & 0o777 for p in closed}
            for p in modes:
                p.chmod(0o500 if p.is_dir() else 0o400)
            try:
                alarm = g.world.wait(lambda m: 'Person' in text(m), 25, 'the alarm on a full disk')
                self.assertTrue(rings(alarm) and shows(alarm[3]['photo']))
                g.world.wait(lambda m: 'could not be saved' in text(m), 25, 'the word about the clip')
                g.world.say('disarm', press=True)
                g.world.wait(lambda m: 'Disarmed' in text(m), 8, 'the answer to Disarm')
                time.sleep(1.5)
                self.assertEqual(g.cameras(), '0')
                self.assertEqual(sum('Disarmed' in text(m) for m in g.world.sent), 1)
            finally:
                for p, mode in modes.items():
                    p.chmod(mode)

    def test_page(self):
        """The live page answers only what came through Tailscale as him, and orders only from the page itself."""
        with Guard('quiet') as g:
            port = [line.split('=')[1].strip() for line in (g.home / 'config.toml').read_text().splitlines()
                    if line.startswith('port')][0]
            import urllib.error
            import urllib.request

            def call(path, data=None, **headers):
                r = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data,
                                           headers={k.replace('_', '-'): v for k, v in headers.items()})
                try:
                    with urllib.request.urlopen(r, timeout=20) as a:
                        return a.status, a.read()
                except urllib.error.HTTPError as e:
                    return e.code, e.read()
            from wachhund import tailscale
            me, host = tailscale()
            him = {'Host': host, 'Tailscale_User_Login': me}
            self.assertEqual(call('/')[0], 403)
            self.assertEqual(call('/', Host=host)[0], 403)
            self.assertEqual(call('/', Tailscale_User_Login=me)[0], 403)
            self.assertEqual(call('/', Host=host, Tailscale_User_Login='someone@else')[0], 403)
            self.assertEqual(call('/', **him)[0], 200)
            self.assertEqual(call('/arm', b'now', **him)[0], 403)
            self.assertEqual(call('/_clip', b'', X_Wachhund='1', **him)[0], 404)
            self.assertEqual(call('/media/../state/state.json', **him)[0], 404)
            self.assertEqual(call('/media/2026-12-27/../../state/ntfy-topic', **him)[0], 404)
            self.assertEqual(call('/now.jpg', **him)[0], 503)
            self.assertEqual(call('/look', b'', X_Wachhund='1', **him)[0], 200)
            end = time.time() + 8
            while call('/now.jpg?small', **him)[0] != 200 and time.time() < end:
                time.sleep(0.2)
            code, small = call('/now.jpg?small', **him)
            self.assertEqual((code, small[:2]), (200, b'\xff\xd8'))
            state = json.loads(call('/state', **him)[1])
            self.assertEqual((state['mode'], state['camera']), ('off', True))
            self.assertEqual(call('/photo', b'', X_Wachhund='1', **him), (200, b'It comes on Telegram.'))
            g.world.wait(lambda m: 'photo' in m[3], 8, 'the photo asked for on the page')
            for method in ('PUT', 'DELETE', 'OPTIONS'):
                with socket.create_connection(('127.0.0.1', int(port))) as s:
                    s.sendall(f'{method} /arm HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                    self.assertIn(b' 501 ', s.recv(200))

    def test_page_during_an_alarm(self):
        """The page shows the running alarm; the clip can be fetched in pieces, as phones do."""
        with Guard('burglar') as g:
            from wachhund import tailscale
            me, host = tailscale()
            port = int([line.split('=')[1] for line in (g.home / 'config.toml').read_text().splitlines()
                        if line.startswith('port')][0])

            def get(path, **more):
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
                c.request('GET', path, headers={'Host': host, 'Tailscale-User-Login': me, **more})
                r = c.getresponse()
                return r, r.read()
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Person' in text(m), 25, 'the alarm')
            time.sleep(0.5)
            now = json.loads(get('/state')[1])['events'][0]
            self.assertTrue(now['running'] and now['alarm'] and now['photo'])
            self.assertIn('one right now', g.ask('status'))
            g.world.wait(lambda m: m[1] == 'sendVideo', 25, 'the first clip')
            clip = json.loads(get('/state')[1])['events'][0]['clips'][0]
            whole = get(f'/media/{clip}')[1]
            r, piece = get(f'/media/{clip}', Range='bytes=100-299')
            self.assertEqual((r.status, piece), (206, whole[100:300]))
            self.assertEqual(r.getheader('Content-Range'), f'bytes 100-299/{len(whole)}')
            r, tail = get(f'/media/{clip}', Range='bytes=-50')
            self.assertEqual((r.status, tail), (206, whole[-50:]))
            self.assertEqual(get(f'/media/{clip}', Range=f'bytes={len(whole)}-')[0].status, 416)


if __name__ == '__main__':
    unittest.main()
