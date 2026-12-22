import pytest

from clipper.timeline import add_cut, clean_overlays, clip_keep, cut_graph, edited_length, format_cuts, keep_from_cuts, map_span, map_time, map_words, overlay_spans, parse_cuts, restore_cuts

KEEP = [(0.0, 10.0), (15.0, 40.0)]


def test_parse_cuts():
    assert parse_cuts("") == []
    assert parse_cuts("1:20-1:25, 90-95") == [(80.0, 85.0), (90.0, 95.0)]
    assert parse_cuts("90-95, 10-12") == [(10.0, 12.0), (90.0, 95.0)]
    for bad in ("5", "a-b", "95-90", "1-2-3"):
        with pytest.raises(ValueError):
            parse_cuts(bad)


def test_format_cuts_round_trips():
    assert parse_cuts(format_cuts([(80.0, 85.5)])) == [(80.0, 85.5)]


def test_keep_from_cuts():
    assert keep_from_cuts([(110, 115), (130, 132)], 100, 140) == [(0, 10), (15, 30), (32, 40)]
    assert keep_from_cuts([], 100, 140) == [(0.0, 40.0)]
    assert keep_from_cuts([(90, 105)], 100, 140) == [(5, 40)]       # a cut over the start
    assert keep_from_cuts([(10, 20)], 100, 140) == [(0.0, 40.0)]    # a cut outside the clip
    assert keep_from_cuts([(100.1, 139)], 100, 140) == [(39, 40)]   # a tiny leftover piece is dropped
    assert keep_from_cuts([(90, 150)], 100, 140) == []              # everything removed


def test_clip_keep():
    assert clip_keep({"start": 100, "end": 140}) is None
    assert clip_keep({"start": 100, "end": 140, "cuts": [[10, 20]]}) is None
    assert clip_keep({"start": 100, "end": 140, "cuts": [[90, 150]]}) is None
    assert clip_keep({"start": 100, "end": 140, "cuts": [[110, 115]]}) == [(0, 10), (15, 40)]


def test_edited_length_and_map_time():
    assert edited_length(KEEP) == 35
    assert map_time(5, KEEP) == 5 and map_time(15, KEEP) == 10 and map_time(20, KEEP) == 15
    assert map_time(12, KEEP) is None and map_time(40, KEEP) is None


def test_map_words():
    words = [(1, 2, "a"), (11, 13, "b"), (14.8, 15.6, "c"), (38, 39.5, "d")]
    out = map_words(words, KEEP)
    assert [w[2] for w in out] == ["a", "c", "d"]  # "b" sits inside the removed part
    assert out[1][:2] == pytest.approx((10.0, 10.6))
    assert out[2][:2] == pytest.approx((33.0, 34.5))


def test_cut_graph():
    g, v, a = cut_graph(KEEP)
    assert (v, a) == ("[vc]", "[ac]")
    assert g.startswith("[0:v]split=2[vs0][vs1];[0:a:0]asplit=2[as0][as1];")
    assert "trim=start=15.000:end=40.000" in g
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vc][ac]" in g
    g, v, a = cut_graph([(2.0, 8.0)], "[vt]", audio=False)
    assert g == "[vt]trim=start=2.000:end=8.000,setpts=PTS-STARTPTS[v0];[v0]concat=n=1:v=1:a=0[vc]" and a is None

def test_add_cut_merges_overlaps():
    assert add_cut([], 5, 3) == [(3, 5)]
    assert add_cut([(3, 5), (10, 12)], 4, 11) == [(3, 12)]
    assert add_cut([(3, 5)], 5, 7) == [(3, 7)]  # touching ranges merge
    assert add_cut([(3, 5)], 8, 9) == [(3, 5), (8, 9)]

def test_restore_cuts():
    cuts = [(3, 5), (10, 12)]
    assert restore_cuts(cuts, 4, 4) == [(10, 12)]
    assert restore_cuts(cuts, 6, 9) == cuts
    assert restore_cuts(cuts, 4, 11) == []

def test_map_span():
    assert map_span(2, 12, KEEP) == [(2.0, 10.0)]
    assert map_span(8, 20, KEEP) == [(8.0, 10.0), (10.0, 15.0)]  # an overlay across a cut is split in two
    assert map_span(11, 14, KEEP) == []                           # an overlay inside a cut disappears


def test_overlay_spans():
    assert overlay_spans({"t0": 105, "t1": 112}, 100, None, 40) == [(5.0, 12.0)]
    assert overlay_spans({"t0": 108, "t1": 120}, 100, KEEP, 40) == [(8.0, 10.0), (10.0, 15.0)]


def test_clean_overlays():
    items = [{"kind": "text", "t0": 1, "t1": 4, "x": 1.7, "y": -1, "text": "  hi   there ", "size": 99, "color": "#ff0000"},
             {"kind": "text", "t0": 1, "t1": 4, "x": .5, "y": .5, "text": "  "},
             {"kind": "text", "t0": 5, "t1": 4, "x": .5, "y": .5, "text": "x"},
             {"kind": "image", "t0": 1, "t1": 2, "x": .5, "y": .5, "path": "a.png", "scale": 5},
             {"kind": "image", "t0": 1, "t1": 2, "x": .5, "y": .5},
             {"kind": "oops"}, "garbage", None]
    out = clean_overlays(items)
    assert [o["kind"] for o in out] == ["text", "image"]
    assert out[0]["text"] == "hi there" and out[0]["x"] == 1.0 and out[0]["y"] == 0.0 and out[0]["size"] == 40 and out[0]["color"] == "FF0000"
    assert out[1]["scale"] == 1.0
    assert clean_overlays(None) == []


def test_clip_and_source_time_round_trip():
    from clipper.timeline import cuts_to_clip, cuts_to_source, overlays_to_clip, overlays_to_source
    cuts = [(100.1, 101.3), (90.0, 95.0)]
    assert cuts_to_clip(cuts, 100.0)[1] == (-10.0, -5.0)
    assert cuts_to_source(cuts_to_clip(cuts, 100.0), 100.0) == cuts
    ov = [{"t0": 100.7, "t1": 103.9}]
    assert overlays_to_source(overlays_to_clip(ov, 33.33), 33.33) == ov and ov[0]["t0"] == 100.7
