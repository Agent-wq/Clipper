"""What Clipper needs and whether it is installed. Standard library only, so it works on a brand-new machine."""
import importlib
import importlib.metadata
import importlib.util
import io
import os
import platform
import re
import shlex
import subprocess
import sys
from clipper.sysutil import FROZEN, PYLIBS, WIN, proc_kw, py_exe, which
from pathlib import Path

def sh(cmd, timeout=None):
    # Resolve commands through the refreshed PATH. The first launch of a program on Windows can be slow (virus scan).
    timeout = timeout or 20
    if cmd:
        resolved = which(cmd[0])
        if not resolved: return 1, ""
        cmd = [resolved] + list(cmd[1:])
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, **proc_kw()); return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.SubprocessError): return 1, ""

def system_info():
    """(pretty system name, package manager). Linux: pacman, apt or dnf. Windows: winget, or 'direct' (Clipper downloads things itself)."""
    if WIN:
        try: build = sys.getwindowsversion().build
        except AttributeError: build = 0
        return (f"Windows {'11' if build >= 22000 else '10'} (build {build})" if build else platform.platform()), ("winget" if which("winget") else "direct")
    info = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                key, _, value = line.partition("=")
                info[key] = value.strip().strip('"')
    except OSError:
        pass
    ids = (info.get("ID", "") + " " + info.get("ID_LIKE", "")).lower()
    groups = (("pacman", ("arch", "cachyos", "manjaro", "endeavouros")),
              ("apt", ("debian", "ubuntu", "linuxmint", "pop")),
              ("dnf", ("fedora", "rhel", "centos")))
    return info.get("PRETTY_NAME", "Linux"), next((manager for manager, keys in groups if any(k in ids for k in keys)), None)

def mgr_label(mgr):
    return {"winget": "winget", "direct": "direct downloads (winget not found)"}.get(mgr) or mgr or "not recognised"

