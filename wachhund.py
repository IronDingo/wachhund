#!/usr/bin/env python3
"""Wachhund: the laptop guards the flat.

  wachhund status          what it is doing
  wachhund arm [now]       switch on: locks the laptop, 60 seconds to leave ("now" = at once)
  wachhund disarm          switch off: the camera is closed, its light goes out
  wachhund photo | clip    a picture or ten seconds of video to Telegram
  wachhund events          the last events
  wachhund phone           sends the instructions for the outage alarm to Telegram (once)
  wachhund proton          connects the Proton Drive backup (once; opens the browser)
  wachhund run             the service itself (systemd starts it)

One thread, the loop in run(), owns everything that happens; the others only bring pictures and orders, or carry
messages and copies away. No sound is ever recorded.
"""
import collections
import contextlib
import http.client
import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import util
from util import survive

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get('WACHHUND_HOME', HERE))      # the tests run in a folder of their own

PRE_ROLL = 5            # a clip starts this many seconds before the movement
QUIET = 8               # an event ends after so many seconds without movement
WARM_UP = 3             # the camera settles and learns the room
DISPLAY_OFF = 7         # locking turns the display off after five seconds: that change of light is no movement
LOOK_EVERY = 0.12       # seconds between two looks for movement
DETECT_EVERY = 0.3      # seconds between two looks for people while something moves
SURE = 0.85             # one look is enough above this score, otherwise it takes two
FOLLOW_UPS = (4, 12)    # more photos so many seconds after an alarm, in case the clip never makes it out

HELP = """/arm – switch on: locks the laptop, 60 seconds to leave (“/arm now” = at once)
/disarm – switch off, the camera is closed (unlocking the laptop does the same)
/photo – a picture now
/clip – ten seconds of video now
/live – the live picture, on your own devices only
/status – what I'm doing
/events – what happened
/mute 30 – no messages for 30 minutes, I keep recording (“/mute off” ends it)
/siren – 30 seconds of siren from the laptop (“/siren off” stops it)
/warn – a spoken warning in German
/say … – the laptop says your words (good for a dog, too)
/phone – set up the alarm for when the laptop itself is gone"""

MENU = [(line.split(' – ')[0].split()[0].lstrip('/'), line.split(' – ')[1].split(':')[0].split(' (')[0][:60])
        for line in HELP.splitlines()]
WORDS = {'person': '🚨 Person', 'dark': '🚨 Movement in the dark', 'dog': '🐕 Dog', 'cat': '🐈 Cat',
         'movement': 'Movement, nobody recognised'}


@dataclass
class Event:
    start: float                                        # clock time
    last: float                                         # the last movement or person (monotonic)
    clip: object = None
    kind: str = 'movement'
    alarm_at: float = 0.0                               # 0 = no alarm (yet)
    follow: list = field(default_factory=lambda: list(FOLLOW_UPS))
    sightings: list = field(default_factory=list)       # when a person was seen (monotonic)
    peak: tuple = (0.0, None)                           # the picture with the most movement
    clips: list = field(default_factory=list)           # names, for the diary
    ready: list = field(default_factory=list)           # finished clips of an event without an alarm
    sent: int = 0
    photo: str = ''

    def entry(self):
        """Its line in the diary."""
        return {'start': self.start, 'end': time.time(), 'kind': self.kind, 'alarm': bool(self.alarm_at),
                'clips': self.clips, 'photo': self.photo}


