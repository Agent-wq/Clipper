import pytest

from clipper.edit import (CAP_BASE, CAP_PRESETS, resolve_caption, encoder_order, fps_args, pix_fmt,
    apply_caption_edit, ass_col, ass_t, ass_text, build_caption_ass, build_overlay_ass, cap_place, caption_chunks,
    clip_words, clip_words_edited, fit_filter, hexcol, split_filter,
)


# ───────────── small helpers ─────────────
def test_hexcol_and_ass_col():
    assert hexcol("#ff00aa", "FFFFFF") == "FF00AA"
    assert hexcol("zzz", "FFFFFF") == "FFFFFF"
    assert ass_col("112233") == "&H00332211"


def test_ass_t():
    assert ass_t(0) == "0:00:00.00"
    assert ass_t(61.5) == "0:01:01.50"
    assert ass_t(3661.25) == "1:01:01.25"
    assert ass_t(-5) == "0:00:00.00"


def test_ass_text_strips_control_characters():
    assert ass_text("a {b} \\c  d") == "a b c d"


def test_clip_words_clips_to_range_and_shifts_time():
    segs = [{"start": 0, "end": 4, "text": "one two three four"}]
    assert clip_words(segs, 1, 3) == [(0.0, 1.0, "two"), (1.0, 2.0, "three")]


def test_caption_chunks():
    words = [(i, i + 0.5, w) for i, w in enumerate("a b c d e".split())]
    assert [len(c) for c in caption_chunks(words, 3, 40)] == [3, 2]
    words = [(0, 0.4, "Hi,"), (0.5, 0.9, "there"), (1.0, 1.4, "friend")]
    assert [len(c) for c in caption_chunks(words, 3, 40)] == [1, 2]  # break after the comma
    words = [(0, 0.4, "a"), (2.0, 2.4, "b")]
    assert [len(c) for c in caption_chunks(words, 3, 40)] == [1, 1]  # break on a long pause


# ───────────── ffmpeg filters ─────────────
@pytest.mark.parametrize("mode", ["blur", "crop", "bars", "squish"])
def test_fit_filter_modes(mode):
    f = fit_filter({"blur": 20, "fit": mode}, 1080, 1920)
    assert isinstance(f, str) and "1080" in f and "1920" in f


def test_fit_filter_unknown_mode_raises():
    with pytest.raises(KeyError):
        fit_filter({"blur": 20, "fit": "nope"}, 1080, 1920)


def test_split_filter_order_and_patch():
    c = {"fit": "bars", "blur": 20}
    lay = {"cam": (0, 0, 400, 300), "main": (0, 300, 1920, 780), "cam_h": 768, "top": True, "patch": None}
    top = split_filter(c, 1080, 1920, "", lay)
    assert "[cam][main]vstack" in top and "delogo" not in top
    bottom = split_filter(c, 1080, 1920, "", dict(lay, top=False))
    assert "[main][cam]vstack" in bottom
    assert "delogo=x=10:y=20:w=30:h=40" in split_filter(c, 1080, 1920, "", dict(lay, patch=(10, 20, 30, 40)))


def test_cap_place():
    c = {"cap_position": "bottom", "cap_margin": 20, "cap_size": 14}
    assert cap_place(c, 1920) == (2, 20)
    assert cap_place(dict(c, cap_position="top"), 1920) == (8, 20)
    assert cap_place(dict(c, cap_position="middle"), 1920) == (5, 20)
    lay = {"cam_h": 768, "top": False}
    align, mv = cap_place(c, 1920, lay)
    assert align == 2 and mv == pytest.approx(20 + 768 * 0.15)
    align, mv = cap_place(dict(c, cap_position="middle"), 1920, {"cam_h": 768, "top": True})
    assert align == 2 and mv == pytest.approx(1152 * 0.15 - 0.6 * 14)


# ───────────── ASS files ─────────────
CAP_CFG = {"captions": True, "cap_preset": "Highlight", "cap_size": 14, "cap_color": "", "cap_hl_color": "",
           "cap_position": "bottom", "cap_margin": 20, "cap_font": "Arial"}


def test_build_caption_ass_highlights_one_word_at_a_time():
    words = [(0.0, 0.5, "hello"), (0.5, 1.0, "world")]
    text = build_caption_ass(CAP_CFG, 1080, 1920, 10.0, words)
    assert text.startswith("[Script Info]") and text.count("Dialogue:") == 2
    assert "HELLO" in text and "WORLD" in text and "Style: Cap," in text and "Style: Box" not in text


def test_build_caption_ass_upper_off_and_nothing_to_draw():
    text = build_caption_ass(dict(CAP_CFG, cap_preset="Minimal"), 1080, 1920, 10.0, [(0.0, 0.5, "hello")])
    assert "hello" in text and "HELLO" not in text
    assert build_caption_ass(CAP_CFG, 1080, 1920, 10.0, []) is None
    assert build_caption_ass(dict(CAP_CFG, captions=False), 1080, 1920, 10.0, [(0.0, 0.5, "a")]) is None


WORDS = [(0.0, 0.4, "one"), (0.4, 0.8, "two"), (1.0, 1.4, "three"), (1.4, 1.8, "four"), (1.8, 2.2, "five")]


