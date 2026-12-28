"""The first start: a bot of his own, the right camera, and the proof that his phone rings.

Safe to run again: it keeps what works and changes only what he wants changed. The token is never shown.
"""
import fcntl
import getpass
import itertools
import json
import os
import re
import struct
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import requests

import util
from bot import FILES, UNHEARD, credentials

HOW = """Wachhund writes to you through a Telegram bot of your own. You get one in a minute:
  1. In Telegram, open the chat with @BotFather (https://t.me/BotFather) and send /newbot
  2. Give it a name, and a username that ends in "bot". Anybody can find it, so leave your name and address out.
  3. BotFather answers with a token, like 123456:ABC-DEF... Copy it and paste it here."""
READY = """
Ready. In the chat with your bot:
  /photo   does the camera see the room? Its light goes on for some seconds
  /arm     when you leave: it locks the laptop, and after a minute it sends you what it sees
  /phone   once: ring even on silent, and when the laptop itself is gone"""
SHORT = 'I guard a room: when somebody walks in, I send a photo here.'
LONG = 'This laptop watches a room while you are out: when somebody walks in, your phone rings and you get a photo.'
OFFLINE = 'no answer'


def setup(home, code, menu):
    if not sys.stdin.isatty():
        sys.exit('This asks questions, so it needs a terminal.')
    if runs := mode(home):
        if runs != 'off':
            sys.exit('I’m on guard. Switch me off first: wachhund disarm')
        systemctl('stop')                               # it reads the bot's messages, too, and must see what is new
        if mode(home):
            sys.exit('I also run outside of systemd. Stop that first.')
    try:
        call, chat = choose_bot(home, code, menu)
        choose_camera(home)
        hear(call, chat)
    except (KeyboardInterrupt, EOFError):
        sys.exit('\nStopped. What was saved stays; go on at any time with: wachhund setup')
    finally:
        if runs:
            systemctl('start')
    print()
    if not subprocess.run(['sh', str(code / 'setup.sh'), 'service']).returncode:
        print(READY)


def mode(home):
    """What the running service does: off, arming or armed; None if it doesn't run."""
    said = util.ask(home, '/state')
    return json.loads(said)['mode'] if said else None


def systemctl(verb):
    with util.survive('systemctl'):
        subprocess.run(['systemctl', '--user', verb, 'wachhund.service'])


# --- asking ---------------------------------------------------------------------------------------------------------

def yes(question, default=None):
    """Enter alone is only an answer where there is a default."""
    while True:
        typed = input(f"{question} [{ {None: 'y/n', True: 'Y/n', False: 'y/N'}[default]}] ").strip().lower()
        if typed[:1] in ('y', 'j', 'n'):
            return typed[0] != 'n'
        if not typed and default is not None:
            return default


# --- the bot --------------------------------------------------------------------------------------------------------

class Direct:
    """Calls to Telegram without the outbox: (answer, what went wrong). The token never gets into the words."""

    def __init__(self, home, token):
        cfg = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
        self.base = f"{cfg.get('test', {}).get('telegram', 'https://api.telegram.org')}/bot{token}"

    def __call__(self, method, files=None, **data):
        try:
            r = requests.post(f'{self.base}/{method}', data=data, files=files, timeout=(10, 60))
            answer = r.json()
        except (requests.RequestException, ValueError):
            return None, OFFLINE
        if answer.get('ok'):
            return answer['result'], ''
        return None, answer.get('description', f'HTTP {r.status_code}')

    def name(self):
        """Its username; '' if Telegram doesn't know the token. Without internet it waits for him."""
        while True:
            me, wrong = self('getMe')
            if wrong != OFFLINE:
                return me['username'] if me else ''
            input('Telegram does not answer. Is this laptop online? Enter = try again. ')


def choose_bot(home, code, menu):
    """(the bot, the number of his chat with it): what is set up already, or a new one."""
    if old := credentials():
        call = Direct(home, old[0])
        if not (name := call.name()):
            print('Telegram does not know the bot that is set up here any more.')
        elif yes(f'This laptop writes to you as @{name} already. Keep that?', True):
            return call, old[1]
    print(HOW)
    while True:
        typed = re.search(r'\d+:[A-Za-z0-9_-]{20,}', getpass.getpass('The token (you won’t see it): '))
        call = Direct(home, typed[0]) if typed else None
        name = call.name() if call else ''
        if not name:
            print('Telegram does not know that token. Copy all of it and try again.' if typed else
                  'That is no token: it has digits, a colon, and then letters and digits.')
        elif chat := wait_for_start(call, name):
            break
    save(typed[0], chat)
    if yes('Give the bot a picture and a few words about itself?', True):
        dress(call, code, menu)
    else:
        list_orders(call, menu)
    return call, chat


def wait_for_start(call, name):
    """The number of the chat in which Start was pressed. Anybody could do that, so he says whether it was him."""
    print(f'That is @{name}. Now open https://t.me/{name} on your phone and press Start. I wait …')
    offset, others, refused, told = 0, set(), 0, ''
    while refused < 5:
        news, wrong = call('getUpdates', offset=offset, timeout=25, allowed_updates='["message"]')
        if wrong:
            refused += wrong != OFFLINE
            if wrong != told:
                print(f'Telegram: {wrong}. I keep trying.')
            told = wrong
            time.sleep(2)
            continue
        for u in news:
            offset = news[-1]['update_id'] + 1
            who, chat = u.get('message', {}).get('from', {}), u.get('message', {}).get('chat', {})
            if chat.get('type') != 'private' or chat['id'] in others:
                continue
            alias = f"(@{who['username']})" if 'username' in who else ''
            words = ' '.join(filter(None, (who.get('first_name'), who.get('last_name'), alias)))
            if yes(f"{''.join(c for c in words if c.isprintable())} pressed Start. Is that you?"):
                call('getUpdates', offset=offset, timeout=0)        # taken: the service won't answer it again
                return chat['id']
            others.add(chat['id'])
    print('Telegram doesn’t give me the bot’s messages. If another program uses this bot, make a new one.')
    return None


