import os
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox

from clipper.qt.dialogs import ReviewDialog
from clipper.qt.cutter import CutDialog

APP = QApplication.instance() or QApplication([])


def make():
    clips = [{"start": 0.0, "end": 25.0, "title": "T", "description": "D", "use": True},
             {"start": 30.0, "end": 55.0, "title": "U", "description": "E", "use": True}]
    holder = {"ev": threading.Event(), "res": None, "duration": 100.0, "min_len": 20, "max_len": 40,
              "segs": [{"start": 0.0, "end": 10.0, "text": "hello world"}]}
    return ReviewDialog(None, clips, "v.mp4", holder), holder


def test_review_saves_title_and_caption_edits():
    dlg, holder = make()
    dlg.t.setText("New title"); dlg.cap.setPlainText("hello brave world")
    dlg.accept()
    res = holder["res"]
    assert holder["ev"].is_set() and res[0]["title"] == "New title"
    assert res[0]["cap_edit"]["text"] == "hello brave world"


def test_review_unchanged_caption_stores_no_edit():
    dlg, holder = make()
    dlg.accept()
    assert "cap_edit" not in holder["res"][0]


def test_review_rejects_bad_times(monkeypatch):
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    dlg, holder = make()
    dlg.s.setText("abc"); dlg.accept()
    assert not holder["ev"].is_set()


def test_review_toggle_row_unticks_a_clip():
    dlg, holder = make()
    dlg.toggle_row(1); dlg.accept()
    assert holder["res"][1]["use"] is False

def test_editor_works_in_clip_time_and_returns_source_seconds(monkeypatch):
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    dlg = CutDialog(None, "missing.mp4", 100.0, 140.0, [], [], play=False)
    tl = dlg.panel.tl
    assert (tl.start, tl.end) == (0.0, 40.0)
    tl.sel = (10.0, 15.0); tl.remove_selection()
    assert tl.cuts == [(10.0, 15.0)]
    tl.undo()
    assert tl.cuts == []
    tl.sel = (0.0, 40.0); tl.remove_selection()
    dlg.accept()
    assert dlg.cuts == []  # removing everything is refused
    tl.undo(); tl.sel = (10.0, 15.0); tl.remove_selection()
    dlg.accept()
    assert dlg.cuts == [(110.0, 115.0)]


def test_editor_round_trips_stored_edits_even_outside_the_clip():
    ov = {"kind": "text", "t0": 90.0, "t1": 95.0, "text": "early", "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"}
    dlg = CutDialog(None, "missing.mp4", 100.0, 140.0, [[50.0, 60.0]], [], play=False, overlays=[ov])
    dlg.accept()
    assert dlg.cuts == [(50.0, 60.0)] and dlg.overlays == [ov]


def text_ov(t0, t1, text="hello"):
    return {"kind": "text", "t0": t0, "t1": t1, "text": text, "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"}


def test_editor_keeps_overlays_and_drops_empty_text():
    dlg = CutDialog(None, "missing.mp4", 100.0, 140.0, [], [], play=False)
    tl = dlg.panel.tl
    tl.add_overlay(text_ov(5.0, 8.0)); tl.add_overlay(text_ov(10.0, 12.0, " "))
    assert tl.sel_ov == 1
    tl.sel_ov = 0; dlg.panel.on_text("changed")
    dlg.accept()
    assert [(o["text"], o["t0"], o["t1"]) for o in dlg.overlays] == [("changed", 105.0, 108.0)]


