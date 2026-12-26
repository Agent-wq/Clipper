"""Finding filler words and long pauses in a clip, and turning the chosen ones into cuts. No UI code.
Words are (start, end, text) in clip time."""
import json, re, unicodedata
from pathlib import Path
from clipper.timeline import add_cut, keep_from_cuts, subtract_cut, trim_cuts, word_removed, words_range

SURE = "um, uh, er, erm, uhm, hmm, mm, उम्म, अम्म, अं, उह"
MAYBE = "like, so, well, actually, basically, literally, you know, i mean, matlab, toh, yaani, accha, haan, bas, मतलब, तो, यानी, अच्छा"
MIN_PAUSE = 0.8   # seconds of silence before it counts as a long pause
KEEP_GAP = 0.15   # left on each side of a removed pause, so speech doesn't run together
LOUD = 0.12       # waveform level above which a gap between words is not silent


def normal(word):
    """Lower case, no punctuation, drawn-out letters shortened: "Ummm," -> "um". Keeps Hindi vowel signs."""
    kept = "".join(c for c in str(word).lower() if unicodedata.category(c)[0] in "LMN" or c in "' ")
    return re.sub(r"([a-z])\1+", r"\1", " ".join(kept.split()))


def phrases(text):
    """'um, you know' -> [['um'], ['you', 'know']]."""
    return [p.split() for p in (normal(x) for x in re.split(r"[,;\n]+", str(text))) if p]


def _loud(wave, rate, a, b):
    """True when a good part of a..b has sound in it."""
    part = wave[int(a * rate):int(b * rate)]
    return bool(part) and sum(p > LOUD for p in part) > len(part) * 0.3


def find(words, cuts, trim_in, trim_out, sure=SURE, maybe=MAYBE, min_pause=MIN_PAUSE, wave=(), rate=50):
    """What could be removed, in time order: dicts with a, b, label and ticked. Already removed parts are left out."""
    keep = keep_from_cuts(trim_cuts(cuts, trim_in, trim_out, trim_out), 0.0, trim_out)
    said = [w for w in words if not word_removed(w, keep)]
    norm = [normal(w[2]) for w in said]
    out, used = [], set()
    for listed, ticked in ((phrases(sure), True), (phrases(maybe), False)):
        for phrase in sorted(listed, key=len, reverse=True):
            n = len(phrase)
            for i in range(len(said) - n + 1):
                if norm[i:i + n] != phrase or used & set(range(i, i + n)): continue
                used |= set(range(i, i + n))
                out.append(dict(a=said[i][0], b=said[i + n - 1][1], ticked=ticked,
                                label="Filler: " + " ".join(w[2] for w in said[i:i + n])))
    # gaps between all the words, also removed ones, so a cut word's place isn't reported as a pause
    edges = [(trim_in, trim_in)] + [(w[0], w[1]) for w in words if trim_in < w[1] and w[0] < trim_out] + [(trim_out, trim_out)]
    reach = edges[0][1]
    for start, end in edges[1:]:
        gap = start - reach
        if gap >= min_pause:
            a, b = reach + KEEP_GAP, start - KEEP_GAP
            already = any(x <= a + 0.05 and y >= b - 0.05 for x, y in cuts)
            if b - a > 0.1 and not already:
                if _loud(wave, rate, a, b):  # often an "um" the transcript left out, but it can be laughter or music
                    out.append(dict(a=a, b=b, ticked=False, label=f"Sound with no words, {gap:.1f} s (listen first)"))
                else:
                    out.append(dict(a=a, b=b, ticked=True, label=f"Pause, {gap:.1f} s"))
        reach = max(reach, end)
    return sorted(out, key=lambda item: item["a"])


def apply(cuts, items, words, trim_in, trim_out):
    """The cuts with the chosen items added. A word that stays is never cut into, and never left in a piece so short
    that the render would drop it."""
    new = []
    for item in items: new = add_cut(new, item["a"], item["b"])
    before = keep_from_cuts(trim_cuts(cuts, trim_in, trim_out, trim_out), 0.0, trim_out)
    staying = [w for w in words if not word_removed(w, before)
               and not any(x["a"] - 1e-6 <= (w[0] + w[1]) / 2 <= x["b"] + 1e-6 for x in items)]
    for i, w in enumerate(words):
        if w not in staying: continue
        new = subtract_cut(new, w[0], w[1])  # never cut into a word that stays
        total = list(cuts)
        for a, b in new: total = add_cut(total, a, b)
        if word_removed(w, keep_from_cuts(trim_cuts(total, trim_in, trim_out, trim_out), 0.0, trim_out)):
            new = subtract_cut(new, *words_range(words, i, i))
    out = list(cuts)
    for a, b in new:
        if b - a > 0.02: out = add_cut(out, a, b)
    return out


def load_prefs(path):
    """The filler lists and pause length the person last used."""
    out = dict(sure=SURE, maybe=MAYBE, min_pause=MIN_PAUSE)
    try: data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError): return out
    if isinstance(data, dict):
        out.update({k: v for k, v in data.items() if k in ("sure", "maybe") and isinstance(v, str)})
        if isinstance(data.get("min_pause"), (int, float)): out["min_pause"] = min(max(float(data["min_pause"]), 0.3), 5.0)
    return out


def save_prefs(path, prefs):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(prefs, indent=1, ensure_ascii=False), encoding="utf-8")
