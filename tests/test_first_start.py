"""From a fresh clone to the first alarm: setup.sh and `wachhund setup`, with someone at a terminal and stand-ins.

  .venv/bin/python -m unittest tests.test_first_start        (about a minute; no camera, nothing leaves the laptop)
"""
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import stage                        # noqa: E402  (first: it keeps the real laptop out)
import bot                          # noqa: E402
import firststart                   # noqa: E402

TOKEN = '42:stand-in-for-the-rehearsals'
OURS, FIRST_VERSIONS = '.config/wachhund/telegram.env', '.config/telegram/credentials.env'
SYSTEMCTL = r'''on() { [ -e "$STAGE/pid" ] && kill -0 "$(cat "$STAGE/pid")" 2> /dev/null; }
case "$*" in
*is-active*) on ;;
*enable*|*' start '*)       # like systemd it waits until the program says that it is ready
    on && exit; : > "$STAGE/log"
    setsid "$HOME/.local/bin/wachhund" run > /dev/null 2>> "$STAGE/log" < /dev/null & echo $! > "$STAGE/pid"
    for _ in $(seq 100); do grep -q 'ready' "$STAGE/log" && exit; sleep 0.1; done; exit 1 ;;
*' stop '*) on && kill "$(cat "$STAGE/pid")"; while on; do sleep 0.1; done ;;
esac'''


class Terminal:
    """Someone sits at the terminal, reads until certain words come, and types."""

    def __init__(self, command, env):
        self.master, slave = pty.openpty()
        self.proc = subprocess.Popen(['setsid', '--ctty', '--wait', *command], stdin=slave, stdout=slave, stderr=slave,
                                     env=env)
        os.close(slave)
        self.text, self.read = '', 0

    def sees(self, words, seconds=30):
        end = time.time() + seconds
        while words not in self.text[self.read:]:
            if time.time() > end or not self.more():
                raise AssertionError(f'“{words}” did not come. The terminal shows:\n{self.text}')
        self.read = self.text.index(words, self.read) + len(words)

    def more(self):
        if select.select([self.master], [], [], 0.2)[0]:
            try:
                self.text += os.read(self.master, 10000).decode(errors='replace').replace('\r\n', '\n')
            except OSError:                             # the other end is closed
                return False
        return True

    def types(self, *lines):
        for line in lines:
            os.write(self.master, f'{line}\n'.encode())

    def talk(self, *pairs):
        """(what he waits for, what he types then; None = nothing)."""
        for words, line in pairs:
            self.sees(words)
            if line is not None:
                self.types(line)

    def ends(self, seconds=30):
        """The exit code."""
        end = time.time() + seconds
        while self.more() and time.time() < end and self.proc.poll() is None:
            pass
        return self.proc.wait(5)