class Wachhund:
    def __init__(self, home=HOME):
        from backup import Backup
        from bot import Bot, credentials
        from camera import Camera
        from detect import Detector
        from motion import Motion
        from outage import Outage, topic
        from sound import Sound

        self.home, self.code, self.log = home, HERE, util.log
        log = util.log
        self.cfg = cfg = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
        self.recordings, self.states = home / 'recordings', home / 'state'
        for d in (self.recordings, self.states):
            d.mkdir(exist_ok=True, mode=0o700)
        self.orders = queue.Queue()
        test = cfg.get('test', {})                      # other addresses, for the tests
        token, chat = credentials(test.get('credentials', '~/.config/telegram/credentials.env'))
        self.bot = Bot(token, chat, self.states / 'outbox', self.orders, log,
                       test.get('telegram', 'https://api.telegram.org'))
        self.cam = Camera(cfg['camera'], PRE_ROLL + 4)
        self.motion, self.detector = Motion(), Detector()
        self.sound = Sound(self.states, log, test.get('volume', 100))
        self.topic = topic(self.states / 'ntfy-topic')
        self.outage = Outage(self.topic, log, test.get('ntfy', 'https://ntfy.sh'))
        self.backup = Backup(home, test.get('proton', HERE / 'bin/proton-drive'), cfg['backup']['folder'],
                             cfg['backup']['keep_days'], log, lambda text: self.tell(text, loud=True))
        self.awake = util.StayAwake()
        self.owner, self.web_host = tailscale()

        self.mode, self.since, self.arm_at = 'off', time.time(), 0.0
        self.announce = ''                              # said with a photo once the camera has settled
        self.settled = 0.0                              # the display is off (monotonic), the light won't change again
        self.warm = None                                # from then on it watches
        self.event = None
        self.count = []                                 # (clock time, kind) since it was armed
        self.muted_until = 0.0                          # clock time
        self.told_at = 0.0                              # the last message (clock time)
        self.louds = {}                                 # when each kind of alarm last rang (monotonic)
        self.looked = self.detected = self.ticked = self.tidied = self.kicked = 0.0
        self.check_until = 0.0                          # look for people even without movement until then
        self.lights = collections.deque(maxlen=40)      # (brightness, picture) of the last seconds
        self.blind, self.turned = False, None
        self.look_until = self.look_limit = 0.0         # someone looks although it is off
        self.wants = []                                 # photos asked for: (from when, give up at, reply)
        self.extra = None                               # a clip asked for: (clip, until, reply)
        self.lock_seen, self.unlocked = False, 0
        self.cam_down = False
        self.plugged, self.level, self.low, self.lid = *util.power(), False, False
        self.daily = ''
        self.stopping = False
        self.diary_file = self.states / 'events.jsonl'
        self.diary = collections.deque(maxlen=200)

    # --- the loop ---------------------------------------------------------------------------------------------------

    def run(self):
        import web
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        self.restore()
        self.bot.start()
        self.outage.start()
        self.backup.start()
        for name, make in (('command', lambda: web.control(self, self.states / 'control.sock')),
                           ('live page', lambda: web.page(self, self.cfg['page']['port']))):
            try:
                util.forever(name, make().serve_forever)
            except OSError as e:                        # the watch matters more
                self.trouble(name, f'The {name} does not work ({e}). Everything else does.')
        util.tell_systemd('READY=1')
        self.log(f'ready, {self.mode}')
        seen, errors = 0, collections.deque(maxlen=20)
        while not self.stopping:
            try:
                if self.mode == 'armed' or self.wants or self.extra or time.monotonic() < self.look_until:
                    self.cam.on()
                    if frames := self.cam.frames(seen, 0.25):
                        seen = frames[-1].seq
                        self.see(frames)
                else:
                    self.cam.off()
                    self.take(0.5)
                while self.take():
                    pass
                self.second()
            except Exception:                           # one bad picture must not end the watch
                errors.append(time.monotonic())
                self.log(traceback.format_exc())
                self.trouble('inside', 'Something in me broke; I keep going. Details: journalctl --user -u wachhund')
                if len(errors) == errors.maxlen and errors[-1] - errors[0] < 60:
                    raise                               # it doesn't get better: systemd starts me afresh
                time.sleep(0.2)
        self.shut_down()

    def stop(self, *_):
        self.stopping = True

    def take(self, timeout=0.0):
        """Carry out one waiting order; False if there is none."""
        try:
            order = self.orders.get(timeout=timeout) if timeout else self.orders.get_nowait()
        except queue.Empty:
            return False
        if callable(order.data):                        # from a thread of my own, never from outside
            order.data()
        elif order.name.isidentifier() and (act := getattr(self, f'do_{order.name}', None)):
            act(order)
        else:
            order.reply(f'I don’t know “{order.name[:30]}”.\n\n{HELP}')
        return True

    def second(self):
        """Once a second: the countdown, the lock, power, lid and camera."""
        now = time.monotonic()
        if now - self.ticked < 1:
            return
        self.ticked = now
        util.tell_systemd('WATCHDOG=1')
        if self.mode == 'arming' and now >= self.arm_at:
            self.go_armed('🟢 Armed')
        if self.mode != 'off':
            self.check_lock()
        if self.mode == 'armed':
            self.guard(now)
        for want in [w for w in self.wants if now > w[1]]:
            self.wants.remove(want)
            want[2](f'📷 No picture: {self.why_dark()}.')
        if self.extra and now > self.extra[1] + 10:
            (clip, _, reply), self.extra = self.extra, None
            clip.finish() if clip else reply(f'📷 No clip: {self.why_dark()}.')
        if now - self.tidied > 60:
            self.tidied = now
            self.tidy()

    # --- what the camera sees ---------------------------------------------------------------------------------------

    def see(self, frames):
        f = frames[-1]
        if self.event:
            for p in frames:
                self.feed(p)
        if self.extra:
            self.feed_extra(frames)
        for want in [w for w in self.wants if f.t >= w[0]]:
            self.wants.remove(want)
            want[2](f'📷 {stamp(f.wall)}', photo=f.jpeg)
        if self.mode != 'armed':
            return
        if self.cam_down:
            self.cam_down, self.warm = False, None
            self.motion.reset()
            self.tell('📷 The camera is back.', photo=f.jpeg)
        if f.t < self.settled:
            return
        if self.warm is None:
            self.warm = f.t + WARM_UP
        if f.t - self.looked >= LOOK_EVERY:
            self.looked = f.t
            self.watch(f)

    def watch(self, f):
        look = self.motion(f.jpeg)
        if look is None or f.t < self.warm:
            return
        if self.announce:
            self.introduce(f, look)
        if look.jump:
            self.check_until = f.t + 2
        if look.moving:
            ev = self.event or self.begin(f)
            ev.last = f.t
            if look.share > ev.peak[0]:
                ev.peak = (look.share, f)
            if self.blind and not ev.alarm_at:          # too dark to recognise anyone: movement is enough
                self.alarm(ev, 'dark', f, brighter(decode(f)), 300)
        if (self.event or f.t < self.check_until) and f.t - self.detected >= DETECT_EVERY:
            self.detected = f.t
            self.look_for_people(f)
        self.check_light(look, f)
        if self.event and f.t - self.event.last > QUIET:
            self.finish()

    def look_for_people(self, f):
        img = decode(f)
        if img is None:
            return
        hits = [h for h in self.detector(img, self.cfg['alerts']['person_score'])
                if self.motion.share_in(h.box) >= 0.03 or f.t < self.check_until]       # a coat on a hook never moves
        people = [h for h in hits if h.label == 'person']
        ev = self.event
        if not people:
            if ev and hits and not ev.alarm_at:
                ev.kind = hits[0].label                 # a dog or a cat
            return
        ev = ev or self.begin(f)
        ev.last = f.t
        ev.sightings = [t for t in ev.sightings if f.t - t < 1.5] + [f.t]
        if not (ev.alarm_at and ev.kind == 'person'):
            if people[0].score >= SURE or len(ev.sightings) >= 2:
                self.alarm(ev, 'person', f, draw(img, people), 60)
        elif ev.follow and f.t - ev.alarm_at >= ev.follow[0]:
            ev.follow.pop(0)
            self.tell(f'Still there, {stamp(f.wall)}', photo=jpeg(draw(img, people)))

    def alarm(self, ev, kind, f, img, gap):
        """The message that rings: at most once in `gap` seconds for each kind, otherwise it comes silently."""
        ev.kind, ev.alarm_at = kind, f.t
        picture = jpeg(img)
        self.tell(f'{WORDS[kind]}, {stamp(f.wall)}', photo=picture, loud=self.may_ring(kind, gap), buttons=[
            [*self.live(), ('🔓 Disarm', 'disarm')],
            [('🔔 Siren', 'siren'), ('🗣 Warning', 'warn'), ('🔕 Mute 30 min', 'mute')]])
        file = self.recordings / day(f.wall) / f"{time.strftime('%H%M%S', time.localtime(f.wall))}-alarm.jpg"
        with survive('alarm photo'):
            file.parent.mkdir(exist_ok=True, mode=0o700)
            file.write_bytes(picture)
            ev.photo = ev.photo or str(file.relative_to(self.recordings))
            self.backup.add(file)
        for clip in ev.ready[-1:]:                      # the piece just before: how they came in
            self.ship(ev, clip)
        ev.ready.clear()

    def check_light(self, look, f):
        """A lamp that goes off or on, or something over the lens."""
        from motion import BRIGHT, DARK
        self.lights.append((look.light, f))
        blind = look.light < (BRIGHT if self.blind else DARK) or look.detail < 6
        if blind == self.blind:
            self.turned = None
            return
        self.turned = self.turned or f.t
        if f.t - self.turned < (1.5 if blind else 0.6):
            return
        before, picture = next(x for x in self.lights if f.t - x[1].t <= 3.5)
        self.blind, self.turned = blind, None
        sudden = abs(before - look.light) > 15 or look.detail < 6
        if blind and sudden:
            self.tell(f'⚫ The picture went black at once, {stamp(f.wall)}: the light went off, or something covers '
                      'the camera. This is the last good picture.', photo=picture.jpeg, loud=self.may_ring('black', 60))
        elif blind:
            self.tell(f'🌙 It is getting too dark to recognise anyone ({stamp(f.wall)}). From now on any movement '
                      'rings. A lamp left on would help.')
        elif sudden:
            self.tell(f'💡 A light went on in the dark flat, {stamp(f.wall)}', photo=f.jpeg,
                      loud=self.may_ring('lamp', 60))

    # --- events and clips -------------------------------------------------------------------------------------------

    def new_clip(self, first, done):
        from camera import Clip
        return Clip(self.recordings / day(first.wall), first, self.cfg['camera']['fps'],
                    lambda clip: self.orders.put(internal(lambda: done(clip))))

    def begin(self, f):
        """An event starts, with the seconds before it."""
        frames = [p for p in self.cam.frames() if p.seq <= f.seq and f.t - p.t <= PRE_ROLL] or [f]
        ev = self.event = Event(f.wall, f.t)
        self.next_clip(ev, frames[0])
        for p in frames:
            ev.clip.add(p)
        return ev

    def next_clip(self, ev, first):
        ev.clip = self.new_clip(first, lambda clip: self.clip_done(ev, clip))
        ev.clips.append(str(ev.clip.path.relative_to(self.recordings)))

    def feed(self, p):
        clip = self.event.clip
        if clip.seconds >= self.cfg['alerts']['clip_seconds'] or clip.gap(p) > 3:
            clip.finish()                               # a piece is full: it leaves the flat while the next one runs
            self.next_clip(self.event, p)
        self.event.clip.add(p)

    def finish(self):
        ev, self.event = self.event, None
        ev.clip.finish()
        self.count.append((ev.start, ev.kind))
        self.diary.append(ev.entry())
        with survive('diary'), open(self.diary_file, 'a', encoding='utf-8') as file:
            file.write(json.dumps(ev.entry()) + '\n')
        gap = self.cfg['alerts']['quiet_every_minutes'] * 60
        if not ev.alarm_at and gap and ev.peak[1] and self.may_ring('quiet', gap):
            self.tell(f'{WORDS[ev.kind]}, {stamp(ev.start)}', photo=ev.peak[1].jpeg)

    def clip_done(self, ev, clip):
        if clip.error:
            self.trouble('clip', f'A clip could not be saved: {clip.error}')
        elif ev.alarm_at:
            self.ship(ev, clip)
        else:
            ev.ready.append(clip)

    def ship(self, ev, clip):
        """A clip of an alarm goes out: to Telegram (the first few) and to the backup (all)."""
        self.backup.add(clip.path)
        if ev.sent < self.cfg['alerts']['clips_per_event']:
            ev.sent += 1
            self.tell(f'🎞 {stamp(clip.start_wall)}, {round(clip.seconds)} seconds', video=clip.path,
                      **self.video_facts(clip))

    def video_facts(self, clip):
        cam = self.cfg['camera']
        return {'duration': max(1, round(clip.seconds)), 'width': cam['width'], 'height': cam['height']}

    def feed_extra(self, frames):
        """The clip somebody asked for."""
        clip, until, reply = self.extra
        if clip is None:
            if frames[-1].t < until - 10:
                return                                  # the camera is still settling
            clip = self.new_clip(frames[-1], lambda c: reply(
                f'📷 No clip: {c.error}' if c.error else f'🎞 {stamp(c.start_wall)}',
                video=None if c.error else c.path, **({} if c.error else self.video_facts(c))))
            frames = frames[-1:]
        for p in frames:
            clip.add(p)
        if frames[-1].t >= until:
            clip.finish()
            self.extra = None
        else:
            self.extra = (clip, until, reply)

    # --- on guard ---------------------------------------------------------------------------------------------------

    def go_armed(self, announce):
        self.mode, self.since, self.count = 'armed', time.time(), []
        self.announce, self.warm = announce, None
        self.motion.reset()
        self.lights.clear()
        self.louds.clear()
        self.blind, self.turned, self.cam_down, self.low = False, None, False, False
        (self.plugged, self.level), self.lid = util.power(), util.lid_closed()
        self.awake.hold(True)
        self.outage.set(True)
        self.save()

    def introduce(self, f, look):
        """The first message after arming: what it sees, and what would weaken it."""
        from motion import DARK
        self.blind = look.light < DARK or look.detail < 6
        notes = []
        if self.blind:
            notes.append('🌙 The picture is almost black: the room is dark, or something covers the lens (a sticker, a '
                         'slider?). Any movement rings, but I can’t recognise anyone. Leave a lamp on.')
        if not self.plugged:
            notes.append(f'🔋 The laptop is not plugged in ({self.level} %).')
        if self.cfg['arming']['lock_screen'] and not self.lock_seen:
            notes.append('🔓 The screen is not locked.')
        self.tell('\n'.join([f'{self.announce}, {stamp(f.wall)}. This is what I see.', *notes]), photo=f.jpeg,
                  loud=bool(notes), buttons=[[*self.live(), ('🔓 Disarm', 'disarm')]])
        self.announce = ''

    def check_lock(self):
        """Unlocking the laptop takes his password, so whoever does it is him: switch off."""
        state = util.locked()
        if state:
            self.unlocked = 0
            if not self.lock_seen:
                self.lock_seen = True
                self.save()
        elif state is False and self.lock_seen and self.cfg['arming']['unlock_disarms']:
            self.unlocked += 1
            if self.unlocked >= 2:
                self.tell(self.go_off(f'the laptop was unlocked with your password at {stamp()}'), loud=True)

    def guard(self, now):
        last = self.cam.last()
        picture = last.jpeg if last else None
        plugged, level = util.power()
        if self.plugged and not plugged:
            self.tell(f'🔌 Power gone, {stamp()}: unplugged, or a power cut. Battery {level} %; it is worn out and '
                      'dies at about 15 %.', photo=picture, loud=True)
        elif plugged and not self.plugged:
            self.low = False
            self.tell(f'🔌 Power is back, {stamp()}.')
        if not plugged and level is not None and level <= 25 and not self.low:
            self.low = True
            self.tell(f'🪫 Battery {level} %: the laptop goes off soon. The last picture:', photo=picture, loud=True)
        self.plugged, self.level = plugged, level
        lid, self.lid = self.lid, util.lid_closed()
        if self.lid and not lid:
            self.tell(f'💻 Someone closed the laptop, {stamp()}. The camera is blind now.', photo=picture, loud=True)

        if self.event and now - self.event.last > QUIET + 5:
            self.finish()                               # no pictures any more, so nothing else would end it
        if self.cam.silent_for() > 8:
            if not self.cam_down:
                self.cam_down = True
                self.tell(f'📷 The camera gives no picture ({self.why_dark()}). I keep trying.', loud=True)
            if now - self.kicked > 15:
                self.kicked = now
                self.cam.restart()

        today, hour = time.strftime('%Y-%m-%d'), time.localtime().tm_hour
        if (hour == self.cfg['alerts']['daily_photo_hour'] and self.daily != today
                and time.time() - max(self.since, self.told_at) > 6 * 3600):
            self.daily = today
            self.tell(f"All quiet. Armed since {time.strftime('%a %H:%M', time.localtime(self.since))}.", photo=picture)

    def why_dark(self):
        if users := self.cam.users():
            return f"{', '.join(users)} is using the camera"
        return self.cam.errors[-1] if self.cam.errors else 'the camera does not answer'

    def go_off(self, why=''):
        """Switch off; returns the message that says so."""
        if self.event:
            self.finish()
        was, self.mode, self.announce = self.mode, 'off', ''
        self.awake.hold(False)
        self.outage.set(False)
        since, self.since = self.since, time.time()
        self.save()
        text = f"⚪ Disarmed{f': {why}' if why else ''}. The camera is off."
        if was == 'armed':
            text += f"\nArmed since {time.strftime('%a %H:%M', time.localtime(since))}: "
            text += (', '.join(f'{stamp(t, False)} {plain(kind)}' for t, kind in self.count[-8:])
                     if self.count else 'nothing happened') + '.'
        return text

    # --- orders -----------------------------------------------------------------------------------------------------

    def do_arm(self, o):
        if self.mode == 'armed':
            return o.reply(f"Already armed since {time.strftime('%a %H:%M', time.localtime(self.since))}.")
        delay = 0 if o.arg.lower() in ('now', '0', 'jetzt') else self.cfg['arming']['delay_seconds']
        self.mode, self.arm_at, self.lock_seen, self.unlocked = 'arming', time.monotonic() + delay, False, 0
        self.awake.hold(True)
        self.save()
        if self.cfg['arming']['lock_screen']:
            self.settled = time.monotonic() + (0 if util.locked() else DISPLAY_OFF)
            util.lock_screen()
        o.reply(f'⏳ Armed in {delay} seconds. A photo follows.' if delay else '⏳ Arming. A photo follows.',
                buttons=[[('Stop', 'disarm')]])

    def do_disarm(self, o):
        if self.mode == 'off':
            return o.reply('I’m off already. The camera is closed.')
        o.reply(self.go_off())

    def do_photo(self, o):
        """At once if the camera runs, otherwise it opens for three seconds."""
        now, runs = time.monotonic(), self.cam.last() is not None
        self.wants.append((now if runs else now + 2.5, now + 12, o.reply))

    def do_clip(self, o):
        if self.extra:
            return o.reply('One is being recorded already.')
        self.extra = (None, time.monotonic() + (10 if self.cam.last() else 12.5), o.reply)
        o.reply('Recording ten seconds.')

    def do_live(self, o):
        if not self.owner:
            return o.reply('No live picture: Tailscale does not run on the laptop. /photo and /clip work.')
        self.do_look(o, quiet=True)
        o.reply('The live picture, on your own devices (Tailscale must be on):', buttons=[self.live()])

    def do_look(self, o, quiet=False):
        """The page asks for this when he looks while it is off: five minutes at most, then the camera closes."""
        now = time.monotonic()
        self.look_until, self.look_limit = now + 60, now + 300
        if not quiet:
            o.reply('Camera on.')

    def do_status(self, o):
        o.reply(self.status())

    def do_events(self, o):
        lines = [f"{time.strftime('%a %d.%m. %H:%M', time.localtime(e['start']))} {plain(e['kind'])}, "
                 f"{max(1, round(e['end'] - e['start']))} s" for e in list(self.diary)[-12:]]
        o.reply('\n'.join(lines) or 'Nothing yet.')

    def do_mute(self, o):
        if o.arg.lower() in ('off', '0', 'aus'):
            self.muted_until = 0.0
            return o.reply('Messages are on again.')
        minutes = min(int(o.arg), 1440) if o.arg.isdigit() else 30
        self.muted_until = time.time() + minutes * 60
        o.reply(f'🔕 No messages until {stamp(self.muted_until, False)}. I keep recording.')

    def do_siren(self, o):
        if o.arg.lower() in ('off', 'stop', 'aus'):
            self.sound.stop()
            return o.reply('Quiet.')
        self.sound.siren()
        o.reply('🔔 Siren for 30 seconds.', buttons=[[('Stop it', 'quiet')]])

    def do_quiet(self, o):
        self.sound.stop()
        o.reply('Quiet.')

    def do_warn(self, o):
        self.sound.warn()
        o.reply('🗣 The laptop says that they are being filmed and must leave.')

    def do_say(self, o):
        if not o.arg:
            return o.reply('What should I say? For example: /say Hallo, ich bin gleich da')
        self.sound.say(o.arg[:500])
        o.reply('🗣 Saying it in a few seconds.')

    def do_phone(self, o):
        o.reply('📱 <b>The alarm for when the laptop itself is gone</b> (stolen, switched off, no power or '
                'internet). Once, two minutes:\n\n1. Install the app “ntfy” from the App Store.\n2. In the app: +, then this '
                f'topic (tap to copy):\n<code>{self.topic}</code>\n3. Allow notifications.\n\nThen press the button and '
                'close this chat: within two minutes ntfy must ring.',
                parse_mode='HTML', buttons=[[('Test it', 'outage')]])

    def do_outage(self, o):
        """A real run of the dead man's switch: a warning that nobody pushes back."""
        ok = self.outage.test()
        o.reply('A test warning is on its way. ntfy rings in about a minute.' if ok else
                'ntfy.sh did not answer. Try again in a minute.')

    def do_backup(self, o):
        self.backup.wake.set()
        o.reply(self.backup.status())

    def do_help(self, o):
        o.reply(HELP)

    do_start = do_help

    # --- telling ----------------------------------------------------------------------------------------------------

    def live(self):
        """The button that opens the live page, if there is one: Telegram refuses a message with a bad address."""
        return [('👁 Live', f'https://{self.web_host}/')] if self.owner else []

    def tell(self, text, **more):
        """A message of my own accord; nothing while muted."""
        if time.time() >= self.muted_until:
            self.told_at = time.time()
            self.bot.send(text, **more)

    def may_ring(self, kind, gap):
        now = time.monotonic()
        if now - self.louds.get(kind, -1e9) < gap:
            return False
        self.louds[kind] = now
        return True

    def trouble(self, kind, text):
        """Something of mine doesn't work: say so, once an hour."""
        self.log(text)
        if self.may_ring(f'trouble {kind}', 3600):
            self.tell(f'⚠️ {text}', loud=self.mode == 'armed')

    def status(self):
        since = time.strftime('%a %H:%M', time.localtime(self.since))
        head = {'armed': f'🟢 Armed since {since}', 'off': '⚪ Off, the camera is closed',
                'arming': f'⏳ Armed in {max(0, round(self.arm_at - time.monotonic()))} seconds'}[self.mode]
        lines = [head]
        if self.mode == 'armed':
            lines.append(f"Camera: {'no picture' if self.cam_down else 'too dark for faces' if self.blind else 'OK'}")
            n = len(self.count) + bool(self.event)
            lines.append(f"Seen: {n} event{'' if n == 1 else 's'}{', one right now' if self.event else ''}")
        if self.muted_until > time.time():
            lines.append(f'Muted until {stamp(self.muted_until, False)}')
        plugged, level = util.power()
        lines.append(f"Power: {'plugged in' if plugged else 'ON BATTERY'}, {level} %")
        files = self.files()
        used, free = sum(size for _, size, _ in files), shutil.disk_usage(self.home).free
        lines.append(f'Recordings: {len(files)} files, {used / 1e6:.0f} MB; {free / 1e9:.0f} GB of disk free')
        lines.append(f'Backup: {self.backup.status()}')
        if self.mode == 'armed':
            ok = self.outage.last_ok
            lines.append('Outage alarm: '
                         + (f'set, last sign of life {stamp(ok, False)}' if ok else 'ntfy not reached yet'))
        if n := self.bot.waiting():
            lines.append(f'Messages waiting: {n}')
        return '\n'.join(lines)

    # --- for the live page ------------------------------------------------------------------------------------------

    def state(self):
        events = list(self.diary)[-40:]
        if ev := self.event:
            events.append({**ev.entry(), 'running': True})

        def there(name):                                # not cut yet, or tidied away already
            return name and (self.recordings / name).exists()
        return {'mode': self.mode, 'since': self.since, 'status': self.status(), 'sound': self.sound.on,
                'camera': self.cam.last() is not None, 'muted': self.muted_until > time.time(),
                'events': [{**e, 'photo': e['photo'] if there(e['photo']) else '',
                            'clips': [c for c in e['clips'] if there(c)]} for e in events[::-1]]}

    def viewed(self):
        """The newest picture. Being looked at keeps the camera open for a little, up to the limit."""
        now = time.monotonic()
        if now < self.look_until:
            self.look_until = max(self.look_until, min(now + 15, self.look_limit))
        return self.cam.last()

    # --- the files --------------------------------------------------------------------------------------------------

    def files(self):
        """(changed, size, path) of every recording, the oldest first."""
        out = []
        for p in self.recordings.rglob('*.*'):
            with contextlib.suppress(FileNotFoundError):        # a clip got its final name in this very moment
                out.append((p.stat().st_mtime, p.stat().st_size, p))
        return sorted(out)

    def tidy(self):
        """The oldest recordings go when they are too many, too old, or the disk runs full."""
        cfg, now = self.cfg['storage'], time.time()
        held = self.bot.held()
        files = self.files()
        used, free = sum(size for _, size, _ in files), shutil.disk_usage(self.recordings).free
        for changed, size, p in files:
            age = (now - changed) / 86400
            if not (used > cfg['max_gb'] * 1e9 or age > cfg['keep_days'] or free < 0.5e9
                    or (free < cfg['min_free_gb'] * 1e9 and age > 2)):
                break
            if str(p) not in held and age > 0.01:       # never what is still being written or sent
                p.unlink(missing_ok=True)
                used, free = used - size, free + size
        if not self.owner:                              # Tailscale wasn't up yet when I started
            self.owner, self.web_host = tailscale()
        for d in self.recordings.iterdir():
            if d.is_dir() and d.name != day() and {p.name for p in d.iterdir()} <= {'SHA256SUMS'}:
                shutil.rmtree(d)
        if free < 0.5e9:
            self.trouble('disk', f'The laptop’s disk is full ({free / 1e9:.1f} GB free): new clips may fail.')

    def save(self):
        with survive('state'):
            util.save(self.states / 'state.json', {'mode': self.mode, 'since': self.since,
                                                   'lock_seen': self.lock_seen, 'boot': util.boot_id()})

    def restore(self):
        """After a restart: carry on as before, and rescue clips that were cut off."""
        if self.diary_file.exists():
            for line in self.diary_file.read_text(encoding='utf-8').splitlines()[-200:]:
                try:
                    self.diary.append(json.loads(line))
                except ValueError:
                    continue
        old = util.load(self.states / 'state.json', {})
        if old.get('mode') in ('armed', 'arming'):
            if old.get('boot') == util.boot_id():
                self.lock_seen = old.get('lock_seen', False)
                self.go_armed('🟢 Armed again after a restart')
                self.since = old.get('since', self.since)
                self.save()
            else:
                self.tell('The laptop was started again while I was armed. That takes your disk password, so I take it '
                          'that it was you: I’m off now. /arm switches me on.', loud=True)
                self.save()
        cut = list(self.recordings.rglob('*.mkv'))
        if cut:
            util.forever('rescue', lambda: self.rescue(cut))

    def rescue(self, cut):
        from camera import to_mp4
        for mkv in cut:
            try:
                to_mp4(mkv)
            except (OSError, subprocess.SubprocessError):
                mkv.rename(mkv.with_suffix('.broken'))
                continue
            self.backup.add(mkv.with_suffix('.mp4'))
            self.tell(f'🎞 A clip that was cut off: {mkv.parent.name}, {mkv.stem[:2]}:{mkv.stem[2:4]}:{mkv.stem[4:6]}',
                      video=mkv.with_suffix('.mp4'))

    def shut_down(self):
        """systemd stops me: finish the clip, and say so if I was on guard."""
        clip = self.event.clip if self.event else None
        if self.event:
            self.finish()
        if self.mode == 'armed':
            self.tell(f'⚠️ I’m being stopped while armed, {stamp()}: the laptop shuts down, or I restart.', loud=True)
        if clip:
            clip.join(8)
        self.take()
        end = time.monotonic() + 4
        while self.bot.waiting('now') and time.monotonic() < end:
            time.sleep(0.2)
        self.cam.off()
        self.awake.hold(False)
        self.log('stopped')


