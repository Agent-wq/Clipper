# Clipper — Full Code Review & Improvement Plan

- **Repo:** `github.com/Agent-wq/Clipper`, branch `main`, commit `78b9313` (v2.7.0)
- **Method:** a full read of every source module (`clipper/` and `clipper/qt/`, ~21 files), the tests, `.github/workflows/build.yaml`, `CHANGELOG.md`, `Clipper_Roadmap.md`, and the repo metadata. Nothing was pushed to the repo — this document is the deliverable.
- **How to read:** every item carries a **What / Where / Why / How**. `Where` is always `file -> function`, so you can jump straight to the spot. Priorities: **P0** = fix now, **P1** = soon, **P2** = when convenient, **P3** = nice to have.

---

## 0. Index

| ID | Area | Title | Priority | Effort |
|----|------|-------|----------|--------|
| B-01 | Bug | `cap_margin` / `out_fps` missing from `DRAFT_KEYS` → stale previews | P0 | XS |
| B-02 | Bug | Interrupted download poisons the cache | P0 | S |
| B-03 | Bug | Linux: cancelling does not kill yt-dlp's ffmpeg children | P1 | S |
| B-04 | Bug | ffmpeg calls run on the Qt main thread → UI freezes | P1 | M |
| B-05 | Bug | `Pipeline.run()` can leak a running ffmpeg on exceptions | P1 | XS |
| B-06 | Bug | A non-dict `settings.json` crashes the app at startup | P1 | XS |
| B-07 | Bug | Review dialog time fields show raw seconds, table shows m:ss | P2 | XS |
| B-08 | Bug | YouTube OAuth can block the upload thread forever | P2 | S |
| B-09 | Bug | `Extras.on_setup_done` is shadowed by `SetupPage.on_setup_done` (dead code, lost message) | P2 | XS |
| B-10 | Bug | Search-result highlight leaves `objectName("hit")` on rows | P3 | XS |
| P-01..P-07 | Perf | caching `has_filter`/encoders, parallel drafts, PATH refresh TTL, yt-dlp speed, Ollama keep-alive | P1 | S–M |
| U-01..U-14 | UI | app icon, clear button, review thumbnails, sortable table, log timestamps, caption previews | P1–P3 | S–M |
| X-01..X-14 | UX | actionable error dialogs, remember geometry/recents, dry-run, queue, per-job log file | P1–P3 | S–L |
| V-01..V-10 | Visual | theme toggle, score badges, step stepper, empty states, zebra tables | P2–P3 | S–M |
| F-01..F-13 | Functions | roadmap endorsement + duplicates, cover chooser, image watermark, GIF export, user presets | P1–P3 | S–L |
| Q-01..Q-10 | Quality | split big modules, typing, lint, event dataclasses, mixin-collision test | P2 | M–L |
| T-01..T-08 | Tests/CI | CI on push/PR, coverage, property tests, Dependabot, branch protection | P0–P1 | S |
| R-01..R-07 | Repo | LICENSE, README rewrite, roadmap status sync, issue templates | P0 | S |

---

## 1. Overall verdict

Clipper is in **surprisingly good shape for a solo project**. The engineering discipline is visible everywhere: atomic file writes (`settings.json` via `.tmp` + `os.replace`, renders via `.part.mp4`), cache keys that include quality/model/language, encoder probing with automatic fallback, a PyAV-compat shim, a frozen-exe `-m` module runner that is genuinely clever, defensive parsing of all AI output, and tests for the pure logic. The roadmap document is a real design doc with "done when" criteria.

The biggest gaps are **not** in the core logic. They are:

1. **A handful of small, silent bugs** (stale previews, poisoned cache, orphan processes on Linux) that erode trust in exactly the thing the app promises — "what you preview is what you render".
2. **Feedback quality**: errors land in a log instead of actionable dialogs; several ffmpeg calls freeze the UI thread; a cancelled job can leave processes running on Linux.
3. **Repo hygiene**: no `LICENSE`, a README that says "For Windows Only" while the code supports Linux, and CI that only runs when you push a tag.
4. **Presentation**: the Qt UI is clean and consistent but text-only — no app icon, no thumbnails, no visual previews of caption styles, nothing that shows off what the app makes.

The plan below fixes all of this, ordered so the cheap high-impact items land first.

---

## 2. What is already good (keep doing this)

- Atomic writes everywhere that matter: settings, drafts, renders, updates.
- Cache design: download key includes source identity + quality; transcript cache name includes model, language, beam, VAD and word-timestamps; loudness cached per hop; drafts keyed by a `DRAFT_KEYS` hash.
- Robustness: GPU→CPU whisper fallback with compute-type ladder, hardware encoder test encodes, `av<19` pinning plus a runtime workaround, AV mismatch detection with a human explanation.
- The frozen build can run `python -m pip` / `-m yt_dlp` through itself (`clipper/__main__.py`) and installs extras into `PYLIBS` with a meta-path shim — well thought out.
- `finish()` treats Ollama output as untrusted input and validates everything; `parse_rating`, `clean_tags`, `parse_region` do the same.
- Pure-function split (`timeline.py`, `moments.py`, `edit.py`) makes the logic testable, and there are 14 test files including offscreen Qt tests.
- UX details that most apps miss: settings search with jump-to-row, wheel-proof spinboxes, ETA estimates, debounced draft re-render, non-destructive editing, caption fixes that keep word timing.
- CI guard that the git tag matches `VERSION`.

---

## 3. Bugs and correctness

### B-01. `cap_margin` (and `out_fps`) are missing from `DRAFT_KEYS` — stale review previews — P0

- **Where:** `clipper/pipeline.py` -> `DRAFT_KEYS` (top of file) and `draft_path()`.
- **What:** `DRAFT_KEYS` lists every setting that changes the *picture* of a draft, so a changed setting re-renders it. It contains `cap_position`, `cap_size`, colors, `fit`, `blur`, split keys, watermark keys — but **not `cap_margin`** and **not `out_fps`**.
- **Why:** change "Distance from the edge" (`cap_margin`, advanced setting on the Captions page) or "Frame rate" and the review preview keeps showing the old framing, while the final render uses the new one. That silently violates your own roadmap rule: *"What the draft and editor preview show must match the final render."*
- **How (one line):**
  ```python
  DRAFT_KEYS = ("aspect", "out_width", "fit", "blur", "face_track",
                "split_enabled", "split_cam_pos", "split_cam_pct", "split_overlap",
                "captions", "cap_preset", "cap_font", "cap_position", "cap_size", "cap_margin", "cap_hl_color", "cap_color",
                "wm_enabled", "wm_text", "wm_position", "wm_size", "wm_opacity", "out_fps")
  ```
  Add a regression test in `tests/test_drafts.py`: mutate each `cap_*` key in a fake cfg and assert `draft_path()` changes.

### B-02. An interrupted download poisons the cache — P0

