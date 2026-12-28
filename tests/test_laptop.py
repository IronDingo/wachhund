"""What the program knows about the laptop, and what it does where something is missing.

  .venv/bin/python -m unittest tests.test_laptop        (some seconds; no camera, no sound, nothing leaves the laptop)
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import stage                        # noqa: E402  (first: it keeps the real laptop out)
import camera                       # noqa: E402
import cv2                          # noqa: E402
import numpy as np                  # noqa: E402
import sound                        # noqa: E402
import util                         # noqa: E402
import wachhund                     # noqa: E402


class Lock(stage.Case):

    def hyprland(self, name, answer):
        """A Hyprland that says so; closing it is a crash: its socket stays."""
        folder = self.laptop.folder / 'run/hypr' / name
        folder.mkdir(parents=True)
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(folder / '.socket.sock'))
        s.listen()

        def serve():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                with c:
                    if c.recv(100) == b'j/locked':
                        c.sendall(answer)
        threading.Thread(target=serve, daemon=True).start()

        def crash():
            s.shutdown(socket.SHUT_RDWR)
            s.close()
        self.addCleanup(s.close)
        return crash

    def test_logind(self):
        run = os.readlink(self.laptop.link)
        self.assertEqual(util.locked(), (f'logind {run} 2', True))
        self.laptop.lock(False)
        self.assertEqual(util.locked(), (f'logind {run} 2', False))
        self.laptop.start_logind()                      # another run of it, another name
        self.assertNotEqual(util.locked()[0], f'logind {run} 2')

    def test_logind_says_nothing_useful(self):
        (self.laptop.folder / 'active').write_text('no')
        self.assertEqual(util.locked()[1], True)
        self.laptop.lock(False)
        self.assertEqual(util.locked(), ('', None), 'somebody else is at the screen')
        (self.laptop.folder / 'active').write_text('yes')
        self.assertEqual(util.locked()[1], False)
        self.laptop.link.unlink()
        self.assertEqual(util.locked(), ('', None), 'nobody knows which logind that is')
        self.laptop.start_logind()
        (self.laptop.folder / 'locked').unlink()
        self.assertEqual(util.locked(), ('', None), 'no session')
        for script in ('echo rubbish', 'exit 1', 'exec sleep 5'):
            with self.subTest(script):
                self.has(loginctl=f'PATH=/usr/bin:/bin\n{script}')
                self.assertEqual(util.locked(), ('', None))
        self.has()
        self.assertEqual(util.locked(), ('', None), 'no systemd at all')

    def test_kde_without_password(self):
        """KDE never asks for the password: its lock says nothing about who opened it."""
        file = self.laptop.home / '.config/kscreenlockerrc'
        file.parent.mkdir()
        for text, tells in (('Autolock=true\nLockGrace=10\n', True), ('RequirePassword=true\n', True),
                            ('RequirePassword=false\n', False), ('RequirePassword[$i]=false\n', False)):
            with self.subTest(text):
                file.write_text(f'[Daemon]\n{text}')
                self.assertEqual(util.locked()[1], True if tells else None)

    def test_hyprland(self):
        """It answers for itself; which run of it speaks is part of the name; without it logind is asked."""
        first = self.hyprland('one', b'{"locked": true}')
        self.assertEqual(util.locked(), ('Hyprland one', True))
        os.utime(self.laptop.folder / 'run/hypr/one/.socket.sock', (1, 1))
        second = self.hyprland('two', b'{"locked": false}')
        self.assertEqual(util.locked(), ('Hyprland two', False))
        second()
        first()
        self.assertRegex(util.locked()[0], '^logind ')

    def test_hyprland_talks_nonsense(self):
        for k, answer in enumerate((b'unknown request', b'{}', b'[]', b'')):
            with self.subTest(answer):
                self.hyprland(f'{k}', answer)
                self.assertRegex(util.locked()[0], '^logind ')

    def test_locking(self):
        """Omarchy's own command where there is one; if it isn't there or fails, logind tells the desktop."""
        self.has(omarchy_system_lock='', systemd_run='', loginctl='')
        util.lock_screen()
        self.assertEqual([c.split()[0] for c in self.laptop.calls()], ['systemd-run'])
        self.has(omarchy_system_lock='', systemd_run='exit 1', loginctl='')
        util.lock_screen()
        self.assertEqual(self.laptop.calls()[-1], 'loginctl lock-session auto')
        self.has(loginctl='')
        util.lock_screen()
        self.assertEqual(len(self.laptop.calls('loginctl')), 2)
        self.has()
        util.lock_screen()                              # nothing there: the watch goes on all the same


class Power(stage.Case):

    def supply(self, **parts):
        """power(...) of a laptop with these: name='type key=value ...'"""
        root = Path(tempfile.mkdtemp(dir=self.dir))
        for name, words in parts.items():
            (root / name).mkdir()
            kind, *rest = words.split()
            (root / name / 'type').write_text(kind + '\n')
            for key, value in (w.split('=') for w in rest):
                (root / name / key).write_text(value + '\n')
        return util.power(root)

    def test_power(self):
        for want, parts in (((True, 80), {'AC': 'Mains online=1', 'BAT0': 'Battery capacity=80'}),
                            ((False, 80), {'AC': 'Mains online=0', 'BAT0': 'Battery capacity=80'}),
                            ((True, 80), {'AC': 'Mains online=0', 'C1': 'USB online=1', 'BAT': 'Battery capacity=80'}),
                            ((False, 64), {'BAT0': 'Battery capacity=5', 'BAT1': 'Battery capacity=64'}),
                            ((True, None), {'mouse': 'Battery capacity=5 scope=Device'}),   # a computer without battery
                            ((True, None), {})):
            with self.subTest(parts):
                self.assertEqual(self.supply(**parts), want)
        self.assertEqual(util.power(self.dir / 'nothing'), (True, None))

    def test_disk_password(self):
        """Only a disk that surely asks for its password counts."""
        there = {'findmnt': 'echo "/dev/mapper/root[/@home]"', 'lsblk': 'printf "crypt\\npart\\n"'}
        for want, programs in ((True, there), (False, {**there, 'lsblk': 'printf "part\\n"'}),
                               (False, {'findmnt': 'echo tmpfs', 'lsblk': 'exit 32'}), (False, {}),
                               (False, {**there, 'clevis': ''})):               # the TPM opens the disk by itself
            with self.subTest(programs):
                self.has(**programs)
                self.assertEqual(util.disk_password(), want)
        self.assertIn('lsblk -sno TYPE /dev/mapper/root', self.laptop.calls())

    def test_staying_awake(self):
        """Without systemd-inhibit, or where it is refused, the watch goes on; it only has to know."""
        for programs, held in (({'systemd-inhibit': f'PATH=/usr/bin:/bin\n{stage.INHIBIT}'}, True),
                               ({'systemd-inhibit': 'exit 1'}, False), ({}, False)):
            with self.subTest(programs):
                self.has(**programs)
                awake = util.StayAwake()
                awake.hold(True)
                time.sleep(0.5)
                self.assertEqual(awake.held, held)
                awake.hold(False)
                self.assertFalse(awake.held)


class Speaker(stage.Case):

    def setUp(self):
        super().setUp()
        self.told = []
        self.sound = sound.Sound(self.dir, lambda text: None, self.told.append)

    def used(self, *names):
        return [c for c in self.laptop.calls() if c.split()[0] in names]

    def wait(self, test):
        end = time.time() + 5
        while not test() and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(test(), self.laptop.calls())

    def test_players(self):
        """PipeWire's player, otherwise PulseAudio's, otherwise ALSA's; the next one also if the first fails."""
        for programs, used in (({'pw-play': '', 'paplay': '', 'aplay': ''}, ['pw-play']),
                               ({'pw-play': 'exit 1', 'paplay': '', 'aplay': ''}, ['pw-play', 'paplay']),
                               ({'paplay': '', 'aplay': ''}, ['paplay']), ({'aplay': ''}, ['aplay -q']),
                               ({'pw-play': '', 'paplay': '', 'pactl': '[ "$1" != info ] || echo "Server Name: pulse"'},
                                ['paplay'])):           # there PipeWire only carries pictures
            with self.subTest(programs):
                (self.laptop.folder / 'calls').unlink(missing_ok=True)
                self.has(**programs)
                self.assertEqual(self.sound.lacks(), '')
                self.sound._play(self.dir / 'x.wav')
                self.assertEqual(self.used('pw-play', 'paplay', 'aplay'), [f"{u} {self.dir / 'x.wav'}" for u in used])
        self.assertEqual(self.told, [])

    def test_no_player(self):
        self.has(espeak_ng='')
        self.assertIn('pw-play, paplay or aplay', self.sound.lacks())
        self.assertEqual(self.sound.lacks(), self.sound.lacks(voice=True))
        self.sound._play(self.dir / 'x.wav')
        self.has(pw_play='exit 3', aplay='exit 1')
        self.sound._play(self.dir / 'x.wav')
        self.assertEqual(self.told, ['The laptop’s speaker does not work (nothing here plays sound).',
                                     'The laptop’s speaker does not work (pw-play ended with 3; aplay ended with 1).'])

    def test_the_right_speaker(self):
        """The laptop's own one if it has a name of its own, otherwise the chosen output; its volume comes back."""
        pactl = """case "$1" in
            list) printf '1\\tnice_headphones\\tx\\n2\\tmy_Speaker__sink\\tx\\n' ;;
            get-sink-volume) echo "Volume: front-left: 20000 /  31% / -31 dB" ;;
            get-sink-mute) echo "Mute: yes" ;;
        esac"""
        self.has(pactl=pactl, pw_play='')
        self.sound._play(self.dir / 'x.wav')
        self.assertEqual(self.used('pw-play'), [f"pw-play --target my_Speaker__sink {self.dir / 'x.wav'}"])
        self.assertEqual(self.laptop.calls('pactl set')[-2:], ['pactl set-sink-volume my_Speaker__sink 31%',
                                                               'pactl set-sink-mute my_Speaker__sink 1'])

    def test_voices(self):
        """Kokoro if it is there, otherwise espeak-ng; in the language of the text; half a recording is not kept."""
        speak = 'PATH=/usr/bin:/bin\n' + stage.PROGRAMS['espeak-ng']
        self.has(espeak_ng=speak, pw_play='')
        self.sound.say('Come here, good dog')
        self.wait(lambda: self.used('pw-play'))
        self.assertIn('espeak-ng -v en-us -w', self.used('espeak-ng')[0])
        self.assertEqual((self.dir / 'say.wav').read_text(), 'Come here, good dog')
        self.sound.warn()
        self.wait(lambda: len(self.used('pw-play')) == 2)
        self.assertIn('espeak-ng -v de -w', self.used('espeak-ng')[1])
        self.sound.warn()                               # it was kept
        self.wait(lambda: len(self.used('pw-play')) == 3)
        self.assertEqual(len(self.used('espeak-ng')), 2)
        better = self.dir / 'kokoro'
        for script, by in (('PATH=/usr/bin:/bin; cat > "$2"', ['kokoro']),
                           ('PATH=/usr/bin:/bin; echo half > "$2"; exit 1', ['kokoro', 'espeak-ng'])):
            stage.program(better, script)
            (self.laptop.folder / 'calls').unlink()
            (self.dir / 'warning.wav').unlink()
            with mock.patch.object(sound, 'KOKORO', better):
                self.sound.warn()
                self.wait(lambda: self.used('pw-play'))
            self.assertEqual([c.split()[0] for c in self.used('kokoro', 'espeak-ng')], by)
            self.assertRegex(self.used('kokoro')[0], r'say\.py .*\.wav de$')
            self.assertEqual((self.dir / 'warning.wav').read_text(), sound.WARNING)
        self.assertEqual(self.told, [])

    def test_no_voice(self):
        self.has(pw_play='')
        self.assertIn('espeak-ng', self.sound.lacks(voice=True))
        self.has(pw_play='', espeak_ng='exit 1')
        self.sound.warn()
        self.wait(lambda: self.told)
        self.assertIn('nothing was said', self.told[0])
        self.assertEqual((self.used('pw-play'), (self.dir / 'warning.wav').exists()), ([], False))


