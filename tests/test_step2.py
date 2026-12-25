import os
import threading
import time

import pytest

from clipper import settings as s

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_link_problem():
    for fine in ("", "https://youtu.be/abc", "youtu.be/abc"):
        assert s.link_problem(fine) == ""
    for bad in ("hello", "http://", "missing.mp4"):
        assert s.link_problem(bad)


def test_recent_is_newest_first_without_repeats():
    assert s.push_recent(["a", "b"], "b") == ["b", "a"]
    assert len(s.push_recent([str(n) for n in range(20)], "new")) == 8


@pytest.fixture
def app():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    win = ui.MainWindow()
    yield win
    win.remove_previews()
    win.deleteLater()


def test_errors_point_to_the_right_page(window):
    assert window.error_page("ffmpeg is not installed or not on PATH.") == "Setup"
    assert window.error_page("No speech found in this video.") in window.pages
    assert window.error_page("Model 'x' isn't installed. Download it on the AI picker page") in window.pages
    assert window.error_page("something else") is None


def test_recent_and_size_survive_a_restart(window):
    window.add_recent("youtu.be/abc")
    window.save()
    window.recent = []
    window.load()
    assert window.recent == ["https://youtu.be/abc"]


def test_review_sort_and_select_all(app):
    from clipper.qt.dialogs import ReviewDialog
    clips = [{"start": 0.0, "end": 25.0, "title": "b", "description": "", "use": True, "score": 4.0},
             {"start": 30.0, "end": 55.0, "title": "a", "description": "", "use": True, "score": 9.0}]
    holder = {"ev": threading.Event(), "res": None, "duration": 100.0, "min_len": 20, "max_len": 40, "segs": []}
    dlg = ReviewDialog(None, clips, "v.mp4", holder)
    dlg.sort_by(4)
    assert dlg.table.verticalHeader().visualIndex(1) == 0
    assert [c["title"] for c in dlg.clips] == ["b", "a"]  # the render order is unchanged
    dlg.set_all(False)
    assert not any(c["use"] for c in dlg.clips) and not dlg.use.isChecked()


def test_every_caption_style_gets_a_preview(app, window):
    from clipper.edit import CAP_PRESETS
    from clipper.pipeline import Pipeline
    if not Pipeline.has_filter("ass"):
        pytest.skip("this ffmpeg can't draw captions")
    window.make_previews()
    combo = window.ctl["cap_preset"]
    end = time.time() + 60
    while window.preview_queue and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert all(not combo.itemIcon(i).isNull() for i in range(len(CAP_PRESETS)))


def test_classic_captions_are_centered_in_every_position():
    from clipper.pipeline import Pipeline
    cfg = dict(cap_preset="Classic", cap_color="", cap_hl_color="", cap_margin=20, cap_size=14, cap_font="Arial",
               fit="crop", blur=20, aspect="9:16")
    pipe = Pipeline(cfg, "", lambda *a: None, threading.Event())
    for position, number in (("bottom", 2), ("middle", 10), ("top", 6)):
        pipe.c = dict(cfg, cap_position=position)
        assert f"Alignment={number}," in pipe.vf(1080, 1920, "s.srt", track=True)
