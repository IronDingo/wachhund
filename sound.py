"""The laptop's speaker: a siren, a spoken warning, and any sentence sent from the phone. Never sounds by itself."""
import re
import subprocess
import threading
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
KOKORO = Path.home() / '.local/share/kokoro-onnx/.venv/bin/python'      # the voice that is already installed
WARNING = ('Achtung! Sie werden gefilmt. Die Aufnahmen sind bereits außer Haus gesichert. '
           'Verlassen Sie sofort die Wohnung!')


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
    return subprocess.run(['pactl', *args], capture_output=True, text=True, timeout=5).stdout


def speaker():
    """The laptop's own speaker, even when headphones or a TV are the chosen output."""
    names = [line.split('\t')[1] for line in pactl('list', 'sinks', 'short').splitlines() if '\t' in line]
    return next((n for n in names if 'Speaker' in n), '@DEFAULT_SINK@')


class Sound:
    def __init__(self, folder, log, volume=100):
        self.folder, self.log, self.volume = folder, log, volume
        self.proc, self.lock = None, threading.Lock()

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
            if not (file and out.exists()):
                try:
                    subprocess.run([str(KOKORO), str(HERE / 'say.py'), str(out)], input=text, text=True, check=True,
                                   capture_output=True, timeout=120)
                except (OSError, subprocess.SubprocessError) as e:
                    self.log(f'voice: {(getattr(e, "stderr", "") or str(e))[-300:]}')
                    return
            self._play(out)
        threading.Thread(target=work, name='say', daemon=True).start()

    @property
    def on(self):
        return bool(self.proc and self.proc.poll() is None)

    def stop(self):
        if self.on:
            self.proc.terminate()

    def _start(self, file):
        threading.Thread(target=self._play, args=(file,), name='sound', daemon=True).start()

    def _play(self, file):
        self.stop()
        with self.lock:                                 # one sound at a time
            sink = speaker()
            before = re.search(r'(\d+)%', pactl('get-sink-volume', sink))
            muted = 'yes' in pactl('get-sink-mute', sink)
            try:
                pactl('set-sink-mute', sink, '0')
                pactl('set-sink-volume', sink, f'{self.volume}%')
                self.proc = subprocess.Popen(['pw-play', '--target', sink, str(file)])
                self.proc.wait(120)
            except (OSError, subprocess.SubprocessError) as e:
                self.log(f'sound: {e}')
                self.stop()
            finally:
                if before:
                    pactl('set-sink-volume', sink, f'{before[1]}%')
                if muted:
                    pactl('set-sink-mute', sink, '1')
