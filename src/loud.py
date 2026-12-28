"""The loud alarm: rings the phone even on silent and in Do Not Disturb, again and again until he reacts.

On an iPhone Apple allows that only to a few apps. Telegram isn't one of them; ntfy is, since version 1.9, and the
outage alarm needs ntfy anyway. The app sounds once for each message. So with every alarm the next rings are laid ready
on ntfy's server, which sends them when they are due, even if the laptop was smashed meanwhile. When he reacts, the
laptop takes back those that are left.
"""
import contextlib
import queue
import re
import time

import requests

import util
from outage import EVERY, SETTLE
from util import forever, survive

AGAIN = (20, 40, 60, 90, 120, 180, 300, 600)        # the next rings, so many seconds after an alarm
APART = 20          # none of them where one from an earlier alarm lies already, give or take so many seconds
SOONEST = 12        # ntfy refuses a delay below ten seconds
LISTEN = 5          # so often it asks whether he pressed the button in ntfy: more would be too much for ntfy.sh

GUIDE = """📱 <b>An alarm that is hard to miss.</b> It rings on silent and in Do Not Disturb, again and again until \
you react. And it rings when the laptop itself is gone (stolen, switched off, no power or internet). Once, two minutes:

1. Install the free app “ntfy” (App Store, Google Play or F-Droid). If you have it, update it: an iPhone needs version \
1.9. Allow whatever it asks for.
2. In the app: +, then this topic (tap to copy):
<code>{topic}</code>
3. In the app’s Settings, switch on:
   iPhone: “Critical alerts for max priority”
   Android: “Keep alerting for highest priority”, and in the settings of its channel for max priority “Override Do Not \
Disturb”
4. Switch your phone to silent, press the button here, and lock the phone. In ten seconds it must ring."""

SILENT = """If it stays silent, it is usually one of these:
1. The app is too old: an iPhone needs ntfy 1.9 or newer.
2. In ntfy under Settings, “Critical alerts for max priority” is off.
3. In the iPhone’s Settings > Notifications > ntfy, “Allow Notifications” or “Critical Alerts” is off.
4. The topic in ntfy is not exactly the one that /phone shows."""


def words(text):
    """The first few words without the symbol, “Person, 20:57:03”: ntfy needn't know more."""
    return re.split(r' \(|[:.](?:\s|$)', re.sub(r'^\W+', '', text), maxsplit=1)[0]


