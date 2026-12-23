import os
import shutil
import subprocess
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtWidgets import QApplication, QMessageBox

from clipper.pipeline import Pipeline
from clipper.qt import app as ui
from clipper.settings import SCHEMA

APP = QApplication.instance() or QApplication([])
DEFAULTS = {o[0]: o[3] for items in SCHEMA.values() for o in items}
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg") or not Pipeline.has_filter("ass"), reason="needs ffmpeg with libass")


def wait(cond, seconds=60):
    for _ in range(seconds * 100):
        APP.processEvents()
        if cond(): return True
        threading.Event().wait(0.01)
    return False


@pytest.fixture
def win(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    # the startup check would open a modal "install the missing tools?" box as soon as a test runs the event loop
    monkeypatch.setattr(ui.MainWindow, "offer_install", lambda *a, **k: None)
    w = ui.MainWindow()
    yield w
    w.editor_page.shutdown(); w.close_dialog(); w.deleteLater()


def review(win, tmp_path):
    draft = tmp_path / "d.mp4"; draft.write_bytes(b"x")
    clips = [{"start": 100.0, "end": 140.0, "title": "T", "description": "D", "use": True}]
    holder = {"ev": threading.Event(), "res": None, "duration": 200.0, "min_len": 20, "max_len": 60, "segs": [], "drafts": {0: str(draft)}}
    win.on_review(clips, "v.mp4", holder)
    return win.review_window, holder


def test_setting_shows_and_hides_the_tab(win):
    assert not win.nav["Editor"].isHidden()
    win.show_page("Editor")
    win.set["editor_tab"](False)
    assert win.nav["Editor"].isHidden() and win.cur_page == "Progress"
    win.set["editor_tab"](True)
    assert not win.nav["Editor"].isHidden()


def test_edit_opens_in_the_tab_and_back_keeps_the_edits(win, tmp_path):
    dlg, _ = review(win, tmp_path)
    assert not dlg.isModal()
    dlg.edit()
    page = win.editor_page
    assert win.cur_page == "Editor" and dlg.isHidden() and page.review is dlg
    assert not page.open_btn.isEnabled() and not page.export_btn.isEnabled()
    page.panel.tl.sel = (10.0, 15.0); page.panel.tl.remove_selection()
    page.back_btn.click()
    assert dlg.clips[0]["cuts"] == [[110.0, 115.0]] and not dlg.isHidden() and page.panel is None
    assert dlg.cuts.text() == "1 cut, 0 overlays"


def test_cancelling_the_job_while_a_clip_is_in_the_tab(win, tmp_path):
    dlg, holder = review(win, tmp_path)
    dlg.edit()
    win.on_review_cancel()
    APP.processEvents()
    assert holder["ev"].is_set() and holder["res"] is None and win.editor_page.panel is None


def test_turning_the_tab_off_returns_the_clip(win, tmp_path):
    dlg, _ = review(win, tmp_path)
    dlg.edit()
    win.set["editor_tab"](False)
    assert not dlg.isHidden() and win.editor_page.review is None
    assert win.edit_in_tab(dlg, 0) is False  # the review window uses its own editor window now


def make_video(path, size, seconds=6, audio=True):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:d={seconds}"]
    if audio: cmd += ["-f", "lavfi", "-i", f"sine=d={seconds}", "-shortest"]
    subprocess.run(cmd + [str(path)], check=True)


@needs_ffmpeg
@pytest.mark.parametrize("size,audio", [("640x360", True), ("360x640", False)])
def test_export_edited_keeps_the_size_and_applies_cuts(tmp_path, size, audio):
    video, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    make_video(video, size, audio=audio)
    pic = tmp_path / "p.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=40x40", "-frames:v", "1", str(pic)], check=True)
    pipe = Pipeline(dict(DEFAULTS, encoder="x264", wm_text="@me"), "", lambda *a: None, threading.Event())
    ovs = [{"kind": "text", "t0": 0, "t1": 4, "text": "hi", "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"},
           {"kind": "image", "t0": 1, "t1": 5, "path": str(pic), "x": 0.5, "y": 0.6, "scale": 0.3}]
    pipe.export_edited(video, [(2.0, 4.0)], ovs, out)
    assert Pipeline.dims(out) == Pipeline.dims(video) and abs(pipe.duration(out) - 4.0) < 0.2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.mp4", "out.mp4", "p.png"]


@needs_ffmpeg
def test_open_a_file_cut_it_and_export(win, tmp_path, monkeypatch):
    video, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    make_video(video, "1280x720")
    win.set["encoder"]("x264")
    page = win.editor_page
    page.open_file(video)
    assert wait(lambda: page.panel is not None)
    assert Pipeline.dims(page.panel.draft) == (640, 360) and not page.dirty()
    proxy_dir = page.tmp
    page.panel.tl.sel = (1.0, 3.0); page.panel.tl.remove_selection()
    assert page.dirty()
    page.export(out)
    assert wait(lambda: page.job is None)
    assert out.is_file() and not page.dirty()
    page.close_session()
    assert not proxy_dir.exists()


@needs_ffmpeg
def test_cancelling_an_export_leaves_no_file(win, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    video, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    make_video(video, "1280x720", seconds=30)
    win.set["encoder"]("x264")
    page = win.editor_page
    page.open_file(video)
    assert wait(lambda: page.panel is not None)
    page.export(out)
    page.cancel_job()
    page.thread.join(timeout=20)
    assert not page.thread.is_alive() and sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".mp4") == ["in.mp4"]
