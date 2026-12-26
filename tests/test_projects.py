import json
import os
import subprocess
import threading

import pytest

from clipper import project as pr
from clipper.pipeline import Cancelled, Pipeline
from clipper.settings import SCHEMA, cast
from clipper.sysutil import which

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def defaults(**changes):
    cfg = {k: cast(t, d, d) for rows in SCHEMA.values() for k, _, t, d, *_ in rows}
    cfg.update(changes)
    return cfg


def make(folder, **fields):
    base = dict(source="https://x.test/v", settings={}, segs=[], clips=[{"start": 0.0, "end": 5.0}], title="t")
    base.update(fields)
    return pr.new_project(folder, "0123456789", **base)


def test_save_load_list_delete(tmp_path):
    first, second = make(tmp_path), None
    pr.save_project(tmp_path, first)
    second = make(tmp_path, title="second")
    assert second["id"] != first["id"]
    pr.save_project(tmp_path, second)
    assert [p["title"] for p in pr.list_projects(tmp_path)] == ["second", "t"]
    pr.delete_project(tmp_path, first["id"])
    assert len(pr.list_projects(tmp_path)) == 1 and not list(tmp_path.glob("*.tmp"))


def test_damaged_and_newer_files_are_refused(tmp_path):
    bad = tmp_path / "x.json"
    for text in ("{", "[]", json.dumps({"schema": 99}), json.dumps({"schema": 1})):
        bad.write_text(text)
        with pytest.raises(ValueError):
            pr.load_project(bad)
    assert pr.list_projects(tmp_path) == []


def test_reopened_settings_keep_the_look_but_not_the_folder():
    now = defaults(output_dir="/new", cap_size=14, review=False)
    out = pr.project_settings(defaults(output_dir="/old", cap_size=30), now)
    assert out["cap_size"] == 30 and out["output_dir"] == "/new" and out["review"] is True


def test_only_the_newest_logs_are_kept(tmp_path):
    for n in range(15):
        (tmp_path / f"job-20260101-{n:06d}.log").write_text("x")
    path = pr.new_log(tmp_path)
    path.write_text("y")
    assert len(list(tmp_path.glob("job-*.log"))) == 10


def test_a_reopened_job_keeps_every_edit_and_renders_it(tmp_path, monkeypatch):
    if not which("ffmpeg") or not Pipeline.has_filter("ass"):
        pytest.skip("needs ffmpeg with captions")
    video = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=12", "-f", "lavfi", "-i",
                    "sine=d=12", "-shortest", str(video)], check=True)
    words = [{"start": 1.0, "end": 2.0, "word": "hello"}]
    segs = [{"start": 1.0, "end": 2.0, "text": "hello", "words": words}]
    monkeypatch.setattr(Pipeline, "audio", lambda self, v: str(tmp_path / "none.wav"))
    monkeypatch.setattr(Pipeline, "transcribe", lambda self, a, total: segs)
    monkeypatch.setattr(Pipeline, "pick", lambda self, s, total: [{"start": 1.0, "end": 6.0, "title": "one", "description": "", "use": True}])
    monkeypatch.setattr(Pipeline, "draft", lambda self, *a: {})
    folder = tmp_path / "projects"
    cfg = defaults(output_dir=str(tmp_path / "out"), review=True, wm_enabled=False, split_enabled=False)

    def review(edit):
        def emit(kind, *a):
            if kind != "review":
                return
            clips, _, holder = a
            holder["res"] = edit(clips, holder)
            holder["ev"].set()
        return emit

    def edit_then_close(clips, holder):
        clips[0].update(title="edited", cuts=[[2.0, 3.0]])
        holder["autosave"](clips)
        return None  # the window was closed

    with pytest.raises(Cancelled):
        Pipeline(cfg, str(video), review(edit_then_close), threading.Event(), folder).go()
    saved = pr.list_projects(folder)[0]
    assert saved["clips"][0]["title"] == "edited" and saved["segs"] == segs

    def no_work(*a):
        raise AssertionError("a saved project is not transcribed or picked again")

    monkeypatch.setattr(Pipeline, "transcribe", no_work)
    monkeypatch.setattr(Pipeline, "pick", no_work)
    seen = []

    def accept(clips, holder):
        seen.append(clips[0])
        return clips

    pipe = Pipeline(pr.project_settings(saved["settings"], cfg), saved["source"], review(accept), threading.Event(), folder, saved)
    out, files = pipe.go()
    assert seen[0]["cuts"] == [[2.0, 3.0]] and seen[0]["title"] == "edited"
    assert abs(pipe.duration(files[0]["path"]) - 4.0) < 0.3
    assert pr.list_projects(folder)[0]["outputs"] == [str(files[0]["path"])]


def test_library_lists_and_opens(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from clipper.qt import app as ui
    monkeypatch.setattr(ui, "SETTINGS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(ui.MainWindow, "setup_check", lambda self: None)
    QApplication.instance() or QApplication([])
    pr.save_project(tmp_path / "projects", make(tmp_path / "projects", title="My talk", is_url=True, settings=defaults()))
    win = ui.MainWindow()
    jobs = []
    monkeypatch.setattr(win, "run_job", lambda cfg, src, project=None: jobs.append((cfg, src, project)))
    win.show_page("Library")
    assert win.library_list.count() == 1 and "My talk" in win.library_list.item(0).text()
    win.library_list.setCurrentRow(0)
    win.library_open()
    assert jobs[0][1] == "https://x.test/v" and jobs[0][2]["title"] == "My talk"
    win.deleteLater()
