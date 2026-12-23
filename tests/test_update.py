import hashlib, io, os, urllib.error

import pytest

from clipper import update

PAYLOAD = b"new program" * 1000


def release(tag="v9.0.0", name="Clipper", digest=None):
    return {"tag_name": tag, "body": "notes", "html_url": "https://github.com/o/r/releases/tag/" + tag,
            "assets": [{"name": name, "size": len(PAYLOAD), "browser_download_url": "https://example.invalid/" + name,
                        "digest": "sha256:" + (digest or hashlib.sha256(PAYLOAD).hexdigest())}]}


class Response(io.BytesIO):
    headers = {}


@pytest.fixture
def exe(tmp_path):
    p = tmp_path / "Clipper"
    p.write_bytes(b"old program")
    return p


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(update, "_open", lambda *a, **k: Response(PAYLOAD))


def asset(**kw):
    return update.parse_release(release(**kw), "Clipper")["asset"]


def test_versions_compare_as_numbers():
    assert update.is_newer("v2.10.0", "2.9.9")
    assert update.is_newer("2.6", "2.5.3")
    assert not update.is_newer("v2.5.0", "2.5.0")
    assert not update.is_newer("v2.4.0", "2.5.0")
    assert not update.is_newer("nightly", "2.5.0")


def test_asset_matches_the_running_build():
    assert update.asset_name(True, "console") == "Clipper.exe"
    assert update.asset_name(True, "windowed") == "Clipper-windowed.exe"
    assert update.asset_name(True, "") == ""
    assert update.asset_name(False, "console") == "Clipper"


def test_release_parsing():
    rel = update.parse_release(release(), "Clipper")
    assert rel["version"] == "9.0.0" and rel["notes"] == "notes" and rel["asset"]["sha256"]
    assert update.parse_release(release(), "Clipper.exe")["asset"] is None
    with pytest.raises(update.UpdateError):
        update.parse_release(release(tag="latest"), "Clipper")


@pytest.mark.parametrize("url", ["https://github.com/me/Clipper.git", "git@github.com:me/Clipper.git", "https://github.com/me/Clipper"])
def test_repo_from_git_config(url):
    assert update.repo_from_git_config(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = x\n') == "me/Clipper"


def test_missing_release_is_explained(monkeypatch):
    def gone(*a, **k):
        raise urllib.error.HTTPError("u", 404, "no", {}, None)
    monkeypatch.setattr(update, "_open", gone)
    with pytest.raises(update.UpdateError, match="private"):
        update.latest_release("o/r")


def test_download_verifies_and_keeps_the_old_program(exe, server):
    seen = []
    new = update.download(asset(), exe, lambda done, total: seen.append((done, total)))
    assert new.read_bytes() == PAYLOAD and exe.read_bytes() == b"old program"
    assert seen[-1] == (len(PAYLOAD), len(PAYLOAD))


def test_bad_checksum_leaves_nothing_behind(exe, server):
    with pytest.raises(update.UpdateError, match="checksum"):
        update.download(asset(digest="0" * 64), exe)
    assert not update.new_path(exe).exists() and exe.read_bytes() == b"old program"


def test_missing_checksum_is_refused(exe, server):
    with pytest.raises(update.UpdateError, match="checksum"):
        update.download(dict(asset(), sha256=""), exe)


def test_cancelled_download_leaves_nothing_behind(exe, server):
    with pytest.raises(update.Cancelled):
        update.download(asset(), exe, cancelled=lambda: True)
    assert not update.new_path(exe).exists() and exe.read_bytes() == b"old program"


def test_dropped_connection_leaves_nothing_behind(exe, monkeypatch):
    class Drops(Response):
        def read(self, *a):
            raise ConnectionResetError("gone")
    monkeypatch.setattr(update, "_open", lambda *a, **k: Drops())
    with pytest.raises(update.UpdateError):
        update.download(asset(), exe)
    assert not update.new_path(exe).exists()


def test_install_swaps_and_starts(exe):
    new = update.new_path(exe)
    new.write_bytes(PAYLOAD)
    started = []
    update.install(new, exe, started.append)
    assert exe.read_bytes() == PAYLOAD and started == [exe]
    assert update.old_path(exe).read_bytes() == b"old program"
    update.cleanup(exe, tries=1)
    assert not update.old_path(exe).exists() and exe.exists()


def test_failed_restart_restores_the_old_program(exe):
    new = update.new_path(exe)
    new.write_bytes(PAYLOAD)
    def fail(_):
        raise OSError("blocked")
    with pytest.raises(update.UpdateError):
        update.install(new, exe, fail)
    assert exe.read_bytes() == b"old program"
    assert not update.old_path(exe).exists() and not new.exists()


@pytest.mark.skipif(os.name == "nt", reason="uses shell scripts as stand-in programs")
def test_a_download_that_cannot_start_is_rejected(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.write_text("#!/bin/sh\nexit 0\n")
    bad.write_text("#!/bin/sh\nexit 1\n")
    update.check_starts(good)
    with pytest.raises(update.UpdateError):
        update.check_starts(bad)


# ───────── the window ─────────
@pytest.fixture
def win(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(update, "get_repo", lambda: "o/r")
    QApplication.instance() or QApplication([])
    w = ui.MainWindow()
    monkeypatch.setattr(w, "check_updates", lambda quiet=False: None)  # no network
    yield w
    w.deleteLater()


def test_notice_and_dialog_from_source(win):
    win.on_update_checked(update.parse_release(release(), "Clipper"), "")
    assert "9.0.0" in win.update_btn.text() and win.update_dialog is None
    win.open_updates()
    win.on_update_checked(win.release, "")
    d = win.update_dialog
    assert d.go_btn.isHidden() and "source" in d.state.text() and "9.0.0" in d.versions.text()
    d.reject()


def test_update_waits_for_running_work(win, monkeypatch):
    from clipper.qt import updates
    monkeypatch.setattr(updates, "FROZEN", True)
    win.open_updates()
    win.on_update_checked(update.parse_release(release(), "Clipper"), "")
    assert not win.update_dialog.go_btn.isHidden()
    win.running = True
    win.start_update()
    assert win.update_cancel is None and "job is running" in win.update_dialog.state.text()
    win.running = False
    win.update_dialog.reject()


def test_failed_install_keeps_the_app_open(win, monkeypatch, exe):
    import threading
    win.open_updates()
    new = update.new_path(exe)
    new.write_bytes(PAYLOAD)
    def fail(*a):
        raise update.UpdateError("no")
    monkeypatch.setattr(update, "install", fail)
    win.on_update_ready(new, exe, threading.Event())
    assert not win.restarting and not new.exists() and win.update_dialog.state.text() == "no"
    win.update_dialog.reject()