class Loud:
    def __init__(self, topic, file, log, answered=lambda: None, server='https://ntfy.sh'):
        self.base, self.file, self.log = f'{server}/{topic}', file, log
        self.answered = answered                # called when he has pressed the button in ntfy
        known = util.load(file, {})
        self.on = known.get('on', False)        # only once he has heard it
        self.laid = known.get('laid', {})       # the rings that lie at ntfy: {name: when it is due (clock time)}
        self.since = known.get('since', 0)      # ntfy's own time of the last alarm
        self.calls, self.ahead = [], []         # (words, again?) to ring now; (due, words) to lay ready
        self.ringing = True                     # False = he has reacted
        self.posted = time.monotonic()          # when the last ring was laid ready: maybe just before a restart
        self.failing = False                    # ntfy doesn't answer, or takes no more
        self.mail = queue.Queue()               # from the watch: (words, again?), or None when he has reacted
        self.http = requests.Session()

    def start(self):
        forever('loud alarm', self.run)

    def turn(self, on):
        self.on = on
        self.save()

    def save(self):
        with survive('loud alarm'):
            util.save(self.file, {'on': self.on, 'since': self.since, 'laid': self.laid})

    def ring(self, text, again=True):
        self.mail.put((words(text), again))

    def stop(self):
        """He has reacted."""
        self.mail.put(None)

    def busy(self):
        """Something still has to reach ntfy: a ring, or that it should be quiet."""
        return not self.mail.empty() or bool(self.calls or self.ahead or self.laid and not self.ringing)

    def status(self):
        return ('no, /phone sets it up' if not self.on else 'yes, but ntfy.sh does not answer' if self.failing else
                'yes')

    # --- the thread -------------------------------------------------------------------------------------------------

    def run(self):
        rest = 0
        while True:
            self.read(rest)
            try:
                rest = self.step()
            except requests.RequestException as e:
                rest = self.trouble(e)
            if rest is None:
                self.http.close()                       # by the next alarm it would be dead (see IDLE in bot.py)

    def read(self, rest):
        """The news from the watch. It waits so many seconds for the first (None = as long as it takes)."""
        with contextlib.suppress(queue.Empty):
            while True:
                news = self.mail.get(timeout=rest)
                self.calls = [*self.calls, news][-3:] if news else []       # the last three, after hours offline
                self.ahead = self.ahead if news else []
                self.ringing, rest = bool(news), 0

    def step(self):
        """Does what is most urgent. Returns how many seconds it may rest then (None = until there is news)."""
        now = time.time()
        self.laid = {name: due for name, due in self.laid.items() if due > now}         # the others have rung
        if self.calls:
            answer = self.post(self.calls[0][0])
            text, again = self.calls.pop(0)
            self.since = int(now)                       # a press from before must not silence this one
            with contextlib.suppress(ValueError, KeyError, TypeError):
                self.since = int(answer.json()['time'])
            if again:
                self.ahead = self.plan(text, answer)
            return 0
        if self.laid and not self.ringing:
            if (early := self.posted + SETTLE - time.monotonic()) > 0:
                return early
            name = min(self.laid, key=self.laid.get)
            self.ask('DELETE', f'/{name}')
            self.laid = {other: due for other, due in self.laid.items() if other != name}
            self.save()
            return 0
        if self.ahead:
            due, text = self.ahead[0]
            if due - now > SOONEST:
                self.post(text, due)
            self.ahead.pop(0)
            return 0
        if self.laid and self.pressed():
            self.answered()
        return LISTEN if self.laid else None

    def ask(self, method, path='', **more):
        answer = self.http.request(method, self.base + path, timeout=10, **more)
        answer.raise_for_status()
        self.failing = False
        return answer

    def post(self, text, due=None):
        """One ring: at once, or when it is due."""
        headers = {'Title': 'Wachhund', 'Priority': 'urgent', 'Tags': 'rotating_light',
                   'Actions': f'http, Stop ringing, {self.base}-seen, clear=true'}
        if not due:
            return self.ask('POST', headers=headers, data=text.encode())
        name, headers['In'] = f'ring-{int(due)}', f'{round(due - time.time())}s'
        self.laid = {**self.laid, name: due}
        self.save()                                     # first: whatever happens now, it can be taken back
        try:
            return self.ask('POST', f'/{name}', headers=headers, data=text.encode())
        finally:
            self.posted = time.monotonic()

    def plan(self, text, answer):
        """The next rings, but only as many as ntfy's daily limit allows: the outage alarm needs its share of that, and
        a ring may cost two, one to lay it ready and one to take it back."""
        now = time.time()
        left = re.search(r'"messages";r=(\d+);t=(\d+)', answer.headers.get('RateLimit', ''))
        most = (int(left[1]) - int(left[2]) // EVERY - 5) // 2 if left else len(AGAIN)
        free = [now + s for s in AGAIN if all(abs(now + s - due) > APART for due in self.laid.values())]
        return [(due, text) for due in free[:max(0, most)]]

    def pressed(self):
        """Did he press the button in ntfy? It writes to a channel of its own."""
        return bool(self.ask('GET', '-seen/json', params={'poll': 1, 'since': self.since}).text.strip())

    def trouble(self, e):
        """Without internet it tries again soon. When ntfy takes no more today, asking on would only get us banned."""
        code = e.response.status_code if e.response is not None else 0
        if not self.failing:
            self.log(f'loud alarm: ntfy not reached ({code or type(e).__name__})')
        self.failing, wait = True, 10 if self.failing else 2
        if code == 429:
            wait = e.response.headers.get('Retry-After', '')
            wait = int(wait) if wait.isdigit() else 60
        if wait > 60 or 400 <= code < 500 and code != 429:
            self.calls, self.ahead, self.laid = [], [], {}
            return None
        return wait
