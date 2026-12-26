"""Random inputs for the timeline math (seeded, so a failure repeats), and the startup update offer."""
import os
import random

import pytest

from clipper import timeline as t

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def cases(n=500):
    rng = random.Random(20260101)
    for _ in range(n):
        start = rng.uniform(0, 100)
        end = start + rng.uniform(1, 90)
        cuts = []
        for _ in range(rng.randint(0, 6)):
            a = rng.uniform(start - 10, end + 5)
            cuts.append((a, a + rng.uniform(0.05, 20)))
        yield rng, start, end, cuts


def test_kept_pieces_are_ordered_and_avoid_the_cuts():
    for _, start, end, cuts in cases():
        keep = t.keep_from_cuts(cuts, start, end)
        last = 0.0
        for a, b in keep:
            assert last <= a < b <= end - start + 1e-9 and b - a >= t.MIN_PIECE - 1e-9
            assert not any(x - start < b - 1e-6 and y - start > a + 1e-6 for x, y in cuts)
            last = b


def test_times_and_words_stay_inside_the_finished_clip():
    for rng, start, end, cuts in cases():
        keep = t.keep_from_cuts(cuts, start, end)
        length = t.edited_length(keep)
        times = sorted(rng.uniform(start, end) for _ in range(6))
        out = [t.output_time(cuts, start, end, x) for x in times]
        assert out == sorted(out) and all(-1e-9 <= x <= length + 1e-9 for x in out)
        words = [(x - start, x - start + 0.4, "w") for x in times]
        for a, b, _ in t.map_words(words, keep):
            assert -1e-9 <= a <= b <= length + 1e-9
        spans = t.map_span(0.0, end - start, keep)
        assert abs(sum(b - a for a, b in spans) - length) < 1e-6


def test_added_cuts_merge_without_overlap():
    for rng, _, _, cuts in cases():
        out = []
        for a, b in cuts:
            out = t.add_cut(out, a, b)
        assert all(x[1] < y[0] for x, y in zip(out, out[1:]))
        assert all(any(s <= a and b <= e for s, e in out) for a, b in cuts)


def release(version):
    return {"version": version, "notes": "New things", "asset": {"url": "x"}, "page": ""}


@pytest.fixture
def window(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt import app as ui
    from clipper.qt import updates
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    monkeypatch.setattr(updates, "FROZEN", True)
    monkeypatch.setattr(updates.QTimer, "singleShot", lambda *a: None)
    monkeypatch.setattr(updates.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    win = ui.MainWindow()
    yield win
    if win.update_dialog:
        win.update_dialog.close()
    win.deleteLater()


def test_a_new_version_is_offered_at_startup(window):
    window.check_at_startup()
    window.on_update_checked(release("999.0.0"), "")
    d = window.update_dialog
    assert d.isVisible() and d.close_btn.text() == "Later" and not d.go_btn.isHidden()


def test_nothing_pops_up_without_an_update_or_while_busy(window):
    window.check_at_startup()
    window.on_update_checked(release("0.0.1"), "")
    assert window.update_dialog is None
    window.check_at_startup()
    window.running = True
    window.on_update_checked(release("999.0.0"), "")
    assert window.update_dialog is None
    window.running = False


def test_a_later_manual_check_does_not_pop_up_by_itself(window):
    window.on_update_checked(release("999.0.0"), "")
    assert window.update_dialog is None
