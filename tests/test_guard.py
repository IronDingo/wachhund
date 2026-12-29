"""Rehearsals: the real program against staged scenes, with stand-ins for Telegram, ntfy and Proton.

  .venv/bin/python -m unittest discover -s tests -v        (about five minutes; no camera, nothing leaves the laptop)
"""
import http.client
import json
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
sys.path.insert(0, str(HERE))

import cv2                          # noqa: E402
import numpy as np                  # noqa: E402

import stage                        # noqa: E402
import util                         # noqa: E402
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
lock_screen = {lock}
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
volume = 0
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

    def __init__(self, scene, delay=0, proton=True, lock='false'):
        self.dir = tempfile.TemporaryDirectory(prefix='wachhund-test-')
        self.home, self.world = Path(self.dir.name), stage.World()
        self.laptop = stage.Laptop(self.home / 'laptop')
        self.env = {**self.laptop.env, 'WACHHUND_HOME': str(self.home)}
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        (self.home / 'telegram.env').write_text('TELEGRAM_TOKEN=TEST:TOKEN\nTELEGRAM_CHAT=42\n')
        (self.home / 'config.toml').write_text(CONFIG.format(video=SCENES[scene], delay=delay, port=port, lock=lock,
                                                             home=self.home, url=self.world.url))
        (self.home / 'proton').write_text(stage.PROTON)
        (self.home / 'proton').chmod(0o755)
        for d in ('cloud', 'trash', 'state'):
            (self.home / d).mkdir()
        if proton:
            (self.home / 'state/proton-on').touch()
        (self.home / 'state/loud.json').write_text('{"on": true}')
        self.log = open(self.home / 'log', 'a+')
        self.proc = None

    def __enter__(self):
        self.start()
        return self

    def start(self):
        self.proc = subprocess.Popen([sys.executable, str(CODE / 'src/wachhund.py'), 'run'], stderr=self.log,
                                     env=self.env)
        end = time.time() + 20
        while 'ready' not in self.said() and time.time() < end:
            time.sleep(0.1)

    def said(self):
        return (self.home / 'log').read_text()

    def ask(self, *words):
        return subprocess.run([sys.executable, str(CODE / 'src/wachhund.py'), *words], capture_output=True, text=True,
                              env=self.env).stdout.strip()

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


def orphans():
    """Sleep blockers whose program is dead."""
    out = subprocess.run(['ps', '-eo', 'ppid=,args='], capture_output=True, text=True).stdout.splitlines()
    parents = [line.split()[0] for line in out if 'systemd-inhibit' in line and '--who=Wachhund' in line]
    return sum('wachhund.py' not in Path(f'/proc/{p}/cmdline').read_text() for p in parents)


def text(m):
    return m[2].get('text') or m[2].get('caption') or ''


