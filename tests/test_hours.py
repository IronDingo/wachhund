"""What happens over hours, with a turned clock; and the loud alarm, the outbox, the outage alarm and the backup alone.

  .venv/bin/python -m unittest tests.test_hours        (about a minute; no camera, nothing leaves the laptop)
"""
import contextlib
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import stage                        # noqa: E402  (first: it keeps the real laptop out)
import backup                       # noqa: E402
import bot                          # noqa: E402
import detect                       # noqa: E402
import loud                         # noqa: E402
import outage                       # noqa: E402
import sound                        # noqa: E402
import util                         # noqa: E402
import wachhund                     # noqa: E402
from bot import Order                       # noqa: E402
from clockwork import ROOM, WALL, WINDOW, House, beam       # noqa: E402

PERSON = (0.4, 0.2, 0.6, 0.95)


class Hours(unittest.TestCase):

    def house(self, *args, **kw):
        h = House(*args, **kw)
        self.addCleanup(h.close)
        return h

    def armed(self, *args, **kw):
        h = self.house(*args, **kw)
        h.order('arm', 'now')
        h.run(12)
        self.assertEqual(len(h.heard('🟢 Armed')), 1)
        return h

    def test_quiet_room(self):
        h = self.armed()
        h.run(120)
        self.assertEqual(len(h.chat.said), 2, h.texts())          # "arming" and "armed", nothing else

    def test_mute(self):
        """What happens while it is muted comes when the mute ends, and rings if an alarm was among it."""
        h = self.armed()
        h.order('mute', '3')
        h.run(5)
        h.person = PERSON
        h.run(20)
        h.person = None
        h.run(100)
        self.assertEqual(h.heard('Person'), [])
        h.run(70)
        (t, loud), = h.heard('While I was muted')
        self.assertTrue(loud and 180 < t < 210)
        self.assertEqual(len(h.heard('🚨 Person')), 1)
        self.assertTrue(h.chat.said[-1][3])                         # the photo of the alarm is with it

    def test_unsure_second_visit(self):
        """Someone was there; two minutes later one doubtful look in the same event: it stays an alarm."""
        h = self.armed()
        h.person = PERSON
        h.run(5, ball=True)
        h.person = None
        h.run(120, ball=True)
        h.person, h.score = PERSON, 0.7
        h.run(0.3, ball=True)
        h.person = None
        h.run(20, ball=True)
        h.run(15)
        self.assertEqual([loud for _, loud in h.heard('🚨 Person')], [True], h.texts())
        self.assertEqual([e['alarm'] for e in h.w.diary], [True])

    def test_restless(self):
        """Movement that doesn't end gets its silent photo while it goes on, not only afterwards."""
        h = self.armed()
        h.run(100, ball=True)
        (t, loud), = h.heard('Movement')
        self.assertTrue(not loud and t < 60, (t, loud))

    def test_ring(self):
        """A test alarm: it leaves time to lock the phone, rings even while muted, and names what may keep it silent."""
        h = self.house()
        h.order('mute', '30')
        h.order('ring')
        h.run(8)
        self.assertEqual([loud for _, loud in h.heard('lock your phone')], [False])
        self.assertEqual(h.heard('This is how an alarm rings'), [])
        h.run(60)
        (at, said, loud), = [(t, text, loud) for t, text, loud, _ in h.chat.said if 'how an alarm rings' in text]
        self.assertTrue(loud and 10 <= at < 12, at)
        self.assertIn('muted until 08:30', said)
        causes = [said.index(words) for words in ('Do Not Disturb', 'chat is muted', 'Notifications for Telegram')]
        self.assertEqual(causes, sorted(causes))
        h.order('mute', 'off')
        h.w.orders.put(Order('ring', reply=h.chat.send, by='the laptop'))       # there he doesn't hold the phone
        h.run(1)
        self.assertEqual([loud for _, loud in h.heard('how an alarm rings')], [True, True])
        self.assertNotIn('muted until', h.chat.said[-2][1])
        h.chat.lost_at = h.clock.time()
        h.order('ring')
        h.run(20)
        self.assertEqual(len(h.heard('nothing rings now')), 1)
        self.assertEqual(len(h.heard('how an alarm rings')), 2)

    def test_armed_without_a_connection(self):
        """He gets time to read the note before the screen is locked, and a stop in that time leaves it open. The voice
        speaks again at the end only if it is still true, and only once if he arms at once."""
        h, notes, locks, said = self.house(), [], [], []
        h.w.sound = mock.Mock(on=False, lacks=lambda voice=False: '', say=lambda text, file: said.append(text))
        with (mock.patch.object(util, 'notify', notes.append),
              mock.patch.object(util, 'lock_screen', lambda: locks.append(h.clock.t))):
            def told():
                return len(notes), len(locks), len(said)
            h.chat.lost_at = h.clock.time()
            for name, seconds in (('arm', 3), ('disarm', 20)):
                h.order(name)
                h.run(seconds)
            self.assertEqual(told(), (1, 0, 1))
            h.order('arm')
            h.run(3)
            self.assertEqual(told(), (2, 0, 2))
            h.chat.lost_at = None                       # back before the 60 seconds are over
            h.run(70)
            self.assertEqual(told(), (2, 1, 2))
            h.order('disarm')
            h.run(2)
            h.chat.lost_at = h.clock.time()
            h.order('arm', 'now')
            h.run(20)
            self.assertEqual(told(), (3, 2, 3))
            h.order('disarm')
            h.order('arm')
            h.run(70)
            self.assertEqual(told(), (4, 3, 5))
            h.order('disarm')
            h.run(2)
            self.assertEqual(len(h.heard('A photo follows')), 0)
            h.chat.lost_at, h.chat.well = None, lambda: False       # it answers, but nothing has got through for long
            h.order('arm')
            h.run(2)
            self.assertIn('I don’t get through to Telegram', h.chat.said[-1][1])

    def test_a_laptop_without_extras(self):
        """What is missing is said once, silently; each order that needs it says so, too."""
        h = self.house()
        h.power = (True, None)
        nothing = Path(h.home / 'bin')
        nothing.mkdir()
        with mock.patch.dict(os.environ, PATH=str(nothing)):
            for _ in range(2):
                h.w.extras()
            h.w.loud.on = True
            for name in ('siren', 'warn', 'say', 'live'):
                h.order(name, 'hallo')
            h.run(1)
        (said, loud), = [(text, loud) for _, text, loud, _ in h.chat.said if 'some extras' in text]
        self.assertFalse(loud)
        for words in ('/siren needs', '/say and /warn need', 'Tailscale', 'on silent', 'wachhund proton'):
            self.assertIn(words, said)
        self.assertEqual([len(h.heard(w)) for w in ('No siren', 'I can’t speak', 'No live picture')], [1, 2, 1])
        self.assertIn('Power: plugged in\n', h.w.status())
        h.w.extras()                                                # everything is there but Proton: he knows that
        (h.home / 'state/lacking.json').unlink()
        (h.home / 'state/proton-on').touch()
        h.w.extras()
        self.assertEqual(len(h.heard('some extras')), 1)

    def test_noon_with_a_dead_camera(self):
        """No "all quiet" with an old picture."""
        h = self.armed('2026-12-28 11:58')
        h.w.since -= 7 * 3600
        h.run(20, camera=False)
        self.assertEqual([loud for _, loud in h.heard('no picture')], [True])
        h.w.told_at = 0.0                                           # that was hours ago
        h.run(120, camera=False)
        self.assertEqual(h.heard('All quiet'), [])
        self.assertTrue(h.heard('Camera: no picture')[0][1])

    def test_noon(self):
        h = self.armed('2026-12-28 11:58')
        h.w.since, h.w.told_at = h.w.since - 7 * 3600, 0.0
        h.run(130)
        self.assertEqual([loud for _, loud in h.heard('All quiet')], [False])

    def test_hanging_camera(self):
        """The same picture again and again is not a picture."""
        h = self.armed()
        h.run(200, jpeg=h.picture())
        (t, loud), = h.heard('it hangs')
        self.assertTrue(loud and 60 < t < 90, t)
        self.assertIn('no picture', h.w.status())
        self.assertGreater(h.w.cam.restarts, 0)
        for _ in range(3):                                          # one new picture is not yet a camera that works
            h.run(0.125)
            h.run(130, jpeg=h.picture())
        self.assertEqual([len(h.heard(w)) for w in ('it hangs', 'The camera is back')], [1, 0])
        h.run(10)
        self.assertEqual(len(h.heard('The camera is back')), 1)
        h.person = PERSON
        h.run(6)
        self.assertEqual([loud for _, loud in h.heard('🚨 Person')], [True])

    def test_broken_pictures(self):
        """The camera sends rubbish from the first moment: he hears that nobody watches."""
        h = self.house()
        h.order('arm', 'now')
        h.run(90, jpeg=b'\xff\xd8rubbish')
        self.assertEqual([loud for _, loud in h.heard('it hangs')], [True])

    def test_turned_away(self):
        """Someone turns the laptop to the wall, in a blink or slowly."""
        for steps in (1, 16):
            with self.subTest(steps=steps):
                h = self.armed()
                h.run(15)
                for k in range(1, steps + 1):                       # the room slides out of the picture
                    x = 1280 * k // steps
                    h.view = ROOM.copy()
                    h.view[:, :1280 - x], h.view[:, 1280 - x:] = ROOM[:, x:], WALL[:, :x]
                    h.run(0.125)
                h.run(40)
                self.assertEqual([loud for _, loud in h.heard('something else')], [True], h.texts())

    def test_light_is_no_move(self):
        """The light in the room changes at once, twice: the view is still the same."""
        h = self.armed()
        h.run(15)
        h.run(30, light=0.5)
        h.run(30)
        self.assertEqual(h.heard('something else'), [])
        self.assertEqual([t for t, _, loud, _ in h.chat.said if loud], [])

    def test_night(self):
        """Dark at once, movement in the dark, light again: the view is still the same."""
        h = self.armed()
        h.run(15)
        h.run(30, light=0.15)
        self.assertEqual(len(h.heard('went black')), 1)
        h.run(10, light=0.15, ball=True)                            # too dark to recognise anything
        h.view = WALL                                               # a real camera shows its own pattern in the dark
        h.run(20, light=0.08)
        self.assertEqual([loud for _, loud in h.heard('Movement in the dark')], [True], h.texts())
        h.view = ROOM
        h.run(30)
        self.assertEqual([len(h.heard(w)) for w in ('A light went on', 'something else')], [1, 0], h.texts())

    def test_dark_room(self):
        """An average brightness of 8 of 255, armed in the dark or in the evening before. Nothing rings while nobody is
        there, but somebody who walks through the room does, even if nobody could recognise them."""
        for name, evening in (('armed in the dark', 0), ('after an evening', 300)):
            with self.subTest(name):
                h, walk = self.house(), stage.walk()
                h.view = walk[0]
                h.order('arm', 'now')
                h.run(15, light=0.2 if evening else 0.06)
                for k in range(4 * evening):
                    h.run(0.25, light=0.2 - 0.14 * k / (4 * evening))
                h.run(45, light=0.06)
                self.assertEqual(len(h.heard('almost black' if not evening else 'too dark')), 1, h.texts())
                self.assertEqual(h.heard('Movement in the dark'), [], h.texts())
                for h.view in walk[60:]:
                    h.run(0.125, light=0.06)
                self.assertEqual([loud for _, loud in h.heard('Movement in the dark')], [True], h.texts())

    def test_flashes(self):
        """Fireworks, lightning or a car flash into a dark room: nothing rings. Somebody who walks through it meanwhile
        does, and at once."""
        for name, room, dark in (('sample room', stage.walk()[0], 0.06), ('painted room', ROOM, 0.1)):
            with self.subTest(name):
                h = self.house()
                h.view = room
                h.order('arm', 'now')
                h.run(12, light=dark)
                for power in (0.15, 0.5, 1.2):
                    h.flash(dark, power)
                for k in range(20):                             # headlights wander over the wall
                    h.run(0.125, light=dark + 0.6 * beam(k / 20, 0.3, 0.1))
                h.run(2, light=dark)
                self.assertEqual([text for _, text, loud in h.texts()[2:] if loud], [], h.texts())
                if room is ROOM:
                    continue
                began = h.clock.t - 1000
                for k, h.view in enumerate(stage.walk()[60::2]):
                    h.run(0.125, light=dark + 0.5 * np.exp(-(k % 30) / 5) * WINDOW)
                (at, loud), = h.heard('Movement in the dark')
                self.assertTrue(loud and at - began < 3, (at - began, loud))

    def test_light_next_door(self):
        """Light that comes into the dark room and stays, in a part of it or everywhere, and the beam of a torch, even
        if nobody is to be seen."""
        def torch(k):
            return beam(0.5 + 0.35 * np.sin(k / 4), 0.45 + 0.2 * np.sin(k / 3), 0.08)
        for name, light, soonest, latest in (('a door', lambda k: 0.2 * beam(0, 0.5, 0.2), 3, 6),
                                             ('everywhere', lambda k: 0.12, 3, 6), ('a torch', torch, 5, 8)):
            with self.subTest(name):
                h = self.house()
                h.view = stage.walk()[0]
                h.order('arm', 'now')
                h.run(12, light=0.06)
                for k in range(8 * latest):
                    h.run(0.125, light=0.06 + light(k))
                (at, loud), = h.heard('Movement in the dark')
                self.assertTrue(loud and soonest < at - 12, (at, loud))

    def test_a_coat_in_flashes(self):
        """A lamp is on, and light flashes over a coat that looks like a person, for minutes and from everywhere: it
        stays silent. Somebody who stands before it rings."""
        h, coat, chance = self.house(), (0.4, 0.3, 0.5, 0.8), np.random.default_rng(11)
        h.view = stage.walk()[0]
        h.order('arm', 'now')
        h.run(16, light=0.5)
        h.w.detector = lambda img, floor=0.35: [detect.Hit('person', 0.95, h.person or coat)]
        for power in 7 * (0.2, 0.6, 1.5):
            where = beam(chance.uniform(0.5, 0.8), chance.uniform(0.3, 0.6), chance.uniform(0.2, 0.5))
            h.flash(0.5, power * chance.uniform(0.4, 1), int(chance.integers(3, 9)), where, chance.uniform(2, 7))
        self.assertEqual([text for _, text, loud in h.texts() if loud], [])
        h.person = PERSON
        h.run(3, light=0.5)
        self.assertEqual([loud for _, loud in h.heard('🚨 Person')], [True])

    def test_somebody_was_there_already(self):
        """Somebody stands in the picture when it is armed, as in everybody's first test. As soon as they wave, it
        rings."""
        h, (x, y), n = self.house(), (0.66, 0.34), 0.33
        h.view = stage.walk()[120]
        h.w.detector = lambda img, floor=0.35: [detect.Hit('person', 0.95, (0.5, 0.03, 0.68, 0.91))]
        h.order('arm', 'now')
        h.run(16)
        self.assertEqual(h.heard('🚨 Person'), [], 'so far as still as a coat')
        for k in range(16):
            up, img = -1 + 0.9 * np.sin(k / 3), stage.walk()[120].copy()
            hand = int(x * stage.W + n * stage.H * np.cos(up)), int(y * stage.H + n * stage.H * np.sin(up))
            h.view = cv2.line(img, (int(x * stage.W), int(y * stage.H)), hand, (120, 115, 110), 34, cv2.LINE_AA)
            h.run(0.125)
        self.assertEqual([loud for _, loud in h.heard('🚨 Person')], [True])

    def test_dusk_and_dawn(self):
        """An evening and a morning in two rooms, one of them with little contrast. A coat hangs there that looks like a
        person. All of it stays silent."""
        for name, room in (('sample room', stage.walk()[0]), ('little contrast', ROOM)):
            with self.subTest(name):
                h = self.house()
                h.view = room
                h.order('arm', 'now')
                h.run(15, light=0.5)
                h.w.detector = lambda img, floor=0.35: [detect.Hit('person', 0.95, (0.4, 0.3, 0.5, 0.8))]
                evening = [0.5 - 0.44 * k / 400 for k in range(400)]
                for light in evening + [0.06] * 100 + evening[::-1]:
                    h.run(0.25, light=light)
                h.run(15, light=0.5)
                self.assertEqual([loud for _, loud in h.heard('too dark to recognise')], [False], h.texts())
                self.assertEqual([text for _, text, loud in h.texts() if loud], [])

    def test_covered(self):
        """Something is put over the lens. It rings even if light still comes through and the room was dim before."""
        for light in (1.0, 0.45):
            with self.subTest(light):
                h = self.house()
                h.order('arm', 'now')
                h.run(20, light=light)
                h.view = np.full_like(ROOM, 127)
                h.run(5, light=light)
                self.assertEqual([loud for _, loud in h.heard('went black at once')], [True], h.texts())

    def test_no_outage_alarm(self):
        """ntfy.sh doesn't answer: he hears that this net is missing, once, and the status doesn't claim otherwise."""
        h = self.armed()
        h.w.outage.failing = h.clock.time() - 60
        h.run(30)
        self.assertEqual(h.heard('ntfy.sh does not answer'), [])
        h.run(200)
        self.assertEqual([loud for _, loud in h.heard('ntfy.sh does not answer')], [True])
        self.assertIn('NOT set', h.w.status())

    def test_state_on_a_full_disk(self):
        """The state couldn't be written to the disk; after a restart it still guards."""
        h = self.house()
        save = util.save

        def full(path, data):
            if h.home in path.parents:
                raise OSError(28, 'No space left on device')
            save(path, data)
        with mock.patch.object(util, 'save', full):
            h.order('arm', 'now')
            h.run(12)
        self.assertFalse((h.home / 'state/state.json').exists())
        again = House(home=h.home)
        try:
            again.w.restore()
            again.run(12)
            self.assertEqual(len(again.heard('Armed again after a restart')), 1)
        finally:
            for p in again.patches:
                p.stop()

    def test_first_start_after_an_update(self):
        """The state as the first version left it, without the time in it: armed stays armed."""
        h = self.house()
        util.save(h.home / 'state/state.json',
                  {'mode': 'armed', 'since': 1e9, 'lock_seen': True, 'boot': util.boot_id()})
        h.w.restore()
        h.run(12)
        self.assertEqual(len(h.heard('Armed again after a restart')), 1)
        self.assertTrue(h.w.lock_seen)

    def test_tidy(self):
        """The oldest go first, those of alarms last; what waits to be sent or copied stays."""
        h = self.house()
        w, day = h.w, h.home / 'recordings/2026-12-20'
        day.mkdir(parents=True)
        names = ['alarm.mp4', 'plain1.mp4', 'plain2.mp4', 'sending.mp4', 'copying.mp4', 'plain3.mp4', 'new.mp4']
        for k, name in enumerate(names):
            (day / name).write_bytes(b'x' * 100_000)
            at = h.clock.time() - (60 if name == 'new.mp4' else 86400 - k)
            os.utime(day / name, (at, at))
        w.diary.append({'alarm': True, 'clips': ['2026-12-20/alarm.mp4'], 'photo': ''})
        w.bot.held = lambda: {str(day / 'sending.mp4')}
        w.backup.held = lambda: {str(day / 'copying.mp4')}
        left = lambda: sorted(p.stem for p in day.iterdir())        # noqa: E731
        w.cfg['storage'].update(max_gb=0.00055, min_free_gb=0.0)
        w.tidy()
        self.assertEqual(left(), ['alarm', 'copying', 'new', 'plain3', 'sending'])
        w.cfg['storage'].update(max_gb=0.0)
        w.tidy()
        self.assertEqual(left(), ['copying', 'new', 'sending'])
        w.cfg['storage'].update(max_gb=3.0, keep_days=0.5)
        w.tidy()
        self.assertEqual(left(), ['copying', 'new', 'sending'])


