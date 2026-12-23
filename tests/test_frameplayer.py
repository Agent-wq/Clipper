import os
import shutil
import subprocess
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")  # ffplay "plays" without a sound card
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtWidgets import QApplication

from clipper.qt import editor
from clipper.qt.cutter import CutDialog
from clipper.qt.frameplayer import clip_time, pieces_from

APP = QApplication.instance() or QApplication([])
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def test_played_time_maps_back_to_clip_time():
    keep = [(0.0, 2.0), (5.0, 8.0)]
    assert pieces_from(keep, 1.0) == [(1.0, 2.0), (5.0, 8.0)] and pieces_from(keep, 3.0) == [(5.0, 8.0)]
    assert [clip_time(t, keep) for t in (0.5, 2.0, 4.0, 99)] == [0.5, 5.0, 7.0, 8.0]


def wait(cond, seconds=20):
    for _ in range(seconds * 100):
        APP.processEvents()
        if cond(): return True
        threading.Event().wait(0.01)
    return False


@needs_ffmpeg
@pytest.mark.parametrize("sound", [True, False])
def test_without_qt_video_the_clip_plays_in_the_preview(tmp_path, monkeypatch, sound):
    video = tmp_path / "d.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=360x640:d=5"]
    if sound: cmd += ["-f", "lavfi", "-i", "sine=d=5", "-shortest"]
    subprocess.run(cmd + [str(video)], check=True)
    monkeypatch.setattr(editor, "HAVE_PLAYER", False)
    dlg = CutDialog(None, str(video), 0.0, 5.0, [[1.0, 3.5]], [], play=False)
    p, seen = dlg.panel, []
    p.basic.moved.connect(seen.append)
    p.toggle_play()
    procs = list(p.basic.procs)
    assert p.basic.playing and p.play_btn.text().startswith("Pause")
    assert wait(lambda: not p.basic.playing)
    assert seen and not any(1.0 <= t < 3.5 for t in seen) and max(seen) > 4.5  # the removed part was skipped
    assert p.tl.head == 5.0 and not p.still.pixmap().isNull() and p.err.isHidden()
    assert all(x.poll() is not None for x in procs)
    p.toggle_play()  # from the end it starts again
    assert wait(lambda: p.tl.head > 0.2 and p.tl.head < 1.0)
    p.tl.move_head(4.0)  # seeking while it plays carries on from there
    assert wait(lambda: p.basic.playing and p.tl.head > 4.3)
    procs = list(p.basic.procs)
    dlg.reject()
    assert not p.basic.playing and all(x.poll() is not None for x in procs)
