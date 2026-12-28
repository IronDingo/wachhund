"""Coming and going: it arms itself when he has left, and knows him by his phone when he comes home.

The laptop pings the phone through Tailscale. Only the phone's own key can answer, and the address that answers says
where it is: on the laptop's own network it is at home; by a relay, or from anywhere else, it is out. No answer says
nothing: phones sleep, and their batteries run down.

Only a phone that left with him can come home. One that stays in the flat switches nothing off, and whatever fails in
here leaves things as they are without it: armed, and it rings.
"""
import ipaddress
import json
import os
import re
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import util
from bot import Order

GONE = 300                  # only answers from elsewhere for so long: it has left
TAKEN = 600                 # he takes it with him: it leaves so soon after I was armed. One that stays was left behind
BACK = 600                  # its return counts for so long; whoever comes in later may be somebody else
EVERY, RARELY = 60, 300     # seconds between two looks; RARELY spares its battery while it is out and nothing waits
UNSURE = 900                # it has been out for so long, and I still can't arm myself: he should know
MORNING = '05:00'           # what leaves between midnight and then may only have dropped the Wi-Fi in its sleep
SILENT = 12 * 3600          # no night is longer: Tailscale is off on the phone, or signed out
MARGIN = 30                 # if the laptop dies while a ring waits, ntfy rings so long after that ring was due
CARDS = Path(os.environ.get('WACHHUND_NET', '/sys/class/net'))      # the tests have some of their own

EXPLAIN = """📱 I see your phone here: {name}. If you like, I arm myself from now on, and I know you by it.
• It has been out for five minutes, and the laptop is locked: I arm myself and send you the photo, silently. The \
button under it switches me off again, for example when somebody is still in the flat. Between midnight and five I \
only ask, because a phone may drop the Wi-Fi while you sleep.
• Somebody comes in: {coming}
So take the phone with you, with Wi-Fi and Tailscale on, and leave the laptop as always: open, plugged in, a lamp on. \
Whoever takes your phone can come in without a ring.

{how}"""
COMING = """the photo comes at once, but silently. If your phone has come home as well, or you unlock the laptop, I \
switch myself off. Otherwise it rings after {} seconds."""
AT_ONCE = """it rings at once, as before, until /phone is set up. From then on I wait {} seconds for a sign that it’s \
you. Not without that app: if somebody broke the laptop meanwhile, nothing else could still ring."""
ON = """✅ On: I know you by {name}. Try it: lock the laptop, take the phone out for ten minutes, and come back in.
/auto shows how it is doing, “/auto off” ends it."""
FIRST = '\n\nDo /phone as well, it takes two minutes: until then it rings as soon as you come in.'
BLIND = '\n\nBut on this desktop I can’t see whether the screen is locked, so I can’t arm myself: send /arm as before.'
NO_PHONE = """I know you by your phone. For that, Tailscale has to run on this laptop and on the phone, signed in with \
the same account: tailscale.com/download. Then send /auto again."""
NOT_HERE = """{names} doesn’t answer from this network. Is it in the same Wi-Fi as this laptop (not in the one for \
guests), with Tailscale on? Then send /auto again."""


# --- the signs ------------------------------------------------------------------------------------------------------

def phones():
    """{name: addresses} of his own phones and tablets that are switched on; {} also if there is no Tailscale."""
    try:
        s = json.loads(util.output('tailscale', 'status', '--json'))
        return {p['DNSName'].split('.')[0]: p['TailscaleIPs'] for p in s['Peer'].values()
                if p['UserID'] == s['Self']['UserID'] and p['OS'] in ('iOS', 'android') and p['Online']}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}


def look(address, tries):
    """Where is the phone? 'here', 'out', or '' if it doesn't answer. It has several addresses, and it is chance which
    of them answers first: so one answer from here is enough, and "out" takes all the tries."""
    found = ''
    for _ in range(tries):
        said = util.output('tailscale', 'ping', '--c=1', '--until-direct=false', '--timeout=2s', address, timeout=5)
        if path := re.search(r'^pong from .* via (\S+) in ', said, re.M):
            if next_door(path[1]):
                return 'here'
            found = 'out'
    return found


