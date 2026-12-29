#!/usr/bin/env python3
"""Wachhund: the laptop guards the flat.

  wachhund setup           the first start: the Telegram bot, the camera, and does your phone ring?
  wachhund status          what it is doing
  wachhund arm [now]       switch on: locks the laptop, 60 seconds to leave ("now" = at once)
  wachhund disarm          switch off: the camera is closed, its light goes out
  wachhund auto [on|off]   arms itself when you leave, and knows you by your phone when you come home
  wachhund photo | clip    a picture or ten seconds of video to Telegram
  wachhund events          the last events
  wachhund ring            rings your phone like an alarm: would you hear it?
  wachhund phone           sends to Telegram how your phone rings on silent, and when the laptop is gone (once)
  wachhund proton          connects the Proton Drive backup (once; opens the browser)
  wachhund dress           gives the bot its picture, a few words about itself, and the list of orders
  wachhund run             the service itself (systemd starts it)

One thread, the loop in run(), owns everything that happens; the others only bring pictures and orders, or carry
messages and copies away. No sound is ever recorded.
"""
import collections
import contextlib
import itertools
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import time
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import util
from util import survive

HERE = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get('WACHHUND_HOME', HERE))      # the tests run in a folder of their own

PRE_ROLL = 5            # a clip starts this many seconds before the movement
QUIET = 8               # an event ends after so many seconds without movement
WARM_UP = 3             # the camera settles and learns the room
UNREACHED = 'Attention! I cannot reach Telegram. Right now nobody would hear an alarm.'      # said aloud
READING = 5             # so many seconds a note stays on the screen before the lock covers it
DISPLAY_OFF = 7         # locking turns the display off after five seconds: that change of light is no movement
LOOK_EVERY = 0.12       # seconds between two looks for movement
DETECT_EVERY = 0.3      # seconds between two looks for people while something moves
SURE = 0.85             # one look is enough above this score, otherwise it takes two
FOLLOW_UPS = (4, 12)    # silent photos so many seconds after an alarm, in case the clip never makes it out
STILL = 300             # whoever stays rings again every so many seconds
HOWL = 20               # the laptop's own siren comes so many seconds after its warning
NEW_VISIT = 60          # nobody seen for so long: the next one is a new alarm, even if something kept moving
RESTLESS = 30           # movement without a person that goes on for so long gets its silent photo at once
SAME_VIEW = 0.5         # below this likeness the camera looks at something else
STAYS = 4               # light that comes into a dark room and stays for so many seconds rings: a lamp next door
LAMP = 3                # ... and one that lights up the room itself after so many
FLICKER = 6             # ... light that comes and goes only after so many (a torch?), and not at all in a night of
FLASHES = 3             # fireworks, lightning or passing cars: so many short flashes within half an hour

HELP = """/arm – switch on: locks the laptop, 60 seconds to leave (“/arm now” = at once)
/disarm – switch off, the camera is closed (unlocking the laptop usually does the same)
/auto – arms itself when you leave, knows you when you come home (“/auto off” ends it)
/photo – a picture now
/clip – ten seconds of video now
/live – the live picture, on your own devices only
/status – what I'm doing
/events – what happened
/mute 30 – no messages for 30 minutes, I keep recording (“/mute off” ends it)
/ring – rings your phone like an alarm: would you hear it?
/siren – 30 seconds of siren from the laptop (“/siren off” stops it)
/warn – a spoken warning in German
/say … – the laptop says your words (good for a dog, too)
/phone – ring even on silent, and when the laptop itself is gone"""

MENU = [(line.split(' – ')[0].split()[0].lstrip('/'), line.split(' – ')[1].split(':')[0].split(' (')[0][:60])
        for line in HELP.splitlines()]
STOP = ('✋ Stop ringing', 'seen')                      # under every alarm that rings on silent
WORDS = {'person': '🚨 Person', 'dark': '🚨 Movement in the dark', 'dog': '🐕 Dog', 'cat': '🐈 Cat',
         'movement': 'Movement, nobody recognised'}


@dataclass
class Event:
    start: float                                        # clock time
    began: float                                        # the same, monotonic
    last: float                                         # the last movement or person (monotonic)
    clip: object = None
    kind: str = 'movement'
    alarmed: bool = False                               # was there an alarm?
    alarm_at: float = 0.0                               # the last one; 0 = the next person is a new one
    follow: object = None                               # when more photos are due, in seconds after the alarm
    due: float = 0.0                                    # the next of them
    sightings: list = field(default_factory=list)       # when a person was seen (monotonic)
    peak: tuple = (0.0, None)                           # the picture with the most movement
    clips: list = field(default_factory=list)           # names, for the diary
    ready: list = field(default_factory=list)           # finished clips of an event without an alarm
    sent: int = 0
    photo: str = ''

    def entry(self):
        """Its line in the diary."""
        return {'start': self.start, 'end': time.time(), 'kind': self.kind, 'alarm': self.alarmed,
                'clips': self.clips, 'photo': self.photo}


