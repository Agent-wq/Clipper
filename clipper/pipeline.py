"""The job from source to finished clips. The steps themselves are in clipper/stages/."""
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from clipper.edit import words_ok
from clipper.moments import creator_handle, parse_region
from clipper.project import new_project, save_project
from clipper.settings import STEPS, needs_words, transcript_cache_name
from clipper.setup import sh, ytdlp_cmd
from clipper.stages.common import Cancelled, OllamaError  # noqa: F401  (re-exported)
from clipper.stages.drafts import DRAFT_KEYS, DraftStage  # noqa: F401  (re-exported)
from clipper.stages.picking import PickStage
from clipper.stages.render import RenderStage
from clipper.stages.source import SourceStage
from clipper.sysutil import VERSION, WIN, kill_tree, proc_kw, refresh_paths, safe_dirname, which
from collections import deque
from pathlib import Path

# ───────────────────────────── pipeline (no UI code) ─────────────────────────────
class Pipeline(SourceStage, PickStage, DraftStage, RenderStage):
    def __init__(self, cfg, src, emit, cancel, projects_dir=None, project=None):
        """projects_dir: where to save this job (None: don't). project: a saved one to reopen."""
        self.c, self.src, self.emit, self.cancel = cfg, src, emit, cancel
        self.proc, self.i = None, 1
        self.projects_dir, self.project, self.reopened = projects_dir, project, project is not None
        self.wm_text, self.regions = "", None
        self.video, self.work, self.creator, self.src_url = None, None, "", ""
        self.leads = {}  # face-tracking crop per (start, end), found for the draft and reused by the final render
        self.hw = None  # hardware encoders that work here, tested once

    # helpers
    def log(self, m): self.emit("log", m)

    def step(self, i, name): self.i = i; self.emit("step", i, name)

    def prog(self, frac, text=""): self.emit("prog", self.i, frac, text)

    def check(self):
        if self.cancel.is_set(): raise Cancelled()

    def kill(self): kill_tree(self.proc)

    def run(self, cmd, cwd=None, on_line=None, keep=400):
        """Run a program. Returns (exit code, its last `keep` output lines; keep=None for all of them)."""
        self.check()
        # The PATH is only rescanned when a program isn't found: the scan is slow on Windows and this runs for every step.
        if cmd:
            resolved = which(cmd[0])
            if not resolved:
                refresh_paths() #a program installed since launch (Setup page) may be visible now
                resolved = which(cmd[0])
            if not resolved:
                raise RuntimeError(
                    f"'{cmd[0]}' is not installed or not on PATH. "
                    "Open the Setup page in Clipper to install it, then try again."
                )
            cmd = [resolved] + list(cmd[1:])
        try:
            self.proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1, start_new_session=not WIN, **proc_kw())
        except FileNotFoundError as e:
            raise RuntimeError(
                f"'{cmd[0]}' is not installed or not on PATH. "
                "Open the Setup page in Clipper to install it, then try again."
            ) from e
        out, proc = deque(maxlen=keep), self.proc
        try:
            for line in proc.stdout:
                self.check()
                line = line.rstrip(); out.append(line)
                if on_line: on_line(line)
            proc.wait()
        finally:
            if proc.poll() is None:  # cancelled: the program must be gone before its files can be removed
                kill_tree(proc)
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: pass
            proc.stdout.close()
        rc = proc.returncode; self.proc = None
        self.check()
        return rc, list(out)

    def prune_cache(self, cache, keep):
        """Delete cache folders not used for cache_days days. Never touches the current one or anything that isn't a cache folder."""
        days = int(self.c["cache_days"])
        if days <= 0 or not cache.is_dir(): return
        cutoff, removed = time.time() - days * 86400, 0
        for d in cache.iterdir():
            try:
                if d == keep or not d.is_dir() or not re.fullmatch(r"[0-9a-f]{10}", d.name) or d.stat().st_mtime >= cutoff: continue
                shutil.rmtree(d); removed += 1
            except OSError: pass
        if removed: self.log(f"Removed {removed} old cache folder(s) (unused for {days}+ days).")

    def duration(self, path):
        ffprobe = which("ffprobe")
        if not ffprobe:
            raise RuntimeError("ffprobe (part of ffmpeg) is not installed or not on PATH. Open the Setup page to install it, then try again.")
        try:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, timeout=20, **proc_kw())
        except subprocess.TimeoutExpired:
            raise RuntimeError("ffprobe timed out while reading the video duration.") from None
        if result.returncode != 0:
            raise RuntimeError("ffprobe could not read the video duration: " + (result.stderr or "unknown error")[:300])
        try:
            duration = float(result.stdout.strip())
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError
            return duration
        except ValueError:
            raise RuntimeError("Couldn't read a valid video duration. Check that the file is valid and ffmpeg is working.") from None

    # saved projects
    def save_project(self, **changes):
        if not self.projects_dir or self.project is None: return
        self.project.update(copy.deepcopy(changes))
        try: save_project(self.projects_dir, self.project)
        except (OSError, TypeError, ValueError) as e: self.log(f"Couldn't save the project: {e}")

    def keep_project(self, key, title, total, segs, clips, video):
        """Start the project of a new job, with a picture of it for the Library."""
        if not self.projects_dir: return
        for cl in clips: cl.setdefault("use", True)
        src = self.src if self.src_url else str(Path(self.src).resolve())
        self.project = new_project(self.projects_dir, key, source=src, is_url=bool(self.src_url), video=str(video), title=title,
                                   duration=total, settings=dict(self.c), creator=self.creator, wm_text=self.wm_text,
                                   regions=self.regions, segs=segs, clips=[])
        self.save_project(clips=clips)
        thumb = Path(self.projects_dir) / f"{self.project['id']}.jpg"
        sh(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{clips[0]['start'] + 1:.2f}", "-i", str(video),
            "-frames:v", "1", "-vf", "scale=-2:90", str(thumb)], timeout=30)

    # main flow
    def go(self):
        c, src, saved = self.c, self.src, self.project if self.reopened else None
        root = Path(c["output_dir"]).expanduser()
        is_url = bool(re.match(r"https?://", src))
        if not is_url and not Path(src).is_file(): raise RuntimeError("That file doesn't exist.")
        # Fail fast with a clear message when required tools are missing.
        refresh_paths()
        missing = [t for t in ("ffmpeg", "ffprobe") if not which(t)]
        if is_url and not ytdlp_cmd(): missing.append("yt-dlp")
        if missing:
            names = ", ".join(missing)
            raise RuntimeError(
                f"{names} {'is' if len(missing) == 1 else 'are'} not installed or not on PATH. "
                "Open the Setup page in Clipper to install what's missing, then try again."
            )
        source_identity = src
        if not is_url:
            source_stat = Path(src).stat()
            source_identity = f"{src}:{source_stat.st_size}:{source_stat.st_mtime_ns}"
        # Quality is part of the key so changing it re-downloads instead of reusing the old file.
        key = hashlib.sha1(f"{source_identity}|q{c['max_height']}".encode()).hexdigest()[:10]
        if saved: key = saved["key"]
        work = root / ".cache" / key; work.mkdir(parents=True, exist_ok=True)
        try: os.utime(work)  # mark as used now, so pruning counts days since the last use
        except OSError: pass
        self.prune_cache(root / ".cache", work)

        self.step(1, STEPS[0])
        if is_url:
            video = self.cached_video(work) if c["use_cache"] or saved else None
            if video: self.log("Using the earlier download."); self.prog(1)
            else: video = self.download(work)
        else:
            video = Path(src); self.prog(1)
        total = self.duration(video)
        if saved and abs(total - float(saved.get("duration") or total)) > 1:
            self.log("Couldn't match the video: its length differs from the one this project was made with, so check the clip times.")
        title = video.stem
        info, meta = work / "video.info.json", {}
        if info.exists():
            try: meta = json.loads(info.read_text(encoding="utf-8"))
            except ValueError: pass
        if not isinstance(meta, dict): meta = {}
        title = meta.get("title") or title
        self.wm_text = (c["wm_text"] or creator_handle(meta)) if c["wm_enabled"] else ""
        if c["wm_enabled"]: self.log(f"Watermark: {self.wm_text}" if self.wm_text else "Watermark: no creator name found (type one on the Watermark page), so it is skipped.")
        self.log(f"Video: {title} ({total / 60:.1f} min)")
        if saved: title = saved.get("title") or title
        self.video, self.work = video, work
        self.creator = c["wm_text"] or creator_handle(meta)
        self.src_url = str(src) if str(src).startswith("http") else ""
        if saved:
            self.wm_text, self.creator = saved.get("wm_text") or "", saved.get("creator") or ""
            if saved.get("regions"): self.regions = tuple(tuple(r) for r in saved["regions"])
        if c["split_enabled"] and not (saved and self.regions): self.regions = self.pick_regions(video, total, work)

        if saved:
            self.step(2, STEPS[1]); self.prog(1); self.step(3, STEPS[2] + " (saved)"); self.prog(1)
            segs, clips = saved["segs"], copy.deepcopy(saved["clips"])
            self.log("Reopened the saved project.")
            self.step(4, STEPS[3] + " (saved)"); self.prog(1)
        else:
            seg_file = work / transcript_cache_name(c)
            cached = False
            if c["use_cache"] and seg_file.exists():
                try:
                    candidate_segs = json.loads(seg_file.read_text(encoding="utf-8"))
                    if isinstance(candidate_segs, list) and all(
                        isinstance(x, dict) and math.isfinite(float(x["start"])) and math.isfinite(float(x["end"]))
                        and 0 <= float(x["start"]) <= float(x["end"]) <= total + 0.05
                        and isinstance(x.get("text"), str) and (not needs_words(c) or words_ok(x)) for x in candidate_segs):                    segs, cached = candidate_segs, True
                    else:
                        self.log("Cached transcript was invalid; transcribing again.")
                except (OSError, ValueError, TypeError, KeyError):
                    self.log("Cached transcript was unreadable; transcribing again.")
            if cached:
                self.step(2, STEPS[1]); self.prog(1); self.step(3, STEPS[2] + " (cached)"); self.prog(1)
                self.log("Using the earlier transcript.")
            else:
                self.step(2, STEPS[1]); audio = self.audio(video); self.prog(1)
                self.step(3, STEPS[2])
                try:
                    segs = self.transcribe(audio, total)
                finally:
                    try: os.unlink(audio)
                    except OSError: pass
                if segs: seg_file.write_text(json.dumps(segs), encoding="utf-8")  # an empty one would stick: "No speech" on every retry
            if not segs: raise RuntimeError("No speech found in this video. Check that it has talking, not only music. Then check 'Spoken language' "
                                             "(leave it empty to detect it), and if 'Skip silence (VAD)' is on, try turning it off.")
            self.log(f"Transcript: {len(segs)} segments.")

            self.step(4, STEPS[3]); clips = self.pick(segs, total)
            if not clips: raise RuntimeError("No usable clips were found. Try again, or check the shortest and longest clip settings.")
            self.prog(1)
            self.keep_project(key, title, total, segs, clips, video)
        pick_only = c.get("pick_only", False)  # look at the picks now, render later from the Library
        if c["review"] or pick_only:
            drafts = {}
            if not pick_only: self.step(5, STEPS[4]); drafts = self.draft(clips, segs, video, work); self.prog(1)
            clips = self.ask_review(clips, video, total, segs, drafts)
            if pick_only: return root, []
            if not clips: raise RuntimeError("No clips were selected.")

        safe = safe_dirname(title) or key
        out = root / safe if c["subfolder"] else root
        out.mkdir(parents=True, exist_ok=True)
        self.step(6, STEPS[5]); files = self.render(clips, segs, video, work, out)
        if self.project is not None:
            self.save_project(outputs=(self.project.get("outputs") or []) + [str(f["path"]) for f in files])
        if c["write_json"]:
            manifest = out / "manifest.json"
            suffix = 2
            while manifest.exists():
                manifest = out / f"manifest_{suffix}.json"; suffix += 1
            manifest.write_text(json.dumps({"schema": 1, "app": VERSION, "title": title, "source": src, "clips": clips}, indent=2), encoding="utf-8")
        return out, files

    def pick_regions(self, video, total, work):
        """Ask for the face-cam box and the content box. The content box is optional: unmarked means the full frame."""
        c = self.c
        saved_cam, saved_main = parse_region(c["split_cam"]), parse_region(c["split_main"])
        full_frame = (0.0, 0.0, 1.0, 1.0)
        if not c["split_ask"] and saved_cam:
            self.log("Split layout: using the saved face-cam and content areas.")
            return saved_cam, saved_main or full_frame
        holder = {"ev": threading.Event(), "res": None, "video": str(video), "duration": total,
                  "saved": saved_cam, "saved_main": saved_main, "work": str(work), "cfg": c}
        self.log("Split layout: mark the face cam and the content area in the window that opened. Leave the content box unmarked to use the full frame.")
        self.emit("regions", holder)
        while not holder["ev"].wait(0.2):
            try: self.check()
            except Cancelled: self.emit("regions_cancel"); raise
        if holder["res"] is None: raise Cancelled()
        return holder["res"]

    def ask_review(self, clips, video, total, segs, drafts=None):
        holder = {"ev": threading.Event(), "res": None,
                  "duration": total, "segs": segs,
                  "min_len": self.c["min_len"], "max_len": self.c["max_len"],
                  "drafts": drafts or {}, "cfg": self.c,
                  "autosave": lambda all_clips: self.save_project(clips=all_clips),
                  "draft_one": lambda cl: self.draft_one(cl, segs, video, self.work),
                  "stop": lambda: (self.cancel.set(), self.kill())}
        self.emit("review", clips, str(video), holder)
        while not holder["ev"].wait(0.2):
            try:
                self.check()
            except Cancelled:
                self.emit("review_cancel")
                raise
        if holder["res"] is None: raise Cancelled()
        self.save_project(clips=holder["res"])
        return [x for x in holder["res"] if x["use"]]
