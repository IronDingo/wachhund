"""What the program knows about the laptop, and what it does where something is missing.

  .venv/bin/python -m unittest tests.test_laptop        (some seconds; no camera, no sound, nothing leaves the laptop)
"""
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import stage                        # noqa: E402  (first: it keeps the real laptop out)
import util                         # noqa: E402


class Case(unittest.TestCase):
    """A laptop of its own for every test; self.has(...) = only these programs are installed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='wachhund-test-')
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.laptop = stage.Laptop(self.dir / 'laptop')
        self.set(mock.patch.dict(os.environ, self.laptop.env))
        self.set(mock.patch.object(util, 'SYSTEMD', self.laptop.folder / 'systemd'))

    def set(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def has(self, **programs):
        """Only these are installed: name=script."""
        folder = Path(tempfile.mkdtemp(dir=self.dir))
        for name, script in programs.items():
            stage.program(folder / name.replace('_', '-'), script)
        os.environ['PATH'] = str(folder)


class Lock(Case):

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


class Power(Case):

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


if __name__ == '__main__':
    unittest.main()