def test_resolve_caption():
    assert resolve_caption(CAP_CFG) == CAP_BASE
    p = resolve_caption(dict(CAP_CFG, cap_preset="Pop", cap_color="#ff0000", cap_hl_color="nonsense"))
    assert p["color"] == "FF0000" and p["hl"] == CAP_PRESETS["Pop"]["hl"]
    assert resolve_caption(dict(CAP_CFG, cap_preset="gone")) == CAP_BASE


def test_highlight_preset_keeps_the_old_look():
    text = build_caption_ass(CAP_CFG, 1080, 1920, 10.0, [(0.0, 0.5, "hello")])
    assert "Style: Cap,Arial,93,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,13,0,2,76,76,133,1" in text
    assert "{\\fscx88\\fscy88\\t(0,100,\\fscx100\\fscy100)}{\\1c&H0000D4FF&}HELLO{\\1c&H00FFFFFF&}" in text


@pytest.mark.parametrize("name", [n for n in CAP_PRESETS if n != "Classic"])
def test_every_animated_preset_draws(name):
    assert "Dialogue:" in build_caption_ass(dict(CAP_CFG, cap_preset=name), 360, 640, 10.0, WORDS)


def test_preset_modes():
    ass = lambda name: build_caption_ass(dict(CAP_CFG, cap_preset=name), 1080, 1920, 10.0, WORDS)
    assert ass("Classic") is None
    assert ass("One word").count("Dialogue:") == 5 and ass("Highlight").count("Dialogue:") == 5
    assert ass("Minimal").count("Dialogue:") == 1
    sweep = ass("Sweep")
    assert sweep.count("Dialogue:") == 2 and "\\kf40}ONE" in sweep
    assert "\\fscx115" in ass("Pop") and "\\blur" in ass("Glow") and "&H66000000" in ass("Boxed")


def test_boxed_draws_one_box_behind_the_whole_line():
    text = build_caption_ass(dict(CAP_CFG, cap_preset="Boxed"), 1080, 1920, 10.0, WORDS[:2])
    boxes = [line for line in text.splitlines() if ",Box," in line and line.startswith("Dialogue: 0,")]
    assert len(boxes) == 2 and all(line.endswith(",,ONE TWO") for line in boxes)
    assert "Dialogue: 1," in text and "Style: Box," in text


def test_one_long_word_is_shrunk_to_fit():
    text = build_caption_ass(dict(CAP_CFG, cap_preset="One word"), 1080, 1920, 10.0, [(0.0, 1.0, "extraordinarily")])
    assert "{\\fs91}EXTRAORDINARILY" in text


def test_apply_caption_edit():
    words = [(0.0, 1.0, "helo"), (1.0, 2.0, "world"), (2.0, 3.0, "again")]
    assert apply_caption_edit(words, "hello world again") == [(0.0, 1.0, "hello"), (1.0, 2.0, "world"), (2.0, 3.0, "again")]
    assert [w[2] for w in apply_caption_edit(words, "helo again")] == ["helo", "again"]        # deleted word
    out = apply_caption_edit(words, "helo big world again")                                      # inserted word
    assert [w[2] for w in out] == ["helo", "big", "world", "again"]
    assert all(w[0] < w[1] for w in out)
    assert apply_caption_edit(words, "") == []


def test_clip_words_edited():
    segs = [{"start": 0, "end": 4, "text": "one two three four"}]
    cl = {"start": 0, "end": 4}
    assert clip_words_edited(segs, cl) == clip_words(segs, 0, 4)
    cl["cap_edit"] = {"text": "one 2 three four", "start": 0, "end": 4}
    assert [w[2] for w in clip_words_edited(segs, cl)] == ["one", "2", "three", "four"]


def test_build_overlay_ass():
    item = {"text": "hi {there}", "x": 0.5, "y": 0.25, "size": 16, "color": "FF0000", "spans": [(1.0, 3.0)]}
    out = build_overlay_ass({"cap_font": "Arial"}, 1080, 1920, [item])
    assert "Dialogue: 4,0:00:01.00,0:00:03.00,Ov" in out and "\\pos(540,480)" in out and "\\1c&H000000FF&" in out and "hi there" in out
    assert build_overlay_ass({"cap_font": "Arial"}, 1080, 1920, []) is None


def test_wrap_text_balances_lines():
    from clipper.edit import wrap_text
    assert wrap_text("aaaa bbbb cccc dddd eeee", 19, len) == ["aaaa bbbb cccc", "dddd eeee"]
    assert wrap_text("aa aa aa aa", 9, len) == ["aa aa", "aa aa"]  # not three words and a leftover
    assert wrap_text("abcdefghij", 4, len) == ["abcdefghij"] and wrap_text("", 10, len) == []


@pytest.mark.parametrize("choice, usable, order", [
    ("auto", [], ["x264"]), ("auto", ["amf"], ["amf", "x264"]), ("auto", ["nvenc", "qsv"], ["nvenc", "qsv", "x264"]),
    ("qsv", ["nvenc", "qsv"], ["qsv", "x264"]), ("amf", ["nvenc"], ["x264"]), ("x264", ["nvenc"], ["x264"])])
def test_encoder_order(choice, usable, order):
    assert encoder_order(choice, usable) == order


def test_fps_and_pixel_format_arguments():
    assert fps_args({"out_fps": "source"}) == [] and fps_args({"out_fps": "60"}) == ["-r", "60"]
    assert pix_fmt(["-c:v", "h264_qsv"]) == "nv12" and pix_fmt(["-c:v", "libx264"]) == "yuv420p"
