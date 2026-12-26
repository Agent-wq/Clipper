import copy, hashlib, json, math, os, re, shutil, subprocess, tempfile, threading, time
from collections import deque
from difflib import SequenceMatcher
from pathlib import Path
import urllib.error, urllib.request
from clipper.project import new_project, save_project
from clipper.sysutil import VERSION, WIN, kill_tree, refresh_paths, which, proc_kw, safe_dirname, split_args
from clipper.setup import ytdlp_cmd, ensure_av_compat, is_av_mismatch, av_mismatch_help, ollama_up, ollama_post, sh, have_mod
from clipper.settings import PICK_AI, PICK_EVEN, STEPS, transcript_cache_name, fmt_t, needs_words, output_stem, srt_t
from clipper.edit import words_ok, fit_filter, split_filter, cap_place, SSA_ALIGN, clip_words_edited, caption_chunks, LOUDNORM, build_caption_ass, build_overlay_ass, resolve_caption, HW_ENCODERS, ENCODER_NAMES, encoder_order, pix_fmt, fps_args
from clipper.timeline import output_time, clean_overlays, clip_keep, cut_graph, edited_length, keep_from_cuts, map_words, overlay_spans
from clipper.moments import (creator_handle, parse_region, is_hinglish, HINGLISH_PROMPT, hinglish_text,
    parse_loudness, clip_text, rerank_prompt, parse_rating, rank_windows, select_candidates,
    keyword_idf, refine_bounds, fallback_meta, clean_title, clean_tags, compose_caption, build_wm_ass,
    region_px, exclude_cam, layout_sizes, youtube_fields, post_text, face_path, track_crop, track_width, camera_x)
DRAFT_WIDTH = 360
# Every setting that changes the picture of a draft. A later feature that changes the picture must add its keys here,
# otherwise an old draft is reused.
DRAFT_KEYS = ("aspect", "out_width", "fit", "blur", "face_track",
              "split_enabled", "split_cam_pos", "split_cam_pct", "split_overlap",
              "captions", "cap_preset", "cap_font", "cap_position", "cap_size", "cap_margin", "cap_hl_color", "cap_color",
              "wm_enabled", "wm_text", "wm_position", "wm_size", "wm_opacity")

class Cancelled(Exception): pass
class OllamaError(RuntimeError): pass  # a real model error (out of memory, bad request) is not worth retrying

