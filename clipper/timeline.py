# ───────────────────────────── cuts: removing parts of a clip (pure functions, no UI) ─────────────────────────────
import math, re
from array import array
from clipper.settings import fmt_clip_t, parse_t

MIN_PIECE = 0.3  # a kept piece shorter than this many seconds is dropped


def parse_cuts(text):
    """'1:20-1:25, 90-95' -> [(80.0, 85.0), (90.0, 95.0)] in source seconds. Raises ValueError with a readable message."""
    out = []
    for part in re.split(r"[,;\n]+", str(text or "")):
        part = part.strip()
        if not part: continue
        bits = re.split(r"\s*[-–—]\s*", part)
        if len(bits) != 2: raise ValueError(f"'{part}' is not a range. Use start-end, for example 1:20-1:25.")
        a, b = parse_t(bits[0]), parse_t(bits[1])
        if not (math.isfinite(a) and math.isfinite(b)): raise ValueError(f"'{part}' has an invalid time.")
        if b <= a: raise ValueError(f"'{part}': the end must come after the start.")
        out.append((a, b))
    return sorted(out)

def add_cut(cuts, a, b):
    """The cuts plus the range (a, b), with overlapping or touching ranges merged."""
    out = []
    for s, e in sorted([tuple(c) for c in cuts] + [(min(a, b), max(a, b))]):
        if out and s <= out[-1][1]: out[-1] = (out[-1][0], max(out[-1][1], e))
        else: out.append((s, e))
    return out


def restore_cuts(cuts, a, b):
    """The cuts without those that touch the range a to b (a == b means one point in time)."""
    return [c for c in cuts if not (c[0] <= b and c[1] >= a)]

def format_cuts(cuts):
    return ", ".join(f"{fmt_clip_t(a)}-{fmt_clip_t(b)}" for a, b in cuts)


def keep_from_cuts(cuts, start, end, min_piece=MIN_PIECE):
    """The parts of the clip that stay, as (from, to) in clip time (0 = the clip's first second).
    cuts are removed ranges in source seconds. Returns [] when nothing is left."""
    length = end - start
    removed = sorted((max(0.0, a - start), min(length, b - start)) for a, b in cuts if b > start and a < end)
    keep, pos = [], 0.0
    for a, b in removed:
        if a - pos >= min_piece: keep.append((pos, a))
        pos = max(pos, b)
    if length - pos >= min_piece: keep.append((pos, length))
    return keep


# clip time (0 = the clip's first second, what the editor shows) <-> source seconds (what clip dicts store).
# Nothing is clamped, so an edit that lies outside a shortened clip survives until the clip is made longer again.
def to_clip_time(t, start): return round(t - start, 6)
def to_source_time(t, start): return round(t + start, 6)
def cuts_to_clip(cuts, start): return [(to_clip_time(a, start), to_clip_time(b, start)) for a, b in cuts]
def cuts_to_source(cuts, start): return [(to_source_time(a, start), to_source_time(b, start)) for a, b in cuts]
def overlays_to_clip(items, start): return [dict(o, t0=to_clip_time(o["t0"], start), t1=to_clip_time(o["t1"], start)) for o in items]
def overlays_to_source(items, start): return [dict(o, t0=to_source_time(o["t0"], start), t1=to_source_time(o["t1"], start)) for o in items]


def clip_keep(cl):
    """The kept parts of a clip dict, or None when the clip has no effective cuts."""
    cuts = cl.get("cuts") or []
    if not cuts: return None
    start, end = float(cl["start"]), float(cl["end"])
    keep = keep_from_cuts(cuts, start, end)
    return keep if keep and (len(keep) > 1 or keep[0] != (0.0, end - start)) else None


def edited_length(keep):
    return sum(b - a for a, b in keep)


def map_time(t, keep):
    """Clip time -> time in the finished clip, or None when t lies in a removed part."""
    acc = 0.0
    for a, b in keep:
        if a <= t < b: return acc + t - a
        acc += b - a
    return None


def map_words(words, keep):
    """Words as (start, end, text) in clip time -> the same words in finished-clip time. Words inside removed parts are dropped."""
    out = []
    for s, e, tx in words:
        mid, acc = (s + e) / 2, 0.0
        for a, b in keep:
            if a <= mid < b:
                s2 = acc + max(s, a) - a
                out.append((s2, max(s2, acc + min(e, b) - a), tx)); break
            acc += b - a
    return out


CUT_FADE = 0.015  # seconds of fade on each side of a join, so a cut doesn't click


