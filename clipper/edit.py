# ───────────────────────────── auto-edit helpers (pure functions, no UI) ─────────────────────────────
import math, re
from difflib import SequenceMatcher
from clipper.sysutil import DEFAULT_FONT

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"

# caption styles: a preset only lists what differs from CAP_BASE. outline and shadow are in 288 px canvas units
CAP_BASE = dict(mode="highlight", upper=True, bold=True, color="FFFFFF", hl="FFD400", ocol="000000",
                outline=2.0, shadow=0.0, box=None, glow=False, words=3, scale=1.0, pop=True)
CAP_PRESETS = {
    "Classic": dict(mode="plain", upper=False, pop=False),  # ordinary subtitles via the SRT path
    "Highlight": dict(),
    "Impact": dict(outline=3.5, shadow=1.0, hl="FFE600", scale=1.15),
    "One word": dict(mode="word", words=1, scale=1.4, outline=3.0),
    "Pop": dict(mode="pop", hl="39FF14", scale=1.1),
    "Sweep": dict(mode="sweep", hl="FF3B6B"),
    "Boxed": dict(box="000000", outline=1.5, hl="FFD400", pop=False),
    "Minimal": dict(mode="block", upper=False, bold=False, outline=1.0, words=5, pop=False),
    "Glow": dict(glow=True, ocol="FF6A3D", hl="FFE08A"),
}

def words_ok(seg):
    """True when a cached segment carries usable Whisper word timestamps."""
    ws = seg.get("words")
    return isinstance(ws, list) and all(
        isinstance(w, dict) and isinstance(w.get("word"), str)
        and math.isfinite(float(w["start"])) and math.isfinite(float(w["end"])) for w in ws)

def hexcol(s, default):
    h = str(s).lstrip("#").upper()
    return h if re.fullmatch(r"[0-9A-F]{6}", h) else default

def ass_col(h):  # RRGGBB -> ASS &H00BBGGRR
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}"

HW_ENCODERS = ("nvenc", "amf", "qsv")  # NVIDIA, AMD, Intel, in the order "auto" prefers them
ENCODER_NAMES = {"nvenc": "NVENC", "amf": "AMF", "qsv": "QuickSync", "x264": "CPU"}

def encoder_order(choice, usable):
    """Encoders to try for one render. usable: the hardware encoders that passed a test, in preference order. x264 is always the last resort."""
    if choice == "auto": return [*usable, "x264"]
    return [choice, "x264"] if choice != "x264" and choice in usable else ["x264"]

def pix_fmt(codec):
    """4:2:0 in the layout the encoder takes: QuickSync only accepts nv12."""
    return "nv12" if "h264_qsv" in codec else "yuv420p"

def fps_args(c):
    return [] if c["out_fps"] == "source" else ["-r", str(c["out_fps"])]

def resolve_caption(c):
    """The preset's fields with the user's color overrides applied. An unknown preset name falls back to Highlight."""
    p = dict(CAP_BASE, **CAP_PRESETS.get(c["cap_preset"], CAP_PRESETS["Highlight"]))
    if c["cap_color"]: p["color"] = hexcol(c["cap_color"], p["color"])
    if c["cap_hl_color"]: p["hl"] = hexcol(c["cap_hl_color"], p["hl"])
    return p

def ass_t(t):
    cs = max(0, int(round(float(t) * 100)))
    h, rem = divmod(cs, 360000); m, rem = divmod(rem, 6000)
    return f"{h}:{m:02}:{rem // 100:02}.{rem % 100:02}"

def ass_text(s):
    return re.sub(r"\s+", " ", re.sub(r"[{}\\]", "", str(s))).strip()

def clip_words(segs, a, b):
    """Words of the clip as (start, end, text) in clip time. Uses Whisper word timestamps when present,
    otherwise spreads each segment's words evenly over the segment."""
    out = []
    for s in segs:
        if s["end"] <= a or s["start"] >= b: continue
        if s.get("words"):
            items = [(float(w["start"]), float(w["end"]), str(w["word"]).strip()) for w in s["words"] if str(w.get("word", "")).strip()]
        else:
            toks = s["text"].split()
            step = max(s["end"] - s["start"], 0.01) / max(len(toks), 1)
            items = [(s["start"] + i * step, s["start"] + (i + 1) * step, t) for i, t in enumerate(toks)]
        for st, en, tx in items:
            if en <= a or st >= b: continue
            s0 = max(0.0, st - a)
            out.append((s0, max(s0, min(b, en) - a), tx))
    return sorted(out)