def next_door(path):
    """Is that an address on the laptop's own network? Then it takes no router to get there. Only a real network card
    counts: through a VPN, the whole world is next door."""
    try:
        way, = ip('route', 'get', str(ipaddress.ip_address(path.rpartition(':')[0].strip('[]'))))
    except ValueError:                                  # a relay, "DERP(fra)", or there is no way at all
        return False
    return not way.keys() & {'gateway', 'via'} and card(way.get('dev', ''))


def router():
    """The hardware address of the router, which tells one network from another; '' = none."""
    for way in ip('route', 'show', 'default'):
        if card(way.get('dev', '')):
            for it in ip('neigh', 'show', way.get('gateway', '-'), 'dev', way['dev']):
                return it.get('lladdr', '')
    return ''


def ip(*words):
    said = util.output('ip', '-j', *words)
    return json.loads(said) if said.strip() else []


def card(name):
    """A real network card, for a cable or for Wi-Fi (Linux calls both type 1)."""
    return (CARDS / name / 'device').exists() and (CARDS / name / 'type').read_text().strip() == '1'


def clock(then):
    """The time of day of a moment on the monotonic clock."""
    return time.strftime('%H:%M', time.localtime(time.time() - time.monotonic() + then))


# --- what follows from them -----------------------------------------------------------------------------------------

@dataclass
class Ring:
    """One that waits for a sign of him."""
    due: float              # (monotonic)
    words: str
    message: dict           # its photo and its buttons