VOICE = {'onnxruntime': '''import os
assert os.environ.get('ORT_DISABLE_TELEMETRY') == '1', 'it would report'
SessionOptions, InferenceSession = type('Options', (), {}), lambda *args: None
''', 'kokoro_onnx': '''class Kokoro:
    from_session = classmethod(lambda cls, *args: cls())
    create = lambda self, text, **how: (f"{how['lang']}: {text}", 24000)
''', 'soundfile': "write = lambda out, audio, rate: open(out, 'w').write(audio)"}


class Reports(stage.Case):
    """Left alone, onnxruntime sends its maker a report about this laptop, and keeps a number for it at home."""

    def setUp(self):
        super().setUp()
        self.set(mock.patch.dict(os.environ))
        os.environ.pop('ORT_DISABLE_TELEMETRY', None)

    def test_detector(self):
        subprocess.run([sys.executable, '-c', 'from detect import Detector; Detector()'], check=True,
                       cwd=stage.CODE / 'src')
        self.assertEqual(list(self.laptop.home.rglob('*')), [])

    def test_voice(self):
        """It runs in a Python of its own. Here all of that is a stand-in."""
        for name, code in VOICE.items():
            (self.dir / f'{name}.py').write_text(code)
        subprocess.run([sys.executable, str(stage.CODE / 'src/say.py'), str(self.dir / 'x.wav'), 'en-us'], check=True,
                       input='Come here', text=True, env={**os.environ, 'PYTHONPATH': str(self.dir)})
        self.assertEqual((self.dir / 'x.wav').read_text(), 'en-us: Come here')


