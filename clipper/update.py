# ───────────────────── in-app updater (no UI code) ─────────────────────
import hashlib, json, os, re, ssl, stat, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
from clipper import buildinfo
from clipper.sysutil import FROZEN, NOWIN, VERSION, WIN, kill_tree

API = "https://api.github.com/repos/{}/releases/latest"


class UpdateError(Exception):
    """A message that can be shown to the user as it is."""


class Cancelled(UpdateError):
    pass


def parse_version(text):
    """'v2.10.1' -> (2, 10, 1). None for anything else, so an odd tag is never taken as newer."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", str(text).strip())
    if not m: return None
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3: parts.append(0)
    return tuple(parts)


def is_newer(latest, current=VERSION):
    a, b = parse_version(latest), parse_version(current)
    return bool(a and b and a > b)


def repo_from_git_config(text):
    """owner/name of the 'origin' remote on GitHub, or ''."""
    m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*\S*github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?\s*$', text, re.M)
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def get_repo():
    if buildinfo.REPO: return buildinfo.REPO
    if FROZEN: return ""
    try: return repo_from_git_config((Path(__file__).resolve().parent.parent / ".git" / "config").read_text(encoding="utf-8", errors="replace"))
    except OSError: return ""


def releases_page(repo):
    return f"https://github.com/{repo}/releases/latest"


def asset_name(win=WIN, variant=None):
    """The release file that matches the running build, or '' when that isn't known."""
    if not win: return "Clipper"
    variant = buildinfo.VARIANT if variant is None else variant
    return {"console": "Clipper.exe", "windowed": "Clipper-windowed.exe"}.get(variant, "")


def parse_release(data, name):
    """The parts of GitHub's release JSON the updater uses. 'asset' is None when this build has no matching file."""
    tag = str(data.get("tag_name") or "")
    if not parse_version(tag): raise UpdateError(f"The latest release has an unexpected version tag: '{tag}'.")
    asset = next((a for a in data.get("assets") or [] if a.get("name") == name), None)
    if asset:
        digest = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", str(asset.get("digest") or ""))
        url = str(asset.get("browser_download_url") or "")
        asset = dict(name=name, url=url if url.startswith("https://") else "", size=int(asset.get("size") or 0),
                     sha256=digest.group(1).lower() if digest else "")
    return dict(version=tag.lstrip("v"), notes=str(data.get("body") or "").strip(),
                page=str(data.get("html_url") or ""), asset=asset)


def _open(url, timeout, accept="*/*"):
    ctx = ssl.create_default_context()
    try:  # a binary built on one Linux distribution may not find another one's certificate store
        import certifi; ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError): pass
    req = urllib.request.Request(url, headers={"User-Agent": "Clipper", "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def latest_release(repo, name=None):
    if not repo: raise UpdateError("This copy of Clipper doesn't know which GitHub repository it came from.")
    try:
        with _open(API.format(repo), 15, "application/vnd.github+json") as r: data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404: raise UpdateError("No published release was found. If the repository is private, updates can't be read.") from None
        if e.code in (403, 429): raise UpdateError("GitHub is limiting requests from your network. Try again in an hour.") from None
        raise UpdateError(f"GitHub answered with error {e.code}. Try again later.") from None
    except (OSError, ValueError) as e:
        raise UpdateError(f"Couldn't reach GitHub. Check your internet connection. ({e})") from None
    return parse_release(data, asset_name() if name is None else name)


def new_path(exe):
    return exe.with_name(exe.stem + ".new" + exe.suffix)  # keeps .exe, so Windows can start it for the check


def old_path(exe):
    return exe.with_name(exe.name + ".old")


def _discard(path):
    try: path.unlink()
    except OSError: pass


def download(asset, exe, progress=lambda done, total: None, cancelled=lambda: False):
    """Download next to the running program (so the swap is a plain rename) and verify it. Returns the new file."""
    if not asset or not asset["url"]: raise UpdateError("This release has no download for your version of Clipper.")
    if not asset["sha256"]: raise UpdateError("The release doesn't publish a checksum, so the download can't be verified.")
    dest = new_path(exe)
    try: f = open(dest, "wb")
    except OSError as e:
        raise UpdateError(f"Clipper can't write to its own folder ({e.strerror}). Move it to a folder you own, or update by hand.") from None
    ok = False
    try:
        h, done = hashlib.sha256(), 0
        with f, _open(asset["url"], 30) as r:
            total = asset["size"] or int(r.headers.get("Content-Length") or 0)
            while True:
                if cancelled(): raise Cancelled("Update cancelled.")
                chunk = r.read(1 << 18)
                if not chunk: break
                f.write(chunk); h.update(chunk); done += len(chunk)
                progress(done, total)
        if asset["size"] and done != asset["size"]: raise UpdateError("The download stopped early. Try again.")
        if h.hexdigest() != asset["sha256"]: raise UpdateError("The download is damaged (checksum mismatch). Try again.")
        ok = True
    except OSError as e:
        raise UpdateError(f"The download failed. Check your connection and free disk space. ({e})") from None
    finally:
        if not ok: _discard(dest)
    return dest


def child_env():
    """Without the reset, a one-file build started by itself reuses this process's unpacked folder."""
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def check_starts(path, cancelled=lambda: False, timeout=180):
    """Run the downloaded build with --version before trusting it (antivirus can make the first start slow)."""
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_env())
    if WIN: kw["creationflags"] = NOWIN
    else: path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    try: p = subprocess.Popen([str(path), "--version"], **kw)
    except OSError as e: raise UpdateError(f"The new version can't be started ({e}). Your current version is unchanged.") from None
    end = time.monotonic() + timeout
    while p.poll() is None:
        if cancelled() or time.monotonic() > end:
            kill_tree(p)
            if cancelled(): raise Cancelled("Update cancelled.")
            raise UpdateError("The new version didn't start in time. Your current version is unchanged.")
        time.sleep(0.1)
    if p.returncode != 0: raise UpdateError("The new version failed to start. Your current version is unchanged.")


def relaunch(exe):
    kw = dict(env=child_env(), close_fds=True)
    if WIN:
        if buildinfo.VARIANT == "console": kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else: kw["start_new_session"] = True
    subprocess.Popen([str(exe)], **kw)


def install(new, exe, launch=relaunch):
    """Swap the verified file in and start it. Any failure puts the old program back.
    A running program can be renamed, but not overwritten, on Windows."""
    old = old_path(exe)
    try:
        _discard(old)
        if not WIN: new.chmod(stat.S_IMODE(exe.stat().st_mode) | stat.S_IXUSR)
        os.replace(exe, old)
        try:
            os.replace(new, exe)
            launch(exe)
        except BaseException:
            os.replace(old, exe)
            raise
    except OSError as e:
        _discard(new)
        raise UpdateError(f"Couldn't install the update ({e}). Your current version is unchanged.") from None


def cleanup(exe=None, tries=20, wait=1.0):
    """Delete what an earlier update left behind. The old program stays locked until its process has fully exited."""
    exe = Path(sys.executable) if exe is None else exe
    left = [old_path(exe), new_path(exe)]
    for n in range(tries):
        for p in left: _discard(p)
        left = [p for p in left if p.exists()]
        if not left: break
        if n + 1 < tries: time.sleep(wait)