- **Where:** `clipper/pipeline.py` -> `go()` (the `find_video(work)` reuse) and `download()`.
- **What:** when yt-dlp merges streams, ffmpeg writes `video.mp4` in place. If the job is cancelled or crashes mid-merge, a header-less partial `video.mp4` stays in the cache folder. On the next run `find_video()` happily returns it, `duration()` then fails with a confusing `ffprobe could not read the video duration` error, and the only way out is "Clear cache" (which the user has no reason to know).
- **How:** two small changes.
  1. In `download()`, delete leftovers when the download fails, before raising:
     ```python
     rc, out = self.run(cmd, cwd=work, on_line=on)
     v = self.find_video(work)
     if rc != 0 or not v:
         for f in work.glob("video.*"): f.unlink()   # never leave a half-written merge behind
         raise RuntimeError("Download failed:\n" + "\n".join(out[-4:]))
     ```
  2. In `go()`, validate a cached file before trusting it, and self-heal:
     ```python
     if video:
         try: self.duration(video)
         except RuntimeError:
             self.log("The earlier download is incomplete; downloading it again.")
             for f in work.glob("video.*"): f.unlink()
             video = self.download(work)
     ```
- **Why:** turns a support-ticket-grade failure ("the app says ffprobe broke") into an invisible repair.

### B-03. On Linux, "Cancel" does not kill yt-dlp's ffmpeg children — P1

- **Where:** `clipper/sysutil.py` -> `kill_tree()` (and every long-running `Popen`: `pipeline.py run()`, `setup.py stream()`).
- **What:** on POSIX `kill_tree()` only calls `p.kill()` on the direct child. yt-dlp spawns ffmpeg for the merge; winget/apt installers spawn their own children. Cancelling a job leaves the merge ffmpeg running in the background, still writing into the cache folder — which is also how B-02 happens.
- **How:** put children in their own process group and kill the group:
  ```python
  # sysutil.py
  def kill_tree(p):
      if p is None or p.poll() is not None: return
      if WIN:
          try: subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, timeout=10, **quiet_kw_run())
          except (OSError, subprocess.SubprocessError): pass
      else:
          try: os.killpg(os.getpgid(p.pid), signal.SIGKILL)
          except (ProcessLookupError, PermissionError, OSError):
              try: p.kill()
              except OSError: pass
  ```
  and add `start_new_session=True` to the `Popen` calls that run long-lived processes (`Pipeline.run`, `setup.py stream()`, `FramePlayer.play`). `start_ollama()` already does this on Linux — copy the pattern. Note: `proc_kw()` is shared by short `subprocess.run` calls too; the flag is harmless there, but adding it only at the `Popen` sites keeps the change small.
- **Why:** correct cancellation is a core trust property of a long-running pipeline app.

### B-04. ffmpeg calls run on the Qt main thread — the window freezes — P1

- **Where:**
  - `clipper/qt/dialogs.py` -> `RegionDialog.load()` (`timeout=60`) and `RegionDialog.preview()` (`timeout=30`)
  - `clipper/qt/editor.py` -> `EditorPanel.frame()` (`timeout=20`)
- **What:** these use blocking `subprocess.run` directly inside Qt slots, on the UI thread. Frame extraction is fast on an SSD (~100–300 ms) but on a network drive, a cold file or a busy machine it can freeze the whole window for seconds. Every 220 ms debounce tick of the region dialog re-enters `preview()` while frozen.
- **How:** run the extract in a worker thread and deliver the `QPixmap` through a signal — the codebase already has exactly this pattern (`Bridge` in `app.py`, `FramePlayer` signals). Minimal version for `EditorPanel.frame()`:
  ```python
  def frame(self):           # called from apply_seek
      t = max(0.0, min(self.tl.head, self.length - 0.1))
      out = self.tmp / "frame.png"; out.unlink(missing_ok=True)
      def work():
          subprocess.run([which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error",
                          "-ss", f"{t:.2f}", "-i", self.draft, "-frames:v", "1", str(out)],
                         capture_output=True, timeout=20, **proc_kw())
          QTimer is not thread-safe, so emit through the existing signal pattern instead:
          self.frame_done.emit(QPixmap(str(out)) if out.is_file() else QPixmap())
      threading.Thread(target=work, daemon=True).start()
  ```
  i.e. add `frame_done = Signal(QPixmap)` to `EditorPanel`, connect it to `show_picture`, and never touch widgets from the thread. Do the same in `RegionDialog` for `load()`/`preview()` (a `QTimer`-polled temp-file check also works and is simpler: write to a unique temp name in the thread, poll for existence with a single-shot timer).
- **Why:** a frozen window reads as "crashed" even when it recovers.

### B-05. `Pipeline.run()` can leak a running ffmpeg behind an exception — P1

- **Where:** `clipper/pipeline.py` -> `run()`, the `for line in self.proc.stdout:` loop.
- **What:** if `on_line` (or `check()`) raises anything, the loop exits with the exception while `self.proc` still runs. Cancel is handled by `stop()` calling `pipe.kill()`, but any other exception path (a bug in a progress regex, an emit failure) leaves ffmpeg encoding at full CPU with the UI showing "Something went wrong."
- **How:**
  ```python
  out = []
  try:
      for line in self.proc.stdout:
          self.check()
          line = line.rstrip(); out.append(line)
          if on_line: on_line(line)
  except BaseException:
      self.kill()            # never leave ffmpeg running behind an exception
      raise
  self.proc.wait(); rc = self.proc.returncode; self.proc = None
  ```
- **Why:** two lines of defense for the most-used function in the app.

### B-06. A non-dict `settings.json` crashes Clipper on every startup — P1

- **Where:** `clipper/qt/app.py` -> `load()`; `clipper/settings.py` -> `migrate_settings()`.
- **What:** `load()` wraps only the file read + `json.loads` in `try`. `migrate_settings(data)` does `dict(data)` **outside** the try. If the JSON file is valid JSON but not an object (a list, a string — e.g. after a bad manual edit or sync-tool conflict), `dict(data)` raises `TypeError`/`ValueError` uncaught, the app dies during `MainWindow.__init__`, and it will die again on every restart until the user finds and deletes the file by hand.
- **How:**
  ```python
  try: data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
  except (OSError, ValueError): return
  if not isinstance(data, dict): data = {}
  data = migrate_settings(data)
  ```
  (Optionally log "settings.json was invalid; defaults loaded" to the log box.)
- **Why:** crash-on-startup loops are the worst failure mode a settings file can cause.

### B-07. Review dialog time fields use a different format than the table — P2

- **Where:** `clipper/qt/dialogs.py` -> `ReviewDialog.pick()` — `self.s.setText(f"{c['start']:.2f}")`.
- **What:** the table shows `fmt_clip_t` (`5:12.30`) while the edit fields show raw seconds (`312.30`). The tip even says "Times accept seconds (90) or m:ss (1:30)", so typing m:ss works, but the two formats next to each other are jarring on long videos (`7245.00`).
- **How:** display `fmt_clip_t(c["start"])` / `fmt_clip_t(c["end"])` in the fields. `parse_t()` already accepts m:ss, and `commit()` only re-parses when the text differs from `self.shown`, so the change is safe. Keep the seconds format accepted on input.

