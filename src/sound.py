"""The laptop's speaker: a siren, a spoken warning, and any sentence sent from the phone. Never sounds by itself."""
import os
import re
import shutil
import subprocess
import threading
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
KOKORO = Path.home() / '.local/share/kokoro-onnx/.venv/bin/python'      # the better voice, if it is installed
WARNING = ('Achtung! Sie werden gefilmt. Die Aufnahmen sind bereits außer Haus gesichert. '
           'Verlassen Sie sofort die Wohnung!')
GERMAN = set('ä ö ü ß der die das und ist ich nicht ein eine sie wir du hier jetzt bitte komm geh sitz platz aus brav '
             'guter gute hund hallo nein ja achtung'.split())


def german(text):
    return bool(re.search('[äöüß]', text.lower())) or bool(GERMAN & set(re.findall(r'\w+', text.lower())))


def make_siren(path, seconds=30, rate=44100):
    """A yelp: 700 to 1600 Hz and back, three times a second."""
    t = np.arange(int(seconds * rate)) / rate
    pitch = 1150 + 450 * np.sin(2 * np.pi * 3 * t)
    tone = np.tanh(3 * np.sin(2 * np.pi * np.cumsum(pitch) / rate)) * 0.9
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((tone * 32767).astype('<i2').tobytes())


def pactl(*args):
    try:
        return subprocess.run(['pactl', *args], capture_output=True, text=True, timeout=5,
                              env={**os.environ, 'LC_ALL': 'C'}).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def speaker():
    """The laptop's own speaker, even when headphones or a TV are the chosen output; '' if none has that name."""
    names = [line.split('\t')[1] for line in pactl('list', 'sinks', 'short').splitlines() if '\t' in line]
    return next((n for n in names if 'Speaker' in n), '')


def players(sink=''):
    """The programs here that can play a file, the best first: PipeWire's, PulseAudio's, ALSA's."""
    ways = [['pw-play', *(['--target', sink] if sink else [])], ['paplay', *([f'--device={sink}'] if sink else [])],
            ['aplay', '-q']]
    return [w for w in ways if shutil.which(w[0])]


def voices(text='', out=''):
    """The commands here that can speak a text (from stdin) into a file, the best first."""
    language = 'de' if german(text) else 'en-us'
    ways = [[str(KOKORO), str(HERE / 'say.py'), str(out), language],
            *([name, '-v', language, '-w', str(out), '--stdin'] for name in ('espeak-ng', 'espeak'))]
    return [w for w in ways if shutil.which(w[0])]


class Sound:
    def __init__(self, folder, log, trouble, volume=100):
        self.folder, self.log, self.trouble, self.volume = folder, log, trouble, volume
        self.proc, self.lock = None, threading.Lock()
        self.stopped = None         # the player that was stopped on purpose

    def lacks(self, voice=False):
        """What is missing for a siren or a voice; '' if nothing is."""
        if not players():
            return 'a program that plays sound (pw-play, paplay or aplay)'
        return 'a voice (espeak-ng, for example)' if voice and not voices() else ''

    def siren(self):
        file = self.folder / 'siren.wav'
        if not file.exists():
            make_siren(file)
        self._start(file)

    def warn(self):
        self.say(WARNING, self.folder / 'warning.wav')

    def say(self, text, file=None):
        """Speaks a text; with a file name the recording is kept for next time."""
        def work():
            out = file or self.folder / 'say.wav'
            if (file and out.exists()) or self._record(text, out):
                self._play(out)
            else:
                self.trouble('The voice does not work: nothing was said. The siren may still work.')
        threading.Thread(target=work, name='say', daemon=True).start()

    def _record(self, text, out):
        new = out.with_name(f'new-{out.name}')          # half a recording is never kept
        for command in voices(text, new):
            try:
                subprocess.run(command, input=text, text=True, check=True, capture_output=True, timeout=120)
                new.replace(out)
                return True
            except (OSError, subprocess.SubprocessError) as e:
                self.log(f'voice: {(getattr(e, "stderr", "") or str(e))[-300:]}')
        return False

    @property
    def on(self):
        return bool(self.proc and self.proc.poll() is None)

    def stop(self):
        if self.on:
            self.stopped = self.proc
            self.proc.terminate()

    def _start(self, file):
        threading.Thread(target=self._play, args=(file,), name='sound', daemon=True).start()

    def _play(self, file):
        self.stop()
        with self.lock:                                 # one sound at a time
            own = speaker()
            sink = own or '@DEFAULT_SINK@'
            before = re.search(r'(\d+)%', pactl('get-sink-volume', sink))
            muted = 'yes' in pactl('get-sink-mute', sink)
            server = pactl('info')
            try:
                pactl('set-sink-mute', sink, '0')
                pactl('set-sink-volume', sink, f'{self.volume}%')
                wrong = []
                for player in players(own):
                    if player[0] == 'pw-play' and 'Server Name' in server and 'PipeWire' not in server:
                        continue                        # PipeWire may run here, but only for pictures
                    wrong.append(self._through(player, file))
                    if not wrong[-1]:
                        return
                self.trouble(f"The laptop’s speaker does not work ({'; '.join(wrong) or 'nothing here plays sound'}).")
            finally:
                if before:
                    pactl('set-sink-volume', sink, f'{before[1]}%')
                if muted:
                    pactl('set-sink-mute', sink, '1')

    def _through(self, player, file):
        """Plays it with this program. Returns what went wrong: nothing, if it was stopped on purpose."""
        try:
            self.proc = subprocess.Popen([*player, str(file)])
            if self.proc.wait(120) and self.stopped is not self.proc:
                return f'{player[0]} ended with {self.proc.returncode}'
            return ''
        except (OSError, subprocess.SubprocessError) as e:
            self.stop()
            return str(e)
