"""Playback inside the preview without Qt's video add-on: ffmpeg supplies the pictures and ffplay, with no window, the sound."""
import queue, re, subprocess, threading, time
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from clipper.sysutil import proc_kw, which

FPS = 25
CLOCK = re.compile(rb"(-?\d+\.\d+) M-A")  # ffplay's status line: the position of the sound it is playing now
SOUND_WAIT = 2.5  # seconds to wait for the sound to start before playing the pictures without it


def clip_time(t, pieces):
    """Seconds into the played video -> clip time. pieces are the (from, to) parts of the clip that are played."""
    for a, b in pieces:
        if t < b - a: return a + t
        t -= b - a
    return pieces[-1][1]


def pieces_from(keep, start):
    """The kept parts of the clip that are still to be played from clip time `start`."""
    return [(max(a, start), b) for a, b in keep if b - max(a, start) > 0.02]


def _binary_kw():
    return {k: v for k, v in proc_kw().items() if k not in ("encoding", "errors")}


class FramePlayer(QObject):
    frame = Signal(QPixmap)
    moved = Signal(float)   # clip time of the picture being shown
    ended = Signal(bool)    # False when no picture could be read at all

    def __init__(self, parent=None):
        super().__init__(parent)
        self.playing, self.procs, self.stop_ev = False, [], threading.Event()
        self.timer = QTimer(self); self.timer.setInterval(15); self.timer.timeout.connect(self.tick)

    def play(self, path, keep, start, width, height):
        """Play the kept parts of path from clip time `start`. False when there is nothing to play or ffmpeg can't be run."""
        self.stop()
        self.pieces = pieces_from(keep, start)
        ffmpeg, ffplay = which("ffmpeg"), which("ffplay")
        if not self.pieces or not ffmpeg: return False
        self.total = sum(b - a for a, b in self.pieces)
        first = self.pieces[0][0]  # ffmpeg counts from where it was told to start
        chosen = "+".join(f"gte(t,{a - first:.3f})*lt(t,{b - first:.3f})" for a, b in self.pieces)
        k = min(1.0, 360 / min(width, height))  # no more pixels than the draft has
        self.size = (max(2, round(width * k / 2) * 2), max(2, round(height * k / 2) * 2))
        head = [ffmpeg, "-v", "error", "-ss", f"{first:.3f}", "-i", str(path)]
        self.stop_ev, self.frames = threading.Event(), queue.Queue(maxsize=12)
        self.anchor, self.sound, self.count, self.held = None, None, 0, None
        try:
            video = subprocess.Popen(head + ["-an", "-vf", f"fps={FPS},select='{chosen}',setpts=N/({FPS}*TB),scale={self.size[0]}:{self.size[1]}",
                                             "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_binary_kw())
            self.procs = [video]
            if ffplay:
                audio = subprocess.Popen(head + ["-vn", "-af", f"aselect='{chosen}',asetpts=N/SR/TB", "-f", "wav", "-"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_binary_kw())
                self.procs.append(audio)
                kw = _binary_kw(); kw["stdin"] = audio.stdout
                self.sound = subprocess.Popen([ffplay, "-hide_banner", "-loglevel", "error", "-stats", "-nodisp", "-autoexit", "-i", "pipe:0"],
                                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kw)
                audio.stdout.close(); self.procs.append(self.sound)
        except OSError:
            self.stop(); return False
        self.threads = [threading.Thread(target=self.read_frames, args=(video, self.frames, self.stop_ev), daemon=True)]
        if self.sound: self.threads.append(threading.Thread(target=self.read_clock, args=(self.sound, self.stop_ev), daemon=True))
        self.began = time.monotonic()
        for t in self.threads: t.start()
        self.playing = True; self.timer.start()
        return True

    def read_frames(self, proc, frames, stop):
        need = self.size[0] * self.size[1] * 3
        while not stop.is_set():
            data = proc.stdout.read(need)
            item = data if len(data) == need else None
            while not stop.is_set():
                try: frames.put(item, timeout=0.1); break
                except queue.Full: pass
            if item is None: return

    def read_clock(self, proc, stop):
        tail = b""
        while not stop.is_set():
            data = proc.stderr.read1(512)
            if not data: return
            tail = (tail + data)[-512:]
            found = CLOCK.findall(tail)
            if found and not stop.is_set():
                self.anchor = (max(0.0, float(found[-1])), time.monotonic()); tail = b""

    def clock(self):
        """Seconds played, following the sound. None while the sound is still starting."""
        now = time.monotonic()
        if self.anchor is None:
            silent = self.sound is None or self.sound.poll() is not None or now - self.began > SOUND_WAIT
            if not silent: return None
            self.anchor = (0.0, now)
        at, when = self.anchor
        return at + now - when

    def tick(self):
        t = self.clock()
        if t is None: return
        show, done = None, False
        while True:  # drop late pictures, keep the newest one that is due
            if self.held is None:
                try: self.held = (self.frames.get_nowait(),)
                except queue.Empty: break
            data = self.held[0]
            if data is None: done = True; break
            if self.count / FPS > t: break
            show, self.held, self.count = data, None, self.count + 1
        if show is not None:
            w, h = self.size
            self.frame.emit(QPixmap.fromImage(QImage(show, w, h, w * 3, QImage.Format_RGB888)))
            self.moved.emit(clip_time((self.count - 1) / FPS, self.pieces))
        if done and (t >= self.total - 0.05 or self.count == 0):
            ok = self.count > 0; self.stop(); self.ended.emit(ok)

    def stop(self):
        self.playing = False; self.timer.stop(); self.stop_ev.set()
        for p in self.procs:
            try: p.kill()
            except OSError: pass
        for p in self.procs:
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: pass
        for t in getattr(self, "threads", []): t.join(timeout=2)
        for p in self.procs:
            for pipe in (p.stdout, p.stderr):
                if pipe: pipe.close()
        self.procs, self.threads = [], []