# ───────────────────────────── pipeline (no UI code) ─────────────────────────────
class Pipeline:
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

    @staticmethod
    def find_video(work):
        v = [p for p in work.glob("video.*") if p.stem == "video" and p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]  # not video.f137.mp4 or video.temp.mp4, which an interrupted download leaves
        return v[0] if v else None

    def cached_video(self, work):
        """The earlier download, or None. One that can't be read is deleted, so it is downloaded again."""
        video = self.find_video(work)
        if not video or not which("ffprobe"): return video
        try: self.duration(video); return video
        except RuntimeError:
            self.log("The earlier download is damaged, so it is downloaded again.")
            for f in work.glob("video.*"): f.unlink(missing_ok=True)
            return None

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

    def download(self, work):
        c, h = self.c, self.c["max_height"]
        if not c["use_cache"]:  # otherwise yt-dlp carries on from what an interrupted download left
            for f in work.glob("video.*"): f.unlink()
        cmd = (ytdlp_cmd() or ["yt-dlp"]) + ["--newline", "--no-playlist", "--write-info-json", "-f", f"bv*[height<={h}]+ba/b[height<={h}]/b",
               "--merge-output-format", "mp4", "--concurrent-fragments", "4", "-o", "video.%(ext)s"]
        ff, fp = which("ffmpeg"), which("ffprobe")  # tell yt-dlp exactly where ffmpeg is, so merging never depends on PATH
        if ff and fp and Path(ff).parent == Path(fp).parent: cmd += ["--ffmpeg-location", str(Path(ff).parent)]
        if c["cookies_browser"] != "none": cmd += ["--cookies-from-browser", c["cookies_browser"]]
        cmd += split_args(c["ytdlp_extra"]) + [self.src]
        n, parts = [0], [2]
        def on(line):
            # Count merged streams ("Downloading 1 format(s): 137+140") so a single-file
            # download fills the whole bar instead of stopping at half of it.
            f = re.search(r"format\(s\):\s*([\w.+=/-]+)", line)
            if f: parts[0] = f.group(1).count("+") + 1
            if "Destination:" in line: n[0] += 1
            m = re.search(r"\[download\]\s+([\d.]+)%", line)
            if m: self.prog(min(1, (max(n[0], 1) - 1 + float(m.group(1)) / 100) / parts[0]), f"{m.group(1)}%")
            elif "ERROR" in line: self.log(line)
        rc, out = self.run(cmd, cwd=work, on_line=on)
        v = self.find_video(work)
        if rc != 0 or not v: raise RuntimeError("Download failed:\n" + "\n".join(out[-4:]))
        return v

    def audio(self, video):
        """Extract a temporary mono 16 kHz WAV; avoid holding long audio in RAM."""
        self.check()
        ffmpeg = which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not installed or not on PATH. Open the Setup page to install it, then try again.")
        fd, audio_path = tempfile.mkstemp(prefix="clipper_audio_", suffix=".wav")
        os.close(fd)
        try:
            rc, lines = self.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", audio_path])
            if rc != 0 or not Path(audio_path).is_file() or Path(audio_path).stat().st_size <= 44:
                raise RuntimeError("Couldn't extract audio from the video: " + " | ".join(lines[-3:]))
            return audio_path
        except Cancelled:
            Path(audio_path).unlink(missing_ok=True); raise
        except Exception as e:
            try: os.unlink(audio_path)
            except OSError: pass
            raise RuntimeError(f"Could not extract audio from the video: {e}") from e

    def transcribe(self, audio, total):
        from faster_whisper import WhisperModel
        import ctranslate2
        c = self.c
        # Decode the audio once, before any model is loaded. Reading the audio does not depend on the GPU, CPU or compute type,
        # so a failure here can never be fixed by the fallbacks below. Fail once with a clear message instead.
        try:
            from faster_whisper import decode_audio
            if ensure_av_compat(): self.log("PyAV 19 or newer found: working around the option it removed (Setup > PyAV can switch to a matching version).")
            self.emit("prog", self.i, None, "Reading audio")
            wave = decode_audio(str(audio), sampling_rate=16000)
        except Cancelled: raise
        except Exception as e:
            if is_av_mismatch(e): raise RuntimeError(av_mismatch_help()) from e
            raise RuntimeError(f"Whisper could not read the audio: {e}") from e
        gpu = c["device"] == "cuda" or (c["device"] == "auto" and ctranslate2.get_cuda_device_count() > 0)
        # CPU compute types to try in order: int8 (fastest) -> int8_float32 (compat) -> float32 (safest).
        # Fall back through compatible CPU compute types if the installed CTranslate2 build rejects one.
        cpu_types = ["int8", "int8_float32", "float32"]
        last_err = None
        for use_gpu in ([True, False] if gpu else [False]):
            if use_gpu:
                attempts = [("float16", "GPU")]
            else:
                attempts = [(ct, "CPU") for ct in cpu_types]
            for compute_type, label in attempts:
                try:
                    self.log(f"Loading Whisper '{c['whisper_model']}' on {label} (compute_type={compute_type}; first use downloads it)...")
                    self.emit("prog", self.i, None, "Loading model")
                    cpu_threads = max(1, min(8, (os.cpu_count() or 4) - 1))
                    model = WhisperModel(
                        c["whisper_model"], device="cuda" if use_gpu else "cpu",
                        compute_type=compute_type, cpu_threads=cpu_threads, num_workers=1)
                    hing = is_hinglish(c["language"])
                    it, info = model.transcribe(wave, language="hi" if hing else (c["language"] or None), initial_prompt=HINGLISH_PROMPT if hing else None,
                    beam_size=c["beam_size"], vad_filter=c["vad_filter"], word_timestamps=True)  # always: saved projects and later editing need them
                    segs = []
                    for s in it:
                        self.check()
                        seg = {"start": s.start, "end": s.end, "text": hinglish_text(s.text.strip(), sentence=True) if hing else s.text.strip()}
                        seg["words"] = [{"start": w.start, "end": w.end, "word": hinglish_text(w.word) if hing else w.word} for w in (s.words or [])]
                        segs.append(seg)
                        self.prog(min(s.end / total, 1), f"{s.end / 60:.1f} of {total / 60:.1f} min")
                    return segs
                except Cancelled: raise
                except Exception as e:
                    if is_av_mismatch(e): raise RuntimeError(av_mismatch_help()) from e
                    last_err = e
                    if use_gpu:
                        self.log(f"GPU failed ({e}). Falling back to the CPU.")
                        break  # break inner loop, outer loop continues to CPU
                    else:
                        # On CPU, try the next compute_type before giving up.
                        if compute_type != cpu_types[-1]:
                            self.log(f"CPU with {compute_type} failed ({e}). Trying next mode...")
                        # If this was the last attempt, just let the loop end;
                        # the clear error message below will be shown.
        # If we get here, every attempt failed. Show a clear, actionable message.
        if last_err:
            raise RuntimeError(
                f"Whisper could not run. Last error: {last_err}\n"
                "Common fixes:\n"
                "  - If you have an NVIDIA GPU: install the CUDA 12 libraries from the Setup page (nvidia-cublas-cu12, nvidia-cudnn-cu12), then restart Clipper.\n"
                "  - If you don't have an NVIDIA GPU: go to the Transcribe settings page and set 'Run Whisper on' to 'cpu' (not 'auto').\n"
                "  - If you still get 'mkl_malloc: failed to allocate memory', close other apps to free RAM, or use a smaller Whisper model (tiny or base)."
                + ("\n  - If the error mentions a missing DLL: install the Microsoft Visual C++ Redistributable (winget install -e --id Microsoft.VCRedist.2015+.x64), then restart Clipper." if WIN else "")
            ) from last_err
        return []

    # picking moments
    def pick(self, segs, total):
        n = self.c["num_clips"]
        if self.c["pick_mode"] != PICK_EVEN: return self.smart_pick(segs, total)
        self.log("Spreading clips evenly.")
        return self.finish([{"start": total * (k + .5) / n} for k in range(n)], segs, total)

    def ask(self, prompt, tag, key="clips"):  # key=None returns the whole JSON object instead of one list
        c, host = self.c, self.c["ollama_host"].rstrip("/")
        for attempt in range(1, c["ai_retries"] + 1):
            text, tokens = "", 0
            body = {"model": c["ollama_model"], "prompt": prompt, "format": "json", "stream": True,
                    "options": {"num_ctx": c["num_ctx"], "temperature": c["temperature"]}}
            try:
                with ollama_post(host, "/api/generate", body, 900) as r:
                    for line in r:
                        self.check()
                        if not line.strip(): continue
                        d = json.loads(line)
                        if "error" in d: raise OllamaError("Ollama: " + d["error"])
                        text += d.get("response", ""); tokens += 1
                        if tokens % 5 == 0: self.emit("prog", self.i, None, f"AI thinking, {tag}, {tokens} tokens")
                        if d.get("done"): break
            except Cancelled:
                raise
            except OllamaError:
                raise  # a real model error will not fix itself; don't waste retries on it
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise RuntimeError(f"Model '{c['ollama_model']}' isn't installed. Download it on the AI picker page, or run: ollama pull {c['ollama_model']}") from None
                detail = e.read(200).decode(errors="replace")
                if attempt < c["ai_retries"]:
                    self.log(f"Ollama request failed ({e.code}; attempt {attempt}/{c['ai_retries']}); retrying...")
                    self.check(); time.sleep(min(attempt, 3)); self.check(); continue
                raise RuntimeError(f"Ollama error {e.code}: {detail}") from None
            except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
                if attempt < c["ai_retries"]:
                    self.log(f"Ollama stream failed ({e}; attempt {attempt}/{c['ai_retries']}); retrying...")
                    self.check(); time.sleep(min(attempt, 3)); self.check(); continue
                raise RuntimeError(f"Ollama request failed after {attempt} attempt(s): {e}") from e
            try:
                payload = json.loads(text)
                if key is None:
                    if isinstance(payload, dict): return payload
                    raise ValueError("JSON response was not an object")
                clips = payload.get(key) if isinstance(payload, dict) else None
                if isinstance(clips, list):
                    return clips
                raise ValueError(f"JSON response did not contain a {key} list")
            except (ValueError, TypeError, AttributeError):
                self.log(f"Bad AI output (attempt {attempt}). Retrying...")
        return []

    # smart picker -------------------------------------------------------------------------------
    def loudness(self, hop=0.5):
        """RMS level every `hop` seconds from the video's audio (cached next to the video); None when it can't be measured."""
        f = self.work / f"loudness_{hop}.json"
        if self.c["use_cache"] and f.is_file():
            try:
                v = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(v, list) and len(v) >= 10 and all(isinstance(x, (int, float)) for x in v): return v
            except (OSError, ValueError): pass
        try:
            rc, lines = self.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-vn", "-af",
                                  f"aresample=16000,asetnsamples=n={int(16000 * hop)}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                                  "-f", "null", "-"], keep=None)
        except RuntimeError: return None
        vals = parse_loudness(lines)
        if rc != 0 or len(vals) < 10:
            self.log("Audio energy couldn't be measured, so moments are ranked on the transcript only."); return None
        try: f.write_text(json.dumps([round(x, 1) for x in vals]), encoding="utf-8")
        except OSError: pass
        return vals

    def rerank(self, cands, segs):
        """Ask the AI to rate the candidates and write their metadata. Returns {candidate index: (score, metadata)}."""
        c = self.c
        items = [(k + 1, w["end"] - w["start"], clip_text(" ".join(s["text"].strip() for s in segs[w["i"]:w["j"] + 1]))) for k, w in enumerate(cands)]
        budget, batches, cur, size = int(max(c["num_ctx"] - 2500, 1500) * 3), [], [], 0
        for it in items:
            if cur and size + len(it[2]) > budget: batches.append(cur); cur, size = [], 0
            cur.append(it); size += len(it[2]) + 40
        batches.append(cur)
        ids, out = {it[0] for it in items}, {}
        for b, batch in enumerate(batches, 1):
            self.check()
            for raw in self.ask(rerank_prompt(batch, c), f"rating {b}/{len(batches)}"):
                r = parse_rating(raw, {it[0] for it in batch} & ids)
                if r and r[0] - 1 not in out: out[r[0] - 1] = (r[1], r[2])
            self.prog(0.2 + 0.7 * b / len(batches), f"rating {b}/{len(batches)}")
        self.log(f"AI rated {len(out)} of {len(cands)} candidates.")
        return out

    def smart_pick(self, segs, total):
        c, n = self.c, self.c["num_clips"]
        loud = self.loudness() if self.video else None
        self.prog(0.1, "scoring moments")
        wins = rank_windows(segs, total, c["min_len"], c["max_len"], loud)
        if len(wins) < max(3, n): wins = rank_windows(segs, total, c["min_len"], c["max_len"], loud, relaxed=True) or wins  # transcript without sentence punctuation
        if not wins:
            self.log("Smart picker: no clip of the requested length fits this transcript (check the shortest and longest clip settings). Spreading clips evenly.")
            return self.finish([{"start": total * (k + .5) / n} for k in range(n)], segs, total)
        cands = select_candidates(wins, min(24, max(n * 3, 8)))
        self.log(f"Smart picker: scored {len(wins)} possible clips ({'audio and transcript' if loud else 'transcript only'}); {len(cands)} strong candidates.")
        rated = {}
        if c["pick_mode"] == PICK_AI:
            if ollama_up(c["ollama_host"].rstrip("/")):
                try: rated = self.rerank(cands, segs)
                except (OllamaError, RuntimeError) as e: self.log(f"The AI rating failed ({e}). Using the audio and transcript scores only.")
            else: self.log("Ollama isn't reachable, so clips are chosen from the audio and transcript scores only.")
        ranked = []
        for k, w in enumerate(cands):
            llm = rated[k][0] if k in rated else None
            ranked.append((0.35 * w["heur"] + 0.65 * llm if llm is not None else w["heur"] * (0.85 if rated else 1.0), k, llm))
        ranked.sort(reverse=True)
        gate, out, used, sigs, skipped = c["pick_min_score"], [], [], [], 0
        for final, k, llm in ranked:
            if len(out) >= n: break
            if rated and (llm if llm is not None else final) < gate: skipped += 1; continue
            clip = self.make_clip(cands[k], segs, total, final, rated.get(k, (None, None))[1])
            sig = self._content_signature(clip["start"], clip["end"], segs)
            if any(clip["start"] < ue and clip["end"] > us for us, ue in used) or any(self._similar_content(sig, s) for s in sigs): continue
            out.append(clip); used.append((clip["start"], clip["end"])); sigs.append(sig)
        if not out and ranked:
            self.log("No moment reached the minimum AI score, so the best one is used anyway.")
            clip = self.make_clip(cands[ranked[0][1]], segs, total, ranked[0][0], rated.get(ranked[0][1], (None, None))[1]); out.append(clip)
        if len(out) < n: self.log(f"Only {len(out)} moment(s) were strong enough" + (f" ({skipped} rated below {gate:g})" if skipped else "") + ".")
        for k, cl in enumerate(out, 1): self.log(f"Clip {k}: {cl['score']}/10, {fmt_t(cl['start'])} to {fmt_t(cl['end'])}: {cl['title']}")
        return out

    def idf(self, segs):
        if getattr(self, "_idf", None) is None or self._idf[0] is not segs: self._idf = (segs, keyword_idf(segs))
        return self._idf[1]

    def make_clip(self, w, segs, total, final, meta):
        """A finished clip dict: refined start and end plus title, hook, caption, hashtags and keywords."""
        c = self.c
        a, b = refine_bounds(w, segs, c["min_len"], total)
        a, b = max(0.0, a - max(0.0, float(c["pad_start"]))), min(total, b + max(0.0, float(c["pad_end"])))
        fb, m = fallback_meta(" ".join(s["text"].strip() for s in segs[w["i"]:w["j"] + 1]), self.idf(segs)), meta or {}
        title = clean_title(m.get("title")) or fb["title"]
        caption = (m.get("caption") or "").strip() or fb["caption"]
        extras = [t for t in re.split(r"[\s,]+", c["extra_hashtags"]) if t.strip("#")]
        tags = clean_tags(m.get("hashtags") or fb["hashtags"], extras, c["hashtag_count"])
        credit = f"Credit: {self.creator}" if c["credit_line"] and self.creator else ""
        return {"start": a, "end": b, "title": title, "description": compose_caption(caption, tags, credit), "use": True, "score": round(final, 1),
                "hook": m.get("hook", "").strip(), "hashtags": tags, "keywords": m.get("keywords") or fb["keywords"], "why": w.get("why", []), "ratings": m.get("ratings", {})}

    def snap(self, start, segs, total):
        c = self.c
        i = min(range(len(segs)), key=lambda k: abs(segs[k]["start"] - start))
        if not c["snap"]: return start, min(total, start + (c["min_len"] + c["max_len"]) / 2), i
        a, j = segs[i]["start"], i
        while j < len(segs) - 1 and segs[j]["end"] - a < c["min_len"]: j += 1
        while j > i and segs[j]["end"] - a > c["max_len"]: j -= 1
        return a, segs[j]["end"], i

    @staticmethod
    def _content_signature(start, end, segs):
        """Build a normalized transcript signature for a candidate time range."""
        words = []
        for segment in segs:
            try:
                if float(segment["end"]) > start and float(segment["start"]) < end:
                    words.extend(re.findall(r"\w+", str(segment.get("text", "")).lower()))
            except (KeyError, TypeError, ValueError):
                continue
        return words

    @staticmethod
    def _similar_content(left, right):
        """Conservative duplicate test; short clips need near-identical wording."""
        if not left or not right:
            return False
        a, b = " ".join(left), " ".join(right)
        if min(len(left), len(right)) < 8:
            return a == b
        # Compare token sets and sequence similarity; require a high threshold to
        # avoid discarding distinct moments that merely share common vocabulary.
        sa, sb = set(left), set(right)
        jaccard = len(sa & sb) / max(1, len(sa | sb))
        sequence = SequenceMatcher(None, a, b, autojunk=False).ratio()
        return jaccard >= 0.82 or sequence >= 0.90

    def finish(self, cands, segs, total):
        c, out, used, used_content = self.c, [], [], []
        rejected = {}

        def reject(reason):
            rejected[reason] = rejected.get(reason, 0) + 1

        # A missing transcript cannot be snapped safely. Return no AI-picked clips
        # rather than letting an empty segment list crash the whole pipeline.
        if not segs:
            self.log("AI selection skipped: the transcript contains no usable segments.")
            return []
        try:
            total = float(total)
            if not math.isfinite(total) or total <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            self.log("AI selection skipped: the video duration is invalid.")
            return []

        # Normalize and validate before sorting. In particular, do not call .get()
        # on arbitrary Ollama output or allow NaN scores to affect sort ordering.
        valid = []
        if not isinstance(cands, (list, tuple)):
            cands = []
            reject("response was not a candidate list")
        for candidate in cands:
            if not isinstance(candidate, dict):
                reject("candidate was not an object")
                continue
            try:
                start = float(candidate["start"])
                if not math.isfinite(start) or start < 0 or start >= total:
                    reject("start timestamp was outside the video")
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                reject("start timestamp was missing or invalid")
                continue

            raw_score = candidate.get("score", 5)
            try:
                score = float(raw_score)
                if not math.isfinite(score) or not 1 <= score <= 10:
                    reject("score was outside 1-10 or invalid")
                    continue
            except (TypeError, ValueError, OverflowError):
                reject("score was outside 1-10 or invalid")
                continue
            valid.append((score, start, candidate))

        for score, start, candidate in sorted(valid, key=lambda item: -item[0]):
            try:
                a, b, i = self.snap(start, segs, total)
                a, b = float(a), float(b)
                if not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= total):
                    reject("snapped clip boundaries were invalid")
                    continue
                signature = self._content_signature(a, b, segs)
                if any(self._similar_content(signature, previous) for previous in used_content):
                    reject("repeated transcript content")
                    continue
                title = str(candidate.get("title") or " ".join(segs[i]["text"].split()[:6])).strip()
                desc = str(candidate.get("description") or f"{title}\n\n#reels #shorts #fyp #viral #video").strip()
                pad_start = max(0.0, float(c["pad_start"]))
                pad_end = max(0.0, float(c["pad_end"]))
                clip_start = max(0.0, a - pad_start)
                clip_end = min(total, b + pad_end)
                if not (math.isfinite(clip_start) and math.isfinite(clip_end) and clip_start < clip_end):
                    reject("final clip boundaries were invalid")
                    continue
                # A candidate that overlaps an already selected clip is trimmed to fit,
                # losing as little as possible; only what still collides is dropped.
                for used_start, used_end in used:
                    if clip_start < used_end and clip_end > used_start:
                        if b <= used_start: clip_end = used_start           # sits before the old clip: shave the tail
                        elif a >= used_end: clip_start = used_end           # starts after the old clip: shave the head
                        elif used_end - clip_start <= clip_end - used_start: clip_start = used_end
                        else: clip_end = used_start
                if clip_end - clip_start < min(c["min_len"], b - a):
                    reject("duplicate or overlapping clip after trimming")
                    continue
                if any(clip_start < used_end and clip_end > used_start for used_start, used_end in used):
                    reject("duplicate or overlapping clip after padding")  # safety net
                    continue
            except (IndexError, KeyError, TypeError, ValueError, OverflowError):
                reject("candidate could not be converted into a clip")
                continue
            used.append((clip_start, clip_end))
            used_content.append(signature)
            out.append({"start": clip_start, "end": clip_end, "title": title, "description": desc, "use": True})
            if len(out) >= c["num_clips"]: break

        if rejected:
            details = "; ".join(f"{count} {reason}" for reason, count in rejected.items())
            self.log(f"AI selection: rejected {sum(rejected.values())} candidate(s) ({details}).")
        self.log(f"AI selection: kept {len(out)} of {len(cands)} candidate(s).")
        return sorted(out, key=lambda x: x["start"])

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

    # rendering
    def fit_expr(self, W, H, c=None): return fit_filter(c or self.c, W, H)
    def split_expr(self, W, H, pre, lay, c=None): return split_filter(c or self.c, W, H, pre, lay)

    def vf(self, W, H, sub, pre="", ass=None, wm=None, layout=None, track=False, ov=None, c=None):
        c = c or self.c  # drafts pass a copy of the settings scaled to their size
        if layout: fit = self.split_expr(W, H, pre, layout, c)
        else: 
            fit = f"scale={W}:{H},setsar=1" if track else self.fit_expr(W, H, c)  # when tracking, `pre` already cuts the right shape
            if pre: fit = pre + "," + fit
        if sub:
            p = resolve_caption(c); h = p["color"]
            al, mv = cap_place(c, H, layout)
            font = re.sub(r"[,'\r\n]", " ", str(c["cap_font"])).strip() or "Arial"
            fit += (f",subtitles={sub}:force_style='FontName={font},FontSize={c['cap_size']},Alignment={SSA_ALIGN[al]},Outline={p['outline']:g},"
                    f"Bold={int(p['bold'])},MarginV={mv:.0f},PrimaryColour=&H00{h[4:6]}{h[2:4]}{h[0:2]}'")
        if ass: fit += ",ass=" + ass
        if ov: fit += ",ass=" + ov
        if wm: fit += ",ass=" + wm
        return fit

    # auto-edit: ffmpeg pieces
    _filters = {}  # ffmpeg path -> its filter list, so drafts don't ask again every time

    @staticmethod
    def has_filter(name):
        exe = which("ffmpeg")
        listed = Pipeline._filters.get(exe)
        if listed is None:
            listed = sh(["ffmpeg", "-hide_banner", "-filters"], timeout=20)[1]
            if exe and listed: Pipeline._filters[exe] = listed
        return re.search(r"^\s*\S+\s+%s\s" % re.escape(name), listed, re.M) is not None

    @staticmethod
    def has_audio(path):
        ffprobe = which("ffprobe")
        if not ffprobe: return True
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                               capture_output=True, timeout=20, **proc_kw())
            return bool(r.stdout.strip())
        except (subprocess.SubprocessError, OSError): return True

    @staticmethod
    def dims(path):
        """(width, height) of the video as ffmpeg sees it, honouring phone rotation; None when unreadable."""
        ffprobe = which("ffprobe")
        if not ffprobe: return None
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation:stream_tags=rotate",
                                "-of", "json", str(path)], capture_output=True, timeout=20, **proc_kw())
            s = json.loads(r.stdout)["streams"][0]
            w, h, rot = int(s["width"]), int(s["height"]), 0
            for sd in s.get("side_data_list") or []:
                if "rotation" in sd: rot = int(float(sd["rotation"]))
            rot = rot or int(float((s.get("tags") or {}).get("rotate", 0)))
            return (h, w) if abs(rot) % 180 == 90 else (w, h)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError, TypeError): return None

    def face_samples(self, video, a, length, sd, fps=2.0, w=480, debug=None):
        """Where the main face is, every 1/fps second of the clip: (time, centre as a fraction of the picture width), or None when no face was seen.
        Looks at a small grey copy of the video, so it is fast and uses no GPU. debug: a list that receives (grey picture, face box or None) per frame."""
        import cv2, numpy as np
        if not hasattr(cv2, "CascadeClassifier"): raise RuntimeError("This OpenCV has no face detector (OpenCV 5 removed it). Install opencv-python-headless<5")
        h = max(2, round(w * sd[1] / sd[0] / 2) * 2)
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if cascade.empty(): raise RuntimeError("OpenCV's face model couldn't be loaded")
        kw = {k: v for k, v in proc_kw().items() if k not in ("encoding", "errors")}  # raw bytes, not text
        p = self.proc = subprocess.Popen([which("ffmpeg") or "ffmpeg", "-v", "error", "-ss", str(a), "-t", str(length), "-i", str(video),
                                          "-vf", f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
        data = p.stdout.read(); p.wait(); self.proc = None; self.check()
        n = len(data) // (w * h)
        if n < 2: raise RuntimeError("couldn't read pictures from the video")
        frames = np.frombuffer(data, np.uint8)[:n * w * h].reshape(n, h, w)
        out, prev = [], None
        for k in range(n):
            self.check()
            faces = cascade.detectMultiScale(cv2.equalizeHist(frames[k]), 1.1, 5, minSize=(w // 24, w // 24))
            cx, box = None, None
            if len(faces):  # the biggest face, preferring the one near where the face was last seen
                r = max(faces, key=lambda r: r[2] * r[3] / (0.2 + (abs((r[0] + r[2] / 2) / w - prev) if prev is not None else 0)))
                cx = (r[0] + r[2] / 2) / w; prev = cx; box = tuple(int(v) for v in r)
            out.append((k / fps, cx))
            if debug is not None: debug.append((frames[k], box))
        return out

    def face_debug_video(self, shots, path, sw, cw, fps, out_file):
        """Saves what the face tracker saw: green box = the face it found, blue box = the part of the picture that is kept (when there is a path)."""
        import cv2
        tmp = Path(tempfile.mkdtemp(prefix="clipper_dbg_"))
        try:
            for k, (gray, box) in enumerate(shots):
                img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR); h, w = gray.shape
                if path:
                    ww = round(cw / sw * w); x0 = max(0, min(round(camera_x(path, k / fps) * w - ww / 2), w - ww))
                    cv2.rectangle(img, (x0, 0), (x0 + ww - 1, h - 1), (255, 128, 0), 3)
                if box: cv2.rectangle(img, (box[0], box[1]), (box[0] + box[2], box[1] + box[3]), (0, 255, 0), 2)
                cv2.imwrite(str(tmp / f"{k:05d}.png"), img)
            rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(tmp / "%05d.png"), "-r", "10",
                              "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_file)])
        finally: shutil.rmtree(tmp, ignore_errors=True)
        return rc == 0

    def face_lead(self, video, a, length, sd, W, H, debug_file=None):
        """For one clip: (crop filter that follows the speaker's face, size of the picture it leaves), or None for no tracking."""
        cw = track_width(sd[0], sd[1], W, H)
        if cw >= sd[0]: return None  # the video is not wider than the output, nothing to cut
        shots = [] if debug_file else None
        try: samples = self.face_samples(video, a, length, sd, debug=shots)
        except Cancelled: raise
        except ImportError:
            self.log("Face tracking needs OpenCV. Install it on the Setup page. Using the normal fit mode."); return None
        except Exception as e:
            self.log(f"Face tracking failed ({e}). Using the normal fit mode."); return None
        path = face_path(samples)
        if debug_file:
            self.log("Face positions (second: % from the left): " + "  ".join(f"{t:.1f}s:{cx * 100:.0f}%" if cx is not None else f"{t:.1f}s:-" for t, cx in samples[:40]))
            try: self.log(f"Face debug video saved: {debug_file}" if self.face_debug_video(shots, path, sd[0], cw, 2.0, debug_file) else "Couldn't save the face debug video.")
            except Cancelled: raise
            except Exception as e: self.log(f"Couldn't save the face debug video ({e}).")
        if not path:
            self.log("No face found in this clip, so the normal fit mode is used."); return None
        self.log(f"Face tracking: a face in {sum(cx is not None for _, cx in samples)} of {len(samples)} frames, {len(path[1])} camera move(s).")
        return track_crop(path, sd[0], sd[1], cw), (cw, sd[1])

    def edit_cmd(self, a, length, video, W, H, ass, codec, out_path, wm=None, layout=None, lead="", keep=None, sub=None, audio=True, ov=None, images=None):
        c = self.c
        pre = "" if keep else lead  # with cuts, the face crop already ran before the cut
        head, vin, ain = "", "[0:v]", "[0:a:0]"
        if keep:  # cuts: the face crop runs on the whole clip first, then the kept parts are joined; everything after works on the joined clip
            src = "[0:v]"
            if lead: head += "[0:v]" + lead + "[vt];"; src = "[vt]"
            cut, vin, ain = cut_graph(keep, src, audio=audio)
            head += cut + ";"
        graph = head + vin + self.vf(W, H, sub, pre, ass, wm, layout, track=bool(lead), ov=ov) + "[v]"
        ag = False
        if keep and ain: graph += ";" + ain + (LOUDNORM if c["loudnorm"] else "anull") + "[aout]"; ag = True
        vmap, img_in = "[v]", []
        for j, im in enumerate(images or []):  # picture overlays, each shown only while its spans are active
            n = 1 + j
            img_in += ["-loop", "1", "-t", "%.3f" % length, "-i", str(im["path"])]
            enable = "+".join("between(t,%.3f,%.3f)" % s for s in im["spans"])
            graph += (";[%d:v]format=rgba,scale=%d:-2[i%d];%s[i%d]overlay=x='max(0,min(W-w,%.4f*W-w/2))':y='max(0,min(H-h,%.4f*H-h/2))':enable='%s':shortest=1[o%d]"
                      % (n, max(8, round(W * im["scale"])), j, vmap, j, im["x"], im["y"], enable, j))
            vmap = "[o%d]" % j
        aud = ["-c:a", "aac", "-b:a", c["audio_bitrate"]] + (["-af", LOUDNORM] if c["loudnorm"] and not ag else [])
        return ["ffmpeg", "-n", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video), *img_in,
                "-filter_complex", graph, "-map", vmap, "-map", "[aout]" if ag else "0:a:0?", *codec, "-pix_fmt", pix_fmt(codec), *aud,
                "-movflags", "+faststart", *fps_args(c), *split_args(c["extra_ffmpeg"]), str(out_path)]

    # shared by the drafts and the final render, so both frame the clip the same way
    def output_size(self, width):
        rw, rh = map(int, self.c["aspect"].split(":"))
        W = width // 2 * 2
        return W, round(W * rh / rw / 2) * 2

    def prepare(self, clips, video, width=None, quiet=False):
        """Everything about the picture that is the same for all clips. width=None means the final output width."""
        c, log = self.c, (lambda m: None) if quiet else self.log
        full = self.output_size(c["out_width"])
        W, H = self.output_size(width) if width else full
        # blur is measured in pixels, so a smaller picture needs less of it
        sized = c if W == full[0] else dict(c, out_width=W, blur=max(1, round(c["blur"] * W / full[0])))
        animated = needs_words(c)
        has_ass = (animated or bool(self.wm_text) or any(cl.get("overlays") for cl in clips)) and self.has_filter("ass")
        if animated and not has_ass: log("This ffmpeg build has no ASS (libass) support, so animated captions are shown as plain subtitles.")
        wm = None
        if self.wm_text:
            if has_ass: wm = build_wm_ass(c, W, H, self.wm_text)
            else: log("This ffmpeg build has no ASS (libass) support, so the watermark is skipped.")
        split = bool(c["split_enabled"] and self.regions)
        sd = self.dims(video) if split or c["face_track"] else None
        layout = None
        if split:
            if sd:
                cam_px = region_px(self.regions[0], *sd)
                main_frac = self.regions[1] if len(self.regions) > 1 and self.regions[1] else (0.0, 0.0, 1.0, 1.0)
                main_px, patch, how = exclude_cam(region_px(main_frac, *sd), cam_px, c["split_overlap"])
                layout = {"cam": cam_px, "main": main_px, "patch": patch, "cam_h": layout_sizes(sized)[2], "top": c["split_cam_pos"] == "top"}
                if how == "crop": log("The face cam is on top of the content box, so the content panel uses only the part without the cam.")
                elif how == "fill": log("The face cam is on top of the content box, so it is painted over in the content panel.")
                if cam_px[2] * 2.5 < full[0]:
                    log(f"The face cam is only {cam_px[2]} px wide in the source and gets stretched to {full[0]} px, so it will look soft. A higher download quality helps.")
            else: log("Couldn't read the video size, so the split layout is skipped.")
        return {"c": sized, "W": W, "H": H, "full": full, "sd": sd, "layout": layout, "animated": animated, "has_ass": has_ass, "wm": wm}

    def clip_lead(self, shot, video, a, length, debug_file=None):
        """Face-following crop for one clip ("" for none). Found at the final size and remembered."""
        if not (self.c["face_track"] and not shot["layout"] and shot["sd"]): return ""
        key = (round(a, 2), round(a + length, 2))
        if debug_file or key not in self.leads:
            got = self.face_lead(video, a, length, shot["sd"], *shot["full"], debug_file)
            self.leads[key] = got[0] if got else ""
        return self.leads[key]

    def caption_files(self, shot, segs, cl, words, rebuild, length, work, stem):
        """Write the caption files for one clip. Returns (plain .srt name or None, animated .ass name or None), relative to work."""
        a, b = cl["start"], cl["end"]
        rows = [s for s in segs if s["end"] > a and s["start"] < b]
        if rebuild:  # plain captions are rebuilt from the corrected or cut words
            rows = [{"start": a + ch[0][0], "end": a + ch[-1][1], "text": " ".join(w[2] for w in ch)}
                    for ch in caption_chunks(words, 8, 42)]
        sub = ass = None
        if self.c["captions"] and rows:
            sub = stem + ".srt"
            (work / sub).write_text("".join(f"{n}\n{srt_t(s['start'] - a)} --> {srt_t(min(s['end'], b) - a)}\n{s['text']}\n\n" for n, s in enumerate(rows, 1)), encoding="utf-8")
        if shot["animated"] and shot["has_ass"]:
            text = build_caption_ass(shot["c"], shot["W"], shot["H"], length, words, shot["layout"])
            if text: ass = stem + ".ass"; (work / ass).write_text(text, encoding="utf-8")
        return sub, ass

    # drafts: small quick previews without cuts and overlays (those are applied by the editor and the final render)
    def draft_path(self, segs, cl, work):
        key = {"v": 3, "keys": {k: self.c.get(k) for k in DRAFT_KEYS}, "style": resolve_caption(self.c), "start": round(cl["start"], 2), "end": round(cl["end"], 2),
               "words": clip_words_edited(segs, cl), "wm": self.wm_text,
               "regions": self.regions if self.c["split_enabled"] else None,
               "cv": bool(self.c["face_track"]) and have_mod("cv2")}
        return work / "drafts" / f"draft_{hashlib.sha1(json.dumps(key).encode()).hexdigest()[:16]}.mp4"

    def draft(self, clips, segs, video, work):
        """A draft of every clip. Returns {clip index: path}; a clip whose draft fails is left out."""
        out, shot = {}, None
        for i, cl in enumerate(clips):
            self.check()
            path = self.draft_path(segs, cl, work)
            if not path.is_file():
                shot = shot or self.prepare(clips, video, DRAFT_WIDTH)
                self.log(f"Drafting clip {i + 1} of {len(clips)}...")
                def on(line, i=i, length=cl["end"] - cl["start"]):
                    m = re.match(r"out_time_us=(\d+)", line)
                    if m: self.prog(min(1, (i + int(m.group(1)) / 1e6 / length) / len(clips)), f"clip {i + 1} of {len(clips)}")
                if not self.render_draft(shot, segs, cl, video, work, path, on): continue
            out[i] = str(path)
            self.prog((i + 1) / len(clips), f"clip {i + 1} of {len(clips)}")
        return out

    def draft_one(self, cl, segs, video, work):
        """The draft of one clip, rendered only when something that shows in it has changed. None when it can't be rendered."""
        path = self.draft_path(segs, cl, work)
        if path.is_file(): return str(path)
        shot = self.prepare([cl], video, DRAFT_WIDTH, quiet=True)
        return str(path) if self.render_draft(shot, segs, cl, video, work, path) else None

    def render_draft(self, shot, segs, cl, video, work, path, on_line=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        a, length, stem = cl["start"], cl["end"] - cl["start"], "drafts/" + path.stem
        lead = self.clip_lead(shot, video, a, length)
        sub, ass = self.caption_files(shot, segs, cl, clip_words_edited(segs, cl), bool(cl.get("cap_edit")), length, work, stem)
        wm = None
        if shot["wm"]: wm = stem + "_wm.ass"; (work / wm).write_text(shot["wm"], encoding="utf-8")
        part = path.with_name(path.stem + ".part.mp4")  # an interrupted draft must never look finished
        try:
            for use_ass, use_sub in ([(ass, None)] if ass else []) + [(None, sub)]:
                vf = self.vf(shot["W"], shot["H"], use_sub, pre=lead, ass=use_ass, wm=wm, layout=shot["layout"], track=bool(lead), c=shot["c"])
                cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video),
                       "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                       "-movflags", "+faststart", str(part)]
                rc, lines = self.run(cmd, cwd=work, on_line=on_line)
                if rc == 0 and part.is_file() and part.stat().st_size > 0:
                    os.replace(part, path); return True
                self.log("Draft failed: " + " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:])
            return False
        finally:
            part.unlink(missing_ok=True)
            for f in (sub, ass, wm):
                if f: (work / f).unlink(missing_ok=True)

    def codec_args(self):
        q = str(self.c["quality"])
        return {"nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", q, "-b:v", "0"],
                "amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", q, "-qp_p", q],
                "qsv": ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", q],
                "x264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", q]}

    _hw = {}  # (ffmpeg path, quality) -> GPU encoders that work, so each job doesn't test them again

    def usable_encoders(self):
        """Hardware encoders that really work here. ffmpeg lists them even without the hardware, so each gets one tiny test
        encode with the arguments of a real render, and a broken one fails once instead of once per clip."""
        key = (which("ffmpeg"), str(self.c["quality"]))
        if self.hw is None: self.hw = Pipeline._hw.get(key)
        if self.hw is None:
            listed, codecs = sh(["ffmpeg", "-hide_banner", "-encoders"])[1], self.codec_args()
            usable, broken = [], []
            for name in HW_ENCODERS:
                if f"h264_{name}" not in listed: continue
                rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                                  *codecs[name], "-pix_fmt", pix_fmt(codecs[name]), "-f", "null", "-"])
                (usable if rc == 0 else broken).append(name)
            self.hw = usable
            if key[0] and usable: Pipeline._hw[key] = usable  # a failure is tested again: a driver update can fix it
            if broken: self.log("GPU encoders that don't work on this computer: " + ", ".join(ENCODER_NAMES[n] for n in broken) + ".")
        return self.hw

    def encoders(self):
        """(encoders to try in order, their ffmpeg arguments)."""
        choice = self.c["encoder"]
        usable = [] if choice == "x264" else self.usable_encoders()
        if choice not in ("auto", "x264") and choice not in usable:
            self.log(f"{ENCODER_NAMES[choice]} isn't usable here, so the CPU encoder is used.")
        return encoder_order(choice, usable), self.codec_args()

    def overlay_layers(self, overlays, a, keep, length):
        """(text overlays, picture overlays) that show in the finished clip, each with its time spans."""
        texts, images = [], []
        for o in clean_overlays(overlays):
            spans = overlay_spans(o, a, keep, length)
            if not spans: continue
            if o["kind"] == "text": texts.append(dict(o, spans=spans))
            elif Path(o["path"]).is_file(): images.append(dict(o, spans=spans))
            else: self.log(f"Overlay image not found, skipped: {o['path']}")
        return texts, images

    # the Editor tab: any video file, cut and decorated, with its picture left as it is
    def even_dims(self, path):
        sd = self.dims(path)
        if not sd: raise RuntimeError("Couldn't read a video picture from that file.")
        return max(2, sd[0] // 2 * 2), max(2, sd[1] // 2 * 2)

    def ffmpeg_to(self, cmd, part, out, length, on_prog=None, cwd=None):
        """Run a command that writes `part`, and move it to `out` only when it finished. Returns "" or ffmpeg's error."""
        def on(line):
            m = re.match(r"out_time_us=(\d+)", line)
            if m and on_prog: on_prog(int(m.group(1)) / 1e6 / length)
        try:
            rc, lines = self.run(cmd, cwd=cwd, on_line=on)
            if rc == 0 and part.is_file() and part.stat().st_size > 0:
                os.replace(part, out); return ""
            return " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:] or "ffmpeg failed"
        finally:
            if self.proc:  # cancelled: ffmpeg must be gone before its file can be removed on Windows
                self.kill()
                try: self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired: pass
            part.unlink(missing_ok=True)

    def proxy(self, path, out, on_prog=None):
        """A small copy of a video to edit on. Returns (length, (width, height) of the original, font for text overlays)."""
        length, (W, H) = self.duration(path), self.even_dims(path)
        k = min(1.0, DRAFT_WIDTH / min(W, H))
        part = out.with_name(out.stem + ".part.mp4")
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", f"scale={round(W * k / 2) * 2}:{round(H * k / 2) * 2},setsar=1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(part)]
        err = self.ffmpeg_to(cmd, part, out, length, on_prog)
        if err: raise RuntimeError("Couldn't open that video: " + err)
        return length, (W, H), self.c["cap_font"]

    def export_edited(self, path, cuts, overlays, out, on_prog=None):
        """Render a video file with cuts (removed ranges, seconds) and overlays applied, keeping its own size and framing."""
        path, out = Path(path).resolve(), Path(out).resolve()
        length, (W, H) = self.duration(path), self.even_dims(path)
        keep = None
        if cuts:
            keep = clip_keep({"start": 0.0, "end": length, "cuts": cuts})
            if not keep and not keep_from_cuts(cuts, 0.0, length): raise RuntimeError("These cuts remove the whole video.")
        elen = edited_length(keep) if keep else length
        texts, images = self.overlay_layers(overlays, 0.0, keep, length)
        self.c = dict(self.c, fit="bars")  # the picture already has its shape
        wm_text = self.c["wm_text"] if self.c["wm_enabled"] else ""
        has_ass = bool(texts or wm_text) and self.has_filter("ass")
        if (texts or wm_text) and not has_ass: self.log("This ffmpeg build has no ASS (libass) support, so text and the watermark are skipped.")
        work = Path(tempfile.mkdtemp(prefix="clipper_export_"))
        part = out.with_name(f"{out.stem}.{work.name[-6:]}.part.mp4")
        try:
            ov = wm = None
            if has_ass:
                text = build_overlay_ass(self.c, W, H, texts)
                if text: ov = "ov.ass"; (work / ov).write_text(text, encoding="utf-8")
                if wm_text: wm = "wm.ass"; (work / wm).write_text(build_wm_ass(self.c, W, H, wm_text), encoding="utf-8")
            order, codecs = self.encoders()
            has_aud = self.has_audio(path)
            for enc in order:
                cmd = self.edit_cmd(0, length, path, W, H, None, codecs[enc], part, wm, keep=keep, audio=has_aud, ov=ov, images=images)
                err = self.ffmpeg_to(cmd, part, out, elen, on_prog, cwd=work)
                if not err: return str(out)
                self.log(f"{enc} failed: {err}")
            raise RuntimeError("The video couldn't be exported. The log on the Progress page says why.")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def render(self, clips, segs, video, work, out):
        c = self.c
        order, codecs = self.encoders()
        audio = ["-c:a", "aac", "-b:a", c["audio_bitrate"]] + (["-af", LOUDNORM] if c["loudnorm"] else [])
        shot = self.prepare(clips, video)
        W, H, layout, has_ass = shot["W"], shot["H"], shot["layout"], shot["has_ass"]
        wm = None
        if shot["wm"]: wm = "wm.ass"; (work / wm).write_text(shot["wm"], encoding="utf-8")
        has_aud = self.has_audio(video)
        files = []
        for k, cl in enumerate(clips, 1):
            a, b = cl["start"], cl["end"]; length = b - a
            lead = self.clip_lead(shot, video, a, length, out / f"face_debug_{k}.mp4" if c["face_debug"] else None)
            name = output_stem(out, c.get("prefix", "clip"), k)
            keep = clip_keep(cl)
            words = clip_words_edited(segs, cl)
            if keep: words = map_words(words, keep)
            elen = edited_length(keep) if keep else length  # length of the finished clip
            texts, images = self.overlay_layers(cl.get("overlays"), a, keep, length)
            sub, ass = self.caption_files(shot, segs, cl, words, bool(cl.get("cap_edit") or keep), elen, work, f"sub_{k}")
            if sub and c["write_srt"]: shutil.copy(work / sub, out / f"{name}.srt")
            ov = None
            if texts:
                if has_ass:
                    text_ov = build_overlay_ass(c, W, H, texts)
                    if text_ov: ov = f"ov_{k}.ass"; (work / ov).write_text(text_ov, encoding="utf-8")
                else: self.log("This ffmpeg build has no ASS (libass) support, so text overlays are skipped.")
            output_path = out / f"{name}.mp4"
            # edited render first; if it fails on every encoder, fall back to the plain captioned clip
            attempts = ([(e, True) for e in order] if ass else []) + [(e, False) for e in order]  # animated captions first, then plain subtitles
            done = False
            for enc, fancy in attempts:
                self.log(f"Rendering {name} ({fmt_t(a)} to {fmt_t(b)}, {ENCODER_NAMES[enc]} encoder{', animated captions' if fancy else ''})...")
                def on(line, k=k, length=elen):
                    m = re.match(r"out_time_us=(\d+)", line)
                    if m: self.prog(min(1, (k - 1 + int(m.group(1)) / 1e6 / length) / len(clips)), f"clip {k} of {len(clips)}")
                use_ass, use_sub = (ass, None) if fancy else (None, sub)
                if keep or ov or images:  # cuts and overlays need the full filter graph
                    cmd = self.edit_cmd(a, length, video, W, H, use_ass, codecs[enc], output_path, wm, layout, lead, keep, use_sub, has_aud, ov=ov, images=images)
                else:
                    cmd = ["ffmpeg", "-n", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video),
                           "-vf", self.vf(W, H, use_sub, pre=lead, ass=use_ass, wm=wm, layout=layout, track=bool(lead)), *codecs[enc], "-pix_fmt", pix_fmt(codecs[enc]), *audio, "-movflags", "+faststart", *fps_args(c), *split_args(c["extra_ffmpeg"]), str(output_path)]
                try: rc, lines = self.run(cmd, cwd=work, on_line=on)
                except Cancelled:
                    output_path.unlink(missing_ok=True); raise  # a half-written clip is unplayable
                if rc == 0 and output_path.is_file() and output_path.stat().st_size > 0:
                    done = True; break
                try: output_path.unlink()  # remove an incomplete file before trying the fallback
                except OSError: pass
                self.log(f"{enc} failed: " + " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:])
                if fancy and enc == order[-1]: self.log("Animated captions failed, so this clip is rendered with plain subtitles.")
            if not done: self.log(f"Skipped {name}: it couldn't be rendered."); continue
            yt = youtube_fields(cl["title"], cl["description"], cl.get("keywords"), self.src_url)
            if c["write_txt"]: (out / f"{name}.txt").write_text(post_text(cl, yt), encoding="utf-8")
            cover = None
            chosen = cl.get("cover_t")
            if chosen is not None and not a <= chosen < b: chosen = None  # the times changed since it was picked
            if c["cover_export"] or chosen is not None:  # without a choice: a frame just after the hook has appeared
                cover = out / f"{name}_cover.jpg"
                rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-ss",
                                  f"{min(1.0, max(0.2, length * 0.3)) if chosen is None else max(0.0, min(output_time(cl.get('cuts'), a, b, chosen), elen - 0.1)):.2f}", "-i", str(output_path), "-frames:v", "1", "-q:v", "2", str(cover)])
                if rc != 0 or not cover.is_file(): cover = None
            files.append({"path": str(out / f"{name}.mp4"), "title": cl["title"], "description": cl["description"], "cover": str(cover) if cover else "",
                          "yt_title": yt["title"], "yt_description": yt["description"], "yt_tags": yt["tags"]})
        if clips and not files: raise RuntimeError("None of the clips could be rendered. The log on the Progress page says why.")
        return files

