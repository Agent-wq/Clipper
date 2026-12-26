import sys
import threading

import pytest

from clipper import pipeline as p
from clipper.stages import source
from clipper.settings import normalize_source


def make(emit=lambda *a: None):
    return p.Pipeline({}, "", emit, threading.Event())


def test_only_the_finished_download_is_reused(tmp_path):
    for name in ("video.f137.mp4", "video.temp.mp4", "video.mp4.part"):
        (tmp_path / name).write_bytes(b"x")
    assert p.Pipeline.find_video(tmp_path) is None
    (tmp_path / "video.mp4").write_bytes(b"x")
    assert p.Pipeline.find_video(tmp_path).name == "video.mp4"


def test_cancel_stops_the_program():
    pipe, seen = make(), []
    def cancel(line):
        seen.append(pipe.proc)
        pipe.cancel.set()
    code = "import time\nfor i in range(600):\n    print(i, flush=True); time.sleep(0.1)"
    with pytest.raises(p.Cancelled):
        pipe.run([sys.executable, "-c", code], on_line=cancel)
    assert seen[0].poll() is not None


def test_cancel_while_reading_audio_is_not_an_error(monkeypatch):
    pipe = make()
    def cancelled(*a, **k): raise p.Cancelled()
    monkeypatch.setattr(pipe, "run", cancelled)
    monkeypatch.setattr(source, "which", lambda name: "ffmpeg")
    with pytest.raises(p.Cancelled):
        pipe.audio("v.mp4")


def test_links_without_a_scheme():
    assert normalize_source(' "youtu.be/abc123" ') == "https://youtu.be/abc123"
    assert normalize_source("www.youtube.com/watch?v=1") == "https://www.youtube.com/watch?v=1"
    for same in ("https://youtu.be/a", "video.mp4", "/home/me/v.mp4", r"C:\videos\v.mp4"):
        assert normalize_source(same) == same
