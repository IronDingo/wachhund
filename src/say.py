"""Text in (stdin), speech out (a WAV file). Runs in Kokoro's own Python: say.py OUT.wav LANGUAGE"""
import os
import sys
from pathlib import Path

os.environ['ORT_DISABLE_TELEMETRY'] = '1'       # before the import, as in detect.py: it would report to Microsoft
import onnxruntime as ort           # noqa: E402
import soundfile as sf              # noqa: E402
from kokoro_onnx import Kokoro      # noqa: E402

MODELS = Path.home() / '.local/share/kokoro-onnx/models'

out, language = sys.argv[1:]
text = sys.stdin.read().strip()
opts = ort.SessionOptions()
opts.intra_op_num_threads = 8
voice = Kokoro.from_session(ort.InferenceSession(str(MODELS / 'model.onnx'), opts), str(MODELS / 'voices-v1.0.bin'))
if language == 'de':
    from phonemizer import phonemize
    said = phonemize(text, 'de', preserve_punctuation=True, with_stress=True).replace('ʏ', 'y')
    said = ''.join(c for c in said if c in voice.tokenizer.vocab)
    audio, rate = voice.create(said, voice='am_michael', speed=0.95, is_phonemes=True)
else:
    audio, rate = voice.create(text, voice='am_michael', speed=0.95, lang=language)
sf.write(out, audio, rate)
