"""Movement: compares each picture with what the room normally looks like, on a small grey copy (320x180)."""
import collections
from dataclasses import dataclass

import cv2
import numpy as np

SIZE = (320, 180)
KERNEL = np.ones((3, 3), np.uint8)
SMALLEST = 0.004        # share of the picture that has to change: 0.4 %, about a cat three metres away
JUMP = 0.55             # more than this at once is the light, not a person walking
DARK, BRIGHT = 22, 45   # average brightness (0..255): below DARK the camera can't make out a person
NOISE, FINE = 4, 1      # what counts as noise at least (variance): in the dark everything differs less
DRIFT = 0.1             # when a dark room has got so much darker still, it is learnt anew


@dataclass(frozen=True)
class Look:
    moving: bool
    share: float        # how much of the picture changed (0..1)
    jump: bool          # nearly everything changed at once
    light: float        # average brightness (0..255)
    detail: float       # spread of the brightness: near zero when something covers the lens


def grey(jpeg):
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_4)
    if img is not None and img.shape[::-1] != SIZE:
        img = cv2.resize(img, SIZE, interpolation=cv2.INTER_AREA)
    return img


def soft(img):
    return cv2.GaussianBlur(img, (5, 5), 0)


def alike(jpeg, other):
    """Do two pictures show the same view, whatever the light? Measured: the same room 0.7 to 1, another view below 0.5;
    two bare surfaces can't be told apart."""
    a, b = (cv2.GaussianBlur(grey(x), (15, 15), 0) for x in (jpeg, other))
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0])


class Motion:
    def __init__(self):
        self.reset()

    def reset(self, dark=False, jpeg=None):
        """Forget the room and learn it anew, from this picture if there is one. In the dark with finer eyes: with the
        usual ones nobody was noticed below an average brightness of 10. Below 6 to 11, depending on the camera's noise,
        these don't help either."""
        self.model = cv2.createBackgroundSubtractorMOG2(history=400, varThreshold=30, detectShadows=False)
        if dark:
            self.model.setVarInit(NOISE)
        self.model.setVarMin(FINE if dark else NOISE)
        self.masks = collections.deque(maxlen=12)       # about the last second and a half
        self.votes = collections.deque(maxlen=5)
        self.dark, self.learnt, self.lights = dark, 0.0, collections.deque(maxlen=40)
        if jpeg:                                        # otherwise the first look is a jump: everything is new
            self.model.apply(soft(grey(jpeg)), learningRate=1)

    def __call__(self, jpeg):
        """What a picture shows, or None if it is broken."""
        img = grey(jpeg)
        if img is None:
            return None
        light, detail = float(img.mean()), float(img.std())
        mask = cv2.morphologyEx(self.model.apply(soft(img)), cv2.MORPH_OPEN, KERNEL)
        share = np.count_nonzero(mask) / mask.size
        if share > JUMP:
            self.model.apply(soft(img), learningRate=1)     # this is the new normal
            self.votes.clear()
            self.masks.clear()
            return Look(False, share, True, light, detail)
        self.masks.append(mask)
        self.votes.append(share >= SMALLEST)
        look = Look(sum(self.votes) >= 3, share, False, light, detail)
        if self.dark and not any(self.votes):
            self.follow(light, jpeg)
        return look

    def follow(self, light, jpeg):
        """The evening goes on in a room that is dark already. For a room remembered as brighter somebody in it would be
        nothing new."""
        self.lights.append(light)
        if len(self.lights) == self.lights.maxlen:
            now = sum(self.lights) / len(self.lights)
            self.learnt = self.learnt or now
            if abs(now - self.learnt) > DRIFT * self.learnt:
                self.reset(True, jpeg)

    def share_in(self, box):
        """How much of a box moved within the last second and a half (0..1): a coat on a hook doesn't."""
        if not self.masks:
            return 0.0
        moved = np.bitwise_or.reduce(np.stack(self.masks))
        (w, h), (x1, y1, x2, y2) = SIZE, box
        part = moved[int(y1 * h):max(int(y2 * h), int(y1 * h) + 1), int(x1 * w):max(int(x2 * w), int(x1 * w) + 1)]
        return np.count_nonzero(part) / part.size if part.size else 0.0