### B-08. YouTube OAuth `run_local_server` can block the upload thread forever — P2

- **Where:** `clipper/qt/extras.py` -> `upload_youtube()` — `InstalledAppFlow...run_local_server(port=0)`.
- **What:** if the user opens the browser and never finishes signing in, the worker thread blocks indefinitely (it is a daemon thread, so it dies with the app, but the UI says "Uploading..." until then and "Stop upload" cannot interrupt auth).
- **How:** pass a timeout so the flow gives up (`run_local_server` accepts `timeout_ms`/`authorization_prompt_message` — verify against your pinned `google-auth-oauthlib` version), catch the timeout, log "Sign-in window timed out", and emit `yt_done`. Also disable `yt_stop` during the auth phase or make it cancel the local server.

### B-09. `Extras.on_setup_done` is dead code (shadowed by `SetupPage.on_setup_done`) — P2

- **Where:** `clipper/qt/extras.py` -> `on_setup_done()` vs `clipper/qt/setup_page.py` -> `on_setup_done()`; MRO is `MainWindow(SetupPage, Extras, Updates, QMainWindow)`.
- **What:** both mixins define `on_setup_done`. Python resolves to `SetupPage`'s version, so the `Extras` version — including the "Restart Clipper so the GPU libraries are loaded" message — never runs. `render_setup()` does show a restart note via `needs_restart`, so users are not left stranded, but the duplication is a trap: the next edit to the `Extras` copy will silently do nothing.
- **How:** delete the `Extras.on_setup_done` definition (or fold the CUDA-restart hint into `SetupPage.on_setup_done` explicitly). Then add a guard test (see Q-05) that walks the mixins and fails when two define the same method name without calling `super()`.

### B-10. Search-result flash leaves `objectName("hit")` behind — P3

- **Where:** `clipper/qt/app.py` -> `go_to()` — `row.setObjectName("hit"); row.setStyleSheet(...)` and later `row.setStyleSheet("")`.
- **What:** the objectName stays `"hit"` after the flash; harmless today (style is cleared) but it will bite a future stylesheet that targets `#hit`.
- **How:** reset the name too: `QTimer.singleShot(1400, lambda: (row.setStyleSheet(""), row.setObjectName("")))`.

### Smaller observations (no action needed, recorded for completeness)

- `Pipeline.run()` accumulates every ffmpeg `-progress` line in `out` for the whole render; bound it to the last ~200 lines to keep memory flat on hour-long sources (the error join already uses `[-4:]`/`[-300:]`).
- `RegionCanvas` handles are 10 px — fine for mouse, small for touch; see X-11.
- `preset()` leaves the Quick Preset combo showing the applied preset; selecting the same item again may not re-emit `activated` on all platforms. Reset to "Choose a preset" after applying (see U-06).
- `draft_path` deliberately excludes cuts/overlays (the editor draws those itself) — correct as designed.

---

## 4. Performance

### P-01. Cache `has_filter()` and hardware-encoder probing — P1, XS

- **Where:** `clipper/pipeline.py` -> `has_filter()` (staticmethod, runs `ffmpeg -hide_banner -filters` each call) and `usable_encoders()` (per-`Pipeline` instance).
- **What:** `prepare()` calls `has_filter("ass")` once per prepare — and `draft_one()` (used by the review window on every time/caption edit, debounced 900 ms) calls `prepare()` per redraft. Each call spawns ffmpeg and lists every filter. Likewise every new `Pipeline` (main job, every Editor-tab open/export) re-runs the three GPU test encodes.
- **How:** make both caches module-level with a TTL (ffmpeg and hardware do not change mid-session):
  ```python
  _filter_cache, _encoders_cache, _cache_at = {}, None, 0.0

  @staticmethod
  def has_filter(name):
      global _cache_at
      if name not in _filter_cache:
          _filter_cache[name] = re.search(r"^\s*\S+\s+%s\s" % re.escape(name),
                                           sh(["ffmpeg", "-hide_banner", "-filters"], timeout=20)[1], re.M) is not None
      return _filter_cache[name]
  ```
  `usable_encoders()` similarly: store `(monotonic_time, list)` and reuse for 5 minutes.
- **Why:** removes a subprocess per preview refresh and ~0.6 s of encoder tests from every editor job.

### P-02. Render drafts in parallel — P1, M

- **Where:** `clipper/pipeline.py` -> `draft()` (sequential `for i, cl in enumerate(clips)` loop).
- **What:** drafts are 360 px, `ultrafast`, CRF 30 — each is cheap, but for 10+ clips they serialize. Two at a time roughly halves the "Draft clips" step on multi-core machines.
- **How:** the obstacle is shared state: `self.proc`, `self.leads`, progress emission. Cleanest path: extract a small `DraftRenderer` that owns its own `proc` (or use the existing `ffmpeg_to()` pattern with a local process handle), then run 2 workers over a clip queue and merge progress as `((i + frac) / n)`. Keep face-tracking (`clip_lead`) on the main worker to avoid racing the `self.leads` cache.
- **Caveat:** on low-RAM machines two x264 encodes can thrash; make worker count `min(2, os.cpu_count() // 4)` or add a setting.

### P-03. Throttle `refresh_paths()` — P1, XS

- **Where:** `clipper/sysutil.py` -> `refresh_paths()`, called from `Pipeline.run()` before **every** subprocess (each yt-dlp/ffmpeg spawn re-reads the Windows PATH registry and re-globs the WinGet package folders).
- **How:** a monotonic-time cache, refreshed at most every few seconds, with `force=True` on the existing "not found, refresh and retry" path:
  ```python
  _paths_at = 0.0
  def refresh_paths(force=False):
      global _paths_at
      if not force and time.monotonic() - _paths_at < 5.0: return
      _paths_at = time.monotonic()
      ...
  ```
  (`sysutil.py` already imports everything except `time` — add it.) The double-refresh in `Pipeline.run()` should pass `force=True` on the miss.

### P-04. Speed up yt-dlp for fragmented downloads — P2, XS

- **Where:** `clipper/pipeline.py` -> `download()` — the yt-dlp command; `clipper/settings.py` — `ytdlp_extra` hint.
- **What/How:** DASH/ HLS sources download fragments one at a time by default. Adding `--concurrent-fragments 4` typically doubles throughput on YouTube DASH. Either add it to the default command (safe; yt-dlp handles non-fragmented media gracefully) or put it in the `ytdlp_extra` hint text so users discover it. Also worth mentioning in the hint: `--proxy http://host:port` is already there — add `--concurrent-fragments 4` as a second example.

### P-05. Keep the Ollama model warm between rating batches — P2, XS

