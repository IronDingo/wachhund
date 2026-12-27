"""Text in (stdin), speech out (a WAV file). Runs in Kokoro's own Python: say.py OUT.wav"""
import re
import sys
from pathlib import Path

import onnxruntime as ort
import soundfile as sf
from kokoro_onnx import Kokoro

MODELS = Path.home() / '.local/share/kokoro-onnx/models'
GERMAN = set('ä ö ü ß der die das und ist ich nicht ein eine sie wir du hier jetzt bitte komm geh sitz platz aus brav '
             'guter gute hund hallo nein ja achtung'.split())


def german(text):
    return bool(re.search('[äöüß]', text.lower())) or bool(GERMAN & set(re.findall(r'\w+', text.lower())))


text = sys.stdin.read().strip()
opts = ort.SessionOptions()
opts.intra_op_num_threads = 8
voice = Kokoro.from_session(ort.InferenceSession(str(MODELS / 'model.onnx'), opts), str(MODELS / 'voices-v1.0.bin'))
if german(text):
    from phonemizer import phonemize
    said = phonemize(text, 'de', preserve_punctuation=True, with_stress=True).replace('ʏ', 'y')
    said = ''.join(c for c in said if c in voice.tokenizer.vocab)
    audio, rate = voice.create(said, voice='am_michael', speed=0.95, is_phonemes=True)
else:
    audio, rate = voice.create(text, voice='am_michael', speed=0.95, lang='en-us')
sf.write(sys.argv[1], audio, rate)