class Wachhund:
    def __init__(self, home=HOME):
        from backup import Backup
        from bot import Bot, credentials
        from camera import Camera
        from detect import Detector
        from home import Him
        from loud import Loud
        from motion import Motion
        from outage import Outage, topic
        from sound import Sound

        self.home, self.log = home, util.log
        log = util.log
        self.cfg = cfg = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
        self.recordings, self.states = home / 'recordings', home / 'state'
        for d in (self.recordings, self.states):
            d.mkdir(exist_ok=True, mode=0o700)
        self.ram = util.ram(home)
        self.orders = queue.Queue()
        test = cfg.get('test', {})                      # other addresses, for the tests
        found = credentials(*([test['credentials']] if 'credentials' in test else []))
        if not found:
            sys.exit('There is no Telegram bot yet. Run: wachhund setup')
        self.bot = Bot(*found, self.states / 'outbox', self.ram / 'outbox', self.orders, log,
                       test.get('telegram', 'https://api.telegram.org'))
        self.cam = Camera(cfg['camera'], PRE_ROLL + 4)
        self.motion, self.detector = Motion(), Detector()
        self.sound = Sound(self.ram, log, lambda text: self.trouble('sound', text), test.get('volume', 100))
        self.topic = topic(self.states / 'ntfy-topic')
        ntfy = test.get('ntfy', 'https://ntfy.sh')
        self.outage = Outage(self.topic, log, self.bot.well, ntfy)
        self.loud = Loud(self.topic, self.states / 'loud.json', log,
                         lambda: self.orders.put(internal(self.reacted)), ntfy)
        self.backup = Backup(home, test.get('proton', HERE / 'bin/proton-drive'), cfg['backup']['folder'],
                             cfg['backup']['keep_days'], log, lambda text: self.tell(text, loud=True, note=True))
        self.awake = util.StayAwake()
        self.owner, self.web_host = tailscale()
        self.him = Him(self, self.states / 'phone.json')

        self.mode, self.since, self.arm_at = 'off', time.time(), 0.0
        self.greeting = '🟢 Armed'                      # the first words once it is
        self.announce = ''                              # said with a photo once the camera has settled
        self.settled = 0.0                              # the display is off (monotonic), the light won't change again
        self.warm = None                                # from then on it watches
        self.event = None
        self.count = []                                 # (clock time, kind) since it was armed
        self.muted_until = 0.0                          # clock time
        self.missed = collections.deque(maxlen=50)      # what he'd have been told: (words, loud?, an alarm?, photo)
        self.told_at = 0.0                              # the last message (clock time)
        self.louds = {}                                 # when each kind of alarm last rang (monotonic)
        self.looked = self.detected = self.ticked = self.tidied = self.kicked = 0.0
        self.check_until = 0.0                          # look for people even without movement until then
        self.lights = collections.deque(maxlen=40)      # (look, picture) of the last seconds
        self.blind, self.turned = False, None
        self.same, self.fresh_at = b'', 0.0             # the last picture, and when it was a new one (monotonic)
        self.alive = 0                                  # how many new ones in a row
        self.view, self.view_at = b'', 0.0              # the calm room, and when it was taken (monotonic)
        self.empty = b''                                # the same from before the first alarm
        self.glow_at, self.flashes = 0.0, collections.deque(maxlen=FLASHES)     # since when light comes into the dark
                                                        # room, and when the last short flashes ended (monotonic)
        self.jumped = 0.0                               # the last jump of the light (monotonic)
        self.look_until = self.look_limit = 0.0         # someone looks although it is off
        self.wants = []                                 # photos asked for: (from when, give up at, reply)
        self.test = None                                # a test alarm: (when (monotonic), which one)
        self.bark_at, self.warned = None, False         # when the laptop makes noise by itself (monotonic); has it?
        self.lock_at = None                             # when to lock the screen, if not at once (monotonic)
        self.extra = None                               # a clip asked for: (clip, until, reply)
        self.lock_seen = ''                             # the lock screen that was seen closed since it was armed
        self.lock_now, self.lock_known = None, 0.0      # the last answer about it, and when it was of use (monotonic)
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
        self.extras()
        self.bot.start()
        self.outage.start()
        self.loud.start()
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
            return True
        if order.by != 'the laptop' and order.name != 'coming':     # those may come from a program, and nobody looked
            self.reacted()
        if order.name.isidentifier() and (act := getattr(self, f'do_{order.name}', None)):
            self.log(f'{order.name}, from {order.by}')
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
        self.him.second(now)
        if self.lock_at and now >= self.lock_at:
            self.lock_at = None
            util.lock_screen()
        if self.mode == 'arming' and now >= self.arm_at:
            self.go_armed(self.greeting)
            if self.unheard():
                self.say_unheard()
        if self.mode != 'off':
            self.check_lock(now)
        if self.mode == 'armed':
            self.guard(now)
        if self.missed and time.time() >= self.muted_until:
            words, rings, alarms, photos = zip(*self.missed, strict=True)
            self.missed.clear()
            part = f' (the last 7 of {len(words)})' if len(words) > 7 else ''       # it has to fit under a photo
            self.tell(f'🔔 While I was muted{part}:\n' + '\n'.join(words[-7:]), loud=any(rings),
                      note=not any(alarms), photo=next(filter(None, photos), None))
        for want in [w for w in self.wants if now > w[1]]:
            self.wants.remove(want)
            want[2](f'📷 No picture: {self.why_dark()}.')
        if self.test and now >= self.test[0]:
            (_, ring), self.test = self.test, None
            ring()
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
        if f.t < self.settled:
            return
        if self.warm is None:
            self.warm = f.t + WARM_UP
        if f.t - self.looked >= LOOK_EVERY:
            self.looked = f.t
            self.watch(f)

    def watch(self, f):
        look = self.motion(f.jpeg)
        if look is None or f.jpeg == self.same:         # broken, or it hangs: a live picture always has new noise
            return
        self.alive = self.alive + 1 if f.t - self.fresh_at < 1 else 1
        self.same, self.fresh_at = f.jpeg, f.t
        if self.cam_down:
            if self.alive < 10:                         # some cameras send one still picture after every start
                return
            self.cam_down, self.warm = False, f.t + WARM_UP
            self.motion.reset(self.blind)
            self.tell('📷 The camera is back.', photo=f.jpeg)
        if f.t < self.warm:
            return
        if self.announce:
            self.introduce(f, look)
        if look.jump:
            self.check_until, self.jumped = f.t + 2, f.t
        elif self.jumped and f.t - self.jumped > 2:
            self.jumped = 0.0
            self.check_view(f)
        if look.moving:
            ev = self.event or self.begin(f)
            ev.last = f.t
            if look.share > ev.peak[0]:
                ev.peak = (look.share, f)
            if f.t - ev.began > RESTLESS:
                self.quiet_word(ev)
        if self.blind and self.somebody_in_the_dark(look, f):
            ev = self.event or self.begin(f)
            ev.last = f.t
            if not ev.alarm_at or f.t - ev.alarm_at > STILL:
                self.alarm(ev, 'dark', f, brighter(decode(f)), STILL - 10)
        if (self.event or f.t < self.check_until) and f.t - self.detected >= DETECT_EVERY:
            self.detected = f.t
            self.look_for_people(f)
        self.check_light(look, f)
        if self.event and f.t - self.event.last > QUIET:
            self.finish()
            self.check_view(f)
        if not (self.event or self.blind or self.jumped) and f.t - self.view_at > 10:
            self.view, self.view_at = f.jpeg, f.t
            if 'person' not in self.louds:
                self.empty = f.jpeg

    def somebody_in_the_dark(self, look, f):
        """Nobody can be recognised in a dark room, so movement has to do. But light from outside moves, too: fireworks,
        lightning, headlights. It only brightens the room and is soon over. Somebody in it darkens a part of it."""
        if look.glow and (look.moving or look.jump):
            self.glow_at = self.glow_at or f.t
        elif self.glow_at and not look.glow:
            self.flashes.append(f.t)
            self.glow_at = 0.0
        if look.body:
            return True
        lit = f.t - self.glow_at if self.glow_at else 0.0
        if lit >= STAYS and self.steady(f, STAYS, 'glow'):
            self.motion.reset(True, f.jpeg)             # that is what the room looks like now
            self.glow_at = 0.0
            return True
        calm_night = len(self.flashes) < FLASHES or f.t - self.flashes[0] > 1800
        return lit >= FLICKER and calm_night

    def steady(self, f, seconds, what):
        """Has the light (or the glow) stayed the same for so long? A lamp does, fireworks don't."""
        values = [getattr(look, what) for look, p in self.lights if f.t - p.t <= seconds]
        return bool(values) and min(values) > 0.75 * max(values)

    def check_view(self, f):
        """After a jump of the light and after an event: does the camera still look at the same room?"""
        from motion import alike
        if self.blind:
            return
        if self.view and alike(self.view, f.jpeg) < SAME_VIEW:
            self.tell(f'🔀 The camera sees something else now, {stamp(f.wall)}: someone moved the laptop, or the light '
                      'changed completely.', photo=f.jpeg, loud=self.may_ring('view', 300))
        self.view, self.view_at = f.jpeg, f.t

    def look_for_people(self, f):
        img = decode(f)
        if img is None:
            return
        hits = [h for h in self.detector(img, self.cfg['alerts']['person_score']) if self.really_there(h.box, f)]
        people = [h for h in hits if h.label == 'person']
        ev = self.event
        if not people:
            if ev and hits and not ev.alarmed:
                ev.kind = hits[0].label                 # a dog or a cat
            return
        ev = ev or self.begin(f)
        if ev.alarm_at and ev.sightings and f.t - ev.sightings[-1] > NEW_VISIT:
            ev.alarm_at, ev.sent = 0.0, 0
        ev.last = f.t
        ev.sightings = [t for t in ev.sightings if f.t - t < 1.5] + [f.t]
        if not (ev.alarm_at and ev.kind == 'person'):
            if people[0].score >= SURE or len(ev.sightings) >= 2:
                self.alarm(ev, 'person', f, draw(img, people), 60)
        elif f.t - ev.alarm_at >= ev.due:
            stays, ev.due = ev.due >= STILL, next(ev.follow)
            self.tell(f"{'🚨 ' if stays else ''}Still there, {stamp(f.wall)}", photo=jpeg(draw(img, people)),
                      loud=stays)
        if self.bark_at and f.t >= self.bark_at and time.time() >= self.muted_until:
            self.bark(f.t)

    def really_there(self, box, f):
        """A coat on a hook can look like a person. But it never moves; and if light flashes over it, the light changes
        all around it as well, and the coat still looks as it did in the calm room."""
        from motion import seen_before
        jumped = f.t < self.check_until                 # the light, a moment ago
        if not jumped and self.motion.share_in(box) < 0.03:
            return False
        if not self.empty or not (jumped or self.motion.flickers(box)):
            return True
        return not seen_before(self.empty, f.jpeg, box)

    def bark(self, now):
        """They are still there, and he hasn't reacted: the laptop warns them, and a little later it howls."""
        quiet = [[('🤫 Quiet', 'quiet')]]
        if self.warned:
            self.bark_at = None
            self.sound.siren()
            return self.tell('🔔 The siren is on for 30 seconds.', buttons=quiet)
        self.bark_at, self.warned = now + HOWL, True
        self.sound.warn()
        self.tell(f'🗣 You don’t react, so the laptop warns them now. In {HOWL} seconds its siren goes off.',
                  buttons=quiet)

    def alarm(self, ev, kind, f, img, gap):
        """The message that rings: at most once in `gap` seconds for each kind, otherwise it comes silently."""
        ev.kind = 'person' if ev.kind == 'person' else kind
        ev.alarmed, ev.alarm_at, ev.follow = True, f.t, itertools.chain(FOLLOW_UPS, itertools.count(STILL, STILL))
        ev.due = next(ev.follow)
        picture = jpeg(img)
        self.somebody(f'{WORDS[kind]}, {stamp(f.wall)}', kind, gap, photo=picture, buttons=[
            [*self.live(), ('🔓 Disarm', 'disarm')],
            [('🔔 Siren', 'siren'), ('🗣 Warning', 'warn'), ('🔕 Mute 30 min', 'mute')]])
        if kind == 'person' and self.bark_at is None and (after := self.cfg['alerts'].get('bark_after_seconds')):
            rung_at = self.him.ring.due if self.him.ring else f.t       # before that, he can't react
            self.bark_at, self.warned = rung_at + after, False
        file = self.recordings / day(f.wall) / f"{time.strftime('%H%M%S', time.localtime(f.wall))}-alarm.jpg"
        with survive('alarm photo'):
            file.parent.mkdir(exist_ok=True, mode=0o700)
            file.write_bytes(picture)
            ev.photo = ev.photo or str(file.relative_to(self.recordings))
            self.backup.add(file)
        for clip in ev.ready[-1:]:                      # the piece just before: how they came in
            self.ship(ev, clip)
        ev.ready.clear()

    def somebody(self, words, kind, gap, **message):
        """Somebody is there: it rings, if this kind didn't a moment ago, and if it can't wait for a sign of him."""
        rings = self.may_ring(kind, gap)
        wait = self.him.waits(words, **message) if rings else ''
        self.tell(words + wait, loud=rings and not wait, **message)

    def check_light(self, look, f):
        """A lamp that goes off or on, or something over the lens."""
        from motion import BRIGHT, DARK
        self.lights.append((look, f))
        blind = look.light < (BRIGHT if self.blind else DARK) or look.detail < 6
        if blind == self.blind:
            self.turned = None
            return
        self.turned = self.turned or (f.t, *next(x for x in self.lights if f.t - x[1].t <= 2))
        since, before, picture = self.turned
        if f.t - since < (1.5 if blind else LAMP) or not (blind or self.steady(f, 2, 'light')):
            return
        self.blind, self.turned, self.glow_at = blind, None, 0.0
        self.motion.reset(blind, f.jpeg)                # and what only the fading light seemed to move is forgotten
        sudden = abs(before.light - look.light) > 15 or before.detail > 2 * look.detail
        if blind and sudden:
            self.tell(f'⚫ The picture went black at once, {stamp(f.wall)}: the light went off, or something covers '
                      'the camera. This is the last good picture.', photo=picture.jpeg, loud=self.may_ring('black', 60))
        elif blind:
            self.tell(f'🌙 It is getting too dark to recognise anyone ({stamp(f.wall)}). From now on any movement '
                      'rings, as long as the camera can still make it out. In full darkness it sees nothing: leave a '
                      'lamp on next time.')
        elif sudden:
            self.somebody(f'💡 A light went on in the dark flat, {stamp(f.wall)}', 'lamp', 60, photo=f.jpeg)

    # --- events and clips -------------------------------------------------------------------------------------------

    def new_clip(self, first, done):
        from camera import Clip
        return Clip(self.recordings / day(first.wall), first, self.cfg['camera']['fps'],
                    lambda clip: self.orders.put(internal(lambda: done(clip))))

    def begin(self, f):
        """An event starts, with the seconds before it."""
        frames = [p for p in self.cam.frames() if p.seq <= f.seq and f.t - p.t <= PRE_ROLL] or [f]
        ev = self.event = Event(f.wall, f.t, f.t)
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
        self.quiet_word(ev)

    def quiet_word(self, ev):
        """Movement without a person: a silent photo now and then."""
        gap = self.cfg['alerts']['quiet_every_minutes'] * 60
        if not ev.alarmed and gap and ev.peak[1] and self.may_ring('quiet', gap):
            self.tell(f'{WORDS[ev.kind]}, {stamp(ev.start)}', photo=ev.peak[1].jpeg)

    def clip_done(self, ev, clip):
        if clip.error:
            self.trouble('clip', f'A clip could not be saved: {clip.error}')
        elif ev.alarmed:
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
        self.view, self.empty, self.jumped, self.fresh_at = b'', b'', 0.0, time.monotonic()
        self.glow_at = 0.0
        self.flashes.clear()
        (self.plugged, self.level), self.lid = util.power(), util.lid_closed()
        self.awake.hold(True)
        self.outage.set(True)
        self.him.armed()
        self.save()

    def introduce(self, f, look):
        """The first message after arming: what it sees, and what would weaken it."""
        from motion import DARK
        self.blind = look.light < DARK or look.detail < 6
        notes = []
        if self.blind:
            self.motion.reset(True, f.jpeg)
            notes.append('🌙 The picture is almost black: the room is dark, or something covers the lens (a sticker, a '
                         'slider?). I can’t recognise anyone, and movement rings only if the camera can still make '
                         'it out. Leave a lamp on.')
        if not self.plugged:
            notes.append(f'🔋 The laptop is not plugged in ({self.level} %).')
        if not self.awake.held:
            notes.append('😴 Nothing here keeps the laptop awake: it may fall asleep, and I with it.')
        if note := self.lock_note():
            notes.append(note)
        head = f"{self.announce}{', with a warning' * bool(notes)}, {stamp(f.wall)}. This is what I see."
        self.tell('\n'.join([head, *notes]), photo=f.jpeg, buttons=[[*self.live(), ('🔓 Disarm', 'disarm')]],
                  loud=bool(notes) and not self.him.alone,      # if it armed itself, he may be asleep
                  again=False)                                  # he has only just left: one ring is enough
        self.announce = ''

    def lock_note(self):
        """What he should know if the lock wasn't seen closed."""
        cfg, (which, _) = self.cfg['arming'], self.lock_now or ('', None)
        if self.lock_seen:
            return ''
        if which.startswith('Hyprland'):                # it would know
            return '🔓 The screen is not locked.' if cfg['lock_screen'] else ''
        unsure = 'I can’t see whether the screen is locked.' if cfg['lock_screen'] else ''
        if cfg['unlock_disarms']:
            return f'🔓 I can’t tell when you unlock this laptop: switch me off with /disarm. {unsure}'.rstrip()
        return unsure and f'🔓 {unsure}'

    def check_lock(self, now):
        """Unlocking the laptop takes his password, so whoever does it is him: switch off. But only if the very lock
        that was seen closed is open now: anything else proves nothing. And only what is seen twice in a row counts."""
        before, self.lock_now = self.lock_now, util.locked()
        (which, closed), twice = self.lock_now, self.lock_now == before
        if which == self.lock_seen:
            self.lock_known = now
        if closed and twice and which != self.lock_seen:
            self.lock_seen, self.lock_known = which, now
            self.save()
            if not which.startswith('Hyprland'):        # KDE opens a lock that closed by itself without the password
                util.lock_session()                     # for some seconds, but not one that was ordered
        elif closed is False and twice and which == self.lock_seen and self.cfg['arming']['unlock_disarms']:
            self.tell(self.go_off(f'the laptop was unlocked with your password at {stamp()}'), loud=True)
            self.him.unlocked()
        elif self.lock_seen and now - self.lock_known > 60:
            self.lock_seen = ''
            self.save()
            if self.cfg['arming']['unlock_disarms']:
                self.tell('🔓 I can’t tell any more when you unlock this laptop: its desktop or its login service '
                          'ended or was started again. I stay armed; switch me off with /disarm.', loud=True, note=True)

    def guard(self, now):
        last = self.cam.last()
        picture = last.jpeg if last and now - last.t < 5 else None      # never an old one as if it were now
        plugged, level = util.power()
        if self.plugged and not plugged:
            self.tell(f'🔌 Power gone, {stamp()}: unplugged, or a power cut. Battery {level} %.', photo=picture,
                      loud=True)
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
        silent = self.cam.silent_for() > 8
        if silent or now - self.fresh_at > 60:
            if not self.cam_down:
                self.cam_down = True
                self.tell(f'📷 The camera gives no picture ({self.why_dark()}). I keep trying.' if silent else
                          '📷 The camera has given no new picture for a minute: it hangs. I keep trying.', loud=True)
            if now - self.kicked > (15 if silent else 120):
                self.kicked = now
                self.cam.restart()

        if (self.outage.failing and time.time() - self.outage.failing > 120 and self.bot.lost_at is None
                and self.may_ring('outage', 6 * 3600)):
            self.tell('📡 ntfy.sh does not answer, so the alarm for when the laptop itself is gone is not set'
                      + ', and nothing rings on silent' * self.loud.on + '. I keep trying; everything else works.',
                      loud=True, note=True)

        today, hour = time.strftime('%Y-%m-%d'), time.localtime().tm_hour
        if (hour == self.cfg['alerts']['daily_photo_hour'] and self.daily != today
                and time.time() - max(self.since, self.told_at) > 6 * 3600):
            self.daily = today
            if self.cam_down or self.event:
                return self.tell(self.status(), loud=self.cam_down, note=True)
            self.tell(f"All quiet. Armed since {time.strftime('%a %H:%M', time.localtime(self.since))}.", photo=picture)

    def why_dark(self):
        if users := self.cam.users():
            return f"{', '.join(users)} is using the camera"
        return self.cam.errors[-1] if self.cam.errors else 'the camera does not answer'

    def go_off(self, why=''):
        """Switch off; returns the message that says so."""
        if self.event:
            self.finish()
        self.him.off()
        was, self.mode, self.announce, self.lock_at = self.mode, 'off', '', None
        self.look_until = 0.0                           # off means closed, even if the live page is still open
        self.wants.clear()
        self.awake.hold(False)
        self.outage.set(False)
        self.reacted()
        since, self.since = self.since, time.time()
        self.save()
        text = f"⚪ Disarmed{f': {why}' if why else ''}. The camera is off."
        if was == 'armed':
            text += f"\nArmed since {time.strftime('%a %H:%M', time.localtime(since))}: "
            text += (', '.join(f'{stamp(t, False)} {plain(kind)}' for t, kind in self.count[-8:])
                     if self.count else 'nothing happened') + '.'
        return text

    # --- orders -----------------------------------------------------------------------------------------------------

    def do_arm(self, o, greeting='🟢 Armed'):
        if self.mode == 'armed':
            return o.reply(f"Already armed since {time.strftime('%a %H:%M', time.localtime(self.since))}.")
        delay = 0 if o.arg.lower() in ('now', '0', 'jetzt') else self.cfg['arming']['delay_seconds']
        self.mode, self.arm_at, self.lock_seen, self.lock_now = 'arming', time.monotonic() + delay, '', None
        self.muted_until, self.greeting = 0.0, greeting
        self.awake.hold(True)
        self.save()
        lost = self.unheard()
        if lost:                                        # he must learn it before he leaves, wherever he armed me
            util.notify(f'{lost} I arm all the same.')
            if delay:                                   # otherwise it is said in a moment, when I am armed
                self.say_unheard()
        if self.cfg['arming']['lock_screen']:
            self.settled = time.monotonic() + (0 if util.locked()[1] else DISPLAY_OFF) + (READING if lost else 0)
            if lost:
                self.lock_at = time.monotonic() + READING
            else:
                util.lock_screen()
        then = f'{lost} I arm all the same, and send what I see as soon as I can.' if lost else 'A photo follows.'
        o.reply(f'⏳ Armed in {delay} seconds. {then}' if delay else f'⏳ Arming. {then}',
                buttons=[[('Stop', 'disarm')]])

    def do_auto(self, o):
        self.him.guide(o)

    def do_coming(self, o):
        self.him.coming(o)

    def unheard(self):
        """What he must know while nothing gets through; '' if all is well."""
        if self.bot.lost_at:
            return (f'⚠️ Telegram can’t be reached since {stamp(self.bot.lost_at, False)}: right now nobody would hear '
                    'an alarm.')
        return '' if self.bot.well() else '⚠️ I don’t get through to Telegram: right now nobody would hear an alarm.'

    def say_unheard(self):
        """He may be on his way out, with the screen locked behind him."""
        if not self.sound.lacks(voice=True):
            self.sound.say(UNREACHED, self.ram / 'unreached.wav')

    def do_disarm(self, o):
        if self.mode == 'off':
            return o.reply('I’m off already. The camera is closed.')
        text = self.go_off('' if o.by == 'Telegram' else f'from {o.by}')
        o.reply(text)
        if o.by != 'Telegram':
            self.tell(text)                             # the chat always tells the whole story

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
        self.reacted()
        o.reply(f'🔕 No messages until {stamp(self.muted_until, False)}. I keep recording.')

    def do_ring(self, o):
        """Would he hear an alarm? The first real one stayed unheard: the phone was on Do Not Disturb."""
        from bot import UNHEARD
        if self.bot.lost_at and not self.loud.on:
            return o.reply(f'I have not reached Telegram since {stamp(self.bot.lost_at, False)}: nothing rings now.')
        if o.by == 'Telegram':                          # an open chat doesn't ring, and he is looking at it
            self.test = time.monotonic() + 10, self.ring
            return o.reply('Close this chat and lock your phone: in ten seconds it must ring.')
        self.ring()
        o.reply(f'Your phone must ring now.\n\n{UNHEARD}')

    def ring(self):
        """Even while muted: he asked for it."""
        from bot import UNHEARD
        from loud import SILENT
        muted, on = time.time() < self.muted_until, self.loud.on
        if on:
            self.loud.ring(f'Test, {stamp()}')
        self.bot.send(f'🔔 This is how an alarm rings, {stamp()}. If you heard it, all is well.'
                      + ' It goes on until you press the button.' * on
                      + (f' But I am muted until {stamp(self.muted_until, False)}: no real one rings before.' * muted)
                      + f'\n\n{SILENT if on else UNHEARD}', loud=True, buttons=[[STOP]] if on else None)

    def do_siren(self, o):
        if o.arg.lower() in ('off', 'stop', 'aus'):
            self.sound.stop()
            return o.reply('Quiet.')
        if lacking := self.sound.lacks():
            return o.reply(f'No siren: this laptop lacks {lacking}.')
        self.sound.siren()
        o.reply('🔔 Siren for 30 seconds.', buttons=[[('Stop it', 'quiet')]])

    def do_quiet(self, o):
        self.sound.stop()
        o.reply('Quiet.')

    def do_warn(self, o):
        if lacking := self.sound.lacks(voice=True):
            return o.reply(f'I can’t speak: this laptop lacks {lacking}.')
        self.sound.warn()
        o.reply('🗣 The laptop says that they are being filmed and must leave.')

    def do_say(self, o):
        if not o.arg:
            return o.reply('What should I say? For example: /say Hallo, ich bin gleich da')
        if lacking := self.sound.lacks(voice=True):
            return o.reply(f'I can’t speak: this laptop lacks {lacking}.')
        self.sound.say(o.arg[:500])
        o.reply('🗣 Saying it in a few seconds.')

    def do_phone(self, o):
        """The app ntfy can do what Telegram can't: ring on silent, and when this laptop is gone. The first is off until
        he says that he has heard it."""
        from loud import GUIDE, SILENT
        test = [[('🔊 Ring it', 'phone test')]]
        match o.arg.lower():
            case 'test':
                self.test = time.monotonic() + 10, self.ring_loud
                o.reply('Lock your phone: in ten seconds it must ring, again and again.')
            case 'yes':
                self.loud.turn(True)
                o.reply('🔊 Good. Every alarm rings like that now: for up to ten minutes, or until you press a button '
                        'here, write to me, open the live page or unlock the laptop. /ring tests it, “/phone off” '
                        'switches it off.')
            case 'no':
                o.reply('ntfy.sh does not answer right now.\n\n' * self.loud.failing + SILENT, buttons=test)
            case 'off':
                self.loud.turn(False)
                o.reply('Off. Alarms ring in Telegram only. The one for when the laptop itself is gone stays.')
            case _:
                o.reply(GUIDE.format(topic=self.topic), parse_mode='HTML', buttons=test)

    do_outage = do_phone                                # the button of an older version

    def ring_loud(self):
        """Silent in Telegram: what he hears can only be ntfy."""
        self.loud.ring(f'Test, {stamp()}')
        self.bot.send('🔊 ntfy rings now, again and again. Did you hear it, with the phone on silent?',
                      buttons=[[('✅ It rang', 'phone yes'), ('🔇 It stayed silent', 'phone no')]])

    def do_seen(self, o):
        o.reply('Your phone is quiet. I keep watching: the next alarm rings again.')

    def do_backup(self, o):
        self.backup.wake.set()
        o.reply(self.backup.status())

    def do_help(self, o):
        o.reply(HELP)

    do_start = do_help

    # --- telling ----------------------------------------------------------------------------------------------------

    def extras(self):
        """What this laptop lacks, said once: the watch works without it."""
        sound, voice = self.sound.lacks(), self.sound.lacks(voice=True)
        lacking = [line for line in (
            sound and f'/siren needs {sound}',
            voice and f'/say and /warn need {voice}',
            not shutil.which('tailscale') and '/live needs Tailscale (tailscale.com/download); /photo and /clip work',
            not self.loud.on and 'an alarm that also rings on silent and in Do Not Disturb needs the app ntfy: /phone',
            not self.backup.on.exists() and 'a copy of every alarm on Proton Drive needs a sign-in: run “wachhund '
                                            'proton” on the laptop') if line]
        if set(lacking) - set(util.load(self.states / 'lacking.json', [])):
            self.tell('ℹ️ I guard all the same, but some extras are not set up here:\n• ' + '\n• '.join(lacking))
        with survive('state'):
            util.save(self.states / 'lacking.json', lacking)

    def live(self):
        """The button that opens the live page, if there is one: Telegram refuses a message with a bad address."""
        return [('👁 Live', f'https://{self.web_host}/')] if self.owner else []

    def tell(self, text, loud=False, note=False, again=True, **more):
        """A message of my own accord. loud = it rings: a note about myself in Telegram, an alarm on silent as well, and
        again and again. While muted I only keep its first line, for when the mute ends."""
        if time.time() >= self.muted_until:
            self.told_at = time.time()
            if loud and not note and self.mode == 'armed' and self.loud.on:
                self.loud.ring(text, again)
                more['buttons'] = [*more.get('buttons', []), *[[STOP]] * again]
            self.bot.send(text, loud=loud, **more)
        elif 'video' not in more:
            self.missed.append((text.split('\n')[0], loud, loud and not note, more.get('photo') if loud else None))

    def reacted(self):
        """He knows of it: his phone may be quiet, and the laptop leaves the rest to him."""
        self.loud.stop()
        self.bark_at = None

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
            self.tell(f'⚠️ {text}', loud=self.mode == 'armed', note=True)

    def status(self):
        since = time.strftime('%a %H:%M', time.localtime(self.since))
        looking = 'open while you look' if self.cam.wanted else 'closed'
        head = {'armed': f'🟢 Armed since {since}', 'off': f'⚪ Off, the camera is {looking}',
                'arming': f'⏳ Armed in {max(0, round(self.arm_at - time.monotonic()))} seconds'}[self.mode]
        lines = [head]
        if self.bot.lost_at:
            lines.append(f'Telegram: no connection since {stamp(self.bot.lost_at, False)}')
        if self.mode == 'armed':
            lines.append(f"Camera: {'no picture' if self.cam_down else 'too dark for faces' if self.blind else 'OK'}")
            n = len(self.count) + bool(self.event)
            lines.append(f"Seen: {n} event{'' if n == 1 else 's'}{', one right now' if self.event else ''}")
        if self.muted_until > time.time():
            lines.append(f'Muted until {stamp(self.muted_until, False)}')
        plugged, level = util.power()
        lines.append(f"Power: {'plugged in' if plugged else 'ON BATTERY'}{'' if level is None else f', {level} %'}")
        files = self.files()
        used, free = sum(size for _, size, _ in files), shutil.disk_usage(self.home).free
        lines.append(f'Recordings: {len(files)} files, {used / 1e6:.0f} MB; {free / 1e9:.0f} GB of disk free')
        if self.him.phone:
            lines.append(self.him.status())
        lines.append(f'Backup: {self.backup.status()}')
        if self.mode == 'armed':
            lines.append('Outage alarm: ' + (
                f'set, last sign of life {stamp(self.outage.last_ok, False)}' if self.outage.ready() else
                'NOT set, ntfy.sh does not answer' if self.outage.failing else
                'NOT set yet' if self.bot.well() else 'NOT set, Telegram can’t be reached'))
        lines.append(f'Rings on silent: {self.loud.status()}')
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
        """The oldest recordings go when they are too many, too old, or the disk runs full; those of alarms go last."""
        cfg, now = self.cfg['storage'], time.time()
        sending, copying = self.bot.held(), self.backup.held()
        alarms = {str(self.recordings / name) for e in self.diary if e['alarm'] for name in (*e['clips'], e['photo'])}
        files = self.files()
        used, free = sum(size for _, size, _ in files), shutil.disk_usage(self.recordings).free
        for changed, size, p in sorted(files, key=lambda f: (str(f[2]) in alarms, f[0])):
            age, tight = (now - changed) / 86400, free < cfg['min_free_gb'] * 1e9
            if not (used > cfg['max_gb'] * 1e9 or age > cfg['keep_days'] or free < 0.5e9 or (tight and age > 2)):
                continue
            if str(p) in sending or age < 0.01 or (str(p) in copying and not tight):
                continue                                # still being written, sent or copied
            if str(p) in copying:
                self.trouble('copies', 'The disk is too full: recordings had to go before they were copied to Proton.')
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
        for folder in (self.ram, self.states):          # in memory as well: the disk may be full
            with survive('state'):
                util.save(folder / 'state.json', {'mode': self.mode, 'since': self.since, 'lock_seen': self.lock_seen,
                                                  'boot': util.boot_id(), 'at': time.time(), **self.him.state()})

    def restore(self):
        """After a restart: carry on as before, and rescue clips that were cut off."""
        if self.diary_file.exists():
            for line in self.diary_file.read_text(encoding='utf-8').splitlines()[-200:]:
                try:
                    self.diary.append(json.loads(line))
                except ValueError:
                    continue
        found = [s for d in (self.states, self.ram) if (s := util.load(d / 'state.json', {}))]
        old = max(found, key=lambda s: s.get('at', 0), default={})      # the newest one
        if old.get('mode') in ('armed', 'arming'):
            if old.get('boot') == util.boot_id():
                seen = old.get('lock_seen')             # the first version only wrote down that there was one
                self.lock_seen, self.lock_known = seen if isinstance(seen, str) else '', time.monotonic()
                self.go_armed('🟢 Armed again after a restart')
                self.since = old.get('since', self.since)
                self.save()
            elif self.cfg['arming']['unlock_disarms'] and util.disk_password():
                self.tell('The laptop was started again while I was armed. That takes your disk password, so I take it '
                          'that it was you: I’m off now. /arm switches me on.', loud=True)
                self.save()
            else:                                       # a burglar could have done it
                self.go_armed('🟢 Armed again')
                self.tell('The laptop was started again while I was armed, so I stay armed. If it was you, switch me '
                          'off with /disarm.', loud=True)
        if self.mode == 'off':                          # what rang before the restart, he has switched off
            self.reacted()
        cut = list(self.recordings.rglob('*.mkv'))
        if cut:
            util.forever('rescue', lambda: self.rescue(cut))
        self.him.restore(old)

    def rescue(self, cut):
        from camera import to_mp4
        broken = 0
        for mkv in cut:
            if not mkv.exists():
                continue
            try:
                to_mp4(mkv)
            except (OSError, subprocess.SubprocessError):
                broken += 1
                with survive('rescue'):
                    mkv.rename(mkv.with_suffix('.broken'))
                continue
            self.backup.add(mkv.with_suffix('.mp4'))
            self.tell(f'🎞 A clip that was cut off: {mkv.parent.name}, {mkv.stem[:2]}:{mkv.stem[2:4]}:{mkv.stem[4:6]}',
                      video=mkv.with_suffix('.mp4'))
        if broken:
            self.trouble('rescue', f'{broken} clip(s) were cut off and can’t be repaired. They stay in the recordings '
                                   'folder, with the ending .broken.')

    def shut_down(self):
        """systemd stops me: finish the clip, and say so if I was on guard."""
        clip = self.event.clip if self.event else None
        if self.event:
            self.finish()
        if self.mode == 'armed':
            self.tell(f'⚠️ I’m being stopped while armed, {stamp()}: the laptop shuts down, or I restart.', loud=True)
        if clip:
            clip.join(8)
        while self.take():
            pass
        end = time.monotonic() + 4
        while (self.bot.waiting('now') or self.loud.busy()) and time.monotonic() < end:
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
    """(his Tailscale name, the live page's address): only requests from both are answered. (None, …) = no live page."""
    try:
        s = json.loads(subprocess.run(['tailscale', 'status', '--json'], capture_output=True, text=True, timeout=10,
                                      check=True).stdout)
        him, host = s['User'][str(s['Self']['UserID'])]['LoginName'], s['Self']['DNSName'].rstrip('.')
        return (him, f'{host}:8443') if host else (None, 'unknown')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None, 'unknown'                          # not there, or signed out


# --- the command ----------------------------------------------------------------------------------------------------

def ask(name, arg=''):
    """Send an order to the running service."""
    said = util.ask(HOME, f'/{name}', arg)
    return said if said is not None else sys.exit('Wachhund is not running. Start it: systemctl --user start wachhund')


def proton():
    """Sign in, then prove it: a small file goes up, is found there, and is removed again."""
    from backup import Backup
    tool = HERE / 'bin/proton-drive'
    if not tool.exists() and subprocess.run(['sh', str(HERE / 'setup.sh'), 'proton']).returncode:
        sys.exit(1)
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
    elif name == 'setup':
        from firststart import setup
        setup(HOME, HERE, MENU)
    elif name == 'dress':
        from bot import credentials
        from firststart import Direct, dress
        if not (found := credentials()):
            sys.exit('There is no Telegram bot yet. Run: wachhund setup')
        dress(Direct(HOME, found[0]), HERE, MENU)
    elif name == 'proton':
        proton()
    elif name in ('status', 'arm', 'disarm', 'auto', 'photo', 'clip', 'events', 'ring', 'phone'):
        print(ask(name, arg))
    else:
        print(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
