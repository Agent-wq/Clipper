import os
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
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

def test_cut_dialog_removes_undoes_and_refuses_a_total_cut(monkeypatch):
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    dlg = CutDialog(None, "missing.mp4", 100.0, 140.0, [], [], play=False)
    dlg.tl.sel = (110.0, 115.0); dlg.tl.remove_selection()
    assert dlg.tl.cuts == [(110.0, 115.0)]
    dlg.tl.undo()
    assert dlg.tl.cuts == []
    dlg.tl.sel = (100.0, 140.0); dlg.tl.remove_selection()
    dlg.accept()
    assert dlg.cuts == []  # removing everything is refused
    dlg.tl.undo(); dlg.tl.sel = (110.0, 115.0); dlg.tl.remove_selection()
    dlg.accept()
    assert dlg.cuts == [(110.0, 115.0)]

def test_cut_dialog_keeps_overlays_and_drops_empty_text():
    dlg = CutDialog(None, "missing.mp4", 100.0, 140.0, [], [], play=False)
    dlg.tl.add_overlay({"kind": "text", "t0": 105.0, "t1": 108.0, "text": "hello", "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"})
    dlg.tl.add_overlay({"kind": "text", "t0": 110.0, "t1": 112.0, "text": " ", "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"})
    assert dlg.tl.sel_ov == 1
    dlg.tl.sel_ov = 0; dlg.on_text("changed")
    dlg.accept()
    assert [o["text"] for o in dlg.overlays] == ["changed"]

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

def test_preview_renders_the_edited_clip_on_a_worker(monkeypatch):
    dlg, holder = make()
    seen, played = [], []
    holder["draft_one"] = lambda cl: seen.append(cl["cap_edit"]["text"]) or "d.mp4"
    monkeypatch.setattr(dlg, "play", lambda path, args: played.append(path))
    dlg.cap.setPlainText("changed words")
    dlg.preview()
    assert not dlg.render_btn.isEnabled()
    for _ in range(200):
        APP.processEvents()
        if played: break
        threading.Event().wait(0.01)
    assert seen == ["changed words"] and played == ["d.mp4"] and dlg.render_btn.isEnabled()