- **Where:** `clipper/pipeline.py` -> `ask()` — the request body.
- **What:** Ollama unloads models after its default 5-minute idle timeout; with batched reranking and user think-time between them, the model can reload several times per job (a 5–8 GB load is seconds from disk, longer from cold page cache).
- **How:** add `"keep_alive": "10m"` to the body in `ask()` (and to `pull_ollama_model` if you want the pull session warm too). One line, no downside for local use.

### P-06. Use the hardware encoder for drafts on weak CPUs — P3

- **Where:** `clipper/pipeline.py` -> `render_draft()` — hardcoded `libx264 ... ultrafast`.
- **What/How:** if `usable_encoders()` already knows a working NVENC/AMF/QSV, drafts on low-power CPUs (common on laptops) render faster through it than x264. Keep x264 as the fallback. Guard with a setting ("fast previews with GPU encoder", default auto) because some drivers add init latency per session.

### P-07. Watch the frozen exe's cold-start — P3, informational

- **Where:** `.github/workflows/build.yaml` (the `--collect-all` list) and the one-file build mode.
- **What:** one-file builds unpack a few hundred MB to temp on every launch, and Windows Defender scans it each time; users perceive "slow to open". Measure first (log startup ms for a release build). If it is bad, consider shipping a `--onedir` ZIP variant alongside the one-file exe — no installer needed, still portable.

---

## 5. UI improvements (layout, controls, information display)

### U-01. Give the app a real icon — P1, S

- **Where:** `clipper/qt/app.py` -> `run()` (no `setWindowIcon` anywhere) and `.github/workflows/build.yaml` (no `--icon` for PyInstaller).
- **What/How:** add `resources/clipper.ico` (plus a 128 px PNG for Linux), set it via `app.setWindowIcon(QIcon(...))`, and add `--icon icon.ico` to both pyinstaller commands in the workflow. Right now the taskbar shows PyInstaller's generic icon. A simple "C" mark / scissors glyph in the orange accent is enough — draw it once, ship it in the repo.

### U-02. URL field: clear button, paste helper, validation feedback — P1, XS

- **Where:** `clipper/qt/app.py` -> `build_main()` — `self.url = QLineEdit(...)`.
- **What/How:**
  - `self.url.setClearButtonEnabled(True)` — it is off today, one line.
  - On focus, if the clipboard holds a URL and the field is empty, show a small "Paste" button (or auto-fill on Ctrl+V focus — your call; auto-fill can surprise).
  - Inline validation: color the field border red when text is non-empty, not a URL and not an existing file path; the current failure happens only after "Make clips" is clicked.

### U-03. Review table: thumbnails, score badges, sorting, multi-toggle — P1, M

- **Where:** `clipper/qt/dialogs.py` -> `ReviewDialog.__init__()` / `row()`.
- **What/How:**
  - Add a leading thumbnail column: each clip already has a draft file on disk; one `ffmpeg -ss 0.5 -frames:v 1` per draft (cached) gives a 64 px-wide still. Makes selection dramatically faster.
  - Score column: render the number plus a colored dot (green ≥ 7, amber 5–7, red < 5) — the data (`cl["score"]`) is already there.
  - `table.setSortingEnabled(True)` for Start/Length/Score/Title (the table is already read-only; keep the checkbox column out of sorting).
  - "Select all / none" buttons (the UploadDialog already has exactly this pattern — copy it).

### U-04. Progress page: step chips with check marks, overall ETA — P2, S

- **Where:** `clipper/qt/app.py` -> `build_progress()` / `paint_chips()`.
- **What/How:** the chips are colored labels; render finished steps with a check glyph and the current one with a spinner-ish pulse. Add an overall ETA next to the "Overall" label — `WEIGHTS` already define per-step shares, so `elapsed_total / weighted_done` gives the estimate. Show elapsed time since job start too.

### U-05. Log: timestamps, save button, clickable "Saved" lines — P2, S

- **Where:** `clipper/qt/app.py` -> `build_progress()` (log buttons) and `on_log()`.
- **What/How:**
  - Prefix each line with `HH:MM:SS` — crucial when comparing against ffmpeg output later.
  - "Save log" button next to "Copy log" writing to `APP_DIR/logs/job-YYYYMMDD-HHMMSS.log` (see X-10).
  - Make `Saved <path>` lines clickable to reveal the file in the file manager (`open_path` on the parent folder). `QTextBrowser` with anchors instead of `QPlainTextEdit` makes this easy.

### U-06. Quick preset combo resets after applying; show divergence — P2, XS

- **Where:** `clipper/qt/app.py` -> `build_side()` (preset combo) and `preset()`.
- **What/How:** after `preset()` applies, reset the combo to index 0 ("Choose a preset") so re-selecting the same preset later re-fires `activated` on every platform. Optionally show a subtle marker when current settings differ from the chosen preset.

### U-07. Settings search: highlight the matched word — P3, XS

- **Where:** `clipper/qt/app.py` -> `on_search()` / `build_search_page()`.
- **What/How:** wrap the matching substring in `<b>` in the result items (they are plain `QListWidgetItem` text today). Small delight, near-zero cost.

### U-08. Setup page: status pills instead of colored text — P3, S

- **Where:** `clipper/qt/setup_page.py` -> `component_row()` — `status = QLabel(text); status.setStyleSheet("color:...;font-weight:700;")`.
- **What/How:** render Ready/Missing/Outdated/Optional as rounded pills (background + contrasting text) so the scan of the page becomes color-blocks instead of colored words. Pure QSS on a small custom label.

### U-09. Editor tab: shortcut cheat sheet — P2, XS

- **Where:** `clipper/qt/editor.py` -> `EditorPanel.__init__()` (the `guarded()` shortcuts) and `editor_page.py`.
- **What/How:** you already have a good key set (Space, R, Delete, Shift+Delete, Ctrl+Z, arrows+Shift). Add a "?" button showing a modal list; and in the editor hint line, mention that typing goes to text fields (the `guarded()` behavior). This is the cheapest discoverability win in the app.

### U-10. Centralize inline `setStyleSheet` strings into theme QSS — P2, M

- **Where:** scattered — e.g. `app.py build_group()` (`"font-size:13pt;font-weight:700;"`), `dialogs.py` (multiple `"font-size:11pt;font-weight:700;"`), `setup_page.py` note colors.
- **What/How:** give these labels objectNames (`sectionHead`, `cardTitle`) and style them once in `theme.py`. Today a restyle (V-01 light theme) has to hunt a dozen inline strings; centralizing makes a second theme a one-file change.

### U-11. Caption style previews — P1, M

- **Where:** settings page, `Captions` section — `cap_preset` choice control (`app.py make_control`).
- **What/How:** nine caption presets are currently just names; users cannot tell "Sweep" from "Glow" without rendering a clip. Render one static sample frame per preset once (a 240 px canvas with the words "YOUR CAPTIONS HERE" in that style — you already have `build_caption_ass()`; feed it fake word timings and render with ffmpeg once, cache the PNGs in `APP_DIR`). Show them as a grid of preview images with names. This is the single highest-value visual upgrade in the settings UI.