def apply_caption_edit(words, text):
    """Replace a clip's words with edited text. Words that stayed keep their timing; changed or added words
    share the time of the words they replace (or the gap they sit in)."""
    new = str(text).split()
    if not new or not words: return []
    norm = lambda s: re.sub(r"[^\w']", "", s.lower())
    sm = SequenceMatcher(None, [norm(w[2]) for w in words], [norm(x) for x in new], autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete": continue
        if tag == "equal":
            out += [(words[i1 + k][0], words[i1 + k][1], new[j1 + k]) for k in range(i2 - i1)]
            continue
        n = j2 - j1
        if tag == "replace": t0, t1 = words[i1][0], words[i2 - 1][1]
        else:
            t0 = words[i1 - 1][1] if i1 > 0 else words[0][0]
            t1 = words[i1][0] if i1 < len(words) else words[-1][1]
        t1 = max(t1, t0 + 0.1 * n)
        step = (t1 - t0) / n
        out += [(t0 + k * step, t0 + (k + 1) * step, new[j1 + k]) for k in range(n)]
    return sorted(out)

def clip_words_edited(segs, cl):
    """Words of a clip in clip time, with the caption fixes made in the Review window applied."""
    a, b = cl["start"], cl["end"]
    plain = clip_words(segs, a, b)
    ed = cl.get("cap_edit")
    if not ed: return plain
    try: ea, eb, text = float(ed["start"]), float(ed["end"]), str(ed["text"])
    except (KeyError, TypeError, ValueError): return plain
    base = clip_words(segs, ea, eb)
    if not base: return plain
    out, n = [], b - a
    for s, e, t in apply_caption_edit(base, text):
        s, e = s + ea - a, e + ea - a
        if e <= 0 or s >= n: continue
        s = max(0.0, s)
        out.append((s, max(s, min(n, e)), t))
    out += [w for w in plain if not ea <= a + (w[0] + w[1]) / 2 <= eb]  # parts of the clip outside the edited range stay as transcribed
    return sorted(out)

def caption_chunks(words, max_words, max_chars):
    """Group words into short caption lines: break on length, pauses and punctuation."""
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or sum(len(x[2]) + 1 for x in cur) + len(w[2]) > max_chars
                    or w[0] - cur[-1][1] > 0.7 or re.search(r"[.!?,;:…]$", cur[-1][2])):
            chunks.append(cur); cur = []
        cur.append(w)
    if cur: chunks.append(cur)
    return chunks

def _num(v, lo, hi):
    try: x = float(v)
    except (TypeError, ValueError): return None
    return x if math.isfinite(x) and lo <= x <= hi else None

def _karaoke(ch, start):
    """Sweep text: each word fills over its own duration; silence between words is a plain k pause."""
    out, pos = "", 0
    for j, (a, b, t) in enumerate(ch):
        s, e = max(pos, round((a - start) * 100)), round((b - start) * 100)
        if s > pos: out += "{\\k%d}" % (s - pos)
        if j: out += " "
        out += "{\\kf%d}%s" % (max(0, e - s), ass_text(t))
        pos = max(s, e)
    return out