def until(test, seconds):
    end = time.time() + seconds
    while not test():
        assert time.time() < end, f'did not happen within {seconds} s'
        time.sleep(0.1)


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
            until(g.world.rang, 1)
            (at, words, _), = g.world.rang()
            self.assertLess(abs(at - alarm[0]), 1, 'on silent it rings later than in Telegram')
            self.assertRegex(words, r'^Person, \d\d:\d\d:\d\d$')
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
            self.assertEqual(g.world.to_come(), 0, 'it rings on after disarming')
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
                self.assertEqual(g.world.rang(time.time() + 700), [])

    def test_two_visits(self):
        """Someone comes and goes, something small keeps moving, someone comes again: the second visit rings, too."""
        with Guard('visits') as g:
            g.world.say('/arm now')
            first = g.world.wait(lambda m: '🚨 Person' in text(m), 25, 'the first visit')
            second = g.world.wait(lambda m: '🚨 Person' in text(m) and m[0] > first[0] + 40, 100, 'the second visit')
            self.assertTrue(rings(second) and shows(second[3]['photo']))
            g.world.wait(lambda m: m[1] == 'sendVideo' and m[0] > second[0], 25, 'a clip of the second visit')
            time.sleep(9)
            self.assertEqual(sum('🚨 Person' in text(m) for m in g.world.sent), 2)

    def test_arming_ends_a_mute(self):
        """Muted at home, armed later: the alarm must not stay muted."""
        with Guard('burglar') as g:
            g.world.say('/mute 1440')
            g.world.wait(lambda m: 'No messages until' in text(m), 5)
            g.world.say('/arm now')
            g.world.wait(lambda m: '🟢 Armed' in text(m), 15, 'the photo after arming')
            g.world.wait(lambda m: '🚨 Person' in text(m), 20, 'the alarm')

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

    def test_only_telegram_is_gone(self):
        """Telegram can't be reached during a break-in, and then the program is killed as well: the phone rings all the
        same, again and again. Started again, it ends that when he disarms."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
            g.world.telegram_down = True
            until(g.world.rang, 25)
            until(lambda: g.world.to_come() == 8, 5)
            g.proc.send_signal(signal.SIGKILL)
            g.proc.wait()
            self.assertFalse(any('Person' in text(m) for m in g.world.sent))
            g.start()
            until(lambda: g.said().count('ready') == 2, 20)
            self.assertGreaterEqual(g.world.to_come(), 6)
            g.ask('disarm')
            until(lambda: not g.world.to_come(), 12)

    def test_crash(self):
        """Killed in the middle of a clip: armed again after the restart, and the cut-off clip is saved and sent."""
        with Guard('burglar') as g:
            g.world.say('/arm now')
            g.world.wait(lambda m: 'Person' in text(m), 30, 'the alarm')
            time.sleep(2)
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
            blockers = subprocess.run(['pgrep', '-c', '-P', str(g.proc.pid), 'systemd-inhibit'], capture_output=True,
                                      text=True).stdout.strip()
            self.assertEqual((blockers, orphans()), ('1', 0), 'a dead program still keeps the laptop awake')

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

    def test_ring(self):
        """The test alarm from the terminal rings at once; the terminal names what may keep a phone silent."""
        with Guard('quiet') as g:
            said = g.ask('ring')
            m = g.world.wait(lambda m: 'how an alarm rings' in text(m), 5, 'the test alarm')
            self.assertTrue(rings(m) and 'Do Not Disturb' in said and 'Critical Alerts' in text(m))
            until(g.world.rang, 2)
            self.assertIn('Test', g.world.rang()[0][1])
            self.assertFalse([m for m in g.world.sent if 'some extras' in text(m)], 'nothing is missing here')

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

    def test_arming_without_a_connection(self):
        """Nobody would hear an alarm. Whoever arms it then is told: by the answer, by a note that he can read before
        the screen is locked, and twice by the voice. The status says it, too, until Telegram is back."""
        with Guard('quiet', delay=9, lock='true') as g:
            g.laptop.lock(False)
            g.world.say('/status')
            self.assertNotIn('Telegram', text(g.world.wait(lambda m: 'Off' in text(m), 10, 'the status')))
            g.world.down = True
            until(lambda: 'no connection to Telegram' in g.said(), 20)
            self.assertIn('Telegram: no connection since', g.ask('status'))
            said, start = g.ask('arm'), time.time()
            self.assertIn('⏳ Armed in 9 seconds. ⚠️ Telegram can’t be reached since', said)
            self.assertIn('right now nobody would hear an alarm', said)
            self.assertNotIn('A photo follows', said)
            self.assertIn('nobody would hear an alarm', g.laptop.calls('notify-send')[0])
            self.assertEqual(g.laptop.calls('loginctl lock-session'), [])
            until(lambda: g.laptop.calls('loginctl lock-session'), 10)
            self.assertGreater(time.time() - start, 3)
            self.assertEqual(len(g.laptop.calls('pw-play')), 1)
            until(lambda: 'Armed since' in g.ask('status'), 15)
            until(lambda: len(g.laptop.calls('pw-play')) == 2, 5)
            page = json.loads(util.ask(g.home, '/state'))
            self.assertIn('Telegram: no connection since', page['status'])
            g.world.down = False
            g.world.wait(lambda m: '🟢 Armed' in text(m) and m[3], 40, 'the photo, once Telegram is back')
            self.assertNotIn('Telegram: no connection', g.ask('status'))

    def test_arming_right_after_a_start(self):
        """Telegram answers the first question at once, not only after the long wait for messages. Otherwise the program
        says right after the set-up that nobody would hear an alarm."""
        with Guard('quiet') as g:
            time.sleep(1)
            self.assertIn('A photo follows', g.ask('arm', 'now'))
            g.world.wait(lambda m: '🟢 Armed' in text(m) and m[3], 15, 'the photo')
            self.assertEqual(g.laptop.calls('notify-send'), [])

    def test_unlocking(self):
        """Arming locks the desktop. A login service that forgot the lock switches nothing off, his password does."""
        with Guard('quiet', lock='true') as g:
            g.laptop.lock(False)
            g.world.say('/arm now')
            armed = g.world.wait(lambda m: '🟢 Armed' in text(m), 20, 'the photo after arming')
            self.assertFalse(rings(armed), text(armed))
            self.assertIn('loginctl lock-session auto', g.laptop.calls())
            g.laptop.start_logind()
            g.laptop.lock(False)
            time.sleep(4)
            self.assertIn('Armed', g.ask('status'))
            g.laptop.lock()
            time.sleep(4)
            g.laptop.lock(False)
            off = g.world.wait(lambda m: 'unlocked with your password' in text(m), 5, 'the word that it is off')
            self.assertTrue(rings(off))
            self.assertIn('Off', g.ask('status'))

    def test_no_way_to_tell(self):
        """A desktop that keeps quiet about its lock: he hears it when he arms, and only his order switches it off."""
        with Guard('quiet', lock='true') as g:
            (g.laptop.folder / 'silent').touch()
            g.laptop.lock(False)
            g.world.say('/arm now')
            armed = g.world.wait(lambda m: '🟢 Armed' in text(m), 20, 'the photo after arming')
            self.assertTrue(rings(armed) and 'I can’t tell when you unlock' in text(armed))
            time.sleep(3)
            self.assertIn('Armed', g.ask('status'))
            g.world.say('/disarm')
            g.world.wait(lambda m: 'Disarmed' in text(m), 5)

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
            g.world.wait(lambda m: 'Proton Drive' in text(m), 25, 'the message behind the bad one')
            g.world.choke = 'nothing any more'
            photo = g.world.wait(lambda m: 'photo' in m[3], 25, 'the photo, once Telegram takes it')
            self.assertIn('📷', text(photo))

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
            me, host = stage.ME, f'{stage.HOST}:8443'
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
            self.assertIn(b'<svg', call('/icon.svg', **him)[1])
            self.assertEqual(call('/look', b'', X_Wachhund='1', **him)[0], 200)
            end = time.time() + 8
            while call('/now.jpg?small', **him)[0] != 200 and time.time() < end:
                time.sleep(0.2)
            code, small = call('/now.jpg?small', **him)
            self.assertEqual((code, small[:2]), (200, b'\xff\xd8'))
            state = json.loads(call('/state', **him)[1])
            self.assertEqual((state['mode'], state['camera']), ('off', True))
            self.assertIn('open while you look', state['status'])
            call('/arm', b'now', X_Wachhund='1', **him)
            g.world.wait(lambda m: '🟢 Armed' in text(m), 15, 'armed from the page')
            self.assertIn('from the live page', call('/disarm', b'', X_Wachhund='1', **him)[1].decode())
            g.world.wait(lambda m: 'Disarmed: from the live page' in text(m), 5, 'the chat hears of it, too')
            for _ in range(8):                          # the page is still open and keeps asking
                call('/now.jpg?small', **him)
                time.sleep(0.25)
            self.assertEqual(g.cameras(), '0', 'it says off, but the camera is open')
            self.assertEqual(call('/look', b'', X_Wachhund='1', **him)[0], 200)
            time.sleep(2)
            self.assertEqual(call('/photo', b'', X_Wachhund='1', **him), (200, b'It comes on Telegram.'))
            g.world.wait(lambda m: 'photo' in m[3], 8, 'the photo asked for on the page')
            for site in ('cross-site', 'same-site'):    # <img src=".../now.jpg"> on another website
                self.assertEqual(call('/now.jpg', Sec_Fetch_Site=site, **him)[0], 403)
            self.assertEqual(call('/now.jpg', Sec_Fetch_Site='same-origin', **him)[0], 200)
            hidden = f'POST /arm HTTP/1.1\r\nHost: {host}\r\nTailscale-User-Login: {me}\r\nX-Wachhund: 1\r\n\r\n'
            for start in (b'x' * 1000, b''):            # a forged order behind a refused one
                body = start + hidden.encode()
                with socket.create_connection(('127.0.0.1', int(port))) as s:
                    s.sendall(f'POST /arm HTTP/1.1\r\nHost: {host}\r\nTailscale-User-Login: {me}\r\n'
                              f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
                    got = b''
                    while piece := s.recv(4000):
                        got += piece
                self.assertEqual((got.count(b'HTTP/1.'), got.count(b' 403 ')), (1, 1))
            self.assertEqual(json.loads(call('/state', **him)[1])['mode'], 'off')
            for method in ('PUT', 'DELETE', 'OPTIONS'):
                with socket.create_connection(('127.0.0.1', int(port))) as s:
                    s.sendall(f'{method} /arm HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                    self.assertIn(b' 501 ', s.recv(200))

    def test_page_during_an_alarm(self):
        """The page shows the running alarm; the clip can be fetched in pieces, as phones do."""
        with Guard('burglar') as g:
            me, host = stage.ME, f'{stage.HOST}:8443'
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
            self.assertGreater(g.world.to_come(), 6, 'a page that was open all along proves nothing')
            self.assertEqual(get('/')[0].status, 200)
            until(lambda: not g.world.to_come(), 8)     # he looks
            clip = json.loads(get('/state')[1])['events'][0]['clips'][0]
            whole = get(f'/media/{clip}')[1]
            r, piece = get(f'/media/{clip}', Range='bytes=100-299')
            self.assertEqual((r.status, piece), (206, whole[100:300]))
            self.assertEqual(r.getheader('Content-Range'), f'bytes 100-299/{len(whole)}')
            r, tail = get(f'/media/{clip}', Range='bytes=-50')
            self.assertEqual((r.status, tail), (206, whole[-50:]))
            self.assertEqual(get(f'/media/{clip}', Range=f'bytes={len(whole)}-')[0].status, 416)

    def test_auto(self):
        """/auto finds his phone. Then somebody comes in: the photo comes at once, but silently, and it rings after the
        wait. Meanwhile the warning at ntfy is due soon. And who may say that it is him: only his phone."""
        g = Guard('burglar')
        config = g.home / 'config.toml'
        config.write_text(config.read_text().replace('[alerts]', 'wait_seconds = 8\n[alerts]'))
        (g.laptop.folder / 'phone').write_text('192.168.1.23:41641')

        def shortcut(path, device):
            """What a shortcut on his phone sends, after Tailscale's proxy."""
            port = int(config.read_text().split('port = ')[1].split()[0])
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            c.request('POST', path, b'{}', {
                'Host': f'{stage.HOST}:8443', 'X-Wachhund': '1', 'Content-Type': 'application/json', 'Accept': '*/*',
                'Tailscale-User-Login': stage.ME, 'X-Forwarded-For': device})
            return c.getresponse().read().decode()

        def due():
            return [h['In'] for _, verb, path, h, _ in g.world.ntfy if verb == 'POST' and path.endswith('/laptop')]
        with g:
            self.assertIn('Switch it on', g.ask('auto'))
            self.assertIn('✅ On: I know you by phone', g.ask('auto', 'on'))
            self.assertIn('phone is at home', g.ask('status'))
            self.assertIn('Only the phone', shortcut('/coming', '100.64.0.8'))
            self.assertIn('changes nothing', shortcut('/coming', stage.PHONE))
            (g.laptop.folder / 'phone').write_text('DERP(fra)')
            g.world.say('arm now', press=True)
            g.world.wait(lambda m: 'Armed' in text(m) and 'photo' in m[3], 15, 'the photo after arming')
            silent = g.world.wait(lambda m: 'Person' in text(m), 20, 'the photo')
            self.assertTrue(not rings(silent) and shows(silent[3]['photo']))
            alarm = g.world.wait(lambda m: 'Person' in text(m) and rings(m), 12, 'the alarm')
            self.assertTrue(7 < alarm[0] - silent[0] < 10 and shows(alarm[3]['photo']))
            until(lambda: due() == ['900s', '38s', '900s'], 15)
            self.assertIn('Already armed', shortcut('/arm', stage.PHONE))
            self.assertIn('the phone: out', g.said())