class FirstStart(stage.Case):
    """The whole way in a copy of the code. Only systemd, the packages and the downloads are stand-ins."""

    def setUp(self):
        super().setUp()
        self.code = stage.clone(self.dir / 'some where' / 'wachhund')
        self.world = stage.World()
        self.world.bots[TOKEN] = 'flat_bot'
        self.settings(cameras=[['Front camera', '/dev/front'], ['USB camera', '/dev/usb']])
        tools = self.dir / 'tools'
        tools.mkdir()
        for name, script in (('systemctl', SYSTEMCTL), ('uv', ''), ('curl', 'exit 1'), ('sudo', 'exit 1')):
            stage.program(tools / name, script)
        self.set(mock.patch.dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"))
        self.addCleanup(self.leave)

    def leave(self):
        subprocess.run(['systemctl', '--user', 'stop', 'wachhund.service'])
        self.world.shutdown()
        self.world.server_close()

    def settings(self, cameras):
        """The settings as they come, with the walk as the camera's picture and the stand-ins' addresses."""
        text = (HERE.parent / 'config.toml').read_text(encoding='utf-8')
        text = text.replace('[arming]', f'test_video = {json.dumps(str(HERE / "walk.mp4"))}\n[arming]')
        (self.code / 'config.toml').write_text(
            f'{text}\n[test]\ntelegram = "{self.world.url}"\nntfy = "{self.world.url}"\nvolume = 0\n'
            f'cameras = [{json.dumps(cameras)}, false]\n', encoding='utf-8')

    def terminal(self, *command):
        t = Terminal(command, dict(os.environ))
        self.addCleanup(os.close, t.master)
        self.addCleanup(t.proc.kill)
        return t

    def has_token(self, file=OURS, chat=42):
        file = self.laptop.home / file
        file.parent.mkdir(parents=True)
        file.write_text(f'TELEGRAM_TOKEN={TOKEN}\nTELEGRAM_CHAT={chat}\n')
        return file

    def wait(self, words, seconds=30, **kw):
        return self.world.wait(lambda m: words in (m[2].get('text') or m[2].get('caption') or ''), seconds, words)

    def test_from_the_clone_to_the_first_alarm(self):
        t = self.terminal('sh', str(self.code / 'setup.sh'))
        t.talk(('The token', 'hello'), ('That is no token', None), ('The token', '99:' + 'x' * 30),
               ('does not know that token', None), ('The token', f'  {TOKEN} '))
        t.sees('https://t.me/flat_bot')
        self.world.say('hello all', chat=-5)            # a group, then a stranger, then him
        self.world.say('/start', chat=666, name='Mallory \x1b[2J')
        t.talk(('Mallory [2J pressed Start', 'n'))
        self.assertNotIn('\x1b[2J', t.text)
        self.world.say('/start', chat=42)
        t.talk(('Ada', 'y'))
        t.sees('Saved in ~/.config/wachhund/telegram.env')
        file = self.laptop.home / OURS
        self.assertEqual((file.stat().st_mode & 0o777, file.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual(bot.credentials(str(file)), (TOKEN, '42'))
        t.talk(('a picture and a few words', ''))
        t.sees('Done.')
        said = {m[1]: m for m in self.world.sent}
        self.assertEqual(json.loads(said['setMyProfilePhoto'][2]['photo']), {'type': 'static', 'photo': 'attach://face'})
        self.assertEqual(said['setMyProfilePhoto'][3]['face'], (self.code / 'docs/bot.jpg').read_bytes())
        self.assertTrue(0 < len(said['setMyShortDescription'][2]['short_description']) <= 120)
        self.assertTrue(0 < len(said['setMyDescription'][2]['description']) <= 512)
        for c in json.loads(said['setMyCommands'][2]['commands']):
            self.assertTrue(re.fullmatch('[a-z0-9_]{1,32}', c['command']) and 0 < len(c['description']) <= 256, c)
        t.talk(('Which one', '7'), ('Which one', '2'))
        t.sees('Camera: USB camera.')
        t.talk(('Enter = ring it now', ''))
        self.wait('how an alarm rings')
        t.talk(('Did your phone ring?', ''), ('Did your phone ring?', 'n'))
        for cause in ('Do Not Disturb', 'chat is muted', 'Notifications for Telegram are off'):
            t.sees(cause)                               # in this order
        t.talk(('Shall I ring again?', ''), ('Enter = ring it now', ''), ('Did your phone ring?', 'y'))
        self.assertEqual([m[2]['disable_notification'] for m in self.world.sent if 'chat_id' in m[2]], ['false'] * 2)
        t.sees('Off, the camera is closed')
        t.sees('Ready.')
        self.assertEqual(t.ends(), 0)
        self.assertNotIn(TOKEN, t.text)
        self.assertIn('device = "/dev/usb"\n', (self.code / 'config.toml').read_text())
        self.assertEqual(self.laptop.calls('sudo'), [])
        self.world.say('/arm now')
        alarm = self.wait('🚨 Person', 60)
        self.assertEqual((alarm[2]['disable_notification'], alarm[3]['photo'][:2]), ('false', b'\xff\xd8'))
        self.world.say('/disarm')
        self.wait('Disarmed')
        self.assertFalse([m for m in self.world.sent if 'only now' in m[2].get('text', '')])     # his old /start

    def test_again(self):
        """A second run keeps what works, never disturbs a guard, and an abandoned one leaves everything as it was."""
        self.settings(cameras=[['Front camera', '/dev/video0']])
        file, command = self.has_token(FIRST_VERSIONS), str(self.code / 'bin/wachhund')
        before = file.read_bytes(), (self.code / 'config.toml').read_bytes()
        subprocess.run(['sh', str(self.code / 'setup.sh'), 'service'], check=True, capture_output=True)
        t = self.terminal(command, 'setup')
        t.talk(('as @flat_bot already. Keep that?', ''), ('Enter = ring it now', ''), ('Did your phone ring?', 'y'))
        t.sees('Ready.')
        self.assertEqual(t.ends(), 0)
        t = self.terminal(command, 'setup')
        t.talk(('Keep that?', 'n'))
        t.sees('The token')
        os.write(t.master, b'\x03')                     # Ctrl-C
        t.sees('Stopped.')
        self.assertEqual(t.ends(), 1)
        self.assertEqual(before, (file.read_bytes(), (self.code / 'config.toml').read_bytes()))
        self.assertFalse((self.laptop.home / OURS).exists())
        self.world.say('/arm now')                      # it runs again, with the old bot
        self.wait('🟢 Armed')
        calls = len(self.laptop.calls('systemctl'))
        t = self.terminal(command, 'setup')
        t.sees('I’m on guard')
        self.assertEqual((t.ends(), len(self.laptop.calls('systemctl'))), (1, calls))
        self.assertIn('Armed', subprocess.run([command, 'status'], capture_output=True, text=True).stdout)

    def test_a_refusal_stops_nothing(self):
        """Telegram doesn't want the picture, he doesn't hear the ringing: he is told, and it goes on."""
        self.settings(cameras=[['Front camera', '/dev/video0']])
        self.world.refuse = 'setMyProfilePhoto'
        t = self.terminal(str(self.code / 'bin/wachhund'), 'setup')
        t.talk(('The token', TOKEN))
        self.world.say('/start')
        t.talk(('Is that you?', 'y'), ('a few words', 'y'))
        t.sees('did not take all of it')
        self.world.refuse = 'sendMessage'
        t.talk(('Enter = ring', ''), ('did not take the message', None), ('Shall I ring again?', 'n'))
        t.sees('may stay unheard')
        self.world.refuse = None
        t.sees('Ready.')
        self.assertEqual(t.ends(), 0)
        n = len(self.world.sent)
        said = subprocess.run([str(self.code / 'bin/wachhund'), 'dress'], capture_output=True, text=True)
        self.assertEqual((said.returncode, len(self.world.sent) - n), (0, 4), said)
        self.assertNotIn(TOKEN, said.stdout + said.stderr + t.text)

    def test_no_terminal(self):
        said = subprocess.run([str(self.code / 'bin/wachhund'), 'setup'], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True)
        self.assertEqual((said.returncode, 'needs a terminal' in said.stderr), (1, True), said)
        said = subprocess.run([str(self.code / 'bin/wachhund'), 'run'], capture_output=True, text=True)
        self.assertEqual((said.returncode, 'Run: wachhund setup' in said.stderr), (1, True), said)


class Parts(stage.Case):

    def test_credentials(self):
        """The first version's file still works; the new place goes first; half a file is none."""
        self.assertIsNone(bot.credentials())
        for file, text, found in ((FIRST_VERSIONS, '# old\nTELEGRAM_TOKEN="1:a"\nTELEGRAM_CHAT = 5\n', ('1:a', '5')),
                                  (OURS, 'TELEGRAM_TOKEN=2:b\n', ('1:a', '5')),
                                  (OURS, 'TELEGRAM_TOKEN=2:b\nTELEGRAM_CHAT=6\n', ('2:b', '6'))):
            path = self.laptop.home / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            self.assertEqual(bot.credentials(), found)

    def test_cameras(self):
        """Only what gives JPEG pictures, under a path that stays the same; a closed one is told apart from none."""
        dev, names = self.dir / 'dev', self.dir / 'names'
        formats = {'video0': [b'YUYV', b'MJPG'], 'video1': [], 'video2': [b'GREY'], 'video10': [b'MJPG']}
        for name in formats:
            (names / name).mkdir(parents=True)
            (names / name / 'name').write_text(f'Camera of {name}\n')
        (dev / 'v4l/by-id').mkdir(parents=True)
        for name in formats:
            (dev / name).touch()
        (dev / 'v4l/by-id/usb-ten').symlink_to('../../video10')

        def ioctl(f, request, about):
            index, kind = struct.unpack('2I', about[:8])
            mine = formats[Path(f.name).name]
            if (request, kind) != (0xC0405602, 1) or index >= len(mine):
                raise OSError(22, 'Invalid argument')
            about[44:48] = mine[index]
        with mock.patch.object(firststart.fcntl, 'ioctl', ioctl):
            self.assertEqual(firststart.cameras(dev, names), ([('Camera of video0', str(dev / 'video0')),
                                                               ('Camera of video10', str(dev / 'v4l/by-id/usb-ten'))],
                                                              False))
            for name in formats:
                (dev / name).chmod(0)
            self.assertEqual(firststart.cameras(dev, names), ([], True))
        self.assertEqual(firststart.cameras(self.dir / 'nothing', names), ([], False))


class Script(stage.Case):
    """setup.sh alone. On its PATH are only stand-ins and the plain tools it needs."""

    def setUp(self):
        super().setUp()
        self.code = stage.clone(self.dir / 'some where' / 'wachhund')
        (self.code / '.venv').unlink()
        (self.code / '.venv/bin').mkdir(parents=True)
        stage.program(self.code / '.venv/bin/python')
        self.link = self.laptop.home / '.local/bin/wachhund'

    def tools(self, **programs):
        self.has(**{'uv': '[ "$UV_PYTHON_DOWNLOADS" = automatic ]', 'curl': 'exit 1', 'sudo': 'exit 1',
                    'systemctl': '[ "$2" != is-active ]', 'loginctl': '',
                    'id': 'case "$1" in -u) echo 1000 ;; -un) echo ada ;; -Gn) echo ada video ;; esac',
                    'tailscale': '', 'ffmpeg': 'echo " V....D libx264  H.264"', **programs})
        for name in {'sh', 'cat', 'chmod', 'dirname', 'echo', 'grep', 'ln', 'mkdir', 'mv', 'readlink', 'rm',
                     'sed', 'sha256sum', 'uname'} - set(programs):
            (Path(os.environ['PATH']) / name).symlink_to(shutil.which(name, path='/usr/bin:/bin'))

    def without(self, *names):
        for name in names:
            (Path(os.environ['PATH']) / name).unlink()

    def run_it(self, *words, system='ID=arch', code=0):
        (self.dir / 'os-release').write_text(system)
        r = subprocess.run(['sh', str(self.code / 'setup.sh'), *words], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env={**os.environ, 'OS_RELEASE': str(self.dir / 'os-release')})
        self.assertEqual(r.returncode, code, r)
        self.assertEqual(self.laptop.calls('sudo'), [])
        return r.stdout + r.stderr

    def did(self):
        """The programs it called, without those that only answer a question."""
        return [c for c in self.laptop.calls() if not re.match('id |ffmpeg |systemctl --user (show-env|is-active)', c)]

    def test_what_is_missing(self):
        """The exact commands for each system; nothing is done before everything is there."""
        fusion = ('sudo dnf install https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-'
                  '$(rpm -E %fedora).noarch.rpm')
        for system, commands in (
                ('ID=arch', ['sudo pacman -S --needed ffmpeg curl uv']),
                ('ID=endeavouros\nID_LIKE=arch', ['sudo pacman -S --needed ffmpeg curl uv']),
                ('ID=debian', ['sudo apt install ffmpeg curl pipx', 'pipx install uv']),
                ('ID=linuxmint\nID_LIKE="ubuntu debian"', ['sudo apt install ffmpeg curl pipx', 'pipx install uv']),
                ('ID=fedora', [fusion, 'sudo dnf install --allowerasing ffmpeg curl uv']),
                ('ID="rocky"\nID_LIKE="rhel centos fedora"', ['ffmpeg (with the x264 encoder)']),
                ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"', ['ffmpeg (with the x264 encoder)']),
                ('', ['uv from'])):
            with self.subTest(system):
                self.tools()
                self.without('ffmpeg', 'curl', 'uv')
                said = self.run_it(system=system, code=1)
                for command in commands:
                    self.assertIn(f'  {command}', said)
        self.tools(ffmpeg='echo " V....D libopenh264"')             # Fedora's own ffmpeg
        self.assertIn('--allowerasing ffmpeg\n', self.run_it(system='ID=fedora', code=1))
        self.tools()
        self.without('uv')
        said = self.run_it('files', system='ID=ubuntu\nID_LIKE=debian', code=1)
        self.assertIn('sudo apt install pipx\n  pipx install uv\n', said)
        self.assertEqual(self.did(), [])
        self.assertFalse((self.code / 'state').exists() or self.link.is_symlink())

    def test_with_a_token(self):
        """The first version's token is enough. Service, command and live page; a second run changes nothing."""
        file = self.laptop.home / FIRST_VERSIONS
        file.parent.mkdir(parents=True)
        file.write_text('TELEGRAM_TOKEN=1:a\nTELEGRAM_CHAT=5\n')
        self.tools()
        for _ in range(2):
            self.assertNotIn('usermod', self.run_it())
            self.assertEqual(self.link.readlink(), self.code / 'bin/wachhund')
            self.assertEqual((self.code / 'state').stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.did(), 2 * [
            'uv sync --frozen',
            f'systemctl --user enable --force --now {self.code}/wachhund.service',
            'loginctl enable-linger ada', 'tailscale status', 'tailscale serve --bg --https=8443 http://127.0.0.1:8790',
            f'python {self.code}/src/wachhund.py status'])
        self.tools(id='[ "$1" = -u ] && echo 1000 || echo ada')         # not in the camera's group
        self.assertIn('sudo usermod -aG video ada,', self.run_it('service'))
        self.tools(systemctl='exit 1', tailscale='exit 1')
        self.assertIn(f'By hand: {self.code}/bin/wachhund run', self.run_it('service'))

    def test_without_a_token(self):
        self.tools()
        self.run_it()
        self.assertEqual(self.did(), ['uv sync --frozen', f'python {self.code}/src/wachhund.py setup'])

    def test_another_one(self):
        """Two installations would share a command and a service: the one that is there stays, a dead link doesn't."""
        self.tools()
        other = self.dir / 'other/bin/wachhund'
        other.parent.mkdir(parents=True)
        other.touch()
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(other)
        self.assertIn(f'Another Wachhund is set up on this laptop: {self.dir}/other\n', self.run_it('service', code=1))
        self.assertEqual((self.link.readlink(), self.did()), (other, []))
        other.unlink()                                  # its folder was moved or deleted
        self.run_it('service')
        self.assertEqual(self.link.readlink(), self.code / 'bin/wachhund')

    def test_downloads(self):
        """What isn't exactly the right file is thrown away. Proton's tool comes only when asked for."""
        self.tools(curl='while [ "$1" != -o ]; do shift; done; echo rubbish > "$2"')
        (self.code / 'models').unlink()
        self.assertIn('models/dfine_s.onnx is not what it should be', self.run_it('files', code=1))
        self.assertEqual((list((self.code / 'models').iterdir()), len(self.laptop.calls('curl'))), ([], 1))
        self.assertIn('bin/proton-drive is not what it should be', self.run_it('proton', code=1))
        self.assertIn('https://proton.me/download/', self.laptop.calls('curl')[1])
        self.assertFalse((self.code / 'bin/proton-drive').exists())
        self.tools(curl='echo "curl: (6) Could not resolve host" >&2; exit 6')       # no connection
        said = self.run_it('files', code=1)
        self.assertIn('Could not resolve host\nmodels/dfine_s.onnx could not be fetched; the reason is above. If this '
                      'laptop is offline, connect it and run this again.\n', said)
        (self.code / 'models').rmdir()
        (self.code / 'models').symlink_to(stage.CODE / 'models')
        self.tools(uv='exit 2')
        self.assertIn('If this laptop is offline', self.run_it('files', code=1))
        self.tools(uname='echo aarch64')
        self.assertIn('64-bit Intel and AMD', self.run_it('proton', code=1))


if __name__ == '__main__':
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    unittest.main()
