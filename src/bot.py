"""Telegram: sends alerts, takes orders. Only one chat is ever obeyed.

Every message is first a file in an outbox folder and is deleted once Telegram has it, so nothing is lost while the
internet is down or the program restarts. Photos and texts have their own lane, so a long clip never holds up an alert.
"""
import collections
import contextlib
import json
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from util import forever, survive

STALE = 120         # an order older than this many seconds came while the laptop was away: ask again
TRIES = 20          # a picture or clip that failed so often: its words go ahead alone
RARELY = 600        # ... and from then on it is tried so many seconds apart, for a day
LONG = 600          # when an alarm has waited so many seconds, he doesn't hear of it: the outage alarm takes over
KEEP = 30 * 86400   # what Telegram refused stays here for so long
IDLE = 30           # a connection unused for so many seconds may be dead

UNHEARD = """If it doesn’t ring, it is usually one of these, in this order:
1. Do Not Disturb or a Focus is on. Let Telegram through:
   iPhone: Settings > Focus > each one you use > Apps > Allow Notifications From > add Telegram.
   Android: Settings > Modes (or Notifications) > Do Not Disturb > Apps > add Telegram.
2. The chat is muted. In the chat, tap the bot’s name at the top and switch its notifications on.
3. Notifications for Telegram are off: in the phone’s own settings, or in Telegram under Settings > Notifications and \
Sounds.
4. The phone is switched to silent, or its volume is down.
The way past all of these: send /phone to your bot."""