class Lock(unittest.TestCase):
    """Unlocking switches it off, but only if it was him. Every way in which an "unlocked" can be wrong."""

    def house(self, lock=('Hyprland a', True), armed=True):
        h = House()
        self.addCleanup(h.close)
        h.lock = lock
        if armed:
            h.order('arm', 'now')
            h.run(12)
        return h

    def test_he_unlocks_it(self):
        for name in ('Hyprland a', 'logind 1 2'):
            with self.subTest(name):
                h = self.house((name, True))
                self.assertEqual([loud for _, loud in h.heard('🟢 Armed')], [False], h.texts())
                h.run(60, camera=False)
                h.lock = (name, False)
                h.run(4)
                self.assertEqual([loud for _, loud in h.heard('unlocked with your password')], [True])
                self.assertEqual(h.w.mode, 'off')

    def test_what_proves_nothing(self):
        """The lock that was seen closed is not the one that is open now: it stays armed and says so, once."""
        for before, after in (('logind 1 2', 'logind 3 2'),         # logind was restarted: it has forgotten it
                              ('logind 1 2', 'logind 1 4'),         # the session ended, another one began by itself
                              ('Hyprland a', 'Hyprland b'),         # Hyprland crashed and came back
                              ('Hyprland a', 'logind 1 2')):        # it crashed, and only logind is left
            with self.subTest(before=before, after=after):
                h = self.house((before, True))
                h.lock = (after, False)
                h.run(50, camera=False)
                self.assertEqual((h.w.mode, h.heard('can’t tell any more')), ('armed', []))
                h.run(300, camera=False)
                self.assertEqual((h.w.mode, [loud for _, loud in h.heard('can’t tell any more')]), ('armed', [True]))
                h.lock = (after, True)                              # he locks the new one, and later unlocks it
                h.run(5)
                h.lock = (after, False)
                h.run(5)
                self.assertEqual(h.w.mode, 'off')

    def test_one_look_is_not_enough(self):
        """KDE closes and opens at once when its lock can't start; an answer can be wrong once."""
        h = self.house(('logind 1 2', False))
        for closed in (True, False) * 3:
            h.lock = ('logind 1 2', closed)
            h.run(1)
        h.run(10)
        self.assertEqual((h.w.mode, h.w.lock_seen), ('armed', ''))
        h = self.house(('logind 1 2', True))
        for lock in (('logind 1 2', False), ('', None)) * 3:
            h.lock = lock
            h.run(1)
        h.lock = ('logind 1 2', True)
        h.run(10)
        self.assertEqual(h.w.mode, 'armed')

    def test_nobody_can_tell(self):
        """A desktop that doesn't tell, or no answer at all: he hears that when he arms, and nothing disarms."""
        for lock in (('logind 1 2', False), ('', None)):
            with self.subTest(lock):
                h = self.house(lock)
                (said, loud), = [(text, loud) for _, text, loud, _ in h.chat.said if '🟢 Armed' in text]
                self.assertIn('I can’t tell when you unlock this laptop: switch me off with /disarm.', said)
                self.assertTrue(loud)
                h.run(600, camera=False)
                self.assertEqual((h.w.mode, h.heard('can’t tell any more')), ('armed', []))

    def test_hyprland_would_know(self):
        h = self.house(('Hyprland a', False))
        said, = [text for _, text, _, _ in h.chat.said if '🟢 Armed' in text]
        self.assertIn('The screen is not locked.', said)
        self.assertNotIn('can’t tell', said)

    def test_no_time_without_a_password(self):
        """KDE opens a lock that closed by itself without the password at first: it is told to lock, once."""
        h = self.house(('logind 1 2', False))
        h.lock = ('logind 1 2', True)
        h.run(20)
        self.assertEqual(h.ordered, 1)
        self.assertEqual(self.house(('Hyprland a', True)).ordered, 0)

    def test_the_program_was_restarted(self):
        """The lock is still known. If it was opened meanwhile, that was him; another one proves nothing."""
        for now, mode in (('logind 1 2', 'off'), ('logind 3 2', 'armed')):
            with self.subTest(now):
                first = self.house(('logind 1 2', True))
                again = House(home=first.home)
                self.addCleanup(again.close)
                again.lock = (now, False)
                again.w.restore()
                again.run(20)
                self.assertEqual(len(again.heard('Armed again after a restart')), mode == 'armed')
                self.assertEqual(again.w.mode, mode)

    def test_the_laptop_was_restarted(self):
        """That switches it off only where starting takes the disk password. Elsewhere a burglar could do it."""
        for password, mode in ((True, 'off'), (False, 'armed')):
            with self.subTest(password=password):
                h = self.house(armed=False)
                h.disk_password = password
                util.save(h.home / 'state/state.json', {'mode': 'armed', 'boot': 'an earlier one', 'at': 1e9})
                h.w.restore()
                h.run(15)
                self.assertEqual(h.w.mode, mode)
                self.assertEqual([loud for _, loud in h.heard('started again while I was armed')], [True])
                self.assertEqual(len(h.heard('This is what I see')), mode == 'armed')