class Pieces(unittest.TestCase):
    """Small parts that are hard to provoke on the stage."""

    def test_two_clips_in_the_same_second(self):
        from camera import Clip, Frame
        with tempfile.TemporaryDirectory() as d:
            ok, buf = cv2.imencode('.jpg', np.full((720, 1280, 3), 90, np.uint8))
            done = []
            clips = [Clip(Path(d), Frame(1, 0.0, 1e9, buf.tobytes()), 15, done.append) for _ in range(2)]
            for c in clips:
                for k in range(30):
                    c.add(Frame(k, k / 15, 1e9 + k / 15, buf.tobytes()))
                c.finish()
            for c in clips:
                c.join(20)
            self.assertEqual([c.error for c in done], ['', ''])
            self.assertEqual(len({c.path for c in done if c.path.stat().st_size > 1000}), 2)

    def test_backup_list_survives_a_full_disk(self):
        from backup import Backup
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'state').mkdir()
            b = Backup(home, 'none', 'Wachhund', 30, print, print)
            b.add(*(home / f'recordings/2026-12-27/{k:06}.mp4' for k in range(200)))
            (home / 'state').chmod(0o500)               # nothing new can be written
            try:
                with self.assertRaises(OSError):
                    b._done(b.waiting()[0])
            finally:
                (home / 'state').chmod(0o700)
            self.assertEqual(len(b.waiting()), 200)

    def test_still_there(self):
        """Whoever stays: photos after 4 and 12 seconds, then a ringing one every five minutes."""
        from wachhund import Event, Wachhund
        w, said = Wachhund.__new__(Wachhund), []
        w.cfg, w.event, w.check_until, w.louds, w.owner = {'alerts': {'person_score': 0.6}}, None, 0.0, {}, None
        w.empty = b''
        w.recordings, w.backup, w.bark_at = Path(tempfile.gettempdir()) / 'none', None, None
        w.tell = lambda t, loud=False, **more: said.append((round(clock - 1000), t.split(',')[0], loud))
        w.motion = type('Moved', (), {'share_in': lambda self, box: 1.0})()
        w.detector = lambda img, floor: [type('Hit', (), {'label': 'person', 'score': 0.9, 'box': (.1, .1, .5, .9)})()]
        w.him = type('Off', (), {'waits': lambda self, words, **message: ''})()
        frame = cv2.imencode('.jpg', np.zeros((72, 128, 3), np.uint8))[1].tobytes()
        w.event = Event(1e9, 1000.0, 1000.0)
        for clock in np.arange(1000.0, 1000 + 660, 1.0):
            w.look_for_people(type('F', (), {'t': clock, 'wall': 1e9 + clock, 'jpeg': frame})())
        self.assertEqual(said, [(0, '🚨 Person', True), (4, 'Still there', False), (12, 'Still there', False),
                                (300, '🚨 Still there', True), (600, '🚨 Still there', True)])


if __name__ == '__main__':
    unittest.main()
