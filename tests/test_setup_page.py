import datetime
import os

import pytest

from clipper import components, installers
from clipper import setup as s
from clipper.settings import PICK_AI, PICK_SMART

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
CFG = dict(pick_mode=PICK_AI, face_track=False, yt_enabled=False, whisper_model="small", ollama_model="llama3.1:8b")


def rows(**states):
    return [dict(d, state=states.get(d["id"], "ok"), detail="version 1.0") for d in s.DEPS]


def items(cfg=CFG, models=(), whisper=None, **states):
    return s.component_list(rows(**states), True, list(models), whisper or {}, cfg)


def by_id(found):
    return {c["id"]: c for c in found}


def test_statuses():
    c = by_id(items(ffmpeg="missing", cv="warn", deno="warn", cuda="skip"))
    assert c["ffmpeg"]["status"] == s.MISSING and c["deno"]["status"] == s.MISSING
    assert c["cv"]["status"] == s.OPTIONAL and c["fw"]["status"] == s.READY
    assert "cuda" not in c and c["ffmpeg"]["size"]


def test_old_ytdlp_is_outdated():
    today = datetime.date(2026, 12, 1)
    assert s.ytdlp_is_old("version 2026.01.15", today)
    assert not s.ytdlp_is_old("version 2026.11.15", today)
    assert not s.ytdlp_is_old("/usr/bin/yt-dlp", today)


def test_todo_is_needed_plus_ticked():
    found = items(ffmpeg="missing", cv="warn", ollama="warn")
    ticked = {c["id"] for c in found if c["ticked"]}
    assert set(s.todo_ids(found, ticked)) == {"ffmpeg", "ollama", "whisper:small", "model"}
    assert s.todo_ids(found, set()) == ["ffmpeg"]


def test_optional_ticks_follow_settings():
    c = by_id(items(dict(CFG, pick_mode=PICK_SMART, face_track=True), cv="warn", ollama="warn"))
    assert c["cv"]["ticked"] and not c["ollama"]["ticked"] and not c["model"]["ticked"]


def test_order_adds_prerequisites():
    found = items(ffmpeg="missing", fw="missing", ollama="warn")
    assert s.ordered(["model", "whisper:small", "ffmpeg"], found) == ["ffmpeg", "fw", "ollama", "whisper:small", "model"]


def test_system_packages_share_one_step(monkeypatch):
    monkeypatch.setattr(installers, "WIN", False)
    steps = s.build_steps(["ffmpeg", "deno", "fw"], items(ffmpeg="missing", deno="warn", fw="missing"), "pacman", False)
    assert steps[0][0] == ["ffmpeg", "deno"] and steps[0][1]["kind"] == "sys"
    assert steps[1][0] == ["fw"] and len(steps) == 2


def test_progress_and_advice():
    assert s.progress_from_line("  25 of 100 MB")[0] == 0.25
    assert s.progress_from_line("Collecting av")[0] is None
    assert s.progress_from_line("random noise") is None
    assert "internet" in s.advice(["<urlopen error timed out>"])
    assert "disk" in s.advice(["OSError: [Errno 28] No space left on device"])
    assert "Retry" in s.advice([])


def run(steps, monkeypatch, install, holder=None):
    seen = {}
    monkeypatch.setattr(components, "run_plan", install)
    monkeypatch.setattr(components, "check_dep", lambda d, nv: ("ok", "version 1"))
    ok = s.run_steps(steps, lambda cid, state, f, msg: seen.__setitem__(cid, (state, msg)), lambda t: None, [],
                     holder if holder is not None else {}, "http://x", "m")
    return ok, seen


def test_failure_skips_only_dependents(monkeypatch):
    steps = [(["ffmpeg"], {"kind": "download"}), (["fw"], {"kind": "pip"}), (["whisper:small"], None)]
    ok, seen = run(steps, monkeypatch, lambda pl, emit, esc, h: pl["kind"] == "download")
    assert not ok and seen["ffmpeg"][0] == "done" and seen["fw"][0] == "failed"
    assert seen["whisper:small"][0] == "failed" and "faster-whisper" in seen["whisper:small"][1]


def test_cancel_stops_the_rest(monkeypatch):
    holder = {}
    def install(pl, emit, esc, h):
        h["cancel"] = True
        return False
    ok, seen = run([(["ffmpeg"], {"kind": "download"}), (["deno"], {"kind": "download"})], monkeypatch, install, holder)
    assert not ok and seen["ffmpeg"][0] == "cancelled" and seen["deno"][0] == "cancelled"


def test_cuda_asks_for_a_restart(monkeypatch):
    ok, seen = run([(["cuda"], {"kind": "pip"})], monkeypatch, lambda *a: True)
    assert ok and seen["cuda"][0] == "restart"


def test_page_shows_first_run_panel_and_retry(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication, QPushButton
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    QApplication.instance() or QApplication([])
    win = ui.MainWindow()
    win.asked_setup = True
    info = dict(sysname="Windows 11", mgr="winget", gpu=None, py="3.13", rows=rows(fw="missing"), up=False,
                models=None, wgpu=None, whisper={n: False for n in s.WHISPER_REPOS}, fw=True, host="h")
    win.on_setup_checked(info)
    assert not win.first_run.isHidden() and win.all_btn.isEnabled()
    win.on_setup_item("fw", "failed", None, "Check your internet connection, then press Retry.")
    win.render_setup()
    assert "Retry" in [b.text() for b in win.comp_box.parentWidget().findChildren(QPushButton)]
    win.on_setup_checked(dict(info, rows=rows()))
    assert win.first_run.isHidden()
    win.deleteLater()