class OnSilent(unittest.TestCase):
    """What rings on silent and in Do Not Disturb as well, and what ends that."""

    def armed(self, on=True):
        h = House()
        self.addCleanup(h.close)
        h.w.loud.on = on
        h.order('arm', 'now')
        h.run(12)
        self.assertEqual([news for news in h.rang() if news], [])
        return h

    def test_what_rings(self):
        """What rings in Telegram, together with it. Not what comes silently there, and not a note about myself."""
        h = self.armed()
        h.run(50, ball=True)
        self.assertEqual([loud for _, loud in h.heard('Movement')], [False])
        h.w.trouble('disk', 'The disk is full.')
        self.assertEqual([loud for _, loud in h.heard('disk is full')], [True])
        h.power = False, 80
        h.run(2)
        self.assertEqual([(words.split(',')[0], again) for words, again in h.rang()], [('Power gone', True)])
        h.person = PERSON
        h.run(4)
        (words, again), = h.rang()
        self.assertRegex(words, r'^Person, \d\d:\d\d:\d\d$')
        self.assertTrue(again)
        self.assertIn('seen', h.chat.buttons[[text[:8] for _, text, *_ in h.chat.said].index('🚨 Person')])

    def test_warning_after_arming(self):
        """Something is wrong with the first photo, so it rings. But he has only just left: once is enough."""
        h = House()
        self.addCleanup(h.close)
        h.w.loud.on, h.power = True, (False, 80)
        h.order('arm', 'now')
        h.run(12)
        self.assertEqual([loud for _, loud in h.heard('🟢 Armed, with a warning')], [True], h.texts())
        (words, again), = [news for news in h.rang() if news]
        self.assertTrue(words.startswith('Armed, with a warning, ') and not again)

    def test_muted(self):
        """Nothing rings while it is muted. Then it does, if there was an alarm; for a note Telegram is enough."""
        for alarm in (True, False):
            with self.subTest(alarm=alarm):
                h = self.armed()
                h.order('mute', '1')
                h.run(1)
                self.assertEqual(h.rang(), [None] * 2)          # it ends what rings now
                if alarm:
                    h.person = PERSON
                else:
                    h.w.trouble('disk', 'The disk is full.')
                h.run(5)
                self.assertEqual(h.rang(), [])
                h.w.muted_until = h.clock.time()
                h.run(2)
                self.assertEqual([loud for _, loud in h.heard('While I was muted')], [True])
                self.assertEqual(h.rang(), [('While I was muted', True)] * alarm)

    def test_what_ends_it(self):
        """Whatever he does on his phone, unlocking the laptop, and switching off. Not an order from the laptop: there
        it may be a program that asks for the status."""
        h = self.armed()
        for order in ('seen', 'status', 'nonsense'):
            h.order(order)
            h.run(1)
            self.assertEqual(h.rang(), [None], order)
        h.w.orders.put(Order('status', reply=h.chat.send, by='the laptop'))
        h.run(1)
        self.assertEqual(h.rang(), [])
        h.lock = 'Hyprland a', False
        h.run(4)
        self.assertEqual((h.w.mode, h.rang()), ('off', [None]))
        h.w.restore()                                   # started again before all of it was taken back
        self.assertEqual(h.rang(), [None])

    def test_set_up(self):
        """Off until he has heard it himself, on silent."""
        h = self.armed(on=False)
        h.person = PERSON
        h.run(5)
        h.person = None
        self.assertEqual([loud for _, loud in h.heard('🚨 Person')], [True])
        self.assertEqual(h.rang(), [])
        h.order('phone')
        h.run(1)
        self.assertIn(h.w.topic, h.chat.said[-1][1])
        h.order(*h.chat.buttons[-1][0].split())
        h.run(8)
        self.assertEqual(h.rang(), [None] * 2)          # time to lock the phone
        h.run(4)
        self.assertEqual([again for _, again in h.rang()], [True])
        yes, no = h.chat.buttons[-1]
        for order, on in ((no, False), (yes, True), ('phone off', False)):
            h.order(*order.split())
            h.run(1)
            self.assertEqual(h.w.loud.on, on, order)
            self.assertIn(f"Rings on silent: {'yes' if on else 'no'}", h.w.status())

    def test_barks_by_itself(self):
        """Somebody stays, or comes back, and he doesn't react: a spoken warning, then the siren, once. Any reaction
        calls it off, and so does a mute. By default the laptop leaves it at ringing."""
        def walk(h, seconds):
            for n in range(seconds):
                h.person = (n % 4 / 5, 0.2, n % 4 / 5 + 0.2, 0.95)
                h.run(1)
            h.person = None
        for case, noise in (('stays', ['warn', 'siren']), ('comes back', ['warn', 'siren']), ('off', []), ('muted', []),
                            ('reacts', []), ('reacts late', ['warn'])):
            with self.subTest(case), mock.patch.object(wachhund, 'HOWL', 5):
                h, made = self.armed(), []
                h.w.sound = mock.Mock(on=False, warn=lambda made=made: made.append('warn'),
                                      siren=lambda made=made: made.append('siren'))
                if case != 'off':
                    h.w.cfg['alerts']['bark_after_seconds'] = 4
                h.w.muted_until = h.clock.time() + 60 * (case == 'muted')
                walk(h, 2)
                if case == 'reacts':
                    h.order('status')
                if case == 'comes back':
                    h.run(10)
                self.assertEqual(made, [])
                walk(h, 4)
                self.assertEqual(made, noise[:1])
                if case == 'reacts late':
                    h.order('status')
                walk(h, 5)
                self.assertEqual(made, noise)

    def test_test_ring(self):
        """/ring sounds like a real alarm, on silent too, and ends with the button."""
        h = self.armed()
        h.chat.lost_at = h.clock.time()                 # ntfy may still be there
        h.order('ring')
        h.run(12)
        self.assertEqual([news and news[1] for news in h.rang()], [None, True])
        self.assertEqual(h.chat.buttons[-1], ['seen'])