class Him:
    def __init__(self, app, file):
        self.app, self.file = app, file
        self.seconds = app.cfg['arming'].get('wait_seconds', 30)
        found = util.load(file, None)                   # /auto writes it
        self.phone = found if isinstance(found, dict) and found.keys() == {'name', 'addresses', 'router'} else None
        self.looking, self.next_look, self.last = False, 0.0, ''
        self.heard_at = time.monotonic()                # its last answer
        self.lost = False                               # he knows that it doesn't answer any more
        self.place = ''                                 # 'here' or 'out', as soon as that is sure
        self.out_at = None                              # the first answer from elsewhere since the last from here
        self.leave_by = 0.0                             # what leaves by then has left with him
        self.taken = False                              # the phone did
        self.back_at = None                             # and then it came home
        self.free = False                               # it has been at home since I was switched off: I may arm myself
        self.told = False                               # he knows that I can't arm myself this time
        self.alone = False                              # I armed myself: whatever I say about it, it doesn't ring
        self.ring = None                                # the ring that waits for a sign of him
        self.rang = False                               # no sign came: until I am switched off, nothing waits any more

    def ask(self, question, then):
        """An answer takes seconds, and the watch must go on: a thread asks, the main loop decides."""
        def work():
            answer = None
            try:
                answer = question()
            except Exception:
                self.app.log(f'the phone:\n{traceback.format_exc(limit=4)}')
            self.app.orders.put(Order('', data=lambda: then(answer)))
        threading.Thread(target=work, name='phone', daemon=True).start()

    def second(self, now):
        """Once a second. A mistake in here must not touch the rest of the watch."""
        try:
            if self.ring:
                self.decide(now)
            if self.phone:
                self.watch(now)
        except Exception:
            self.broke()

    def broke(self):
        self.app.log(traceback.format_exc())
        self.app.trouble('phone', 'Something in me broke while I looked for your phone. I go on without it. Details: '
                                  'journalctl --user -u wachhund')

    def watch(self, now):
        if not self.looking and now >= self.next_look:
            idle = self.place == 'out' and not (self.app.mode == 'off' and self.free)
            self.next_look = now + (1 if self.ring else RARELY if idle else EVERY)
            home, address, tries = self.phone['router'], self.phone['addresses'][0], 1 if self.ring else 3
            # in another network, the phone's place says nothing about the flat
            self.ask(lambda: look(address, tries) if router() == home else '', self.looked)
            self.looking = True
        if now - self.heard_at > SILENT and not self.lost:
            self.lost = True
            self.app.tell(f'📱 I have not found your phone since {clock(self.heard_at)}. Is Tailscale on there? With a '
                          'new router, send “/auto on”. Until I find it, I can’t arm myself, and I know you only by '
                          'your password.')

    def looked(self, where):
        self.looking = False
        if where != self.last:
            self.app.log(f"the phone: {where or 'no answer'}")
        self.last = where
        if where and self.phone:                        # /auto may have been switched off meanwhile
            self.saw(where)

    def saw(self, where):
        now = time.monotonic()
        self.heard_at, self.lost = now, False
        if where == 'here':
            if self.place == 'out' and self.taken:
                self.back_at = now
            self.place, self.out_at, self.free, self.told = 'here', None, True, False
            if self.back_at is not None and now - self.back_at >= BACK:
                self.back_at = None
                self.app.tell('📱 Your phone has been at home for ten minutes, but I haven’t seen you. I stay armed.',
                              buttons=[[('🔓 Disarm', 'disarm')]])
            return
        self.out_at = now if self.out_at is None else self.out_at
        if now - self.out_at >= GONE:
            self.place, self.back_at = 'out', None
            if self.app.mode == 'off':
                self.leave(now)
            if self.app.mode == 'armed' and not self.taken and self.out_at < self.leave_by:
                self.taken = True
                self.app.save()

    def leave(self, now):
        """He has gone. If the laptop is locked, nobody is at it, and I arm myself."""
        since = clock(self.out_at)
        if self.free and since >= MORNING and util.locked()[1]:
            self.app.log(f'arming by myself, the phone has been out since {since}')
            self.alone = True
            self.app.do_arm(Order('arm', 'now'), f'🟢 Armed by myself, because your phone left at {since}')
        elif not self.told and now - self.out_at >= UNSURE:
            why = ('I had not seen it at home before; perhaps its Wi-Fi is off' if not self.free else
                   'at night it may only have dropped the Wi-Fi while you sleep' if since < MORNING else
                   'as far as I can see, the laptop isn’t locked')
            self.free, self.told = False, True
            self.app.tell(f'📱 Your phone has been out since {since}, but {why}. So I don’t arm myself.',
                          buttons=[[('🟢 Arm', 'arm now')]])

    def came_home(self, now):
        """Did he take it with him, and is it back, for less than ten minutes?"""
        return self.place == 'here' and self.back_at is not None and now - self.back_at < BACK

    # --- a ring that waits ------------------------------------------------------------------------------------------

    def waits(self, words, **message):
        """Somebody came in. May the ring wait for a sign of him? Returns the words that say so, or '' to ring now. It
        only waits while everything else works, because these seconds belong to a burglar as well: if he breaks the
        laptop, nothing but the app ntfy can still ring."""
        try:
            now, app = time.monotonic(), self.app
            if not (self.phone and self.seconds and app.loud.on and app.outage.ready()) or self.rang or app.unheard():
                return ''
            if not self.ring:
                self.ring, self.next_look = Ring(now + self.seconds, words, message), now
                self.app.outage.hurry(self.seconds + MARGIN)
            self.ring.words, self.ring.message = words, message         # the newest one says the most
            self.app.save()
            return f'\nIf I don’t recognise you, it rings in {max(1, round(self.ring.due - now))} seconds.'
        except Exception:                               # a mistake in here must not swallow an alarm
            self.broke()
            return ''

    def decide(self, now):
        ring = self.ring
        if now >= ring.due:
            self.app.tell(ring.words, loud=True, **ring.message)
            self.ring, self.rang = None, True
            self.app.outage.hurry(None)
            self.app.save()
        elif self.came_home(now):                       # it rings as well: if that wasn't him, he sees who it was
            took = round(now - ring.due + self.seconds)
            self.app.tell(self.app.go_off(f'your phone has come home, {took} seconds after I saw you'), loud=True,
                          photo=ring.message.get('photo'), buttons=[[('🟢 That isn’t me: arm', 'arm now')]])

    def armed(self):
        """A phone that is left behind may lose the Wi-Fi in its sleep, and my own photo may wake it when somebody comes
        in. That must not look like coming home. So what counts is that it left when he did."""
        self.leave_by = time.monotonic() + TAKEN
        self.taken = self.alone                         # I armed myself because it had left

    def off(self):
        """Switched off: this absence is over. And he may have a reason: until the phone has been at home again, I don't
        arm myself."""
        self.ring, self.rang, self.taken, self.back_at = None, False, False, None
        self.free, self.told, self.alone = False, True, False

    def unlocked(self):
        """He is at the laptop, whatever his phone says."""
        self.place, self.out_at, self.back_at, self.told = '', None, None, False

    def state(self):
        """What has to outlive a restart."""
        return {'waits': self.ring.words if self.ring else '', 'rang': self.rang, 'taken': self.taken}

    def restore(self, old):
        """I was restarted. If I am armed again, what waited then is due now."""
        if self.app.mode == 'armed':
            self.rang, self.taken = bool(old.get('rang')), bool(old.get('taken'))
            self.leave_by = 0.0                         # he left long ago
            self.ring = Ring(0.0, old['waits'], {}) if old.get('waits') else None
            self.app.save()

    # --- orders -----------------------------------------------------------------------------------------------------

    def coming(self, o):
        """The phone says so itself, by a shortcut on it: quicker than any look. The call has to come from this phone,
        and only counts if it was out. So it is of no use to somebody who finds the phone in the flat."""
        if not self.phone or o.data not in self.phone['addresses']:
            return o.reply('Only the phone that /auto knows can say that.')
        if self.place != 'out' or not self.taken:
            return o.reply('I had not noticed that you left with this phone, so this changes nothing. Unlock the '
                           'laptop.')
        self.saw('here')
        o.reply('Good. If somebody comes in within the next minutes, I take it that it’s you.')

    def guide(self, o):
        """/auto finds the phone, says what will change, and switches it on if he wants that."""
        arg = o.arg.strip().lower()
        if arg in ('off', '0', 'aus'):
            self.phone = None
            with util.survive('phone'):
                self.file.unlink(missing_ok=True)
            return o.reply('Off. Only /arm switches me on, and your password or /disarm switches me off.')
        if self.phone and not arg:
            return o.reply(self.status(), buttons=[[('Switch it off', 'auto off')]])

        def question():
            found = phones()
            near = sorted((name, addresses) for name, addresses in found.items() if look(addresses[0], 2) == 'here')
            return found, near, router()
        self.ask(question, lambda answer: self.choose(o, arg, *(answer or ({}, [], ''))))

    def choose(self, o, arg, found, near, network):
        if not found:
            return o.reply(NO_PHONE)
        if not (near and network):
            return o.reply(NOT_HERE.format(names=' or '.join(sorted(found))), buttons=[[('Look again', 'auto')]])
        only = len(near) == 1
        pick = int(arg) if arg.isdecimal() else 1 if arg == 'on' and only else 0
        if not 1 <= pick <= len(near):
            how = ('Switch it on with the button, or with “/auto on”.' if only else 'Which one do you always have with '
                   'you? ' + ', '.join(f'“/auto {k}”: {name}' for k, (name, _) in enumerate(near, 1)))
            coming = ((COMING if self.app.loud.on else AT_ONCE).format(self.seconds) if self.seconds else
                      'it rings at once, as before.')
            return o.reply(EXPLAIN.format(name=' and '.join(n for n, _ in near), coming=coming, how=how),
                           buttons=[[('✅ Switch it on', 'auto on')]] if only else None)
        name, addresses = near[pick - 1]
        self.phone = {'name': name, 'addresses': addresses, 'router': network}
        with util.survive('phone'):
            util.save(self.file, self.phone)
        self.unlocked()                                 # what was known of another phone doesn't count
        self.saw('here')
        o.reply(ON.format(name=name) + FIRST * self.hasty() + BLIND * (util.locked()[1] is None))

    def hasty(self):
        """Does it ring as soon as he comes in, only because /phone is missing?"""
        return bool(self.seconds) and not self.app.loud.on

    def status(self):
        where = {'here': 'at home', 'out': f'out since {clock(self.out_at or 0)}', '': 'not found yet'}[self.place]
        silent = time.monotonic() - self.heard_at > 2 * RARELY
        return (f"By itself: on. {self.phone['name']} is {where}"
                + (f', but has not answered since {clock(self.heard_at)}' if silent else '')
                + '. When you come in it rings at once, until /phone is set up' * self.hasty())