def build_caption_ass(c, W, H, length, words, lay=None):
    """ASS subtitle file with the animated captions of the chosen preset. Drawn by libass in the same ffmpeg pass.
    Returns None when there is nothing to draw."""
    if not (c["captions"] and words): return None
    p = resolve_caption(c); mode = p["mode"]
    if mode == "plain": return None
    k = H / 288.0  # caption sizes are expressed on a 288 px tall canvas, like the plain captions
    fs, outline, shadow = max(8, round(c["cap_size"] * k * p["scale"])), round(p["outline"] * k), round(p["shadow"] * k)
    base, hl, upper = p["color"], p["hl"], p["upper"]
    align, mvu = cap_place(dict(c, cap_size=c["cap_size"] * p["scale"]), H, lay); mv = round(mvu * k)
    font = re.sub(r"[,\r\n]", " ", str(c["cap_font"])).strip() or DEFAULT_FONT
    side, ev = round(W * 0.07), []
    ws = [(a, b, t.upper() if upper else t) for a, b, t in words]
    wide = 0.68 if upper else 0.6  # rough width of a letter as a share of the font size
    maxc = max(8, min(30, int(W * 0.84 / (fs * wide))))
    if mode == "block": maxc = min(42, maxc * 2)  # a block may take two lines
    glow = "{\\blur%g}" % round(0.6 * k, 1) if p["glow"] else ""
    scale_in = "{\\fscx88\\fscy88\\t(0,100,\\fscx100\\fscy100)}"
    bounce = "\\t(0,90,\\fscx115\\fscy115)\\t(90,180,\\fscx100\\fscy100)"
    on, off = "\\1c" + ass_col(hl) + "&", "\\1c" + ass_col(base) + "&"
    if mode == "pop": on, off = on + bounce, off + "\\fscx100\\fscy100"
    def add(s, e, text):
        if p["box"]:  # one box behind the whole line: a box per word would overlap its neighbours and leave dark seams
            ev.append("Dialogue: 0,%s,%s,Box,,0,0,0,,%s" % (ass_t(s), ass_t(e), re.sub(r"\{[^}]*\}", "", text)))
        ev.append("Dialogue: %d,%s,%s,Cap,,0,0,0,,%s%s" % (bool(p["box"]), ass_t(s), ass_t(e), glow, text))
    chunks, cur = caption_chunks(ws, p["words"], maxc), 0.0
    for ci, ch in enumerate(chunks):
        nxt = chunks[ci + 1][0][0] if ci + 1 < len(chunks) else length
        t_end, start = min(ch[-1][1] + 0.25, nxt, length), max(ch[0][0], cur)
        if t_end - start < 0.03: continue
        plain = " ".join(ass_text(w[2]) for w in ch)
        if mode in ("word", "block", "sweep"):  # one event for the whole chunk
            if mode == "sweep": text = _karaoke(ch, start)
            else:  # one word can't wrap, so a long one is shrunk to fit
                fit = int(W * 0.86 / (max(len(plain), 1) * wide))
                text = ("{\\fs%d}" % max(8, fit) if mode == "word" and fit < fs else "") + plain
            add(start, t_end, text); cur = t_end
            continue
        for i in range(len(ch)):
            s = start if i == 0 else max(ch[i][0], cur)
            e = t_end if i + 1 == len(ch) else min(max(ch[i + 1][0], s), t_end)
            if e - s < 0.02: continue
            txt = " ".join("{" + on + "}" + ass_text(w[2]) + "{" + off + "}" if j == i else ass_text(w[2]) for j, w in enumerate(ch))
            add(s, e, (scale_in if i == 0 and mode == "highlight" and p["pop"] else "") + txt)
            cur = e
    if not ev: return None
    # sweep: libass fills from the secondary colour (not yet spoken) to the primary one
    primary, secondary = (ass_col(hl), ass_col(base)) if mode == "sweep" else (ass_col(base), "&H000000FF")
    style = ("Style: %s,%s,%d,%s,%s,%s,%s,%d,0,0,0,100,100,0,0,%d,%d,%d,%d,%d,%d,%d,1\n")
    bold, place = -1 if p["bold"] else 0, (align, side, side, mv)
    styles = style % ("Cap", font, fs, primary, secondary, ass_col(p["ocol"]), "&H64000000", bold, 1, 0 if p["box"] else outline, shadow, *place)
    if p["box"]:  # invisible letters, so only the box shows; outline is its padding
        col = "&H66" + ass_col(p["box"])[4:]
        styles += style % ("Box", font, fs, "&HFF000000", "&HFF000000", col, col, bold, 3, max(1, outline), 0, *place)
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "%s\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, styles))
    return head + "\n".join(ev) + "\n"