class Extras(stage.Case):

    def test_font(self):
        """A clip without the time in it is better than none."""
        picture = cv2.imencode('.jpg', np.full((720, 1280, 3), 90, np.uint8))[1].tobytes()
        self.set(mock.patch.object(camera, 'FONT', '/nowhere.ttf'))
        self.addCleanup(camera.font.cache_clear)
        (self.dir / 'fonts.conf').write_text('<?xml version="1.0"?><fontconfig></fontconfig>')
        with mock.patch.dict(os.environ, FONTCONFIG_FILE=str(self.dir / 'fonts.conf')):
            camera.font.cache_clear()
            self.assertEqual(camera.font(), '', 'ffmpeg finds a font although there is none')
        done = []
        clip = camera.Clip(self.dir, camera.Frame(1, 0.0, 1e9, picture), 15, done.append)
        for k in range(15):
            clip.add(camera.Frame(k, k / 15, 1e9 + k / 15, picture))
        clip.finish()
        clip.join(20)
        self.assertEqual([c.error for c in done], [''])
        self.assertGreater(done[0].path.stat().st_size, 1000)

    def test_tailscale(self):
        """Signed out, or without names: no live page, but no crash and no button that Telegram would refuse."""
        self.has(tailscale=stage.PROGRAMS['tailscale'])
        self.assertEqual(wachhund.tailscale(), (stage.ME, f'{stage.HOST}:8443'))
        for said in ("""echo '{"User": null, "Self": {"UserID": 0, "DNSName": ""}}'""", 'exit 1', 'echo rubbish',
                     """echo '{"User": {"7": {"LoginName": "me"}}, "Self": {"UserID": 7, "DNSName": ""}}'"""):
            with self.subTest(said):
                self.has(tailscale=said)
                self.assertEqual(wachhund.tailscale(), (None, 'unknown'))
        self.has()
        self.assertEqual(wachhund.tailscale(), (None, 'unknown'))


if __name__ == '__main__':
    unittest.main()
