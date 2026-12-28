"""The camera and the clips.

ffmpeg hands over the webcam's own JPEG pictures; the last few seconds stay in memory, so a clip starts before the
movement did. A clip is written as MKV first (readable even if the power dies halfway) and becomes an MP4 when it ends.
"""
import collections
import functools
import hashlib
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from util import forever

FONT = '/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Bold.ttf'
FFMPEG = ['ffmpeg', '-hide_banner', '-loglevel', 'error']


@dataclass(frozen=True)
class Frame:
    seq: int
    t: float        # monotonic seconds: for measuring
    wall: float     # clock time: for people
    jpeg: bytes


def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@functools.cache
def font():
    """How ffmpeg finds a font for the time in the clips; '' if it has none here (or can't write at all)."""
    if Path(FONT).exists():
        return f'fontfile={FONT}'
    try:
        tried = subprocess.run([*FFMPEG, '-nostdin', '-f', 'lavfi', '-i', 'color=duration=0.1', '-vf',
                                'drawtext=font=monospace:text=1', '-f', 'null', '-'], capture_output=True, timeout=30)
        return '' if tried.returncode else 'font=monospace'
    except (OSError, subprocess.SubprocessError):
        return ''


def source(cfg):
    """The ffmpeg input: the webcam, or a video file that plays in a loop (for tests)."""
    size = f"{cfg['width']}x{cfg['height']}"
    if cfg.get('test_video'):
        return ['-re', '-stream_loop', '-1', '-i', cfg['test_video'],
                '-vf', f"scale={cfg['width']}:{cfg['height']},fps=30", '-c:v', 'mjpeg', '-q:v', '4']
    return ['-f', 'v4l2', '-input_format', 'mjpeg', '-video_size', size, '-framerate', '30', '-i', cfg['device'],
            '-c:v', 'copy', '-bsf:v', 'mjpeg2jpeg']


def read_part(pipe):
    """The next picture of an mpjpeg stream, or None at its end."""
    size = None
    while line := pipe.readline():
        if line.lower().startswith(b'content-length:'):
            size = int(line.split(b':')[1])
        elif size is not None and not line.strip():
            data = pipe.read(size)
            return data if len(data) == size else None
    return None


class Camera:
    """Runs only while wanted: off means the device is closed and its light is out."""

    def __init__(self, cfg, keep_seconds):
        self.device = cfg['device']
        self.step = 1 / cfg['fps']
        self.cmd = [*FFMPEG, '-nostdin', *source(cfg), '-an', '-f', 'mpjpeg', 'pipe:1']
        self.ring = collections.deque(maxlen=int(keep_seconds * cfg['fps']))
        self.cond = threading.Condition()
        self.errors = collections.deque(maxlen=3)
        self.wanted = False
        self.wanted_at = 0.0
        self.proc = None
        self.seq = 0
        forever('camera', self._run)

    def on(self):
        with self.cond:
            if not self.wanted:
                self.wanted, self.wanted_at = True, time.monotonic()
                self.ring.clear()
                self.errors.clear()
                self.cond.notify_all()

    def off(self):
        with self.cond:
            self.wanted = False
            self.ring.clear()
            if self.proc:
                self.proc.terminate()   # its own thread sees to the rest, the caller never waits

    def restart(self):
        """For a camera that hangs: the reader sees the end of the stream and opens it again."""
        if self.proc:
            self.proc.kill()

    def last(self):
        with self.cond:
            return self.ring[-1] if self.ring else None

    def frames(self, after=0, timeout=0.0):
        """The pictures newer than number `after`; waits up to `timeout` for one."""
        with self.cond:
            if timeout and not (self.ring and self.ring[-1].seq > after):
                self.cond.wait(timeout)
            return [f for f in self.ring if f.seq > after]

    def silent_for(self):
        """Seconds without a picture although one is wanted."""
        with self.cond:
            if not self.wanted:
                return 0.0
            return time.monotonic() - (self.ring[-1].t if self.ring else self.wanted_at)

    def users(self):
        """Other programs that hold the camera (the usual reason for no picture)."""
        names, device = set(), Path(self.device).resolve()      # the settings may name a link to it
        for fd in Path('/proc').glob('[0-9]*/fd/*'):
            try:
                if fd.readlink() == device and (not self.proc or int(fd.parts[2]) != self.proc.pid):
                    names.add((fd.parents[1] / 'comm').read_text().strip())
            except OSError:
                continue
        return sorted(names)

    def _run(self):
        while True:
            with self.cond:
                while not self.wanted:
                    self.cond.wait()
            try:
                self._stream()
            except OSError as e:
                self.errors.append(str(e))
            if self.wanted:
                time.sleep(1)           # it stopped by itself: try again

    def _stream(self):
        proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with self.cond:
            self.proc = proc
        threading.Thread(target=self._drain, args=(proc.stderr,), daemon=True).start()
        last = 0.0
        try:
            while self.wanted and (jpeg := read_part(proc.stdout)):
                now = time.monotonic()
                if now - last < self.step - 0.012:
                    continue            # the camera gives 30 a second, half of them are enough
                last = now
                with self.cond:
                    if not self.wanted:
                        break
                    self.seq += 1
                    self.ring.append(Frame(self.seq, now, time.time(), jpeg))
                    self.cond.notify_all()
        finally:
            proc.stdout.close()         # first: ffmpeg would wait for somebody to read on
            stop(proc)

    def _drain(self, pipe):
        with pipe:
            for line in pipe:
                self.errors.append(line.decode(errors='replace').strip())


