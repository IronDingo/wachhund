"""Telegram: sends alerts, takes orders. Only one chat is ever obeyed.

Every message is first a file in an outbox folder and is deleted once Telegram has it, so nothing is lost while the
internet is down or the program restarts. Photos and texts have their own lane, so a long clip never holds up an alert.
"""
import collections
import json
import os
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests

from util import forever, survive

STALE = 120         # an order older than this many seconds came while the laptop was away: ask again
TRIES = 20          # Telegram answers, but not to this message: after so many tries the next one gets its turn


@dataclass
class Order:
    name: str
    arg: str = ''
    reply: Callable[..., Any] = lambda *a, **k: None
    data: Any = None
    at: float = field(default_factory=time.monotonic)


class Bot:
    def __init__(self, token, chat, folder, orders, log, api='https://api.telegram.org'):
        self.base, self.token, self.chat = f'{api}/bot{token}', token, str(chat)
        self.orders, self.log = orders, log
        self.offset_file = folder / 'offset'
        self.failed = folder / 'failed'
        self.reached = 0.0          # when Telegram last answered (monotonic; 0 = never)
        self.lost_at = None         # clock time at which the connection was lost
        self.state = threading.Lock()
        self.lanes = {name: (folder / name, threading.Event()) for name in ('now', 'clips')}
        for path in (*(p for p, _ in self.lanes.values()), self.failed):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.spare = Path(os.environ.get('XDG_RUNTIME_DIR', '/tmp')) / f'wachhund-{os.getpid()}'    # in memory

    def start(self):
        for name in self.lanes:
            forever(f'sending ({name})', lambda name=name: self._send_loop(*self.lanes[name]))
        forever('receiving', self._poll_loop)

    # --- sending ----------------------------------------------------------------------------------------------------

    def send(self, text, photo=None, video=None, loud=False, buttons=None, **extra):
        """Queue a message. photo = JPEG bytes, video = a file's path, buttons = rows of (label, order or link)."""
        folder, wake = self.lanes['clips' if video else 'now']
        try:
            self._put(folder, text, photo, video, loud, buttons, extra)
        except OSError as e:                            # the disk is full: an alarm goes out all the same
            self.log(f'outbox: {e}; using memory')
            self.spare.mkdir(exist_ok=True, mode=0o700)
            self._put(self.spare, text, photo, video, loud, buttons, extra)
            wake = self.lanes['now'][1]
        wake.set()

    def _put(self, folder, text, photo, video, loud, buttons, extra):
        name = f'{time.time_ns()}'
        data = {'chat_id': self.chat, 'disable_notification': 'false' if loud else 'true', **extra}
        files, method = {}, 'sendMessage'
        if photo:
            (folder / f'{name}.jpg').write_bytes(photo)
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
        part.write_text(json.dumps({'method': method, 'data': data, 'files': files}), encoding='utf-8')
        part.rename(folder / f'{name}.json')

    def waiting(self, *lanes):
        return sum(1 for name in lanes or self.lanes for _ in self.lanes[name][0].glob('*.json'))

    def held(self):
        """Clips that still wait to be sent: nothing may delete them yet."""
        out = set()
        for job in self.lanes['clips'][0].glob('*.json'):
            try:
                out.update(json.loads(job.read_text(encoding='utf-8'))['files'].values())
            except (OSError, ValueError, KeyError):
                continue
        return out

    def _send_loop(self, folder, wake):
        http, pause, tries = requests.Session(), 1, collections.Counter()
        while True:
            job = min(folder.glob('*.json'), default=None)
            if job is None and folder.name == 'now':
                job = min(self.spare.glob('*.json'), default=None)
            if job is None:
                wake.wait(30)
                wake.clear()
                continue
            try:
                wait = self._deliver(http, job.parent, job)
            except Exception:                           # one odd message must not block those behind it
                self.log(f'set aside {job.name}:\n{traceback.format_exc(limit=3).replace(self.token, "***")}')
                job.replace(self.failed / job.name)
                wait = None
            if wait is not None and time.monotonic() - self.reached < STALE:
                tries[job.name] += 1
                if tries[job.name] >= TRIES:
                    self._give_up(job, 'no answer to it')
                    wait = None
            if wait is None:
                pause = 1
                tries.clear()
            else:                                       # keep the order, try again soon
                time.sleep(wait or pause)
                pause = min(pause * 2, 10)

    def _deliver(self, http, folder, job):
        """None = finished with this one; a number = try again after so many seconds (0 = the usual pause)."""
        opened = {}
        try:
            j = json.loads(job.read_text(encoding='utf-8'))
            paths = {k: folder / v for k, v in j['files'].items()}      # an absolute path stays as it is
            opened = {k: open(p, 'rb') for k, p in paths.items()}
        except (OSError, ValueError, KeyError) as e:
            for f in opened.values():
                f.close()
            self.log(f'dropped a message that can no longer be sent: {e}')
            job.unlink(missing_ok=True)
            return None
        try:
            r = http.post(f"{self.base}/{j['method']}", data=j['data'], files=opened or None, timeout=(10, 180))
            answer = r.json() if r.content else {}
        except (requests.RequestException, ValueError) as e:
            self._lost(e)
            return 0
        finally:
            for f in opened.values():
                f.close()
        if r.status_code == 429:
            return answer.get('parameters', {}).get('retry_after', 5)
        if r.status_code >= 500:
            return 0
        if not r.ok:
            self._give_up(job, answer.get('description', f'HTTP {r.status_code}'))
            return None
        self._found()
        job.unlink(missing_ok=True)
        for p in paths.values():
            if p.parent == folder:                      # a photo made for this message only
                p.unlink(missing_ok=True)
        return None

    def _give_up(self, job, why):
        """Telegram won't take it: set it aside, and send at least the words of a picture or clip."""
        j = json.loads(job.read_text(encoding='utf-8'))
        self.log(f"Telegram refused {j['method']}: {why}")
        job.replace(self.failed / job.name)
        for name in j['files'].values():
            if (photo := job.parent / name).parent == job.parent and photo.exists():
                photo.replace(self.failed / name)
        if j['files']:
            self.send(f"⚠️ Telegram refused a picture or clip ({why}). It is still on the laptop.\n"
                      f"{j['data'].get('caption', '')}", loud=j['data']['disable_notification'] == 'false')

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
            self.send(f'🌐 Back online. The laptop had no internet from {since} to {now}. '
                      'Whatever it saw in that time comes now.')

    # --- receiving --------------------------------------------------------------------------------------------------

    def _poll_loop(self):
        http = requests.Session()
        try:
            offset = int(self.offset_file.read_text())
        except (OSError, ValueError):
            offset = 0
        seen = -1e9                                     # when the last answer came (monotonic)
        while True:
            try:
                r = http.get(f'{self.base}/getUpdates', timeout=(10, 65), params={
                    'timeout': 50, 'offset': offset, 'allowed_updates': '["message","callback_query"]'})
                answer = r.json()
            except (requests.RequestException, ValueError) as e:
                self._lost(e)
                time.sleep(3)
                continue
            if not r.ok:                                # 409 = another program reads this bot's messages
                self.log(f"Telegram getUpdates: {answer.get('description', r.status_code)}")
                time.sleep(10)
                continue
            self._found()
            late, seen = time.monotonic() - seen > STALE, time.monotonic()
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
                self.orders.put(Order(press['data'], reply=self.send))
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

    def call(self, method, **data):
        """One direct call (setup and tests)."""
        r = requests.post(f'{self.base}/{method}', json=data, timeout=20)
        return r.json()


def credentials(path):
    env = {}
    for line in Path(path).expanduser().read_text(encoding='utf-8').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k, v = line.split('=', 1)
            env[k.strip()] = v.strip().strip('"\'')
    return env['TELEGRAM_TOKEN'], env['TELEGRAM_CHAT']