def find_nvidia_smi():
    exe = which("nvidia-smi")
    if exe or not WIN: return exe
    for base in (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI"):
        if (base / "nvidia-smi.exe").is_file(): return str(base / "nvidia-smi.exe")
    return None

def gpu_info():  # (name, VRAM in GB) of the first NVIDIA GPU, or None
    smi = find_nvidia_smi()
    if not smi: return None
    rc, out = sh([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if rc or not out: return None
    name, _, mem = out.splitlines()[0].partition(",")
    try: return name.strip(), round(float(mem) / 1024, 1)
    except ValueError: return name.strip(), None

def have_mod(name):
    try: return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError): return False

def pip_ver(dist):
    try: return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError: return None

def pip_name(spec):  # "yt-dlp[default]" -> "yt-dlp"
    return re.split(r"[\[<>=!~; ]", spec, maxsplit=1)[0]

def av_supports_metadata_errors():
    """faster-whisper 1.2.x opens audio with av.open(..., metadata_errors="ignore"). PyAV 19 removed that keyword.
    True = fine, False = this PyAV rejects it, None = PyAV not installed."""
    try: import av
    except Exception: return None
    real = getattr(av.open, "_clipper_real", av.open)  # look through our own workaround below
    try: real(io.BytesIO(b""), metadata_errors="ignore")
    except TypeError as e: return "metadata_errors" not in str(e)  # rejected before it even looks at the data
    except Exception: return True                                   # any other error: the keyword itself was accepted
    return True

def ensure_av_compat():
    """Workaround for PyAV 19 + faster-whisper 1.2.x: drop the one keyword PyAV no longer accepts. Returns True if it was needed."""
    if av_supports_metadata_errors() is not False: return False
    import av
    if getattr(av.open, "_clipper_real", None): return False
    real = av.open
    def open_compat(*a, **kw):
        kw.pop("metadata_errors", None)
        return real(*a, **kw)
    open_compat._clipper_real = real
    av.open = open_compat
    return True

def is_av_mismatch(e):
    return isinstance(e, TypeError) and "metadata_errors" in str(e)

def av_mismatch_help():
    return ("The audio decoder (PyAV) and faster-whisper don't match: PyAV 19 removed an option that faster-whisper still uses. "
            "This is not a GPU or memory problem, so trying other modes would not help.\n"
            "Fix: open the Setup page and click Install on PyAV, then restart Clipper. Or run this and restart:\n  "
            + quote_cmd(pip_argv(["av<19", "faster-whisper"], upgrade=True)))

def ytdlp_cmd():
    """How to start yt-dlp: the program on PATH, or the Python module (works even when its Scripts folder is not on PATH)."""
    exe = which("yt-dlp")
    if exe: return [exe]
    return [py_exe(), "-m", "yt_dlp"] if have_mod("yt_dlp") else None

# winget ids and direct-download names are used on Windows; pkgs/manual are used on Linux.
DEPS = [
    dict(id="qt", name="PySide6 (Qt)", level="required", why="Draws this window.", mods=["PySide6"], pips=["PySide6-Essentials"]),
    dict(id="qtmm", name="PySide6 Addons (video player)", level="optional", why="Smoother video playback in the editor. Without it the editor uses a basic built-in player.", mods=["PySide6.QtMultimedia"], pips=["PySide6-Addons"]),
    dict(id="ffmpeg", name="ffmpeg", level="required", why="Cuts, crops and encodes the clips. Includes ffprobe and ffplay.", bins=["ffmpeg", "ffprobe"], vflag="-version",
         pkgs={"pacman": ["ffmpeg"], "apt": ["ffmpeg"], "dnf": ["ffmpeg"]}, winget="Gyan.FFmpeg", direct="ffmpeg", win_url="https://www.gyan.dev/ffmpeg/builds/"),
    dict(id="ytdlp", name="yt-dlp", level="required", why="Downloads videos from links. Update it when downloads start failing.", bins=["yt-dlp"], mods=["yt_dlp"], pips=["yt-dlp[default]"], updatable=True),
    dict(id="deno", name="deno", level="recommended", why="A JavaScript runtime that recent YouTube downloads need.", bins=["deno"],
         pkgs={"pacman": ["deno"]}, manual="curl -fsSL https://deno.land/install.sh | sh", url="https://deno.com", winget="DenoLand.Deno", direct="deno", win_url="https://deno.com"),
    dict(id="ollama", name="Ollama", level="optional", why="Runs the local AI that picks the moments. Not needed if the AI picker is off.", bins=["ollama"],
         pkgs={"pacman": ["ollama"]}, manual="curl -fsSL https://ollama.com/install.sh | sh", url="https://ollama.com/download", winget="Ollama.Ollama", direct="ollama", win_url="https://ollama.com/download/windows"),
    dict(id="fw", name="faster-whisper", level="required", why="Turns speech into text.", mods=["faster_whisper"], pips=["faster-whisper", "av<19"]),
    dict(id="av", name="PyAV", level="required", why="Reads the audio for Whisper. faster-whisper 1.2.x does not work with PyAV 19 yet, so this keeps it below 19.", mods=["av"], pips=["av<19"], updatable=True),
    dict(id="cuda", name="CUDA 12 libraries", level="optional", why="Lets Whisper use an NVIDIA GPU. Restart Clipper after installing. Without this, Whisper falls back to the CPU (slower but works).", mods=["nvidia.cublas", "nvidia.cudnn"],
         pips=["nvidia-cublas-cu12", "nvidia-cudnn-cu12"], only_nvidia=True),
    dict(id="cv", name="OpenCV", level="optional", why="Finds the speaker's face so the vertical crop can follow it (Video page: Follow the speaker's face).", mods=["cv2"], pips=["opencv-python-headless<5"]),
    dict(id="yt", name="YouTube upload packages", level="optional", why="Lets Clipper upload finished clips to YouTube. Not needed if you upload by hand.", mods=["googleapiclient", "google_auth_oauthlib"],
         pips=["google-api-python-client", "google-auth-oauthlib"]),
]

def check_dep(d, nvidia):
    if d.get("only_nvidia") and not nvidia: return "skip", "No NVIDIA GPU found, so not needed"
    mods, bins = d.get("mods"), d.get("bins")
    mods_ok = bool(mods) and all(have_mod(m) for m in mods)
    paths = [which(b) for b in bins] if bins else []
    bins_ok = bool(bins) and all(paths)
    if not (mods_ok or bins_ok): return "missing", "not installed" if mods and not bins else "not found"
    v = pip_ver(pip_name(d["pips"][0])) if (mods_ok and d.get("pips")) else None
    if not v and bins_ok:
        # An executable merely existing on PATH is not proof that it can run.
        # Check every declared binary, not just the first one (ffprobe is required too).
        outputs = []
        for binary in bins:
            rc, output = sh([binary, d.get("vflag", "--version")])
            if rc != 0:
                return "missing", f"{binary} was found but failed its version check (exit code {rc})"
            outputs.append(output)
        m = re.search(r"\d+(?:\.\d+)+", outputs[0]) if outputs else None
        v = m.group(0) if m else None
    if d["id"] == "av" and mods_ok and av_supports_metadata_errors() is False:
        return "warn", f"version {v or '?'} is too new for faster-whisper (PyAV 19 removed an option it uses). Click Install to switch to a compatible version"
    if v: return "ok", f"version {v}"
    return "ok", (paths[0] if bins_ok else "installed")

def check_all(nvidia):
    out = []
    for d in DEPS:
        state, detail = check_dep(d, nvidia)
        if state == "missing" and d["level"] != "required": state = "warn"
        out.append(dict(d, state=state, detail=detail))
    return out

def pip_argv(pkgs, upgrade=False, break_sys=True):
    args = [py_exe(), "-m", "pip", "install"] + (["--upgrade"] if upgrade else [])
    if FROZEN:  # no Python on this machine: the exe runs pip itself and installs into its own folder
        return args + ["--target", str(PYLIBS)] + list(pkgs)
    if sys.prefix == sys.base_prefix:
        args += ["--user"]
        if break_sys and not WIN:
            args += ["--break-system-packages"]
    return args + list(pkgs)

def quote_cmd(argv):
    """A command line you can paste into a terminal (PowerShell on Windows)."""
    argv = [str(a) for a in argv]
    if WIN:
        text = " ".join(f'"{a}"' if re.search(r"[<>|&^]", a) else subprocess.list2cmdline([a]) for a in argv)
        return ("& " + text) if argv and " " in argv[0] else text
    return " ".join(shlex.quote(a) for a in argv)