def cut_graph(keep, vin="[0:v]", ain="[0:a:0]", audio=True):
    """ffmpeg filter graph that joins the kept parts. Returns (graph, video label, audio label or None)."""
    n, parts, cat = len(keep), [], ""
    if n > 1:
        parts.append(vin + "split=%d" % n + "".join("[vs%d]" % i for i in range(n)))
        if audio: parts.append(ain + "asplit=%d" % n + "".join("[as%d]" % i for i in range(n)))
    for i, (a, b) in enumerate(keep):
        parts.append("%strim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS[v%d]" % ("[vs%d]" % i if n > 1 else vin, a, b, i)); cat += "[v%d]" % i
        if audio:
            fades = ",afade=t=in:d=%.3f" % CUT_FADE if i else ""
            if i < n - 1: fades += ",afade=t=out:st=%.3f:d=%.3f" % (max(0.0, b - a - CUT_FADE), CUT_FADE)
            parts.append("%satrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS%s[a%d]" % ("[as%d]" % i if n > 1 else ain, a, b, fades, i)); cat += "[a%d]" % i
    parts.append("%sconcat=n=%d:v=1:a=%d[vc]%s" % (cat, n, 1 if audio else 0, "[ac]" if audio else ""))
    return ";".join(parts), "[vc]", "[ac]" if audio else None

def map_span(t0, t1, keep):
    """A range in clip time -> the pieces of it that survive the cuts, as (from, to) in finished-clip time."""
    out, acc = [], 0.0
    for a, b in keep:
        s, e = max(t0, a), min(t1, b)
        if e > s: out.append((acc + s - a, acc + e - a))
        acc += b - a
    return out


def overlay_spans(o, a, keep, length):
    """Where an overlay shows in the finished clip. a = the clip's start in source seconds, length = the clip's length before cuts."""
    return map_span(o["t0"] - a, o["t1"] - a, keep or [(0.0, length)])


def clean_overlays(items):
    """Overlays from a clip dict with anything unusable dropped. Times are source seconds; x and y are fractions (0-1) of the finished picture."""
    out = []
    for o in items or []:
        try:
            kind, t0, t1 = o["kind"], float(o["t0"]), float(o["t1"])
            x, y = min(max(float(o["x"]), 0.0), 1.0), min(max(float(o["y"]), 0.0), 1.0)
            if kind not in ("text", "image") or not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0: continue
            if kind == "text":
                text = re.sub(r"\s+", " ", str(o.get("text") or "")).strip()
                color = str(o.get("color") or "FFFFFF").lstrip("#").upper()
                if not text: continue
                out.append({"kind": "text", "t0": t0, "t1": t1, "x": x, "y": y, "text": text, "size": min(max(int(o.get("size", 16)), 6), 40),
                            "color": color if re.fullmatch(r"[0-9A-F]{6}", color) else "FFFFFF"})
            else:
                path = str(o.get("path") or "")
                if not path: continue
                out.append({"kind": "image", "t0": t0, "t1": t1, "x": x, "y": y, "path": path, "scale": min(max(float(o.get("scale", 0.5)), 0.05), 1.0)})
        except (KeyError, TypeError, ValueError): continue
    return out


def output_time(cuts, start, end, t):
    """Where source second t of a clip lands in the finished file, after the cuts. A removed moment maps to what follows it."""
    at, done = t - start, 0.0
    for a, b in keep_from_cuts(cuts or [], start, end):
        if at <= b: return done + max(0.0, at - a)
        done += b - a
    return done


# ───────── editor: trimming, snapping, waveform ─────────
MIN_CLIP = 0.5  # trim handles can't come closer than this

def trim_cuts(cuts, trim_in, trim_out, length):
    """The cuts plus everything outside the trim handles, all in clip time: what playback and export leave out."""
    out = [tuple(c) for c in cuts]
    if trim_in > 1e-6: out = add_cut(out, 0.0, trim_in)
    if trim_out < length - 1e-6: out = add_cut(out, trim_out, length)
    return out

def snap_time(t, points, tolerance):
    """t, or the nearest of `points` when one is within `tolerance` seconds."""
    best = min(points, key=lambda p: abs(p - t), default=None)
    return best if best is not None and abs(best - t) <= tolerance else t

def segment_at(t, bounds, lo, hi):
    """The stretch between two neighbouring boundaries (splits, cut edges) that holds t, inside lo..hi."""
    a = max([lo] + [b for b in bounds if lo < b <= t])
    b = min([hi] + [b for b in bounds if t < b < hi])
    return a, b

def wave_peaks(pcm, rate, per_second=50):
    """Loudest sample in each slice of 16-bit mono audio, scaled so the loudest slice is 1.0."""
    samples = array("h")
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    step = max(1, rate // per_second)
    peaks = [max(map(abs, samples[i:i + step])) for i in range(0, len(samples), step)]
    top = max(peaks, default=0)
    return [p / top for p in peaks] if top else [0.0] * len(peaks)


# ───────── editing by transcript ─────────
def subtract_cut(cuts, a, b):
    """The cuts with exactly the range a to b put back; a cut that sticks out on either side stays there."""
    out = []
    for s, e in cuts:
        if e <= a or s >= b: out.append((s, e)); continue
        if s < a: out.append((s, a))
        if e > b: out.append((b, e))
    return out

def word_removed(word, keep):
    """True when the (start, end, text) word is not in the finished clip."""
    mid = (word[0] + word[1]) / 2
    return not any(a <= mid < b for a, b in keep)

def words_range(words, first, last):
    """The time the words first..last take up, wide enough that the piece isn't dropped when it is put back."""
    a, b = words[first][0], words[last][1]
    short = max(0.0, MIN_PIECE + 0.05 - (b - a)) / 2
    return max(0.0, a - short), b + short