def wrap_text(text, max_width, width_of):
    """Lines the way libass wraps with WrapStyle 0: fill each line, then move words down while that evens out two neighbouring lines.
    width_of(string) measures a line. A single word wider than max_width keeps a line to itself."""
    lines = []
    for w in str(text).split():
        if lines and width_of(" ".join(lines[-1] + [w])) <= max_width: lines[-1].append(w)
        else: lines.append([w])
    uneven = lambda a, b: abs(width_of(" ".join(a)) - width_of(" ".join(b)))
    moved = True
    while moved:
        moved = False
        for i in range(len(lines) - 1):
            a, b = lines[i], lines[i + 1]
            if len(a) > 1 and uneven(a[:-1], a[-1:] + b) < uneven(a, b):
                lines[i], lines[i + 1], moved = a[:-1], a[-1:] + b, True
    return [" ".join(x) for x in lines]

def build_overlay_ass(c, W, H, items):
    """ASS file with the text overlays. items: dicts with text, x, y, size, color and spans (start, end pairs in finished-clip time). None when empty."""
    k = H / 288.0
    font = re.sub(r"[,\r\n]", " ", str(c["cap_font"])).strip() or DEFAULT_FONT
    side, ev = round(W * 0.07), []
    for it in items:
        fs, col = max(8, round(it["size"] * k)), ass_col(hexcol(it["color"], "FFFFFF"))
        for s, e in it["spans"]:
            fx = "\\an5\\pos(%d,%d)\\fs%d\\1c%s&\\fad(90,120)" % (round(W * it["x"]), round(H * it["y"]), fs, col)
            ev.append("Dialogue: 4,%s,%s,Ov,,0,0,0,,{%s}%s" % (ass_t(s), ass_t(e), fx, ass_text(it["text"])))
    if not ev: return None
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Ov,%s,%d,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,%d,0,5,%d,%d,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, font, round(24 * k), max(1, round(2 * k)), side, side))
    return head + "\n".join(ev) + "\n"

def fit_filter(c, W, H):
    b = c["blur"]
    return {
        "blur": f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur={b}:5[bg];"
                f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1",
        "crop": f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1",
        "bars": f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
        "squish": f"scale={W}:{H},setsar=1",
    }[c["fit"]]

def split_filter(c, W, H, pre, lay):
    """Face cam enlarged in its own panel, main content (with the usual fit mode and zoom) in the other.
    Any space left beside the cam is filled with a blurred copy of the content instead of black bars."""
    cx, cy, cw, ch = lay["cam"]; mx, my, mw, mh = lay["main"]; cam_h = lay["cam_h"]
    px, py, pw, ph = lay.get("patch") or (0, 0, 0, 0)  # area of the content that still shows the cam: painted over
    fix = f"delogo=x={px}:y={py}:w={pw}:h={ph}," if lay.get("patch") else ""
    content = f"crop={mw}:{mh}:{mx}:{my}," + fix
    # The whole user-selected face-cam rectangle is kept (scaled to fit, never cropped).
    cam_fg = f"crop={cw}:{ch}:{cx}:{cy},scale={W}:{cam_h}:force_original_aspect_ratio=decrease"
    cam_bg = content + f"scale={W}:{cam_h}:force_original_aspect_ratio=increase,crop={W}:{cam_h},boxblur={c['blur']}:5"
    main = content + (pre + "," if pre else "") + fit_filter(c, W, H - cam_h)
    stack = "[cam][main]vstack" if lay["top"] else "[main][cam]vstack"
    return (f"split=3[sc][sm][sb];[sc]{cam_fg}[fg];[sb]{cam_bg}[bg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[cam];[sm]{main}[main];{stack},setsar=1")

# force_style (plain subtitles) takes the old SSA numbers, unlike ASS files: there 5 is top left, not middle center
SSA_ALIGN = {2: 2, 5: 10, 8: 6}

def cap_place(c, H, lay=None):
    """(ASS alignment, margin in 288 px units) for captions. In split mode 'bottom' stays on the content panel
    (never over the face cam) and 'middle' sits on the seam between the two panels."""
    pos = c["cap_position"]; align, mv = {"bottom": 2, "middle": 5, "top": 8}[pos], c["cap_margin"]
    if lay:
        k = 288.0 / H; seam = lay["cam_h"] if lay["top"] else H - lay["cam_h"]
        if pos == "bottom" and not lay["top"]: mv += lay["cam_h"] * k
        elif pos == "middle": align, mv = 2, max(0.0, (H - seam) * k - 0.6 * c["cap_size"])
    return align, mv

