"""The dead man's switch: tells the phone when the laptop itself can't any more.

While armed, a warning lies ready at ntfy.sh, due in 15 minutes, and every 8 minutes it is pushed back again. If the
laptop is stolen, switched off, or loses power or internet, nobody pushes it back and it reaches the phone.
The topic's random name is the only key to it; the message says nothing about who or where.

It is pushed back only while he can be reached by Telegram: if alarms can't get out, this one must ring.
"""
import secrets
import threading
import time

import requests

from util import forever

DUE, EVERY = 15 * 60, 8 * 60        # 180 messages a day; ntfy.sh allows 250
SETTLE = 6      # ntfy stores messages in batches: an update or a cancellation right after one is lost on it (tested)
LETTERS = 'abcdefghjkmnpqrstuvwxyz23456789'


def topic(file):
    """The secret channel name, made up once."""
    if not file.exists():
        file.write_text('wachhund-' + ''.join(secrets.choice(LETTERS) for _ in range(12)), encoding='utf-8')
        file.chmod(0o600)
    return file.read_text(encoding='utf-8').strip()


class Outage:
    def __init__(self, topic, log, well=lambda: True, server='https://ntfy.sh', due=DUE, every=EVERY):
        self.base, self.log, self.due, self.every = f'{server}/{topic}', log, due, every
        self.well = well            # does Telegram work?
        self.armed, self.armed_at = False, 0.0
        self.soon = None            # the warning is due after so many seconds, instead of `due`
        self.failing = None         # clock time since which ntfy doesn't answer
        self.pending = True         # a warning may still lie there from an earlier run
        self.last_ok = 0.0          # clock time of the last sign of life
        self.posted = -SETTLE       # when the last one went out (monotonic)
        self.wake = threading.Event()

    def start(self):
        forever('outage alarm', self.run)

    def set(self, armed):
        self.armed, self.armed_at, self.soon = armed, time.time(), None
        self.wake.set()

    def hurry(self, seconds):
        """While a ring waits for a sign of him, the warning is due so soon: he may be a burglar. None = as usual."""
        self.soon = seconds
        self.wake.set()

    def ready(self):
        """Does a warning lie at ntfy that will ring if this laptop falls silent?"""
        return self.armed and self.last_ok >= self.armed_at and time.time() - self.last_ok < self.due

    def test(self):
        """A warning that nobody pushes back: it rings after a minute. True if ntfy took it."""
        try:
            return requests.post(f'{self.base}/test', timeout=15, headers={
                'In': '60s', 'Title': 'Wachhund: test', 'Priority': 'urgent', 'Tags': 'white_check_mark'},
                data='This is how it sounds when the laptop is gone. All is well.').ok
        except requests.RequestException:
            return False

    def run(self):
        http = requests.Session()
        while True:
            wait = self.every
            time.sleep(max(0, self.posted + SETTLE - time.monotonic()))
            try:
                if self.armed and not self.well():
                    wait = 30
                elif self.armed:
                    now = time.strftime('%d.%m. %H:%M')
                    r = http.post(f'{self.base}/laptop', timeout=20, headers={
                        'In': f'{self.soon or self.due}s', 'Title': 'Wachhund is silent', 'Priority': 'urgent',
                        'Tags': 'rotating_light'},
                        data=f'No sign of life from the laptop since {now}. It is off or stolen, or it has no power, '
                             'no internet or no way to Telegram. It was armed.')
                    r.raise_for_status()
                    self.pending, self.last_ok, self.posted = True, time.time(), time.monotonic()
                    self.failing = None
                elif self.pending:
                    r = http.delete(f'{self.base}/laptop', timeout=20)
                    if r.status_code != 404:
                        r.raise_for_status()
                    self.pending, self.failing = False, None
            except requests.RequestException as e:
                if not self.failing:
                    self.failing = time.time()
                    self.log(f'outage alarm: ntfy not reached ({type(e).__name__})')
                wait = 30
            self.wake.wait(wait if self.armed or self.pending else None)
            self.wake.clear()