# --- small things ---------------------------------------------------------------------------------------------------

def internal(work):
    from bot import Order
    return Order('', data=work)


def stamp(wall=None, seconds=True):
    return time.strftime('%H:%M:%S' if seconds else '%H:%M', time.localtime(wall))


def day(wall=None):
    return time.strftime('%Y-%m-%d', time.localtime(wall))


def plain(kind):
    return WORDS[kind].split(' ', 1)[1].lower() if not WORDS[kind][0].isalpha() else WORDS[kind].split(',')[0].lower()


def decode(f):
    import cv2
    import numpy as np
    return cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)


def jpeg(img):
    import cv2
    return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()


def draw(img, hits):
    import cv2
    img, (h, w) = img.copy(), img.shape[:2]
    for hit in hits:
        x1, y1, x2, y2 = (int(v * s) for v, s in zip(hit.box, (w, h, w, h), strict=True))
        cv2.rectangle(img, (x1, y1), (x2, y2), (60, 60, 255), 3)
    return img


def brighter(img):
    """A dark picture, turned up so that one can make something out."""
    import cv2
    import numpy as np
    return cv2.LUT(img, (255 * (np.arange(256) / 255) ** 0.4).astype('uint8'))


def tailscale():
    """(his Tailscale name, the live page's address): only requests from both are answered."""
    try:
        s = json.loads(subprocess.run(['tailscale', 'status', '--json'], capture_output=True, text=True, timeout=10,
                                      check=True).stdout)
        return s['User'][str(s['Self']['UserID'])]['LoginName'], s['Self']['DNSName'].rstrip('.') + ':8443'
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None, 'unknown'


