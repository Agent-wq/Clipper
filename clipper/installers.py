"""How each part is installed: commands, downloads and setup scripts. Standard library only."""
import ctypes
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from clipper.deps import DEPS, pip_argv, quote_cmd, sh
from clipper.sysutil import APP_BIN, WIN, proc_kw, py_exe, refresh_paths, which
from pathlib import Path

def winget_text(pkg_id):
    return "winget install -e --id %s --source winget --accept-package-agreements --accept-source-agreements" % pkg_id

def winget_argv(pkg_id):
    return [which("winget") or "winget", "install", "-e", "--id", pkg_id, "--source", "winget", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]

def plan_for(d, mgr, nvidia, upgrade=False):
    """Return the install plan for one dependency on this system."""
    upgrade = upgrade or bool(d.get("always_upgrade"))
    if d.get("pips") and not d.get("pkgs") and not d.get("winget") and not d.get("direct"):
        return {"kind": "pip", "pkgs": d["pips"], "upgrade": upgrade, "text": quote_cmd(pip_argv(d["pips"], upgrade))}
    if WIN:
        direct = {"kind": "download", "what": d["direct"], "bins": d.get("bins"), "url": d.get("win_url"),
                  "text": f"Clipper downloads it for you (Install button). By hand: {d.get('win_url')}"} if d.get("direct") else None
        if d.get("winget") and mgr == "winget":
            return {"kind": "winget", "id": d["winget"], "bins": d.get("bins"), "fallback": direct, "url": d.get("win_url"), "text": winget_text(d["winget"])}
        if direct: return direct
        return {"kind": "manual", "text": d.get("manual_win") or "Install it by hand.", "url": d.get("win_url")}
    packages = (d.get("pkgs") or {}).get(mgr)
    if d["id"] == "ollama" and mgr == "pacman":
        packages = ["ollama-cuda" if nvidia else "ollama"]
    if not packages:
        return {"kind": "manual", "text": d.get("manual") or "Install it with your distribution's package manager.", "url": d.get("url")}
    return sys_plan(mgr, packages)

def sys_plan(mgr, pk):
    cmd = {"pacman": "pacman -S --needed --noconfirm", "apt": "apt-get install -y", "dnf": "dnf install -y"}[mgr]
    root = True
    inner = f"apt-get update && {cmd} {' '.join(pk)}" if mgr == "apt" else f"{cmd} {' '.join(pk)}"
    text = ("sudo " + inner.replace(" && ", " && sudo ")) if root else inner
    return {"kind": "sys", "mgr": mgr, "pkgs": list(pk), "root": root, "inner": inner, "text": text}

def merge_plans(plans, mgr):  # one system command (one password prompt) for all system packages, then the rest
    pk = [p for pl in plans if pl["kind"] == "sys" for p in pl["pkgs"]]
    return ([sys_plan(mgr, list(dict.fromkeys(pk)))] if pk else []) + [pl for pl in plans if pl["kind"] != "sys"]

# progress bars and spinners from winget would flood the log with one line per frame
NOISE = re.compile(r"^[\s\-\\|/]*$|[█▒▓░\ufffd]|^\s*[\d.]+\s*[KMG]B\s*/\s*[\d.]+\s*[KMG]B\s*$")

def stream(argv, emit, holder):
    emit("$ " + quote_cmd(argv))
    try: p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1, **proc_kw())
    except OSError as e: emit(f"Couldn't start it: {e}"); return 127, []
    holder["p"] = p; out = []
    def pump():
        for line in p.stdout:
            line = line.rstrip(); out.append(line)
            if line and not NOISE.search(line): emit(line)
    t = threading.Thread(target=pump, daemon=True); t.start()
    p.wait(); t.join(timeout=3)  # an installer's background program can keep the pipe open; don't wait for it
    holder["p"] = None
    return (-1 if holder.get("cancel") else p.returncode), out

# ── Windows: download programs directly when winget is missing or fails ──
FFMPEG_ZIPS = ["https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
               "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"]

