import os
import subprocess
import sys
import threading
import time

import pytest

from clipper import pipeline as p
from clipper.stages import source
from clipper.settings import SCHEMA, cast, migrate_settings
from clipper.sysutil import WIN, kill_tree

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_settings_that_are_not_an_object():
    for bad in (["a"], "x", 5, None):
        assert isinstance(migrate_settings(bad), dict)


def test_every_caption_setting_changes_the_draft(tmp_path):
    cfg = {k: cast(t, d, d) for rows in SCHEMA.values() for k, _, t, d, *_ in rows}
    pipe = p.Pipeline(cfg, "", lambda *a: None, threading.Event())
    clip = {"start": 0.0, "end": 5.0}
    before = pipe.draft_path([], clip, tmp_path)
    for key in [k for k in cfg if k.startswith(("cap_", "wm_"))]:
        if key not in p.DRAFT_KEYS:
            continue
        pipe.c = dict(cfg, **{key: "changed"})
        assert pipe.draft_path([], clip, tmp_path) != before, key
    assert "cap_margin" in p.DRAFT_KEYS


def test_damaged_download_is_dropped(tmp_path, monkeypatch):
    pipe = p.Pipeline({}, "", lambda *a: None, threading.Event())
    (tmp_path / "video.mp4").write_bytes(b"junk")
    def bad(path): raise RuntimeError("unreadable")
    monkeypatch.setattr(pipe, "duration", bad)
    monkeypatch.setattr(source, "which", lambda n: n)
    assert pipe.cached_video(tmp_path) is None and not (tmp_path / "video.mp4").exists()


@pytest.mark.skipif(WIN, reason="Windows uses taskkill /T")
def test_cancel_kills_grandchildren(tmp_path):
    mark = tmp_path / "alive"
    child = f"import time,pathlib\ntime.sleep(1.5); pathlib.Path({str(mark)!r}).touch()"
    parent = f"import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(30)"
    proc = subprocess.Popen([sys.executable, "-c", parent], start_new_session=True)
    time.sleep(0.5)
    kill_tree(proc)
    time.sleep(2)
    assert not mark.exists()


def test_no_mixin_hides_another():
    pytest.importorskip("PySide6.QtWidgets")
    from clipper.qt.app import MainWindow
    mixins = [c for c in MainWindow.__mro__ if c.__module__.startswith("clipper.")]
    owners = {}
    for cls in mixins:
        for name, value in vars(cls).items():
            if callable(value) and not name.startswith("__"):
                owners.setdefault(name, []).append(cls.__name__)
    clashes = {n: o for n, o in owners.items() if len(o) > 1 and n != "page_shown"}  # page_shown calls super()
    assert not clashes


def test_shot_reads_frames_and_keeps_only_the_newest(tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt.widgets import Shot
    app = QApplication.instance() or QApplication([])
    if not p.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    shot, got = Shot(None), []
    for n in range(3):
        shot.start(["-f", "lavfi", "-i", "color=s=64x64", "-frames:v", "1"], tmp_path / f"{n}.png", lambda ok, n=n: got.append((n, ok)))
    end = time.time() + 30
    while not got and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert got == [(2, True)]
