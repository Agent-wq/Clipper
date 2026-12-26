import os
import struct
import threading

import pytest

from clipper import timeline as t

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_trim_counts_as_cutting():
    assert t.trim_cuts([(5, 6)], 2, 8, 10) == [(0.0, 2), (5, 6), (8, 10)]
    assert t.trim_cuts([], 0, 10, 10) == []


def test_snap_and_segments():
    assert t.snap_time(1.04, [1.0, 2.0], 0.1) == 1.0
    assert t.snap_time(1.5, [1.0, 2.0], 0.1) == 1.5
    assert t.segment_at(5, [3, 7], 0, 10) == (3, 7)
    assert t.segment_at(1, [3, 7], 0, 10) == (0, 3)


def test_wave_peaks():
    pcm = struct.pack("<4h", 0, 100, -200, 50)
    assert t.wave_peaks(pcm, 100, per_second=50) == [0.5, 1.0]
    assert t.wave_peaks(b"", 100) == []


@pytest.fixture
def panel():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt.editor import EditorPanel
    QApplication.instance() or QApplication([])
    # the clip is 100 to 140 inside footage that runs from 85 to 155
    p = EditorPanel("missing.mp4", 100.0, 140.0, [], [], play=False, window=(85.0, 155.0))
    p.tl.resize(700, 200)
    yield p
    p.shutdown()


def test_every_edit_can_be_undone_and_redone(panel):
    tl = panel.tl
    start = panel.snapshot()
    tl.set_trim("in", 5.0); tl.record()  # earlier than the clip was
    tl.head = 30.0; tl.split()
    tl.sel = (20.0, 25.0); tl.remove_selection()
    tl.add_overlay({"kind": "text", "t0": 20.0, "t1": 23.0, "text": "hi", "x": 0.5, "y": 0.5, "size": 16, "color": "FFFFFF"})
    panel.on_text("hello"); tl.record()
    tl.delete_overlay()
    end = panel.snapshot()
    assert panel.trim() == (90.0, 140.0) and panel.splits() == [115.0]
    assert end[0][0] == [(105.0, 110.0)]
    for _ in range(6):
        tl.undo()
    assert panel.snapshot() == start
    for _ in range(6):
        tl.redo()
    assert panel.snapshot() == end


def test_zoom_stays_inside_the_footage(panel):
    tl = panel.tl
    tl.zoom(1000)
    assert abs((tl.v1 - tl.v0) - tl.MIN_VIEW) < 1e-6
    tl.follow(69.0)
    assert tl.v0 <= 69.0 <= tl.v1 <= tl.end
    tl.fit_view()
    assert (tl.v0, tl.v1) == (0.0, 70.0)
    tl.grab()  # paints without error


def test_apply_stores_the_new_start_end_and_splits():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt.dialogs import ReviewDialog
    QApplication.instance() or QApplication([])
    clips = [{"start": 100.0, "end": 140.0, "title": "a", "description": "", "use": True}]
    holder = {"ev": threading.Event(), "res": None, "duration": 300.0, "min_len": 20, "max_len": 60, "segs": []}
    dlg = ReviewDialog(None, clips, "v.mp4", holder)
    dlg.store_edit(0, [], [], (95.0, 141.5), [120.0])
    assert (dlg.clips[0]["start"], dlg.clips[0]["end"], dlg.clips[0]["splits"]) == (95.0, 141.5, [120.0])
    assert dlg.commit() and dlg.clips[0]["start"] == 95.0
    dlg.undo()
    assert dlg.clips[0]["start"] == 100.0 and "splits" not in dlg.clips[0]
