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
LEVELS = 3              # a dark room: from so many levels (of 255) on a place counts as darker or brighter than before
SAME_THING = 0.6        # above this likeness a thing stood there already when the room was calm, see seen_before()
AROUND = 0.03           # so much does flashing light change the brightness around a thing, see flickers()


@dataclass(frozen=True)
class Look:
    moving: bool
    share: float        # how much of the picture changed (0..1)
    jump: bool          # nearly everything changed at once
    light: float        # average brightness (0..255)
    detail: float       # spread of the brightness: near zero when something covers the lens
    body: bool = False  # in a dark room: somebody stands before something, so a part of it got darker
    glow: float = 0.0   # ... by how much light that came in brightened the picture (0 = as dark as before)


def grey(jpeg):
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_4)
    if img is not None and img.shape[::-1] != SIZE:
        img = cv2.resize(img, SIZE, interpolation=cv2.INTER_AREA)
    return img


def soft(img):
    return cv2.GaussianBlur(img, (5, 5), 0)


def share_of(mask):
    """How much of the picture a mask covers, without single dots (0..1)."""
    return np.count_nonzero(cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, KERNEL)) / mask.size


def alike(jpeg, other):
    """Do two pictures show the same view, whatever the light? Measured: the same room 0.7 to 1, another view below 0.5;
    two bare surfaces can't be told apart."""
    a, b = (cv2.GaussianBlur(grey(x), (15, 15), 0) for x in (jpeg, other))
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0])


def seen_before(calm, jpeg, box):
    """Did the thing in this box stand there already in the calm picture? Whatever light falls on it: only its fine
    lines are compared, each place with its own surroundings. Measured under flashes from a window: a thing that never
    moved 0.67 to 1, people 0.54 at most, and mostly below 0.33. Before books, bricks and leaves it was much the same;
    before a striped curtain one look in fifty got to 0.63."""
    def lines(jpeg):
        img = soft(grey(jpeg)).astype(np.float32)
        return part(img / (cv2.GaussianBlur(img, (0, 0), 9) + 1), box)
    return float(cv2.matchTemplate(lines(calm), lines(jpeg), cv2.TM_CCOEFF_NORMED)[0, 0]) > SAME_THING


def part(img, box, wider=0.0):
    """What lies in this box, or in one that is wider and higher on every side by this share of it."""
    (h, w), (x1, y1, x2, y2) = img.shape, box
    dx, dy = wider * (x2 - x1), wider * (y2 - y1)
    x, y = (min(max(int(v), 0), size - 1) for v, size in (((x1 - dx) * w, w), ((y1 - dy) * h, h)))
    return img[y:max(int((y2 + dy) * h), y + 1), x:max(int((x2 + dx) * w), x + 1)]


class Motion:
    def __init__(self):
        self.reset()

    def reset(self, dark=False, jpeg=None):
        """Forget the room and learn it anew, from this picture if there is one."""
        self.learn(dark, jpeg)
        self.calm, self.level, self.still = None, LEVELS, 0         # see compare()
        self.past, self.bodies = collections.deque(maxlen=12), collections.deque(maxlen=10)
        self.lately = collections.deque(maxlen=40)                  # see flickers()

    def learn(self, dark, jpeg):
        """In the dark with finer eyes: with the usual ones nobody was noticed below an average brightness of 10. Below
        6 to 11, depending on the camera's noise, these don't help either."""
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
        light, detail, img = float(img.mean()), float(img.std()), soft(img)
        fine = img.astype(np.float32)
        self.lately.append(cv2.resize(fine, (32, 18), interpolation=cv2.INTER_AREA) + 1)
        glow = self.compare(fine) if self.dark else 0.0
        mask = cv2.morphologyEx(self.model.apply(img), cv2.MORPH_OPEN, KERNEL)
        share = np.count_nonzero(mask) / mask.size
        jump = share > JUMP
        if jump:
            self.model.apply(img, learningRate=1)       # this is the new normal
            self.votes.clear()
            self.masks.clear()
        else:
            self.masks.append(mask)
            self.votes.append(share >= SMALLEST)
        self.still = 0 if jump or any(self.votes) else self.still + 1
        moving, bodies = sum(self.votes) >= 3, list(self.bodies)
        body = moving and sum(bodies[-5:]) >= 3 or sum(bodies) >= 8
        if self.dark and not jump and not any(self.votes):
            self.follow(light, jpeg)
        return Look(moving, share, jump, light, detail, body, glow)

    def compare(self, img):
        """A dark room against itself when it was calm. Whoever is in it stands before something, so a part of the
        picture gets darker than the rest: 3 to 10 % of it, measured. Fireworks, lightning and headlights only make it
        brighter: by how much? And at dusk, or when the camera turns itself down, all of it fades alike."""
        if self.calm is None or self.still >= 40 and len(self.past) == self.past.maxlen:
            self.calm = np.mean(self.past, axis=0) if self.past else img        # nothing has moved for five seconds
            self.level = max(LEVELS, 4.5 * float(np.std(self.past, axis=0).mean())) if self.past else LEVELS
        self.past.append(img)
        was, now = self.calm[::4, ::4] + 1, img[::4, ::4] + 1
        bright = was >= np.median(was)
        faded = min(1.0, float(np.median(now[bright] / was[bright])))
        self.bodies.append(SMALLEST <= share_of(img < faded * self.calm - self.level) < JUMP)
        change = img - self.calm
        return float(change.mean()) if share_of(change > self.level) >= SMALLEST else 0.0

    def follow(self, light, jpeg):
        """The evening goes on in a room that is dark already. For a room remembered as brighter somebody in it would be
        nothing new."""
        self.lights.append(light)
        if len(self.lights) == self.lights.maxlen:
            now = sum(self.lights) / len(self.lights)
            self.learnt = self.learnt or now
            if abs(now - self.learnt) > DRIFT * self.learnt:
                self.learn(True, jpeg)

    def share_in(self, box):
        """How much of a box moved within the last second and a half (0..1): a coat on a hook doesn't."""
        if not self.masks:
            return 0.0
        moved = part(np.bitwise_or.reduce(np.stack(self.masks)), box)
        return np.count_nonzero(moved) / moved.size

    def flickers(self, box):
        """Did the light change around this box within the last five seconds? Then what moves in it may be light on a
        thing that hangs there. The masks can't tell: they get used to flashes. Measured, on average over all places
        well away from the box: flashes and headlights 3.7 % at least, somebody who waves 1.5 % at most."""
        if not self.lately:
            return False
        looks = np.stack(self.lately)
        around = np.ones(looks[0].shape, bool)
        part(around, box, 0.5)[:] = False
        places = looks[:, around]
        return places.size > 0 and float((places.max(0) / places.min(0) - 1).mean()) > AROUND