class Clip(threading.Thread):
    """One piece of video. Pictures go in as they come, a steady stream comes out, with the time burnt in.
    `done(clip)` is called from this thread when the MP4 is ready or failed (`clip.error`)."""
    given = collections.deque(maxlen=50)        # names in use: ffmpeg opens its file a moment later

    def __init__(self, folder, first, fps, done):
        super().__init__(name='clip', daemon=True)
        name = time.strftime('%H%M%S', time.localtime(first.wall))
        self.mkv = next(p for i in range(100)
                        if (p := folder / f"{name}{f'-{i}' if i else ''}.mkv") not in self.given
                        and not p.exists() and not p.with_suffix('.mp4').exists())
        self.given.append(self.mkv)
        self.path = self.mkv.with_suffix('.mp4')
        self.fps, self.step, self.done = fps, 1 / fps, done
        self.start_t, self.start_wall = first.t, first.wall
        self.due, self.count, self.error, self.sha256 = first.t, 0, '', ''
        self.pictures = queue.Queue()
        self.start()

    def command(self):
        """ffmpeg makes a film of the pictures. A clip without the time is better than none."""
        stamp = rf"%{{pts\:localtime\:{int(self.start_wall)}\:%d.%m.%Y %H\\\:%M\\\:%S}}"
        clock = (f"drawtext={font()}:text='{stamp}':x=14:y=h-th-14:fontsize=22:fontcolor=white:"
                 'box=1:boxcolor=black@0.55:boxborderw=6,') if font() else ''
        # it must not look at seconds of pictures before it writes the first one: the power may be gone by then
        return [*FFMPEG, '-probesize', '32', '-f', 'mjpeg', '-framerate', str(self.fps), '-i', 'pipe:0', '-an',
                '-threads', '4',
                '-vf', f'{clock}format=yuv420p',
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '25', '-maxrate', '3M', '-bufsize', '6M',
                '-g', str(self.fps * 2), '-f', 'matroska', '-cluster_time_limit', '1000', '-flush_packets', '1',
                '-y', str(self.mkv)]

    @property
    def seconds(self):
        return self.count * self.step

    def gap(self, frame):
        """Seconds since the last picture that went in."""
        return frame.t - self.due

    def add(self, frame):
        while self.due <= frame.t + 1e-6:       # a slow camera (dark room) repeats pictures, so time stays right
            self.pictures.put(frame.jpeg)
            self.due += self.step
            self.count += 1

    def finish(self):
        self.pictures.put(None)

    def run(self):
        proc = None
        try:
            self.mkv.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            proc = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                for jpeg in iter(self.pictures.get, None):
                    proc.stdin.write(jpeg)
                proc.stdin.close()
            except OSError:
                pass                            # ffmpeg gave up: its own words follow
            said = proc.stderr.read().decode(errors='replace').strip()
            if proc.wait(60):
                raise OSError(said or f'ffmpeg ended with {proc.returncode}')
            self.sha256 = to_mp4(self.mkv)
        except (OSError, subprocess.SubprocessError) as e:
            self.error = str(e)[-300:] or type(e).__name__
        finally:
            stop(proc)
        self.done(self)


def to_mp4(mkv):
    """Repack an MKV as an MP4 that plays at once on a phone; returns the file's SHA-256."""
    part, mp4 = mkv.with_suffix('.part'), mkv.with_suffix('.mp4')
    subprocess.run([*FFMPEG, '-nostdin', '-i', str(mkv), '-c', 'copy', '-movflags', '+faststart', '-f', 'mp4',
                    '-y', str(part)], check=True, capture_output=True, timeout=120)
    part.rename(mp4)
    mkv.unlink()
    with open(mp4, 'rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    with open(mp4.parent / 'SHA256SUMS', 'a', encoding='utf-8') as f:
        f.write(f'{digest}  {mp4.name}\n')
    return digest