class Alone(unittest.TestCase):
    """For one part of the program alone, in real time."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='wachhund-test-'))
        self.ram = util.ram(self.home)
        self.world = stage.World()
        self.log = []
        self.addCleanup(self.clean)

    def clean(self):
        self.world.shutdown()
        self.world.server_close()
        for p in self.home.rglob('*'):
            with contextlib.suppress(FileNotFoundError):        # a thread may still be at work in there
                p.chmod(0o700)
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.ram)


class Loud(Alone):
    """The loud alarm. The stand-in for ntfy knows what will ring in the next minutes, so nobody has to wait for it."""

    def setUp(self):
        super().setUp()
        p = mock.patch.multiple(loud, SETTLE=0.3, LISTEN=0.05)
        p.start()
        self.addCleanup(p.stop)
        self.world.batch, self.reacted = 0.2, 0

    def loud(self, run=True):
        def answered():
            self.reacted += 1
            a.stop()
        a = loud.Loud('topic', self.home / 'loud.json', self.log.append, answered, self.world.url)
        if run:
            threading.Thread(target=a.run, daemon=True).start()
        return a

    def rings(self, alarm, count, seconds=5):
        """Wait until the alarm has done its part and so many rings are to come in all: (seconds from now, words)."""
        end = time.time() + seconds
        while (len(got := self.world.rang(time.time() + 3600)) != count or alarm.busy()) and time.time() < end:
            time.sleep(0.02)
        self.assertFalse(alarm.busy())
        self.assertEqual(len(got), count, got)
        return [(round(at - time.time()), words) for at, words, _ in got]

    def test_until_he_reacts(self):
        """It rings at once, and again and again for ten minutes; not even a laptop that is gone stops that. ntfy learns
        a few words. The button in ntfy ends it."""
        a = self.loud()
        a.ring('🚨 Person, 20:57:03')
        got = self.rings(a, 1 + len(loud.AGAIN))
        self.assertEqual([at for at, _ in got], [0, *loud.AGAIN])
        self.assertEqual({words for _, words in got}, {'Person, 20:57:03'})
        self.assertLessEqual(got[-1][0], 600)
        for _, _, headers in self.world.rang(time.time() + 3600):
            self.assertEqual((headers['Title'], headers['Priority']), ('Wachhund', 'urgent'))
        time.sleep(0.3)
        self.assertEqual(self.reacted, 0)
        self.world.press(self.world.rang()[0])
        self.rings(a, 1)
        self.assertEqual(self.reacted, 1)

    def test_next_alarm(self):
        """Another alarm while it still rings: it rings at once, and the series gets longer, not twice as dense."""
        a = self.loud()
        a.ring('🚨 Person, 20:57:03')
        first = self.rings(a, 1 + len(loud.AGAIN))
        with mock.patch.object(loud, 'AGAIN', tuple(s + 5 for s in loud.AGAIN) + (700,)):       # five seconds later
            a.ring('🔌 Power gone, 20:57:08: unplugged, or a power cut.')
            got = self.rings(a, len(first) + 2)
        self.assertEqual([words for at, words in got if at in (0, 700)],
                         ['Person, 20:57:03', 'Power gone, 20:57:08', 'Power gone, 20:57:08'])
        a.stop()
        self.rings(a, 2)
        a.ring('🚨 Person, 21:30:00')                    # after he has reacted, the next one rings like the first
        self.rings(a, 2 + len(first))

    def test_halfway(self):
        """Only some of the rings lie at ntfy yet. If he reacts now, the others don't follow. If the program is killed,
        those come all the same, and started again it can still take them back."""
        for killed in (False, True):
            with self.subTest(killed=killed):
                self.world.ntfy.clear()
                a = self.loud(run=False)
                a.turn(True)
                a.ring('🚨 Person, 20:57:03')
                a.read(0)
                for _ in range(4):                      # the first ring, and three more laid ready
                    a.step()
                self.assertEqual(len(self.world.rang(time.time() + 3600)), 4)
                if killed:
                    a = self.loud()
                    self.assertTrue(a.on)
                    self.world.press(self.world.rang()[0])
                else:
                    a.stop()
                    threading.Thread(target=a.run, daemon=True).start()
                self.rings(a, 1)
                self.assertEqual(len(self.world.ntfy), 4 + 3 + killed)          # three taken back, and his button

    def test_no_internet(self):
        """Without internet it goes on trying, says so once, and rings late. If he reacts meanwhile, it doesn't."""
        a, self.world.down = self.loud(), True
        a.ring('🚨 Person, 20:57:03')
        time.sleep(0.3)
        self.assertTrue(a.busy() and a.failing)
        self.world.down = False
        self.rings(a, 1 + len(loud.AGAIN))
        self.assertFalse(a.failing)
        self.assertEqual(len(self.log), 1, self.log)
        a.stop()
        self.rings(a, 1)
        self.world.down = True
        a.ring('🚨 Person, 21:30:00')
        time.sleep(0.3)
        a.stop()
        self.world.down = False
        time.sleep(3)
        self.rings(a, 1)

    def test_old_press(self):
        """He ended an earlier alarm in ntfy. That must not silence the next one, even if ntfy doesn't say how late it
        is there."""
        a, unknown = self.loud(), mock.patch.object(requests.Response, 'json', mock.Mock(side_effect=ValueError))
        for n, clock in enumerate((contextlib.nullcontext(), unknown)):
            with self.subTest(n), clock:
                a.ring('🚨 Person, 20:57:03')
                self.rings(a, n + 1 + len(loud.AGAIN))
                time.sleep(0.2)
                self.assertEqual(self.reacted, n)
                self.world.press(self.world.rang()[-1])
                self.rings(a, n + 1)
                time.sleep(1)                           # ntfy counts in whole seconds

    def test_daily_limit(self):
        """ntfy.sh takes 250 messages a day. The outage alarm needs its share of what is left, so the rings get fewer;
        and when nothing is left, it doesn't ask again and again."""
        for left, rings in ((250, 1 + len(loud.AGAIN)), (20, 1 + 3), (6, 1)):
            with self.subTest(left=left):
                self.world.ntfy.clear()
                self.world.left = left, 3600            # until tomorrow the outage alarm sends seven more
                a = self.loud()
                a.ring('🚨 Person, 20:57:03')
                self.rings(a, rings)
                time.sleep(0.2)
                a.stop()
                self.rings(a, 1)
                self.assertGreaterEqual(self.world.left[0], min(left - 1, 3600 // outage.EVERY))
        self.world.left = 0, 3600
        a.ring('🚨 Person, 20:57:03')
        time.sleep(0.3)
        self.assertTrue(a.failing and not a.busy())
        self.assertIn('429', self.log[-1])


class Trouble(Alone):
    """The outbox, the outage alarm and the backup, each alone, in real time."""

    def bot(self, send=True):
        b = bot.Bot('TEST:TOKEN', 42, self.home / 'outbox', self.ram / 'outbox', queue.Queue(), self.log.append,
                    self.world.url)
        for lane in b.lanes if send else ():
            threading.Thread(target=b._send_loop, args=(lane,), daemon=True).start()
        return b

    def test_refused_picture_on_a_full_disk(self):
        """The outbox lives in memory because the disk is full; a refused picture there must not jam it."""
        b = self.bot()
        (self.home / 'outbox/now').chmod(0o500)
        self.world.refuse = 'sendPhoto'
        b.send('first', photo=b'\xff\xd8picture', loud=True)
        b.send('second')
        self.world.wait(lambda m: m[2].get('text') == 'second', 8, 'the message behind it')
        self.world.wait(lambda m: 'refused' in m[2].get('text', '') and 'first' in m[2]['text'], 8, 'its words')
        time.sleep(0.5)
        self.assertEqual(b.waiting(), 0)

    def test_memory_outlives_a_restart(self):
        b = self.bot(send=False)
        (self.home / 'outbox/now').chmod(0o500)
        b.send('while the disk was full')
        self.assertEqual(b.waiting('now'), 1)
        self.bot()                                                  # the program starts again
        self.world.wait(lambda m: 'disk was full' in m[2].get('text', ''), 5, 'the message from before')

    def test_missing_clip(self):
        """A clip that is gone: its words come, and the next one goes out."""
        b = self.bot()
        b.send('🎞 lost', video=self.home / 'gone.mp4')
        self.world.wait(lambda m: 'lost' in m[2].get('text', ''), 5, 'the words of the lost clip')

    def test_unreadable_picture(self):
        """A picture that can't even be opened: its words come, and the next message goes out."""
        b = self.bot(send=False)
        b.send('odd', photo=b'x', loud=True)
        picture, = (self.home / 'outbox/now').glob('*.jpg')
        picture.unlink()
        picture.mkdir()
        b.send('next')
        self.bot()
        words = self.world.wait(lambda m: 'odd' in m[2].get('text', ''), 8, 'its words')
        self.assertEqual(words[2]['disable_notification'], 'false')
        self.world.wait(lambda m: m[2].get('text') == 'next', 8, 'the next message')

    def test_well(self):
        """Telegram silent, or an alarm that has been waiting for ten minutes: he can't be reached."""
        b = self.bot(send=False)
        self.assertFalse(b.well())
        b.reached = time.monotonic()
        self.assertTrue(b.well())
        b.send('waiting')
        self.assertTrue(b.well())
        with mock.patch.object(bot, 'LONG', 0.05):
            time.sleep(0.1)
            b.reached = time.monotonic()
            self.assertFalse(b.well())
            b.alone.update(b._jobs('now'))                          # its words went ahead: that one doesn't count
            self.assertTrue(b.well())

    def test_everything_full(self):
        """Neither the disk nor the memory takes a message: that is logged, and the watch goes on."""
        b = self.bot(send=False)
        (self.home / 'outbox/now').chmod(0o500)
        (self.ram / 'outbox').chmod(0o500)
        try:
            b.send('lost', photo=b'x', loud=True)
        finally:
            (self.ram / 'outbox').chmod(0o700)
        self.assertEqual(b.waiting(), 0)

    def test_one_that_never_gets_through(self):
        """Telegram answers, only one picture always fails: its words come, and the others aren't held up."""
        with mock.patch.object(bot, 'TRIES', 2):
            b = self.bot()
            self.world.choke = 'bad'
            b.reached = time.monotonic()
            b.send('bad', photo=b'x', loud=True)
            words = self.world.wait(lambda m: 'get through' in m[2].get('text', ''), 15, 'its words')
            self.assertIn('bad', words[2]['text'])
            b.send('good')
            self.world.wait(lambda m: m[2].get('text') == 'good', 3, 'the message behind it')
            time.sleep(0.5)
            self.assertEqual(b.waiting('now'), 1)
            self.assertTrue(b.well())

    def test_idle_connection(self):
        """The other end dropped the idle connection without a word: that must not cost the next message a second."""
        with mock.patch.object(bot, 'IDLE', 0.2):
            b, self.world.stale = self.bot(), 0.3
            for text in ('one', 'two'):
                start = time.time()
                b.send(text, loud=True)
                got = self.world.wait(lambda m, text=text: m[2].get('text') == text, 5, text)
                self.assertLess(got[0] - start, 0.4)
                time.sleep(0.6)
            self.assertEqual(self.log, [])

    def test_outage_alarm_needs_telegram(self):
        """No sign of life goes to ntfy while alarms can't get out: the warning there must ring."""
        well = threading.Event()
        with mock.patch.object(outage, 'SETTLE', 0):
            o = outage.Outage('t', self.log.append, well.is_set, self.world.url, due=900, every=0.05)
            o.start()
            well.set()
            o.set(True)
            time.sleep(0.5)
            self.assertTrue(o.ready())
            well.clear()
            time.sleep(0.2)
            n = len(self.world.ntfy)
            self.assertGreater(n, 3)
            time.sleep(0.5)
            self.assertEqual(len(self.world.ntfy), n)
            o.set(False)
            time.sleep(0.3)
            self.assertEqual(self.world.ntfy[-1][1], 'DELETE')
            self.assertFalse(o.ready())

    def test_speaker(self):
        """A siren stopped on purpose is no broken speaker; a player that fails is. (Silent, with a stand-in.)"""
        told, player = [], self.home / 'bin/pw-play'
        player.parent.mkdir()
        player.write_text('#!/bin/sh\ntrap "exit 1" TERM\nsleep 3 & wait\n')
        player.chmod(0o700)
        with (mock.patch.dict(os.environ, PATH=f"{player.parent}:{os.environ['PATH']}"),
              mock.patch.object(sound, 'pactl', lambda *args: '')):
            s = sound.Sound(self.home, self.log.append, told.append)
            s.siren()
            time.sleep(1)
            self.assertTrue(s.on)
            s.stop()
            time.sleep(0.5)
            self.assertEqual((s.on, told), (False, []))
            for name in ('pw-play', 'paplay', 'aplay'):
                stage.program(player.with_name(name), 'exit 1')
            s.siren()
            time.sleep(0.5)
            self.assertEqual(['speaker does not work' in t for t in told], [True])

    def test_backup_trouble(self):
        """One file that always fails doesn't hold up the others; an expired sign-in is told even after a hiccup."""
        (self.home / 'state').mkdir()
        (self.home / 'state/proton-on').touch()
        told, sent, signed = [], [], threading.Event()
        signed.set()
        b = backup.Backup(self.home, 'none', 'Wachhund', 30, self.log.append, told.append)

        def drive(*args, timeout=300):
            if not signed.is_set():
                raise backup.SignedOut('You need to login first')
            if args[0] == 'upload':
                if 'bad' in args[-2]:
                    raise OSError('no')
                sent.append(Path(args[-2]).name)
            return '[]'
        b.drive, b._pause = drive, lambda seconds: time.sleep(0.02)
        day = self.home / 'recordings/2026-12-27'
        day.mkdir(parents=True)
        for name in ('bad.mp4', 'one.mp4', 'two.mp4'):
            (day / name).touch()
        b.add(*(day / n for n in ('bad.mp4', 'one.mp4', 'two.mp4')))
        b.start()
        time.sleep(0.6)
        self.assertEqual(sent, ['one.mp4', 'two.mp4'])
        self.assertEqual(b.held(), {str(day / 'bad.mp4')})
        self.assertEqual(told, [])
        signed.clear()
        time.sleep(0.4)
        self.assertEqual(sum('new sign-in' in t for t in told), 1, told)
        b._pause = lambda seconds: time.sleep(9e6)      # its thread rests now, so that the folder can go
        time.sleep(0.2)


if __name__ == '__main__':
    unittest.main()