### U-12. Verify the minimum window size on small laptops — P3, XS

- **Where:** `app.py` — `self.setMinimumSize(1040, 700)`.
- **What/How:** on 1366×768 with 125% Windows scaling the usable height is ~584 px, less than the minimum, so the window cannot fit. Consider 960×620 min and let the layout shrink (the review dialog already handles this: it clamps to screen size).

### U-13. Nav: section icons and an "Advanced (n)" badge — P3, S

- **Where:** `app.py` -> `build_side()`.
- **What/How:** small monochrome glyphs per nav item (download, scissors, sliders, gear) improve scanning at 220 px sidebar width. On the Advanced switch row, show the count of hidden advanced rows ("Advanced options · 38") so users know what the toggle hides.

### U-14. Review and upload dialogs: numeric columns right-aligned, zebra rows — P3, XS

- **Where:** `theme.py` QSS (`QTableWidget::item`) and the two dialogs' tables.
- **What/How:** right-align Start/End/Length/Score cells via item alignment; add alternating-row background in QSS. Density stays the same, readability jumps.

---

## 6. UX improvements (flows, feedback, recovery)

### X-01. Actionable error dialogs instead of log-only errors — P1, M

- **Where:** `clipper/qt/app.py` -> `on_error()`; error origins across `pipeline.py`.
- **What:** today every pipeline failure ends as red text in the log. Several failures have an obvious next action that the app already knows: missing tool → open Setup page; model not installed (Ollama 404) → open Setup page / AI picker; "No usable clips were found" → open Clips settings; "min_len >= max_len" → open Clips settings.
- **How:** introduce a light error taxonomy in `pipeline.py`:
  ```python
  class JobError(RuntimeError):
      def __init__(self, msg, page=None, section=None): super().__init__(msg); self.page, self.section = page, section
  ```
  raise `JobError("ffmpeg is not installed...", page="Setup")` etc.; in `on_error()`, if the error carries a page, show a `QMessageBox` with the message plus an "Open <page>" button that calls `show_page(...)`. Keep the traceback in the log either way. This one change converts the most common support situations into one-click fixes.

### X-02. Remember window geometry, split state, and recent sources — P1, S

- **Where:** `clipper/qt/app.py` -> `MainWindow.__init__()` / `closeEvent()` (use `QSettings("Clipper", "Clipper")`).
- **What/How:** save/restore geometry and maximized state; keep a "Recent" list (last ~8 URLs/files) shown as a dropdown attached to the URL field or a small "Recent" button. Users pasting the same channel's videos weekly will feel it immediately. (Settings persistence exists for the config; this is about window/layout/recents.)

### X-03. "Just pick moments" dry-run — P2, S

- **Where:** `clipper/pipeline.py` -> `go()` — add an early-exit flag; `app.py` — a button next to "Make clips".
- **What/How:** a mode that stops after `pick()` (+drafts) and shows the review window without rendering, so users iterating on `focus`, model choice or `pick_min_score` do not pay the render cost every time. Implementation: cfg flag `dry_run`; in `go()`, after review, skip `render()` and return the clips. Pairs naturally with the review flow ("Render selected" becomes the real start).

### X-04. Batch queue (endorses roadmap WP15) — P2, M

- **Where:** new `clipper/queue.py` + a Queue page; `app.py start()`.
- **What/How:** multiple URLs/files, run one after another with the current settings; per-row status; failures do not stop the queue; "review later" for each finished job (needs WP3 project files to be truly good, but a queue that renders with defaults and offers the review dialog per job is already useful). Keep the cancel semantics of B-03/B-05 in mind from day one.

### X-05. Per-job log file — P2, XS

- **Where:** `clipper/qt/app.py` -> `on_log()`; `sysutil.py` (APP_DIR).
- **What/How:** tee every log line to `APP_DIR/logs/<timestamp>.log`, keep the last 10, delete older. `.gitignore` already lists `logs.txt` — align the name. When a user reports "it said something went wrong", you ask for the file instead of a screenshot of a scrolled log.

### X-06. Review dialog: undo button and duplicate-clip — P2, S

- **Where:** `clipper/qt/dialogs.py` -> `ReviewDialog`.
- **What/How:**
  - The dialog mutates `clips[i]` on every `commit()`; a simple undo stack (list of deep-copied clip dicts, ~10 deep) with Ctrl+Z covers "oops, I changed the wrong start time".
  - A "Duplicate" button on the selected row: copies the clip dict, start/end offset — lets the user try two edits of the same moment without re-running the job. Cheap (a dict copy + table row) and high perceived value.

### X-07. Post-job affordances — P2, XS

- **Where:** `app.py` -> `on_done()`.
- **What/How:** when finished, the log lists `Saved ...` paths; add a small "Files" strip above the log with one chip per clip (name + thumbnail) — click reveals the file, double-click opens it. Also a "Run again with the same source" button (re-uses cache; great after tweaking caption settings).

### X-08. First-run: guide from Setup success to first clip — P2, XS

- **Where:** `clipper/qt/setup_page.py` -> `on_setup_done()`.
- **What/How:** when the first-run panel was showing and the install finished OK, jump to the Progress page and set the status line to "Everything is installed — paste a video link to make your first clips." Today the user stays on Setup with no prompt to move.

### X-09. "No speech found" guidance — P3, XS

- **Where:** `pipeline.py go()` raise; tie into X-01's JobError (`page="Picking"`).
- **What/How:** the message should suggest the two usual suspects: wrong language hint, and music-only audio. One sentence each in the error text is enough.

### X-10. Editor empty state — P3, XS

- **Where:** `clipper/qt/editor_page.py` — the `EMPTY` label.
- **What/How:** add the drop-zone visual (dashed border card, "Drop a video here or click Open clip") — it already accepts drops; the affordance just is not visible. `setAcceptDrops(True)` + a styled `QFrame` with `dragEnter/Leave` repainting the border.

### X-11. Accessibility pass — P3, M

- **Where:** global; `widgets.py Switch`, `dialogs.py RegionCanvas`.
- **What/How:** set `accessibleName` on switches (they are custom buttons without text); ensure tab order on settings pages; bump `RegionCanvas.HANDLE` from 10 to 12 px for precision; give the `Preview` a focus frame. Not glamorous; matters for anyone using keyboard-only or a screen reader, and cheap when done module by module.

### X-12. Keyboard shortcut help (F1) — P3, XS

- **Where:** `app.py` — global shortcuts exist (Ctrl+O, Ctrl+Return, Esc, Ctrl+F) but are undiscoverable.
- **What/How:** an F1 dialog listing them plus the editor keys from U-09. Ten lines of code.

### X-13. Localization readiness — P3, M

