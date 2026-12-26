import shutil, subprocess, threading

import pytest

from clipper.pipeline import DRAFT_KEYS, Cancelled, Pipeline
from clipper.settings import SCHEMA

DEFAULTS = {o[0]: o[3] for items in SCHEMA.values() for o in items}
SEGS = [{"start": 0.0, "end": 6.0, "text": "hello there world"}]


def make(**over):
    return Pipeline(dict(DEFAULTS, **over), "src", lambda *a: None, threading.Event())


def test_draft_keys_cover_captions_and_watermark():
    assert set(DRAFT_KEYS) <= set(DEFAULTS)
    assert {k for k in DEFAULTS if k.startswith(("cap_", "wm_"))} <= set(DRAFT_KEYS)


def test_draft_path_changes_only_when_the_picture_does(tmp_path):
    cl = {"start": 0.0, "end": 5.0}
    base = make().draft_path(SEGS, cl, tmp_path)
    assert make(loudnorm=True).draft_path(SEGS, dict(cl, cuts=[[1, 2]]), tmp_path) == base
    for other in (make(cap_size=20), make(fit="crop")):
        assert other.draft_path(SEGS, cl, tmp_path) != base
    assert make().draft_path(SEGS, dict(cl, end=4.0), tmp_path) != base
    edited = dict(cl, cap_edit={"text": "hi there world", "start": 0.0, "end": 5.0})
    assert make().draft_path(SEGS, edited, tmp_path) != base


@pytest.mark.skipif(not shutil.which("ffmpeg") or not Pipeline.has_filter("ass"), reason="needs ffmpeg with libass")
@pytest.mark.parametrize("over", [{}, {"cap_preset": "Classic"}, {"split_enabled": True, "blur": 60}])
def test_real_draft_is_rendered_once_and_is_small(tmp_path, over):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=4", "-f", "lavfi", "-i", "sine=d=4",
                    "-shortest", str(video)], check=True)
    pipe = make(**over)
    pipe.wm_text, pipe.regions = "@me", ((0, 0, 0.3, 0.3), (0, 0, 1, 1))
    clips = [{"start": 0.0, "end": 3.0}]
    path = pipe.draft(clips, SEGS, video, tmp_path)[0]
    assert Pipeline.dims(path) == (360, 640)
    pipe.run = lambda *a, **k: pytest.fail("an unchanged draft must be reused")
    assert pipe.draft_one(clips[0], SEGS, video, tmp_path) == path
    assert [p.suffix for p in (tmp_path / "drafts").iterdir()] == [".mp4"]


def test_cancel_stops_the_draft_step(tmp_path):
    pipe = make()
    pipe.cancel.set()
    with pytest.raises(Cancelled):
        pipe.draft([{"start": 0.0, "end": 3.0}], SEGS, "v.mp4", tmp_path)


def test_review_window_can_redraft(tmp_path):
    pipe, got = make(), []
    pipe.work = tmp_path
    pipe.draft_one = lambda cl, segs, video, work: got.append(work) or "d.mp4"
    def emit(kind, *a):
        if kind != "review": return
        clips, _, holder = a
        assert holder["draft_one"](clips[0]) == "d.mp4"
        holder["res"] = clips
        holder["ev"].set()
    pipe.emit = emit
    pipe.ask_review([{"start": 0.0, "end": 3.0, "use": True}], "v.mp4", 6.0, SEGS)
    assert got == [tmp_path]


def test_final_render_reuses_the_face_tracking_found_for_the_draft(tmp_path):
    pipe, calls = make(face_track=True), []
    pipe.face_lead = lambda *a: calls.append(a) or ("crop=10:10:0:0", (10, 10))
    shot = {"layout": None, "sd": (640, 360), "full": (1080, 1920)}
    assert pipe.clip_lead(shot, "v.mp4", 1.0, 5.0) == pipe.clip_lead(shot, "v.mp4", 1.0, 5.0) == "crop=10:10:0:0"
    assert len(calls) == 1


def test_hardware_encoders_are_tested_once_and_broken_ones_reported(monkeypatch):
    monkeypatch.setattr("clipper.stages.render.sh", lambda *a, **k: (0, " V h264_nvenc\n V h264_amf\n V h264_qsv\n"))
    log, ran = [], []
    pipe = Pipeline(dict(DEFAULTS), "src", lambda kind, *a: kind == "log" and log.append(a[0]), threading.Event())
    pipe.run = lambda cmd, **k: ran.append(cmd) or (0 if "h264_amf" in cmd else 1, [])
    order, codecs = pipe.encoders()
    assert order == ["amf", "x264"] and set(codecs) == {"nvenc", "amf", "qsv", "x264"}
    assert pipe.encoders()[0] == order and len(ran) == 3
    assert log == ["GPU encoders that don't work on this computer: NVENC, QuickSync."]
