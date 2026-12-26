"""The Setup page's list of components, and installing them in order. No UI code."""
import datetime
import os
import re
import sys
from clipper.deps import DEPS, check_dep
from clipper.installers import merge_plans, plan_for, run_plan
from clipper.ollama import SUGGESTED, ollama_models, pull_ollama_model, start_ollama
from clipper.settings import PICK_AI
from pathlib import Path

# Whisper model files (downloaded by faster-whisper from Hugging Face on first use)
WHISPER_REPOS = {"tiny": "Systran/faster-whisper-tiny", "base": "Systran/faster-whisper-base", "small": "Systran/faster-whisper-small", "medium": "Systran/faster-whisper-medium",
                 "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "large-v3": "Systran/faster-whisper-large-v3"}

WHISPER_MB = {"tiny": 75, "base": 145, "small": 484, "medium": 1500, "large-v3-turbo": 1600, "large-v3": 3100}

def whisper_cached(name):
    base = Path(os.environ.get("HF_HUB_CACHE") or (Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub"))
    return bool(list((base / ("models--" + WHISPER_REPOS[name].replace("/", "--")) / "snapshots").glob("*/model.bin")))

# ───────── Setup page: one component list, ordered installs, per-item progress ─────────
# Pure logic, no UI. Components are the DEPS ids plus "whisper:<size>" and "model" (the Ollama model).
READY, MISSING, OUTDATED, OPTIONAL = "ready", "missing", "outdated", "optional"

INSTALL_ORDER = ["ffmpeg", "deno", "qt", "fw", "av", "ytdlp", "qtmm", "cuda", "cv", "yt", "ollama"]

# rough download sizes in MB, only to tell small from large
DEP_MB = {"qt": 100, "qtmm": 170, "ffmpeg": 100, "ytdlp": 15, "deno": 45, "ollama": 1000, "fw": 150, "av": 35,
          "cuda": 1000, "cv": 50, "yt": 20}

YTDLP_MAX_AGE_DAYS = 90

def size_text(mb):
    if not mb: return ""
    return f"about {mb / 1000:.1f} GB" if mb >= 1000 else f"about {mb:.0f} MB"

def ytdlp_is_old(detail, today=None):
    """yt-dlp versions are release dates. Sites change often, so an old one is likely to fail."""
    m = re.search(r"(20\d\d)\.(\d\d?)\.(\d\d?)", detail or "")
    if not m: return False
    try: released = datetime.date(*map(int, m.groups()))
    except ValueError: return False
    return ((today or datetime.date.today()) - released).days > YTDLP_MAX_AGE_DAYS

def has_model(models, name):
    names = [n for n, _ in models or []]
    return name in names or (":" not in name and name + ":latest" in names)

def component_list(rows, up, models, whisper, settings, today=None):
    """rows: check_all(); up/models: Ollama; whisper: {size: cached}; settings: the few settings that matter here.
    'needed' items are installed by "Install everything needed". The others have a tick box, ticked in 'ticked'
    when the current settings use them."""
    ai = settings.get("pick_mode") == PICK_AI
    wants = {"ollama": ai, "cv": bool(settings.get("face_track")), "yt": bool(settings.get("yt_enabled"))}
    out = []
    for r in rows:
        if r["state"] == "skip": continue
        needed = r["level"] != "optional"
        if r["state"] == "ok": status = OUTDATED if r["id"] == "ytdlp" and ytdlp_is_old(r["detail"], today) else READY
        elif r["id"] == "av" and r["state"] == "warn" and "too new" in r["detail"]: status = OUTDATED
        else: status = MISSING if needed else OPTIONAL
        detail = r["detail"]
        if r["id"] == "ollama" and status == READY and not up: detail += ", not running"
        if r["id"] == "cuda" and status != READY: detail = "recommended for your NVIDIA GPU"
        out.append(dict(id=r["id"], name=r["name"], why=r["why"], status=status, detail=detail, needed=needed,
                        ticked=wants.get(r["id"], False), size=size_text(DEP_MB.get(r["id"])), updatable=bool(r.get("updatable"))))
    size = settings.get("whisper_model") or "small"
    if size in WHISPER_REPOS:
        got = whisper.get(size, False)
        out.append(dict(id=f"whisper:{size}", name=f"Speech model ({size})", why="Whisper's model files. If left out, they download on the first job.",
                        status=READY if got else OPTIONAL, detail="downloaded" if got else "not downloaded yet",
                        needed=False, ticked=True, size=size_text(WHISPER_MB[size]), updatable=False))
    model = (settings.get("ollama_model") or "").strip()
    if model:
        got = has_model(models, model)
        detail = "downloaded" if got else ("not downloaded yet" if models is not None else "start Ollama to check")
        out.append(dict(id="model", name=f"AI model ({model})", why="The Ollama model that rates moments (chosen on the Picking page).",
                        status=READY if got else OPTIONAL, detail=detail, needed=False, ticked=ai,
                        size=size_text(SUGGESTED[model][0] * 1000) if model in SUGGESTED else "", updatable=False))
    return out

def todo_ids(items, ticked):
    """What "Install everything needed" does: required parts that are missing or outdated, plus ticked optional ones."""
    return [c["id"] for c in items if c["status"] != READY and (c["needed"] or c["id"] in ticked)]

def required_missing(rows):
    return [r["name"] for r in rows if r["level"] == "required" and (r["state"] == "missing" or (r["id"] == "av" and r["state"] == "warn"))]

def prerequisite(cid):
    return "fw" if cid.startswith("whisper:") else "ollama" if cid == "model" else None

def ordered(ids, items):
    """Add prerequisites that aren't ready, then sort into install order."""
    status = {c["id"]: c["status"] for c in items}
    want = set(ids)
    for cid in ids:
        need = prerequisite(cid)
        if need and status.get(need) != READY: want.add(need)
    rank = lambda cid: INSTALL_ORDER.index(cid) if cid in INSTALL_ORDER else len(INSTALL_ORDER) + (cid == "model")
    return sorted(want, key=rank)

def build_steps(ids, items, mgr, nvidia):
    """[(component ids, plan or None)]. System packages share one step, so Linux asks for the password once."""
    deps = {d["id"]: d for d in DEPS}
    outdated = {c["id"] for c in items if c["status"] == OUTDATED}
    ready = {c["id"] for c in items if c["status"] == READY}
    steps, sys_ids, sys_plans = [], [], []
    for cid in ordered(ids, items):
        if cid not in deps: steps.append(([cid], None)); continue
        pl = plan_for(deps[cid], mgr, nvidia, upgrade=cid in outdated or cid in ready)
        if pl["kind"] == "sys": sys_ids.append(cid); sys_plans.append(pl)
        else: steps.append(([cid], pl))
    if sys_plans: steps.insert(0, (sys_ids, merge_plans(sys_plans, mgr)[0]))
    return steps

def progress_from_line(line):
    """(fraction or None, short message) for an installer's output line, or None when it says nothing useful."""
    line = (line or "").strip()
    m = re.match(r"([\d.]+) of ([\d.]+) MB$", line)
    if m and float(m.group(2)) > 0: return min(1.0, float(m.group(1)) / float(m.group(2))), f"Downloading, {line}"
    if line.startswith(("Collecting ", "Downloading ", "Installing ", "Successfully installed", "Trying ", "Running ", "Setting up ", "Unpacking ", "Get:")):
        return None, line[:90]
    return None

def advice(lines):
    """What to do about a failed install, from its output."""
    text = "\n".join(lines[-60:]).lower()
    for keys, tip in (
        (("no space left", "not enough space", "errno 28"), "The disk is full. Free some space, then press Retry."),
        (("timed out", "getaddrinfo", "name resolution", "could not resolve", "connection", "urlopen error", "network", "ssl"), "Check your internet connection, then press Retry."),
        (("request dismissed", "not authorized", "exit code 126", "exit code 127"), "The password prompt was closed. Press Retry and enter your password."),
        (("failed retrieving", "error 404", "404 not found"), "Your package list is out of date. Update the system (for example 'sudo pacman -Syu' or 'sudo apt-get update'), then press Retry."),
        (("could not get lock", "unable to lock"), "Another installer is running. Wait for it to finish, then press Retry."),
        (("access is denied", "permission denied", "winerror 5", "winerror 32"), "A file is in use or protected. Close Clipper and other programs using it, open Clipper again and press Retry."),
        (("no matching distribution",), "There is no package for this Python version. Install Python 3.12 or 3.13, then press Retry."),
    ):
        if any(k in text for k in keys): return tip
    return "Press Retry. If it fails again, open the log below, or use Copy command and run it in a terminal."

def needs_restart(cid):
    """True when a fresh install only takes effect after Clipper is restarted."""
    return cid in ("cuda", "qtmm") or (cid == "av" and "av" in sys.modules)

def download_whisper(name):
    from faster_whisper import download_model
    download_model(name)

def run_steps(steps, report, emit, esc, holder, host, model):
    """Run build_steps() output. report(id, state, fraction, message); states: working, done, restart, failed, cancelled.
    One failure doesn't stop the rest, except what depends on it. Returns True when everything succeeded."""
    deps = {d["id"]: d for d in DEPS}
    failed, ok_all = set(), True
    for ids, _ in steps:
        for cid in ids: report(cid, "waiting", None, "Waiting")
    for ids, pl in steps:
        lines = []
        def say(line, ids=ids, lines=lines):
            emit(line); lines.append(line)
            p = progress_from_line(line)
            if p:
                for cid in ids: report(cid, "working", p[0], p[1])
        def finish(cid, state, msg=""):
            report(cid, state, None, msg)
        if holder.get("cancel"):
            for cid in ids: finish(cid, "cancelled", "Cancelled")
            ok_all = False; continue
        need = prerequisite(ids[0])
        if need in failed:
            finish(ids[0], "failed", f"Skipped, because {deps[need]['name']} failed. Fix that first, then press Retry."); failed.add(ids[0]); ok_all = False; continue
        for cid in ids: report(cid, "working", None, "Starting")
        ok, note = False, None
        try:
            if ids[0].startswith("whisper:"):
                say("Downloading the speech model. This step shows no percentage and can't be interrupted.")
                report(ids[0], "working", None, "Downloading (can't be interrupted)")
                download_whisper(ids[0].split(":", 1)[1]); ok = True
            elif ids[0] == "model":
                if start_ollama(host, say, holder):
                    err = None if has_model(ollama_models(host), model) else pull_ollama_model(
                        host, model, lambda f, t: report("model", "working", f, t), lambda: holder.get("cancel"))
                    if err: say(err)
                    ok = not err
            elif pl["kind"] == "manual":
                note = "Install this one yourself: " + pl["text"]
            elif pl["kind"] == "sys" and pl["root"] and esc is None:
                note = "Needs admin rights and 'pkexec' wasn't found. Run in a terminal: " + pl["text"]
            else:
                ok = run_plan(pl, say, esc or [], holder)
        except Exception as e:
            say(f"Error: {e}")
        for cid in ids:
            if holder.get("cancel") and not ok: finish(cid, "cancelled", "Cancelled"); ok_all = False; continue
            good = ok
            if ok and cid in deps and needs_restart(cid): finish(cid, "restart", "Installed. Restart Clipper to use it."); continue
            if ok and cid in deps:
                state, detail = check_dep(deps[cid], True)
                if state != "ok": good = False; say(f"{deps[cid]['name']}: {detail}")
            if good: finish(cid, "done", "Installed")
            else: finish(cid, "failed", note or advice(lines)); failed.add(cid); ok_all = False
    return ok_all