def clock():
    """Seconds that go on while the laptop sleeps, unlike time.monotonic()."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


@dataclass
class Order:
    name: str
    arg: str = ''
    reply: Callable[..., Any] = lambda *a, **k: None
    data: Any = None
    by: str = 'Telegram'        # where it came from


class Bot:
    def __init__(self, token, chat, folder, spare, orders, log, api='https://api.telegram.org'):
        self.base, self.token, self.chat = f'{api}/bot{token}', token, str(chat)
        self.orders, self.log = orders, log
        self.offset_file = folder / 'offset'
        self.spare = spare          # a folder in memory: the lane `now` uses it when the disk is full
        self.reached = -1e9         # when Telegram last answered (monotonic)
        self.lost_at = None         # clock time at which the connection was lost
        self.warned = -1e9          # when he last heard that his orders may not arrive (monotonic)
        self.alone = set()          # pictures and clips whose words went ahead
        self.state = threading.Lock()
        self.lanes = {name: (folder / name, threading.Event()) for name in ('now', 'clips')}
        for path in (*(p for p, _ in self.lanes.values()), spare):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    def start(self):
        for lane in self.lanes:
            forever(f'sending ({lane})', lambda lane=lane: self._send_loop(lane))
        forever('receiving', self._poll_loop)

    # --- sending ----------------------------------------------------------------------------------------------------

    def send(self, text, photo=None, video=None, loud=False, buttons=None, **extra):
        """Queue a message. photo = JPEG bytes, video = a file's path, buttons = rows of (label, order or link)."""
        lane = 'clips' if video else 'now'
        try:
            self._put(self.lanes[lane][0], text, photo, video, loud, buttons, extra)
        except OSError as e:                            # the disk is full: an alarm goes out all the same
            self.log(f'outbox: {e}; using memory')
            lane = 'now'
            with survive('outbox in memory'):
                self._put(self.spare, text, photo, video, loud, buttons, extra)
        self.lanes[lane][1].set()

    def _put(self, folder, text, photo, video, loud, buttons, extra):
        name = f'{time.time_ns()}'
        data = {'chat_id': self.chat, 'disable_notification': 'false' if loud else 'true', **extra}
        files, method = {}, 'sendMessage'
        if photo:
            files, method = {'photo': f'{name}.jpg'}, 'sendPhoto'
        elif video:
            files, method = {'video': str(video)}, 'sendVideo'
            data['supports_streaming'] = 'true'
        data['caption' if files else 'text'] = text
        if buttons:
            data['reply_markup'] = json.dumps({'inline_keyboard': [
                [{'text': label, 'url' if to.startswith('https://') else 'callback_data': to} for label, to in row]
                for row in buttons]})
        part = folder / f'{name}.part'
        try:
            if photo:
                (folder / f'{name}.jpg').write_bytes(photo)
            part.write_text(json.dumps({'method': method, 'data': data, 'files': files}), encoding='utf-8')
            part.rename(folder / f'{name}.json')
        except OSError:
            for half in (part, folder / f'{name}.jpg'):
                with contextlib.suppress(OSError):
                    half.unlink(missing_ok=True)
            raise

    def _jobs(self, lane):
        """What waits in a lane, the oldest first."""
        folders = [self.lanes[lane][0], *([self.spare] if lane == 'now' else [])]
        return sorted((p for d in folders for p in d.glob('*.json')), key=lambda p: p.name)

    def waiting(self, *lanes):
        return sum(len(self._jobs(lane)) for lane in lanes or self.lanes)

    def held(self):
        """Clips that still wait to be sent: nothing may delete them yet."""
        out = set()
        for job in (j for lane in self.lanes for j in self._jobs(lane)):
            with contextlib.suppress(OSError, ValueError, KeyError):
                out.update(json.loads(job.read_text(encoding='utf-8'))['files'].values())
        return out

    def well(self):
        """Would he hear of an alarm? Telegram answers, and nothing urgent has been waiting for long."""
        oldest = min((int(p.stem) for p in self._jobs('now') if p not in self.alone), default=time.time_ns())
        return time.monotonic() - self.reached < LONG and time.time_ns() - oldest < LONG * 1e9

    def _send_loop(self, lane):
        http, pause, wake, used = requests.Session(), 1, self.lanes[lane][1], clock()
        tries, broken = collections.Counter(), set()
        while True:
            jobs = [j for j in self._jobs(lane) if j not in broken]
            if not jobs:
                tries.clear()
                for folder in (self.lanes[lane][0], self.spare):
                    for p in folder.glob('*.failed*'):
                        with contextlib.suppress(FileNotFoundError):
                            if time.time() - p.stat().st_mtime > KEEP:
                                p.unlink()
                wake.wait(30)
                wake.clear()
                continue
            job = min(jobs, key=lambda j: (tries[j.name], j.name))      # one that fails lets the others go first
            if clock() - used > IDLE:                   # the first alarm of the night must not find out that it's dead
                http.close()
            try:
                wait = self._deliver(http, job)
            except Exception:                           # an odd one must not come back again and again
                self.log(f'set aside {job.name}:\n{traceback.format_exc(limit=3).replace(self.token, "***")}')
                broken.add(job)
                with survive('its words'):
                    self._words(job, 'A picture or clip could not be sent.')
                self._aside(job)
                wait = None
            used = clock()
            if wait is None:
                pause = 1
                continue
            tries[job.name] += 1
            if tries[job.name] >= TRIES and job not in self.alone and time.monotonic() - self.reached < 60:
                self.alone.add(job)                     # Telegram answers, only this one doesn't get through
                self._words(job, 'A picture or clip doesn’t get through. I keep trying for a day.')
            if job in self.alone:
                if time.time_ns() - int(job.stem) > 86400e9:
                    self._aside(job)
                wake.wait(RARELY)                       # a new message ends the wait
                wake.clear()
            else:
                time.sleep(wait or pause)
                pause = min(pause * 2, 10)

    def _deliver(self, http, job):
        """None = finished with this one; a number = try again after so many seconds (0 = the usual pause)."""
        j = json.loads(job.read_text(encoding='utf-8'))
        paths = {k: job.parent / v for k, v in j['files'].items()}      # an absolute path stays as it is
        opened = {}
        try:
            for k, p in paths.items():
                opened[k] = open(p, 'rb')
            # The first number is for the connection, but it also limits the whole upload: 25 kB/s must be enough.
            size = sum(p.stat().st_size for p in paths.values())
            r = http.post(f"{self.base}/{j['method']}", data=j['data'], files=opened or None,
                          timeout=(10 + size / 25_000, 60))
        except FileNotFoundError:
            self._words(job, 'A picture or clip was gone before it could be sent.')
            job.unlink(missing_ok=True)
            return None
        except requests.RequestException as e:
            self._lost(e)
            return 0
        finally:
            for f in opened.values():
                f.close()
        try:
            answer = r.json()
        except ValueError:
            answer = {}
        why = answer.get('description', f'HTTP {r.status_code}')
        if r.status_code == 429:
            return answer.get('parameters', {}).get('retry_after', 5)
        if r.status_code in (400, 413):                 # it will never take this one
            self.log(f"Telegram refused {j['method']}: {why}")
            self._words(job, f'Telegram refused a picture or clip ({why}). It is still on the laptop.')
            self._aside(job)
            return None
        if not r.ok:                                    # trouble at their end, or the bot is blocked: it may pass
            return 0 if r.status_code >= 500 else 30
        self._found()
        job.unlink(missing_ok=True)
        job.with_suffix('.jpg').unlink(missing_ok=True)
        return None

    def _words(self, job, why):
        """The words of a picture or clip, alone, as loud as they were meant."""
        j = json.loads(job.read_text(encoding='utf-8'))
        if j['files']:
            self.send(f"⚠️ {why}\n{j['data'].get('caption', '')}", loud=j['data']['disable_notification'] == 'false')

    def _aside(self, job):
        """Out of the way, but kept for a while (in the same folder: moving to another disk may fail)."""
        for old, new in ((job, job.with_suffix('.failed')), (job.with_suffix('.jpg'), job.with_suffix('.failed.jpg'))):
            with contextlib.suppress(OSError):
                old.replace(new)

    # --- the connection ---------------------------------------------------------------------------------------------

    def _lost(self, error):
        with self.state:
            first, self.lost_at = self.lost_at is None, self.lost_at or time.time()
        if first:
            self.log(f'no connection to Telegram: {str(error).replace(self.token, "***")[:200]}')

    def _found(self):
        self.reached = time.monotonic()
        with self.state:
            lost, self.lost_at = self.lost_at, None
        if lost and time.time() - lost > 90:
            since, now = (time.strftime('%H:%M', time.localtime(t)) for t in (lost, time.time()))
            self.log(f'connection back, it was gone from {since} to {now}')
            self.send(f'🌐 Back online. I could not reach Telegram from {since} to {now}. '
                      'Whatever I saw in that time comes now.')

    # --- receiving --------------------------------------------------------------------------------------------------

    def _poll_loop(self):
        http = requests.Session()
        try:
            offset = int(self.offset_file.read_text())
        except (OSError, ValueError):
            offset = 0
        seen = -1e9                                     # when the last answer came
        while True:
            try:
                # after a start or an outage the first answer comes at once: until then it counts as cut off
                wait = 0 if self.lost_at or self.reached < 0 else 50
                r = http.get(f'{self.base}/getUpdates', timeout=(10, 65), params={
                    'timeout': wait, 'offset': offset, 'allowed_updates': '["message","callback_query"]'})
                answer = r.json()
            except (requests.RequestException, ValueError) as e:
                self._lost(e)
                time.sleep(3)
                continue
            if not r.ok:                                # 409 = another program reads this bot's messages
                why = answer.get('description', r.status_code)
                self.log(f'Telegram getUpdates: {why}')
                if time.monotonic() - self.warned > 3600:
                    self.warned = time.monotonic()
                    self.send(f'⚠️ Your messages may not reach me: {why}. Alarms still go out.', loud=True)
                time.sleep(10)
                continue
            self._found()
            late, seen = clock() - seen > STALE, clock()
            for u in answer.get('result', []):
                offset = u['update_id'] + 1
                with survive('offset'):                 # a full disk must not keep his orders out
                    self.offset_file.write_text(str(offset))
                try:
                    self._take(http, u, late)
                except (KeyError, TypeError, ValueError) as e:
                    self.log(f'could not read a message: {type(e).__name__} {e}')

    def _take(self, http, u, late):
        press = u.get('callback_query')
        msg = (press or {}).get('message') or u.get('message') or {}
        who = (press or msg).get('from', {}).get('id')
        if str(msg.get('chat', {}).get('id')) != self.chat or str(who) != self.chat:
            return                                      # a stranger: no answer at all
        if press:
            try:
                http.post(f'{self.base}/answerCallbackQuery', data={'callback_query_id': press['id']}, timeout=10)
            except requests.RequestException:
                pass
            if late:                                    # a press has no date, but I was away: it may be hours old
                self.send('A button you pressed reached me only now, so I left it. Press it again if you still want '
                          'it.', loud=True)
            else:
                self.orders.put(Order(*press['data'].split(' ', 1), reply=self.send))
            return
        text = msg.get('text', '').strip()
        if not text:
            return
        word, _, rest = text.partition(' ')
        name = word.lstrip('/').split('@')[0].lower()
        if time.time() - msg['date'] > STALE:
            sent = time.strftime('%H:%M', time.localtime(msg['date']))
            self.send(f'Your “{text[:60]}” from {sent} reached me only now, so I left it. Send it again if you still '
                      'want it.', loud=True)
            return
        self.orders.put(Order(name, rest.strip(), self.send))


FILES = ('~/.config/wachhund/telegram.env',
         '~/.config/telegram/credentials.env')          # the first version's place


def credentials(*files):
    """(token, chat) from the first of these files that has both; None if there is none."""
    for file in files or FILES:
        env = {}
        with contextlib.suppress(OSError, ValueError):
            for line in Path(file).expanduser().read_text(encoding='utf-8').splitlines():
                if '=' in line and not line.lstrip().startswith('#'):
                    k, v = line.split('=', 1)
                    env[k.strip()] = v.strip().strip('"\'')
        if env.get('TELEGRAM_TOKEN') and env.get('TELEGRAM_CHAT'):
            return env['TELEGRAM_TOKEN'], env['TELEGRAM_CHAT']
    return None
