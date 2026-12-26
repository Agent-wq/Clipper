import os
import subprocess
import threading

import pytest

from clipper import timeline as t
from clipper.edit import clip_words_edited
from clipper.sysutil import which

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
WORDS = [{"start": 100.0 + i, "end": 100.8 + i, "word": w} for i, w in enumerate("one two three four five six".split())]
SEGS = [{"start": 100.0, "end": 106.0, "text": "one two three four five six", "words": WORDS}]


def test_restoring_puts_back_only_that_range():
    assert t.subtract_cut([(1, 5)], 2, 3) == [(1, 2), (3, 5)]
    assert t.subtract_cut([(1, 2), (4, 6)], 0, 5) == [(5, 6)]


def test_cuts_get_fades_only_at_the_joins():
    graph = t.cut_graph([(0, 2), (3, 5), (6, 8)])[0]
    assert graph.count("afade=t=in") == 2 and graph.count("afade=t=out") == 2
    assert "afade" not in t.cut_graph([(1, 5)])[0]


def test_faded_graph_runs(tmp_path):
    if not which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    src, out = tmp_path / "a.mp4", tmp_path / "b.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:d=4", "-f", "lavfi", "-i",
                    "sine=d=4", "-shortest", str(src)], check=True)
    graph, v, a = t.cut_graph([(0, 1), (2, 3)])
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", graph, "-map", v, "-map", a, str(out)], check=True)
    assert out.stat().st_size > 0


@pytest.fixture
def app():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(app):
    from clipper.qt.editor import EditorPanel
    p = EditorPanel("missing.mp4", 100.0, 106.0, [], SEGS, play=False)
    yield p
    p.shutdown()


def struck(panel):
    out = []
    for i, (a, _) in enumerate(panel.transcript.spans):
        cursor = panel.transcript.span_cursor(a, a + 1)
        if cursor.charFormat().fontStrikeOut():
            out.append(panel.tl.script[i][2])
    return out


def test_text_and_timeline_show_the_same_cuts(panel):
    tr, tl = panel.transcript, panel.tl
    tr.select_words(1, 2)
    tr.cut()
    assert tl.cuts[0] == pytest.approx((1.0, 2.8)) and struck(panel) == ["two", "three"]
    tr.select_words(1, 1)
    tr.restore()
    assert struck(panel) == ["three"]
    tl.undo()
    assert struck(panel) == ["two", "three"]
    tl.sel = (4.0, 4.8)
    tl.remove_selection()  # cut on the timeline, seen in the text
    assert struck(panel) == ["two", "three", "five"]


def test_a_spelling_fix_changes_only_the_captions(panel):
    assert panel.caption_edit() is None
    panel.transcript.fix_word(1, "too")
    edit = panel.caption_edit()
    assert edit["text"] == "one too three four five six" and panel.tl.cuts == []
    words = clip_words_edited(SEGS, {"start": 100.0, "end": 106.0, "cap_edit": edit})
    assert [w[2] for w in words][1] == "too" and words[1][0] == pytest.approx(1.0)
    panel.tl.undo()
    assert panel.caption_edit() is None


def test_apply_stores_the_fixed_captions(app):
    from clipper.qt.dialogs import ReviewDialog
    clips = [{"start": 100.0, "end": 106.0, "title": "a", "description": "", "use": True}]
    holder = {"ev": threading.Event(), "res": None, "duration": 300.0, "min_len": 1, "max_len": 60, "segs": SEGS}
    dlg = ReviewDialog(None, clips, "v.mp4", holder)
    edit = {"text": "one too three four five six", "start": 100.0, "end": 106.0}
    dlg.store_edit(0, [], [], (100.0, 106.0), [], edit)
    assert dlg.commit() and dlg.clips[0]["cap_edit"]["text"] == edit["text"] and "too" in dlg.cap.toPlainText()
    dlg.store_edit(0, [], [], (100.0, 106.0), [], {})
    assert "cap_edit" not in dlg.clips[0]
