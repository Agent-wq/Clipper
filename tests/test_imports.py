import importlib
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CORE = ["clipper.sysutil", "clipper.settings", "clipper.edit", "clipper.moments", "clipper.setup", "clipper.pipeline", "clipper.deps", "clipper.installers", "clipper.ollama", "clipper.components", "clipper.stages.source", "clipper.stages.picking", "clipper.stages.drafts", "clipper.stages.render", "clipper.update"]
UI = ["clipper.qt.theme", "clipper.qt.widgets", "clipper.qt.frameplayer", "clipper.qt.editor", "clipper.qt.cutter", "clipper.qt.editor_page", "clipper.qt.dialogs", "clipper.qt.extras", "clipper.qt.setup_page", "clipper.qt.usability", "clipper.qt.library_page", "clipper.project", "clipper.qt.results", "clipper.qt.cover", "clipper.qt.transcript", "clipper.qt.cleanup_dialog", "clipper.cleanup", "clipper.qt.updates", "clipper.qt.app"]


@pytest.mark.parametrize("name", CORE)
def test_core_module_imports(name):
    importlib.import_module(name)


@pytest.mark.parametrize("name", UI)
def test_ui_module_imports(name):
    pytest.importorskip("PySide6.QtWidgets")
    importlib.import_module(name)


def test_main_window_builds():
    """Builds the whole window offscreen, so a broken page or a bad wiring edit fails here instead of at launch."""
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt import theme
    from clipper.qt.app import MainWindow
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    win = MainWindow()
    assert {"Progress", "Editor", "Setup", "Search", "Input", "Picking", "Look", "Layout", "Output"} <= set(win.pages)
    win.on_search("caption font")
    assert win.results.count() >= 1
    win.deleteLater()

def test_every_settings_section_is_on_a_page():
    pytest.importorskip("PySide6.QtWidgets")
    from clipper.settings import SCHEMA
    from clipper.qt.app import GROUPS
    assert sorted(s for _, sections in GROUPS.values() for s in sections) == sorted(SCHEMA)


def test_setting_rules(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    QApplication.instance() or QApplication([])
    win = ui.MainWindow()
    win.set["pick_mode"]("Smart only")
    assert not win.row_of["ollama_model"].isEnabled() and win.row_of["pick_min_score"].isHidden()
    win.set["split_enabled"](True)
    assert not win.ctl["face_track"].isEnabled()
    win.set["split_enabled"](False); win.set["face_track"](True)
    assert not win.ctl["split_enabled"].isEnabled()
    assert "split_cam" not in win.row_of
    win.set["split_cam"]("0,0,0.5,0.5")
    assert win.cfg()["split_cam"] == "0,0,0.5,0.5"
    win.deleteLater()
