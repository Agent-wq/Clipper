import os
import subprocess
import threading

import pytest

from clipper import settings as s
from clipper.moments import score_report
from clipper.pipeline import Pipeline
from clipper.sysutil import which
from clipper.timeline import output_time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_every_clip_explains_its_score():
    assert "AI was not used" in score_report({"score": 6.0})
    assert "AI was not used" not in score_report({"score": 6.0, "ratings": {"hook": 8}})
    assert score_report({}).startswith("Not scored")


def test_cover_time_follows_the_cuts():
    assert output_time([], 10, 20, 13) == 3
    assert output_time([(11, 13)], 10, 20, 15) == 3
    assert output_time([(11, 13)], 10, 20, 12) == 1


def test_presets_keep_the_look_not_the_computer(tmp_path):
    path = tmp_path / "presets.json"
    s.save_preset(path, "mine", {"cap_size": 20, "output_dir": "/x", "yt_enabled": True})
    assert s.load_presets(path) == {"mine": {"cap_size": 20}}
    s.delete_preset(path, "mine")
    assert s.load_presets(path) == {}
    path.write_text("[1]")
    assert s.load_presets(path) == {}


@pytest.fixture
def app():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def review(app, **cfg):
    from clipper.qt.dialogs import ReviewDialog
    clips = [{"start": 0.0, "end": 25.0, "title": "a", "description": "", "use": True}]
    holder = {"ev": threading.Event(), "res": None, "duration": 100.0, "min_len": 20, "max_len": 40, "segs": [], "cfg": cfg}
    return ReviewDialog(None, clips, "v.mp4", holder)


def test_undo(app):
    dlg = review(app)
    dlg.t.setText("changed")
    assert dlg.commit()
    dlg.set_cover(0, 5.0)
    dlg.undo()
    assert "cover_t" not in dlg.clips[0] and dlg.clips[0]["title"] == "changed"
    dlg.undo()
    assert dlg.clips[0]["title"] == "a" and dlg.t.text() == "a"
    dlg.t.setText("typed only")
    dlg.undo()
    assert dlg.t.text() == "a"


def test_pick_only_button(app):
    assert review(app, pick_only=True).render_btn.text() == "Save picks"


def test_window_presets_and_results(app, monkeypatch, tmp_path):
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    win = ui.MainWindow()
    s.save_preset(win.presets_file(), "mine", dict(win.cfg(), cap_size=22))
    win.fill_presets()
    assert win.preset_combo.findText("mine") > 0
    win.preset("mine")
    assert win.cfg()["cap_size"] == 22
    win.show_results([{"path": str(tmp_path / "a.mp4"), "title": "A", "cover": ""}])
    assert not win.results_box.isHidden() and win.result_list.count() == 1
    win.hide_results()
    win.remove_result_thumbs()
    win.deleteLater()


def test_pick_only_saves_without_rendering(tmp_path, monkeypatch):
    if not which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    from tests.test_projects import defaults
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=8", str(video)], check=True)
    monkeypatch.setattr(Pipeline, "audio", lambda self, v: str(tmp_path / "none.wav"))
    monkeypatch.setattr(Pipeline, "transcribe", lambda self, a, total: [{"start": 1.0, "end": 2.0, "text": "hi", "words": []}])
    monkeypatch.setattr(Pipeline, "pick", lambda self, segs, total: [{"start": 1.0, "end": 6.0, "title": "t", "description": "", "use": True}])

    def never(*a):
        raise AssertionError("pick only neither drafts nor renders")

    monkeypatch.setattr(Pipeline, "draft", never)
    monkeypatch.setattr(Pipeline, "render", never)

    def emit(kind, *a):
        if kind == "review":
            a[2]["res"] = a[0]
            a[2]["ev"].set()

    cfg = defaults(output_dir=str(tmp_path / "out"), review=False, wm_enabled=False, split_enabled=False, pick_only=True)
    _, files = Pipeline(cfg, str(video), emit, threading.Event(), tmp_path / "projects").go()
    assert files == [] and len(list((tmp_path / "projects").glob("*.json"))) == 1


def test_number_choices_survive_a_restart(app, monkeypatch, tmp_path):
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    win = ui.MainWindow()
    win.set["max_height"](720)
    win.save()
    win.set["max_height"](1080)
    win.load()
    assert win.cfg()["max_height"] == 720
    win.deleteLater()