# --- the command ----------------------------------------------------------------------------------------------------

def ask(name, arg=''):
    """Send an order to the running service."""
    class Socket(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(20)
            self.sock.connect(str(HOME / 'state/control.sock'))
    try:
        c = Socket('wachhund')
        c.request('POST', f'/{name}', arg.encode(), {'X-Wachhund': '1'})
        return c.getresponse().read().decode()
    except OSError:
        sys.exit('Wachhund is not running. Start it: systemctl --user start wachhund')


def proton():
    """Sign in, then prove it: a small file goes up, is found there, and is removed again."""
    from backup import Backup
    tool = HERE / 'bin/proton-drive'
    if subprocess.run([str(tool), 'auth', 'login']).returncode:
        sys.exit('The sign-in did not work. Try again: wachhund proton')
    cfg = tomllib.loads((HOME / 'config.toml').read_text(encoding='utf-8'))['backup']
    b = Backup(HOME, tool, cfg['folder'], cfg['keep_days'], print, print)
    probe = HOME / 'recordings' / day() / f"test-{time.strftime('%H%M%S')}.txt"
    probe.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    probe.write_text('Wachhund test\n', encoding='utf-8')
    try:
        b.upload(probe)
        there = f"/my-files/{cfg['folder']}/{probe.parent.name}"
        if probe.name not in b.names(there):
            sys.exit('The test file did not arrive in Proton Drive.')
        b.drive('trash', f'{there}/{probe.name}')
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        sys.exit(f'The test upload failed: {e}')
    finally:
        probe.unlink()
    (HOME / 'state/proton-on').touch()
    print('Works: a test file went up and came back off.', ask('backup'))


def main(args):
    name, arg = (args or ['status'])[0], ' '.join(args[1:])
    if name == 'run':
        Wachhund().run()
    elif name == 'proton':
        proton()
    elif name in ('status', 'arm', 'disarm', 'photo', 'clip', 'events', 'phone'):
        print(ask(name, arg))
    else:
        print(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