- **Where:** every user-facing string (worst offenders: `settings.py` labels/hints, dialogs).
- **What/How:** wrap strings in Qt's `tr()` (or a no-op `_()` today) so a Hindi UI can be added later without a string hunt. Do it opportunistically when touching files anyway — full i18n only if you actually plan a translated UI.

### X-14. Clipboard-aware URL field — P3, XS

(covered with U-02 — listed for index completeness.)

---

## 7. Visual style

The dark theme is consistent and the orange accent is used with restraint — the foundation is solid. These items raise the ceiling without redesigning anything.

### V-01. Light/dark theme toggle and accent picker — P2, M

- **Where:** `clipper/qt/theme.py` (single hardcoded palette) + a "Theme" setting row.
- **What/How:** build the QSS/palette from a dict per theme (`DARK`, `LIGHT`); add `accent` as a color choice (orange default, plus e.g. blue/green/pink). Users making beauty-content clips often work in bright rooms; a light theme also helps screenshots in docs. Do U-10 (centralize inline styles) first or this doubles in difficulty.

### V-02. Score visualization everywhere scores appear — P2, XS

- **Where:** `dialogs.py` (review `why` label + table), future score breakdown (WP14).
- **What/How:** `describe_score()` already returns good text; add a compact horizontal 0–10 bar or colored dot next to it. Scores are the app's headline number; they deserve pixels, not just text.

### V-03. Progress bars: slightly larger, rounded, with percent text on the overall bar — P3, XS

- **Where:** `theme.py` QSS (`QProgressBar` min/max-height 6 px) and `build_progress()`.
- **What/How:** 8 px height, 4 px radius; enable `setTextVisible` on the all-steps bar (busy indeterminate bars stay clean).

### V-04. Empty states with simple illustrations — P3, S

- **Where:** Progress page "Ready." status, Editor tab EMPTY, Search "Nothing matches".
- **What/How:** a muted line-art glyph (film-strip, scissors, magnifier) above the text. Even a 40-line `QPainter` drawable suffices; no asset licensing issues if you draw it.

### V-05. Review table zebra + right-aligned numerics — see U-14.

### V-06. Step chips as a connected stepper — P3, S

- **Where:** `app.py build_progress()` chips row.
- **What/How:** draw the 6 steps as a horizontal stepper (dot + label, line between, filled = done, ring = current). Communicates "6 steps, you are on 4" instantly, which plain colored labels do not.

### V-07. App icon and brand mark — see U-01.

### V-08. Caption style previews — see U-11.

### V-09. Buttons: keep the flat style, add a pressed state — P3, XS

- **Where:** `theme.py` QSS.
- **What/How:** `QPushButton:pressed { background: $ACC_HI; }` — tactile feedback for the primary action. One line.

### V-10. Per-section accent for wayfinding (optional, careful) — P3

- **Where:** `theme.py`.
- **What/How:** if you ever feel the sidebar is monochrome, tinting each group's section label (not the buttons) with 3–4 hues helps navigation. Optional and easy to overdo; the single-accent approach is also defensible. Listed as an option, not a recommendation.

---

## 8. Functions and feature additions

The roadmap (`Clipper_Roadmap.md`) is well-chosen; these items endorse, order, and extend it.

### F-01. Endorse the roadmap order, with one suggested change — P1

Recommended next packages: **WP3 (project files/library)** → **WP6 (transcript editing)** → **WP7 (filler removal)** → **WP14 (score breakdown)** → **WP15 (batch queue)**. Reasoning: WP3 unblocks everything durable (re-open jobs, queue, re-render after setting changes without re-transcribing — the cache only helps within a key today); WP6+WP7 are the highest daily-use value for clip quality; WP14 is nearly free (the `ratings`/`why` data already rides on every clip — see `describe_score()`); WP15 pairs with X-04. One suggested change: pull the "always request word timestamps" part of WP6 forward — several future features (filler removal, transcript-click-to-seek, score breakdowns) all need words, and the cache already keys on it (`transcript_cache_name`), so the cost is one-time per video.

### F-02. Duplicate a clip in review — P2, XS (see X-06)

### F-03. Cover frame chooser — P2, S

- **Where:** `clipper/pipeline.py` -> `render()` — `cover_export` block (fixed 30% frame).
- **What/How:** let the user pick the cover in the review window: a "Set cover" scrub on the draft timeline stores `cl["cover_t"]`, and `render()` uses it instead of the heuristic. Also fix a subtle point: the cover is taken from the **rendered** file at 30% of clip length — after cuts, that lands somewhere different than the source-time 30%. Exposing the choice removes the surprise.

### F-04. Image watermark / logo — P2, M