def save(token, chat):
    """Only he can read the file, from its first moment on."""
    file = Path(FILES[0]).expanduser()
    part = file.with_suffix('.part')
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part.unlink(missing_ok=True)
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as f:
        f.write(f'TELEGRAM_TOKEN={token}\nTELEGRAM_CHAT={chat}\n')
    part.replace(file)
    print(f'Saved in {FILES[0]}; only you can read it.')


def dress(call, code, menu):
    """A face, a few words and the list of orders. The bot works without them, so a refusal is only told."""
    wrong = [list_orders(call, menu), call('setMyShortDescription', short_description=SHORT)[1],
             call('setMyDescription', description=LONG)[1]]
    with util.survive('the picture'):
        wrong.append(call('setMyProfilePhoto', {'face': (code / 'docs/bot.jpg').read_bytes()},
                          photo='{"type": "static", "photo": "attach://face"}')[1])
    wrong = sorted(set(filter(None, wrong)))
    print(f"Telegram did not take all of it ({'; '.join(wrong)}). The bot works all the same." if wrong else
          'Done. Telegram may need a while to show it.')


def list_orders(call, menu):
    """Telegram offers them when he types a slash."""
    return call('setMyCommands', commands=json.dumps([{'command': c, 'description': d} for c, d in menu]))[1]


# --- the camera -----------------------------------------------------------------------------------------------------

def choose_camera(home):
    """One camera is taken without a question. The settings are only touched if they name another one."""
    file = home / 'config.toml'
    text = file.read_text(encoding='utf-8')
    cfg = tomllib.loads(text)
    found, closed = cfg.get('test', {}).get('cameras') or cameras()
    if not found:
        return print('You may not open the camera. Allow it, then log in again: sudo usermod -aG video $USER' if closed
                     else 'I find no camera that gives JPEG pictures (MJPEG); most webcams do. If yours has a switch '
                          'or a key, turn it on and run “wachhund setup” again.')
    now = next((k for k, (_, path) in enumerate(found)
                if Path(path).resolve() == Path(cfg['camera']['device']).resolve()), None)
    pick = 0
    if len(found) > 1:
        print('\n'.join(['\nCameras:', *(f'  {k}  {name}' for k, (name, _) in enumerate(found, 1))]))
        default, typed = (now or 0) + 1, ''
        while not (typed.isdigit() and 1 <= int(typed) <= len(found)):
            typed = input(f'Which one watches the room? [{default}] ').strip() or str(default)
        pick = int(typed) - 1
    if pick != now:
        part = file.with_suffix('.part')
        line = f'device = {json.dumps(found[pick][1])}'
        part.write_text(re.sub(r'(?m)^device\s*=.*$', lambda _: line, text, count=1), encoding='utf-8')
        part.replace(file)
    print(f'Camera: {found[pick][0]}.')


def cameras(dev=Path('/dev'), names=Path('/sys/class/video4linux')):
    """([(name, path)] of every camera that gives JPEG pictures, was one closed to me?). Asking doesn't switch it on.
    The path is one that stays the same when a second camera is plugged in."""
    found, closed = [], False
    for node in sorted(dev.glob('video*'), key=lambda p: (len(p.name), p.name)):
        try:
            if gives_jpeg(node):
                links = [p for d in ('by-id', 'by-path') for p in sorted((dev / 'v4l' / d).glob('*'))
                         if p.resolve() == node]
                found.append(((names / node.name / 'name').read_text().strip(), str((links or [node])[0])))
        except PermissionError:
            closed = True
        except OSError:
            continue
    return found, closed


def gives_jpeg(node):
    """Asks the driver for its formats, one after the other (VIDIOC_ENUM_FMT), until it has no more."""
    with open(node, 'rb', buffering=0) as f:
        for index in itertools.count():
            about = bytearray(struct.pack('2I', index, 1) + bytes(56))      # 1 = a device that takes pictures
            try:
                fcntl.ioctl(f, 0xC0405602, about)
            except OSError:
                return False
            if about[44:48] == b'MJPG':
                return True


# --- the phone ------------------------------------------------------------------------------------------------------

def hear(call, chat):
    """The test that counts: the first real alarm stayed unheard, because the phone was on Do Not Disturb."""
    print('\nAn alarm only helps if you hear it. Leave the phone the way it is when you are out, close Telegram\n'
          'everywhere, and lock the phone.')
    while True:
        input('Enter = ring it now. ')
        _, wrong = call('sendMessage', chat_id=chat, disable_notification='false',
                        text='🔔 This is how an alarm rings. Did you hear it? Answer on the laptop.')
        if wrong:
            print(f'Telegram did not take the message: {wrong}.')
        elif yes('Did your phone ring?'):
            return print('Good. You can ring it again at any time: /ring in Telegram, or “wachhund ring” here.')
        else:
            print(f'\n{UNHEARD}\n')
        if not yes('Shall I ring again?', True):
            return print('Until it rings, an alarm may stay unheard. Test it again with /ring in Telegram, or '
                         '“wachhund ring” here.')