def test_dragging_on_the_preview_sets_fractions_of_the_picture(tmp_path):
    pic = tmp_path / "p.png"
    pm = QPixmap(100, 100); pm.fill(Qt.red); pm.save(str(pic))
    dlg = CutDialog(None, "missing.mp4", 0.0, 40.0, [], [], play=False, aspect="9:16")
    tl, view = dlg.panel.tl, dlg.panel.view
    assert (view.W, view.H) == (324, 576)
    tl.add_overlay(text_ov(0.0, 3.0))
    view.grab_at(view.items_[0].pos()); view.drag_to(QPointF(81, 432))
    assert (tl.overlays[0]["x"], tl.overlays[0]["y"]) == (0.25, 0.75)
    tl.add_overlay({"kind": "image", "t0": 0.0, "t1": 3.0, "path": str(pic), "x": 0.5, "y": 0.5, "scale": 0.5})
    view.grab_at(view.items_[1].pos()); view.drag_to(QPointF(-500, 9000))  # a picture stays inside the frame, like in the render
    assert tl.overlays[1]["x"] == 0.25 and tl.overlays[1]["y"] == (576 - 81) / 576
    view.grab_at(QPointF(5, 5))
    assert tl.sel_ov is None


def test_close_with_none_answers_the_pipeline_without_asking():
    dlg, holder = make()
    dlg.close_with_none()
    assert holder["ev"].is_set() and holder["res"] is None

def test_review_shows_a_cuts_summary_and_keeps_the_cuts():
    dlg, holder = make()
    dlg.clips[1]["cuts"] = [[35.0, 40.0]]
    dlg.table.selectRow(1)
    assert dlg.cuts.isReadOnly() and dlg.cuts.text() == "1 cut, 0 overlays"
    dlg.accept()
    assert holder["res"][1]["cuts"] == [[35.0, 40.0]]

def wait(cond):
    for _ in range(300):
        APP.processEvents()
        if cond(): return True
        threading.Event().wait(0.01)
    return False


def drafting(tmp_path):
    """A review window whose clip 0 has a draft, with a fake renderer that records what it was asked for."""
    d = tmp_path / "d.mp4"; d.write_bytes(b"x")
    clips = [{"start": 0.0, "end": 25.0, "title": "T", "description": "D", "use": True}]
    seen = []
    holder = {"ev": threading.Event(), "res": None, "duration": 100.0, "min_len": 20, "max_len": 40,
              "segs": [{"start": 0.0, "end": 10.0, "text": "hello world"}], "drafts": {0: str(d)},
              "draft_one": lambda cl: seen.append(cl) or str(d)}
    return ReviewDialog(None, clips, "v.mp4", holder), holder, seen


def test_only_changes_that_alter_the_picture_redraft(tmp_path):
    dlg, _, seen = drafting(tmp_path)
    dlg.clips[0]["cuts"] = [[1.0, 2.0]]; dlg.t.setText("x"); dlg.refresh_draft()
    assert not dlg.todo and not dlg.rendering
    dlg.e.setText("3"); dlg.refresh_draft()  # half typed: too short to be a clip
    assert not dlg.rendering
    dlg.e.setText("30"); dlg.refresh_draft()
    assert not dlg.render_btn.isEnabled()
    assert wait(lambda: not dlg.rendering)
    assert [c["end"] for c in seen] == [30.0] and dlg.render_btn.isEnabled() and dlg.ready(0) is False
    assert dlg.commit() and dlg.ready(0)


def test_edit_prepares_wider_footage_once_and_again_after_a_change(tmp_path, monkeypatch):
    dlg, _, seen = drafting(tmp_path)
    opened = []
    monkeypatch.setattr(dlg, "open_editor", opened.append)
    dlg.edit()
    assert wait(lambda: opened == [0])
    assert (seen[0]["start"], seen[0]["end"]) == (0.0, 40.0)  # the clip is 0 to 25
    dlg.edit()
    assert len(opened) == 2 and len(seen) == 1  # ready, so at once
    dlg.cap.setPlainText("changed words"); dlg.edit()
    assert wait(lambda: len(opened) == 3)
    assert seen[1]["cap_edit"]["text"] == "changed words" and dlg.edit_btn.isEnabled()


def test_typing_the_old_time_back_is_noticed(tmp_path):
    dlg, _, _ = drafting(tmp_path)
    old = dlg.e.text()
    dlg.e.setText("30"); assert dlg.commit()
    dlg.e.setText(old); assert dlg.commit()
    assert dlg.clips[0]["end"] == 25.0