- **Where:** `settings.py` Watermark section (text only) + `moments.py build_wm_ass()`.
- **What/How:** support `wm_kind: text|image` with a path, scale, opacity — the ASS overlay machinery (`build_overlay_ass`) already draws images? No — images go through the ffmpeg `overlay` filter (`edit_cmd`'s `images` loop). Reuse that path for a full-clip watermark image. Ties directly into WP12 (brand templates) later.

### F-05. GIF export (social teasers) — P3, S

- **Where:** `pipeline.py export_edited` sibling or the editor's Export dialog.
- **What/How:** a "Export GIF (6 s, 480 px)" option using ffmpeg's palettegen/paletteuse two-pass. Nice for posting teasers of the clip itself; ~30 lines.

### F-06. "Open this finished clip in the Editor" — P3, S

- **Where:** `app.py on_done()` files strip (X-07) — feed the output path into `EditorPage.open_file()`'s proxy flow.
- **What/How:** already possible mechanically (the Editor tab opens any file); just a button wiring it to outputs so the user can cut a long clip further without re-running the job.

### F-07. User-defined presets (brand templates lite, pre-WP12) — P2, S

- **Where:** `settings.py PRESETS` (hardcoded three) + `app.py preset()`.
- **What/How:** "Save current settings as preset…" writing user presets into `APP_DIR/presets.json`; list them in the Quick Preset combo. This is the 20% of WP12 users will use daily (caption style + watermark + quality), deliverable without the full template system.

### F-08. Watch folder — P3, M

- **Where:** new module; polls a folder for new files/URLs (a `.txt` of links) and enqueues them (pairs with F/X-04 queue).
- **What/How:** only valuable combined with the queue; defer.

### F-09. Cookies-from-file option — P3, XS

- **Where:** `settings.py` `cookies_browser` choice; `pipeline.py download()`.
- **What/How:** add a `cookies_file` path setting passed as `--cookies <file>`; browser cookie extraction is the flakiest path on Windows (your own hint says so), and a `cookies.txt` is the stable fallback for members-only videos.

### F-10. Optional CLI/headless mode — P3, decision

- **What/How:** `run.py <url>` with settings from the saved file, no window. Enables cron/server batch use. Conflicts with "desktop app" philosophy — decide explicitly; if yes, it is mostly plumbing around `Pipeline.go()` since the pipeline is already UI-free.

### F-11. `--concurrent-fragments` — see P-04.

### F-12. Editable Hinglish/initial prompt — P3, XS

- **Where:** `moments.py HINGLISH_PROMPT`; a settings text row.
- **What/How:** power users tuning transcription of mixed-language speech will want to edit the Roman-script hint. Advanced-only.

### F-13. Multi-select rows in review — covered in U-03.

---

## 9. Code quality and architecture

### Q-01. Split the two giant modules — P2, M

- **Where:** `clipper/setup.py` (~45 KB) and `clipper/pipeline.py` (~66 KB).
- **What/How:** they each carry 4–5 responsibilities. Suggested layout (public imports unchanged, so tests keep passing):
  ```
  clipper/setup/  __init__.py (re-export the used names), deps.py (DEPS/check_dep/check_all),
                 install.py (plans, run_plan, direct installers, stream), ollama.py (up/models/post/pull),
                 script.py (setup_script), components.py (component_list/todo/ordered/build_steps/run_steps), cli.py
  clipper/pipeline/ job.py (Pipeline.go flow), transcribe.py, pick.py (smart_pick/rerank/finish),
                    render.py (render/edit_cmd/prepare/drafts), ffmpeg.py (run/duration/dims/has_filter/has_audio)
  ```
  The roadmap's "pipeline.py has no UI code" rule survives; you just get more, smaller no-UI files. Do it before WP3/WP5 grow these files further.

### Q-02. Type hints on the pure modules + mypy in CI — P2, M

- **Where:** `timeline.py`, `moments.py`, `edit.py`, `settings.py` (all pure).
- **What/How:** these are exactly the functions the tests exercise; annotating them (`-> list[tuple[float, float]]` etc.) catches a whole bug class (None where float expected) that the current runtime tests miss. Add `mypy clipper/timeline.py clipper/moments.py clipper/edit.py` to CI once clean.

### Q-03. Widen ruff beyond F — P2, XS

- **Where:** `ruff.toml` — currently `select = ["F"]` with F403/F405 ignored.
- **What/How:** add `E, W, I, B` (pycodestyle, isort, bugbear) and fix the handful of findings; add `ruff format --check`. The code is already tidy, so the migration cost is an afternoon, and bugbear (B) catches real loop-variable capture and mutable-default bugs like the ones this codebase is careful about manually.

### Q-04. Structured events instead of tuple payloads — P3, M

- **Where:** `app.py emit()` (`self.emit("prog", i, frac, text)` etc.) and every `on_*` handler.
- **What/How:** a frozen dataclass per event (`StepEvent`, `LogEvent`, `ProgEvent`) emitted through the bridge keeps the dispatch type-checked and makes adding fields (X-01 error pages) non-breaking. Optional but increasingly worth it as events multiply (`update_*`, `setup_*`, `yt_*`, `pull_*`…).

### Q-05. A mixin-collision test — P2, XS

- **Where:** `tests/` (new file) — guards B-09-class bugs forever.
- **What/How:**
  ```python
  def test_no_shadowed_mixin_methods():
      from clipper.qt.app import MainWindow
      names = {}
      for cls in MainWindow.__mro__:
          if cls is object: continue
          for n, fn in vars(cls).items():
              if callable(fn) and n.startswith(("on_", "page_shown", "build_", "init_")):
                  assert n not in names or getattr(fn, "_chains_super", False) or callable(getattr(fn, "__wrapped__", None)) or True, \
                      f"{cls.__name__}.{n} shadows {names[n]}"
  ```
  (Simplify: just enumerate collisions and assert each shadowing method calls `super()`, which `page_shown` does and `on_setup_done` did not.) The point is to fail the build when two mixins accidentally define the same handler.

### Q-06. Centralize magic numbers — P3, S

- **Where:** scattered: heuristic weights `W = {...}` and blend `0.35/0.65` (`moments.py`, `pipeline.py smart_pick`), `FPS = 25`, `SOUND_WAIT = 2.5`, `MIN_PIECE = 0.3`, various timeouts (20/30/60).
- **What/How:** a `clipper/constants.py` (or dataclass) with named constants and short comments. Not urgent; pays off when you start tuning the picker (WP14 wants to expose these weights in the UI).

### Q-07. Per-job file logging — see X-05 (same work item).

### Q-08. `finish()`'s heavy validation is a mostly-dead path — P3

- **Where:** `pipeline.py finish()` — the long rejection-reason block.
- **What/How:** in the current flow `finish()` only ever receives internally-built even-spread candidates; the defensive parsing of untrusted AI lists is exercised by tests but rarely by production (AI candidates go through `rerank`/`make_clip`). Keep it (it is correct and tested) but consider folding it into `pick.py` with a comment clarifying which paths reach it, or simplify to the even-spread needs once you have a clear plan.

### Q-09. Version the manifest — P3, XS

- **Where:** `pipeline.py go()` — `write_json` manifest.
- **What/How:** add `"schema": 1, "app": VERSION` to the JSON now, so WP3 project files can evolve without a migration guess later.

### Q-10. CONTRIBUTING.md — P3, XS

- **Where:** repo root.
- **What/How:** half a page: how to run tests (`QT_QPA_PLATFORM=offscreen python -m pytest -q`), ruff, the tag-must-match-VERSION rule, where the roadmap lives and the "one work package at a time" protocol. You already have all of this in the roadmap's section 0 — duplicating the runnable parts into CONTRIBUTING is what visitors see first.

---

## 10. Tests and CI

### T-01. Run CI on every push and PR — P0, XS

- **Where:** `.github/workflows/` — today `build.yaml` triggers only on `v*` tags and manual dispatch, so a broken commit is only discovered at release time.
- **How:** add a `ci.yaml` running on `push` (main + testing) and `pull_request`: both OSes, `pip install -r requirements-build.txt`, `QT_QPA_PLATFORM: offscreen python -m pytest -q`, `ruff check`. The tag build can then skip its inline test step (or keep it as a final gate). Keep `build.yaml` exactly as is otherwise — its tag/VERSION check is good practice.

### T-02. Coverage on the pure modules — P1, S

- **Where:** CI + `pytest-cov`.
- **What/How:** target ≥ 70% on `timeline.py`, `edit.py`, `moments.py`, `settings.py`, `update.py` (the pure, fast modules); don't gate the Qt files initially. Upload the HTML report as an artifact.

### T-03. Property/round-trip tests for the timeline math — P2, S

- **Where:** `tests/test_timeline.py` extensions.
- **What/How:** the invariants that matter: `map_time`/`map_span`/`map_words` commute with `keep_from_cuts` for random cut sets (hypothesis or plain random with a seed); `to_clip_time`/`to_source_time` round-trip; `add_cut` then `restore_cuts` is idempotent. This is the math that keeps preview == export true; random cases will find the edge the fixed cases miss.

### T-04. Mixin-collision test — see Q-05.

### T-05. Updater install/rollback test with temp dirs — P2, S

- **Where:** `tests/test_update.py` (exists — extend).
- **What/How:** exercise `install()` on fake exe files in `tmp_path` (skip on failure-to-launch cases), assert the `.old` swap and restore-on-exception. The updater is the riskiest code in the app; its happy path and rollback deserve direct tests.

### T-06. Dependabot + pin the third-party action — P2, XS

- **Where:** `.github/dependabot.yml` (new); `build.yaml` uses `softprops/action-gh-release@v3`.
- **What/How:** enable Dependabot for github-actions and pip; optionally pin the release action to a commit SHA. Low effort, keeps the pipeline building for years.

### T-07. Branch protection + work through PRs — P2, process

- **Where:** repo settings; you commit to `main` directly (commit history shows it).
- **What/How:** protect `main` (require the CI check), merge `testing` into it or delete it (it currently holds updater experiments; the updater shipped in 2.6.0). With T-01 live, PRs become cheap and the tag builds stop being the first place breakage appears.

### T-08. Test for B-01's regression — see the note in B-01.

---

## 11. Repository and docs hygiene

### R-01. Add a LICENSE — P0, XS

- **Where:** repo root — there is **no LICENSE file** today.
- **What/How:** pick one (MIT fits a solo public tool; you already MIT'd Fruit-Catcher). Without it, nobody technically may use/redistribute Clipper, and GitHub shows no license badge. One file, done.

### R-02. Rewrite the README — P0, S

- **Where:** `README.md` — currently 2 lines and factually wrong: it says "**For Windows Only**", while `__main__.py` supports Windows **and Linux**, CI builds Linux assets, and the Setup page handles apt/dnf/pacman.
- **What/How:** include: what it is (AI clip picker: yt-dlp download → Whisper transcript → smart/AI moment ranking → captions/styles → review/editor → render, all local); screenshots of the review window and editor (the UI is good — show it); install (Windows: grab the release exe, console vs windowed variants; Linux: `python3 run.py --install`); 60-second quickstart; the privacy statement (everything local, no cloud, YouTube upload optional and user-triggered); troubleshooting (YouTube blocked → cookies setting; PyAV note; CUDA note) linking to the Setup page; license. This is the product's front door.

### R-03. Reconcile roadmap status with reality — P2, XS

- **Where:** `Clipper_Roadmap.md` section 5 — says "WP3 to WP15: not started", while a commit message says "wp3 has been implemented now". The code confirms the roadmap (no project files/library exist), so the commit message is the wrong one — but a future handoff will trust either. Update the status line with one sentence of history and keep section 5 as the single source of truth after every package.

### R-04. Issue templates + Discussions — P3, XS

- **Where:** `.github/ISSUE_TEMPLATE/`.
- **What/How:** a bug template asking for the log file (X-05 makes that one click for the user) and the Setup page's "Copy all commands" output.

### R-05. CHANGELOG discipline — already good; add entries to "Unreleased" as you fix the B-items above, not only at release time.

### R-06. Add `security`-ish basics — P3

- **What/How:** `setup.py download_to()` has no size cap — bound it (e.g. 2 GB) so a misbehaving mirror cannot fill the disk; the zip extraction already caps member sizes and MZ-checks executables (nice work). Everything else downloads over HTTPS.

### R-07. The `testing` branch — merge or delete once T-07 branch protection is on (see T-07).

---

## 12. Suggested order of work

**Phase 1 — an afternoon each, highest trust-per-hour (P0/P1 quick wins)**
1. B-01 (one line: `DRAFT_KEYS`) + the regression test.
2. B-06 (`load()` isinstance guard) and B-05 (`run()` kill on exception).
3. B-02 (cache self-heal + cleanup on failed download).
4. T-01 (CI on push/PR) — then everything else lands safely.
5. R-01 (LICENSE) and R-02 (README rewrite).
6. P-01/P-03 (filter + encoder + PATH caches) and P-04 (`--concurrent-fragments`).

**Phase 2 — robustness week (P1)**
7. B-03 (Linux process groups) and B-04 (async frame extraction).
8. B-07, B-08, B-09 (+ Q-05 mixin test), B-10.
9. U-01 (app icon), U-02 (clear button), U-03 (review thumbnails + sorting).
10. X-01 (actionable error dialogs) and X-02 (geometry + recents).

**Phase 3 — the product leaps (features, per roadmap)**
11. WP3 project files → WP6 transcript panel → WP7 filler removal.
12. F-03 (cover chooser), F-07 (user presets), X-03 (dry-run), WP14 score breakdown (mostly UI on existing data).
13. WP15 batch queue (+ X-04), built on WP3.

**Phase 4 — polish and scale**
14. P-02 (parallel drafts), P-06 (GPU drafts).
15. U-11/V-08 (caption style previews) — biggest "looks like a product" win.
16. Q-01 (module split) before starting WP5/WP10; Q-02/Q-03 typing+lint.
17. V-01 (light theme) after U-10 (style centralization).

---

## 13. Appendix — quick reference of files and their roles (for the "where" above)

| File | Role | Size |
|------|------|------|
| `clipper/__main__.py` | entry, frozen `-m` runner, CLI flags | 1.7 KB |
| `clipper/sysutil.py` | platform helpers, PATH/CUDA/kill/process utils | 9.3 KB |
| `clipper/settings.py` | settings schema, casts, time formats, migration | 16.4 KB |
| `clipper/timeline.py` | pure cut/keep/map math | 7.0 KB |
| `clipper/moments.py` | heuristics, Hinglish, prompts, ASS helpers, face path | 33.7 KB |
| `clipper/edit.py` | caption presets/ASS, encoders, fit/split filters | 16.2 KB |
| `clipper/pipeline.py` | the whole job flow (download → render) | 66.7 KB |
| `clipper/setup.py` | dependency checks + installers + Ollama API + setup UI logic | 45.1 KB |
| `clipper/update.py` | self-updater | 8.6 KB |
| `clipper/qt/app.py` | main window, settings pages, progress, dispatch | 29.6 KB |
| `clipper/qt/dialogs.py` | review, region picker, upload dialogs | 33.2 KB |
| `clipper/qt/editor.py` | editor panel, timeline widget, overlay items, players | 31.0 KB |
| `clipper/qt/editor_page.py` | Editor tab wrapper (open/export/apply) | 10.8 KB |
| `clipper/qt/extras.py` | Ollama download + YouTube upload | 16.6 KB |
| `clipper/qt/frameplayer.py` | ffplay/ffmpeg preview fallback player | 6.6 KB |
| `clipper/qt/setup_page.py` | Setup page UI | 16.0 KB |
| `clipper/qt/updates.py` | update dialog + flow | 8.0 KB |
| `clipper/qt/theme.py` | QSS + palette | 6.3 KB |
| `clipper/qt/widgets.py` | Switch, wheel-proof spin/combo | 2.0 KB |
| `clipper/qt/cutter.py` | editor dialog wrapper | 1.8 KB |

End of analysis. Nothing was pushed to the repository; this file is the only output.