WINGET_OK = {0, 0x8A150061, 0x8A15002B}  # success, "already installed", "no newer version"

def download_to(url, dest, emit, holder):
    """Save a URL to disk; a short socket timeout keeps cancellation responsive."""
    emit(f"Downloading {url}")
    # urllib applies this timeout to every read, and a timed-out read cannot be resumed. 20 s survives a slow patch
    # on a normal connection; Cancel is still checked between every chunk.
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Clipper"}), timeout=20) as r, open(dest, "wb") as f:
        total, done, last = int(r.headers.get("Content-Length") or 0), 0, time.time()
        while True:
            if holder.get("cancel"): return False
            try:
                chunk = r.read(1 << 16)
            except TimeoutError:
                if holder.get("cancel"): return False
                raise
            if not chunk: break
            f.write(chunk); done += len(chunk)
            if time.time() - last > 2:
                emit(f"  {done / 1e6:.0f} of {total / 1e6:.0f} MB" if total else f"  {done / 1e6:.0f} MB"); last = time.time()
    return True

def extract_exes(zip_path, names, dest_dir):
    """Extract only explicitly named executables; never write archive paths to disk."""
    dest_dir.mkdir(parents=True, exist_ok=True); found = []
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            base = member.filename.rsplit("/", 1)[-1]
            if member.is_dir() or base.lower() not in names: continue
            # A corrupt or hostile archive should not be able to fill the disk.
            if member.file_size <= 0 or member.file_size > 500 * 1024 * 1024:
                raise zipfile.BadZipFile(f"Unexpected executable size in archive: {base}")
            part = dest_dir / (base + ".part")
            try:
                with zf.open(member) as src, open(part, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if part.stat().st_size != member.file_size:
                    raise zipfile.BadZipFile(f"Incomplete executable in archive: {base}")
                with open(part, "rb") as check:
                    if check.read(2) != b"MZ":
                        raise zipfile.BadZipFile(f"Invalid Windows executable in archive: {base}")
                os.replace(part, dest_dir / base)
                found.append(base.lower())
            finally:
                try: part.unlink()
                except FileNotFoundError: pass
    return found

def install_ffmpeg_direct(emit, holder):
    with tempfile.TemporaryDirectory(prefix="clipper_dl_") as tmp:
        for url in FFMPEG_ZIPS:
            z = Path(tmp) / "ffmpeg.zip"
            try:
                if not download_to(url, z, emit, holder): return False
                stage = Path(tmp) / "bin"
                found = extract_exes(z, {"ffmpeg.exe", "ffprobe.exe", "ffplay.exe"}, stage)
                if {"ffmpeg.exe", "ffprobe.exe"} <= set(found):
                    APP_BIN.mkdir(parents=True, exist_ok=True)
                    for name in ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe"):
                        candidate = stage / name
                        if candidate.is_file(): os.replace(candidate, APP_BIN / name)
                    refresh_paths()
                    checks = [sh([str(APP_BIN / name), "-version"])[0] for name in ("ffmpeg.exe", "ffprobe.exe")]
                    if all(rc == 0 for rc in checks):
                        emit(f"Installed and verified ffmpeg to {APP_BIN}"); return True
                    emit("The downloaded FFmpeg files did not pass their startup checks.")
            except (OSError, urllib.error.URLError, zipfile.BadZipFile) as e:
                emit(f"That download failed ({e}). Trying the next source..."); continue
    emit("Couldn't download ffmpeg. Check your internet connection, or install it from https://www.gyan.dev/ffmpeg/builds/ and add its bin folder to PATH.")
    return False

def install_deno_direct(emit, holder):
    arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
    with tempfile.TemporaryDirectory(prefix="clipper_dl_") as tmp:
        z = Path(tmp) / "deno.zip"
        if not download_to(f"https://github.com/denoland/deno/releases/latest/download/deno-{arch}-pc-windows-msvc.zip", z, emit, holder): return False
        stage = Path(tmp) / "bin"
        if "deno.exe" not in extract_exes(z, {"deno.exe"}, stage):
            emit("Couldn't find deno.exe in the download."); return False
        APP_BIN.mkdir(parents=True, exist_ok=True)
        os.replace(stage / "deno.exe", APP_BIN / "deno.exe")
        refresh_paths()
        if sh([str(APP_BIN / "deno.exe"), "--version"])[0] != 0:
            emit("The downloaded Deno executable did not pass its startup check."); return False
    emit(f"Installed and verified deno to {APP_BIN}"); return True

def install_ollama_direct(emit, holder):
    with tempfile.TemporaryDirectory(prefix="clipper_dl_") as tmp:
        exe = Path(tmp) / "OllamaSetup.exe"
        if not download_to("https://ollama.com/download/OllamaSetup.exe", exe, emit, holder): return False
        emit("Running the Ollama installer. This can take a minute.")
        rc, _ = stream([str(exe), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], emit, holder)
    return rc == 0

DIRECT_INSTALLERS = {"ffmpeg": install_ffmpeg_direct, "deno": install_deno_direct, "ollama": install_ollama_direct}

def is_admin():
    try: return bool(ctypes.windll.shell32.IsUserAnAdmin()) if WIN else os.geteuid() == 0
    except (AttributeError, OSError): return False

def elevation(gui):
    """Command prefix that gains admin rights on Linux: [] when already root, None when there is no way.
    Windows needs none: winget and the installers ask for rights themselves when they need them."""
    if WIN or is_admin(): return []
    tool = shutil.which("pkexec" if gui else "sudo")
    return [tool] if tool else None

def run_plan(pl, emit, esc, holder):
    """Run one plan. esc is the command prefix for admin rights on Linux, for example ["pkexec"] or ["sudo"]."""
    kind = pl["kind"]
    if kind == "pip":
        for i, brk in enumerate((True, False)):
            rc, out = stream(pip_argv(pl["pkgs"], pl.get("upgrade", False), brk), emit, holder)
            if rc == 0: refresh_paths(); return True
            if holder.get("cancel"): return False
            if any("no module named pip" in l.lower() for l in out):
                emit("pip itself is missing. Installing it first...")
                if stream([py_exe(), "-m", "ensurepip", "--user"], emit, holder)[0] != 0: return False
                rc, out = stream(pip_argv(pl["pkgs"], pl.get("upgrade", False), brk), emit, holder)
                if rc == 0: refresh_paths()
                return rc == 0
            if i == 0 and not any("no such option" in l.lower() for l in out): return False
        return False
    if kind == "sys":
        argv = (esc if pl["root"] else []) + ["sh", "-c", pl["inner"]]
        rc, out = stream(argv, emit, holder)
        if rc != 0 and pl["mgr"] == "pacman" and any("404" in line or "failed retrieving" in line for line in out):
            emit("Your package database looks out of date. Run 'sudo pacman -Syu' once, then try again.")
        return rc == 0
    if kind == "winget":
        rc, _ = stream(winget_argv(pl["id"]), emit, holder)
        refresh_paths()
        if holder.get("cancel"): return False
        if (rc & 0xFFFFFFFF) in WINGET_OK:
            if not pl.get("bins") or all(which(b) for b in pl["bins"]): return True
            emit("winget says it is installed, but the program isn't visible yet.")
        else:
            emit(f"winget couldn't install it (exit code {rc}).")
        if pl.get("fallback"):
            emit("Trying a direct download instead...")
            return run_plan(pl["fallback"], emit, esc, holder)
        return False
    if kind == "download":
        fn = DIRECT_INSTALLERS.get(pl["what"])
        try: ok = bool(fn and fn(emit, holder))
        except (OSError, urllib.error.URLError, zipfile.BadZipFile, ValueError) as e: emit(f"Couldn't download it: {e}"); ok = False
        refresh_paths()
        if ok and pl.get("bins") and not all(which(b) for b in pl["bins"]): emit("Downloaded, but the program still isn't found. Restart Clipper and check again."); return False
        return ok
    emit("This one has to be installed by hand: " + pl["text"]); return False

def setup_script(mgr):
    if WIN: return setup_script_windows(mgr)
    lines = ["#!/usr/bin/env bash", "# Installs required and recommended Clipper dependencies on Linux.", "set -e", ""]
    installable = [d for d in DEPS if d["level"] in ("required", "recommended")]
    system_deps = [d for d in installable if d.get("pkgs")]
    packages = [pkg for dep in system_deps for pkg in (dep.get("pkgs") or {}).get(mgr, [])]
    if mgr and packages:
        lines += ["# System packages", sys_plan(mgr, list(dict.fromkeys(packages)))["text"], ""]
    manual = [d for d in installable if not (d.get("pkgs") or {}).get(mgr) and d.get("manual")]
    if manual:
        lines += ["# Official installers"] + [d["manual"] for d in manual] + [""]
    pips = [pkg for dep in installable if dep.get("pips") and not dep.get("pkgs") and not dep.get("only_nvidia") for pkg in dep["pips"]]
    pips = list(dict.fromkeys(pips))
    if pips:
        pip_flags = "--user --break-system-packages " if sys.prefix == sys.base_prefix else ""
        lines += ["# Python packages", "python3 -m pip install --upgrade " + pip_flags + " ".join(shlex.quote(p) for p in pips), ""]
    lines += ["# Optional: local AI picker (Ollama)", "# curl -fsSL https://ollama.com/install.sh | sh", ""]
    lines += ["# Optional: YouTube upload integration", "# python3 -m pip install --user --break-system-packages google-api-python-client google-auth-oauthlib", ""]
    lines += ["# Optional: NVIDIA GPU acceleration for Whisper", "# python3 -m pip install --user --break-system-packages nvidia-cublas-cu12 nvidia-cudnn-cu12", ""]
    if mgr == "pacman":
        lines += ["# Optional: NVIDIA-accelerated Ollama", "# sudo pacman -S --needed ollama-cuda", ""]
    lines += ["echo 'Done. Start Clipper with: python3 run.py'"]
    return "\n".join(lines) + "\n"

def setup_script_windows(mgr):
    py = py_exe()
    pip = lambda pk: f'& "{py}" -m pip install --upgrade --user ' + " ".join(f'"{p}"' for p in pk)
    lines = ["# Installs the Clipper dependencies on Windows.", "# Run it in PowerShell:  powershell -ExecutionPolicy Bypass -File setup_clipper.ps1", ""]
    wg = winget_text
    if mgr == "winget":
        lines += ["# Programs"] + [wg(d["winget"]) for d in DEPS if d.get("winget") and d["level"] in ("required", "recommended")] + [""]
        lines += ["# Optional: local AI picker (Ollama)", "# " + wg("Ollama.Ollama"), ""]
    else:
        lines += ["# winget was not found. Install these by hand (or let the Setup page in Clipper download them):",
                  "#   ffmpeg: https://www.gyan.dev/ffmpeg/builds/   (add its bin folder to PATH)", "#   deno:   https://deno.com",
                  "#   ollama (optional): https://ollama.com/download/windows", ""]
    pips = [pkg for d in DEPS if d["level"] in ("required", "recommended") and d.get("pips") and not d.get("winget") and not d.get("only_nvidia") for pkg in d["pips"]]
    pips = list(dict.fromkeys(pips))
    lines += ["# Python packages", pip(pips), ""]
    lines += ["# Optional: YouTube upload integration", "# " + pip(["google-api-python-client", "google-auth-oauthlib"]), ""]
    lines += ["# Optional: NVIDIA GPU acceleration for Whisper", "# " + pip(["nvidia-cublas-cu12", "nvidia-cudnn-cu12"]), ""]
    lines += ['Write-Host "Done. Start Clipper with: py run.py"']
    return "\r\n".join(lines) + "\r\n"
