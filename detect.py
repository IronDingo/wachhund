"""Finds people, dogs and cats in a picture (D-FINE small, COCO classes, on the CPU)."""
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

MODEL = Path(__file__).resolve().parent / 'models' / 'dfine_s.onnx'
CLASSES = {0: 'person', 15: 'cat', 16: 'dog'}
SIZE = 640


@dataclass(frozen=True)
class Hit:
    label: str
    score: float
    box: tuple          # x1, y1, x2, y2 as fractions of the picture (0..1)

    @property
    def area(self):
        x1, y1, x2, y2 = self.box
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)


class Detector:
    def __init__(self, model=MODEL, threads=4):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry('session.intra_op.allow_spinning', '0')   # idle threads sleep, not spin
        self.net = ort.InferenceSession(str(model), opts, providers=['CPUExecutionProvider'])
        self.input = self.net.get_inputs()[0].name
        self.ids = np.array(sorted(CLASSES))

    def __call__(self, bgr, floor=0.35):
        """The hits in a BGR picture, best first."""
        rgb = cv2.cvtColor(cv2.resize(bgr, (SIZE, SIZE), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
        x = rgb.transpose(2, 0, 1)[None].astype(np.float32) / 255
        logits, boxes = self.net.run(['logits', 'pred_boxes'], {self.input: x})
        scores = 1 / (1 + np.exp(-logits[0][:, self.ids]))
        best = scores.argmax(1)
        top = scores[np.arange(len(best)), best]
        hits = []
        for i in np.flatnonzero(top >= floor):
            cx, cy, w, h = (float(v) for v in boxes[0][i])
            box = tuple(min(1.0, max(0.0, v)) for v in (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
            hits.append(Hit(CLASSES[int(self.ids[best[i]])], float(top[i]), box))
        return sorted(hits, key=lambda h: -h.score)
