import os

import pytest

from clipper import cleanup as c
from clipper.timeline import keep_from_cuts, word_removed

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
WORDS = [(0.0, 0.5, "So"), (0.6, 1.0, "Ummm,"), (1.1, 1.3, "I"), (1.35, 1.7, "uh"), (3.5, 4.0, "cook"), (4.1, 4.5, "you"),
         (4.55, 4.9, "know"), (5.0, 5.5, "rice")]


def labels(items, ticked):
    return [i["label"] for i in items if i["ticked"] is ticked]


def test_normal_words():
    assert c.normal("Ummm,") == "um" and c.normal("Uh...") == "uh"
    assert c.normal("मतलब,") == "मतलब" and c.phrases("um, you know") == [["um"], ["you", "know"]]


def test_finds_fillers_and_pauses():
    items = c.find(WORDS, [], 0.0, 6.0)
    assert labels(items, True) == ["Filler: Ummm,", "Filler: uh", "Pause, 1.8 s"]
    assert labels(items, False) == ["Filler: So", "Filler: you know"]


def test_a_noisy_gap_is_not_ticked():
    wave = [0.0] * 500
    wave[90:170] = [0.8] * 80  # sound between "uh" and "cook"
    gap = [i for i in c.find(WORDS, [], 0.0, 6.0, wave=wave) if "no words" in i["label"]]
    assert len(gap) == 1 and not gap[0]["ticked"]


def test_applying_keeps_every_other_word_even_a_short_one():
    items = [i for i in c.find(WORDS, [], 0.0, 6.0) if i["ticked"]]
    cuts = c.apply([], items, WORDS, 0.0, 6.0)
    keep = keep_from_cuts(cuts, 0.0, 6.0)
    gone = [w[2] for w in WORDS if word_removed(w, keep)]
    assert gone == ["Ummm,", "uh"]  # "I" sits alone between two fillers and must survive
    for start, end, word in WORDS:
        if word not in gone:
            assert any(a <= start + 1e-6 and end <= b + 1e-6 for a, b in keep), word
    assert c.find(WORDS, cuts, 0.0, 6.0, maybe="") == []


def test_prefs(tmp_path):
    path = tmp_path / "cleanup.json"
    assert c.load_prefs(path)["sure"] == c.SURE
    c.save_prefs(path, {"sure": "um, अम्म", "maybe": "", "min_pause": 99})
    assert c.load_prefs(path) == {"sure": "um, अम्म", "maybe": "", "min_pause": 5.0}


def test_one_undo_puts_everything_back(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper import settings
    from clipper.qt.cleanup_dialog import CleanupDialog
    from clipper.qt.editor import EditorPanel
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / "s.json")
    words = [{"start": a, "end": b, "word": w} for a, b, w in WORDS]
    panel = EditorPanel("missing.mp4", 0.0, 6.0, [], [{"start": 0.0, "end": 6.0, "text": "x", "words": words}], play=False)
    dlg = CleanupDialog(panel, panel.tl)
    assert dlg.list.count() == 5
    dlg.accept()
    assert panel.tl.cuts and (tmp_path / "cleanup.json").is_file()
    panel.tl.undo()
    assert panel.tl.cuts == []
    panel.shutdown()
