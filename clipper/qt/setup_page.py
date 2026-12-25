import html, os, shutil, sys, threading, webbrowser
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QVBoxLayout, QWidget)
from clipper.sysutil import WIN
from clipper.setup import (DEPS, MISSING, OPTIONAL, OUTDATED, READY, WHISPER_MB, WHISPER_REPOS, build_steps, check_all, component_list,
                           elevation, gpu_info, is_admin, merge_plans, mgr_label, ollama_models, ollama_up, ordered, plan_for,
                           required_missing, run_steps, setup_script, size_text, start_ollama, system_info, todo_ids, whisper_cached)
from clipper.qt.theme import DANGER, FG, MUTED, SUCCESS

WARN = "#e8b86d"
STATUS = {READY: ("Ready", SUCCESS), MISSING: ("Missing", DANGER), OUTDATED: ("Outdated", WARN), OPTIONAL: ("Optional", MUTED)}
SETTING_KEYS = ("pick_mode", "face_track", "yt_enabled", "whisper_model", "ollama_model")


class SetupPage:
    """The Setup page: one list of components. Mixed into MainWindow; the logic is in clipper/setup.py."""

    def build_setup(self):
        sc, lay = self.make_page("Setup", "What Clipper needs, what is here, and what is missing. Nothing installs until you press a button.")

        self.first_run, v = self._card("Finish setting up Clipper")
        self.first_run_lbl = QLabel(); self.first_run_lbl.setWordWrap(True); v.addWidget(self.first_run_lbl)
        self.first_run.hide(); lay.addWidget(self.first_run)

        top, v = self._card()
        self.sys_lbl = QLabel("Checking this computer..."); self.sys_lbl.setWordWrap(True); v.addWidget(self.sys_lbl)
        bt = QHBoxLayout(); bt.setSpacing(10)
        self.all_btn = self._btn("Install everything needed", self.setup_install_all, primary=True)
        self.job_stop = self._btn("Cancel", self.job_cancel); self.job_stop.setEnabled(False)
        for b in (self.all_btn, self.job_stop, self._btn("Check again", self.setup_check)): bt.addWidget(b)
        bt.addStretch(1); v.addLayout(bt)
        self.setup_note = QLabel(); self.setup_note.setWordWrap(True); self.setup_note.hide(); v.addWidget(self.setup_note)
        self.job_pb = QProgressBar(); self.job_pb.setRange(0, 0); self.job_pb.setTextVisible(False); self.job_pb.hide(); v.addWidget(self.job_pb)
        lay.addWidget(top)

        card, v = self._card("Components", "Tick the optional parts you want; \"Install everything needed\" includes them.")
        self.comp_box = QVBoxLayout(); self.comp_box.setSpacing(0); v.addLayout(self.comp_box); lay.addWidget(card)

        card, v = self._card()
        head = QHBoxLayout(); head.setSpacing(10)
        self.log_toggle = self._btn("Show full log", self.toggle_setup_log); head.addWidget(self.log_toggle)
        head.addWidget(self._btn("Other speech models", self.toggle_other_models)); head.addStretch(1)
        head.addWidget(self._btn("Copy all commands", self.setup_copy_all)); head.addWidget(self._btn("Save setup script", self.setup_save_script))
        v.addLayout(head)
        self.setup_log = QPlainTextEdit(); self.setup_log.setObjectName("log"); self.setup_log.setReadOnly(True)
        self.setup_log.setMaximumBlockCount(2000); self.setup_log.setFixedHeight(220); self.setup_log.hide(); v.addWidget(self.setup_log)
        self.other_box = QWidget(); QGridLayout(self.other_box); self.other_box.hide(); v.addWidget(self.other_box)
        lay.addWidget(card); lay.addStretch(1)
        self.pages["Setup"] = sc; self.stack.addWidget(sc)

    def toggle_setup_log(self):
        show = self.setup_log.isHidden(); self.setup_log.setVisible(show)
        self.log_toggle.setText("Hide full log" if show else "Show full log")

    def toggle_other_models(self): self.other_box.setVisible(self.other_box.isHidden())

    def slog(self, t):
        col = DANGER if t.startswith(("Error", "Couldn't", "FAILED")) else FG
        self.setup_log.appendHtml(f'<pre style="margin:0;color:{col}">{html.escape(t)}</pre>')

    def on_setup_log(self, t): self.slog(t)

    # ───────── checking ─────────
    def setup_check(self):
        host = self.get["ollama_host"]().rstrip("/")
        def run():
            nv = gpu_info(); name, mgr = system_info(); rows = check_all(nv is not None)
            fw = any(r["id"] == "fw" and r["state"] == "ok" for r in rows)
            wgpu = None
            if nv and fw:
                try: import ctranslate2; wgpu = ctranslate2.get_cuda_device_count() > 0
                except Exception: wgpu = False
            self.emit("setup_checked", dict(sysname=name, mgr=mgr, gpu=nv, py=sys.version.split()[0], rows=rows, up=ollama_up(host),
                                            models=ollama_models(host), wgpu=wgpu, whisper={n: whisper_cached(n) for n in WHISPER_REPOS}, fw=fw, host=host))
        threading.Thread(target=run, daemon=True).start()

    def on_setup_checked(self, i):
        self.setup_info = i; nv = i["gpu"]
        gpu = (f"NVIDIA GPU: {nv[0]}" + (f", {nv[1]} GB VRAM" if nv[1] else "")) if nv else "No NVIDIA GPU found, so Whisper and encoding use the CPU"
        if nv and i["wgpu"] is not None: gpu += ". Whisper can use it." if i["wgpu"] else ". Whisper can't use it yet: install the CUDA 12 libraries."
        self.sys_lbl.setText(f"{i['sysname']}, package manager: {mgr_label(i['mgr'])}, Python {i['py']}\n{gpu}")
        if nv:
            fit = f", {nv[1]} GB. Models up to about {max(nv[1] - 2, 1):.0f} GB fit fully on it. Larger ones run partly on the CPU and are slower." if nv[1] else "."
            self.gpu_note.setText(f"Your GPU: {nv[0]}{fit}")
        else: self.gpu_note.setText("No NVIDIA GPU found, so models run on the CPU. Prefer the small ones.")
        self.render_setup()
        missing = required_missing(i["rows"])
        self.nav["Setup"].setText("Setup  ●" if missing else "Setup")
        if self.guide_next and not missing and not self.running:
            self.guide_next = False; self.show_page("Progress")
            self.status.setText("Everything needed is installed. Paste a video link to make your first clips.")
        if missing and not self.asked_setup: self.asked_setup = True; QTimer.singleShot(300, self.offer_install)
        if i["models"] is not None: self.on_models(i["models"], True)

    def components(self):
        i = self.setup_info
        if not i: return []
        return component_list(i["rows"], i["up"], i["models"], i["whisper"], {k: self.get[k]() for k in SETTING_KEYS})

    def offer_install(self):
        """First run: a required part is missing, so open this page, where the panel says what to do."""
        if not self.running: self.show_page("Setup")

    def page_shown(self, name):
        super().page_shown(name)
        if name == "Setup" and self.setup_info: self.render_setup()  # settings may have changed

    # ───────── the list ─────────
    def ticked(self, items):
        return {c["id"] for c in items if self.setup_ticks.get(c["id"], c["ticked"])}

    def render_setup(self):
        items = self.components(); i = self.setup_info
        missing = required_missing(i["rows"])
        self.first_run.setVisible(bool(missing))
        self.first_run_lbl.setText("Clipper can't make clips until these are installed: " + ", ".join(missing) +
                                   ".\nPress \"Install everything needed\" below. This can take several minutes.")
        restart = [c["name"] for c in items if self.setup_prog.get(c["id"], ("",))[0] == "restart"]
        self.setup_note.setVisible(bool(restart)); self.setup_note.setStyleSheet(f"color:{WARN};")
        self.setup_note.setText("Restart Clipper to finish setting up: " + ", ".join(restart) + ".")
        self.all_btn.setEnabled(not self.job_busy and bool(todo_ids(items, self.ticked(items))))
        self._clear(self.comp_box); self.setup_widgets = {}
        for c in items: self.comp_box.addWidget(self.component_row(c))
        grid = self.other_box.layout(); self._clear(grid)
        current = self.get["whisper_model"]()
        for n, size in enumerate(k for k in WHISPER_REPOS if k != current):
            got = i["whisper"][size]
            grid.addWidget(QLabel(f"{size}, {size_text(WHISPER_MB[size])}"), n, 0)
            if got or not i["fw"]: grid.addWidget(QLabel("downloaded" if got else "install faster-whisper first"), n, 1)
            else:
                b = self._btn("Download", lambda s=size: self.setup_whisper(s)); b.setEnabled(not self.job_busy); grid.addWidget(b, n, 1)

    def component_row(self, c):
        state, frac, msg = self.setup_prog.get(c["id"], ("", None, ""))
        if c["status"] == READY and state != "restart": state, msg = "", ""
        busy = state in ("waiting", "working")
        row = QWidget(); outer = QVBoxLayout(row); outer.setContentsMargins(0, 8, 0, 8); outer.setSpacing(4)
        h = QHBoxLayout(); h.setSpacing(12); outer.addLayout(h)
        if c["needed"] or c["status"] == READY:  # nothing to choose, so no box
            tick = QWidget()
        else:
            tick = QCheckBox(); tick.setChecked(self.setup_ticks.get(c["id"], c["ticked"])); tick.setEnabled(not self.job_busy)
            tick.setToolTip("Include in \"Install everything needed\"")
            tick.toggled.connect(lambda on, cid=c["id"]: self.set_tick(cid, on))
        tick.setFixedWidth(20); h.addWidget(tick, 0, Qt.AlignTop)
        mid = QVBoxLayout(); mid.setSpacing(2); why = QLabel(c["why"]); why.setObjectName("hint"); why.setWordWrap(True)
        mid.addWidget(QLabel(c["name"])); mid.addWidget(why); h.addLayout(mid, 1)
        text, col = STATUS[c["status"]]
        side = QVBoxLayout(); side.setSpacing(2)
        status = QLabel(text); status.setStyleSheet(f"color:{col};font-weight:700;"); status.setAlignment(Qt.AlignRight)
        info = QLabel("\n".join(x for x in (c["detail"], c["size"] if c["status"] != READY else "") if x))
        info.setObjectName("hint"); info.setWordWrap(True); info.setAlignment(Qt.AlignRight)
        side.addWidget(status); side.addWidget(info)
        sw = QWidget(); sw.setLayout(side); sw.setFixedWidth(190); h.addWidget(sw, 0, Qt.AlignTop)
        for label, fn in self.row_buttons(c, state):
            b = self._btn(label, fn); b.setEnabled(not self.job_busy or label in ("Copy command", "Website")); h.addWidget(b, 0, Qt.AlignTop)
        bar = QProgressBar(); bar.setTextVisible(False); outer.addWidget(bar)
        note = QLabel(); note.setObjectName("hint"); note.setWordWrap(True); note.setContentsMargins(32, 0, 0, 0); outer.addWidget(note)
        self.setup_widgets[c["id"]] = (bar, note)
        self.paint_progress(c["id"], state, frac, msg)
        bar.setVisible(busy and state == "working"); note.setVisible(bool(state and msg))
        return row

    def row_buttons(self, c, state):
        cid, status, i = c["id"], c["status"], self.setup_info
        if state in ("waiting", "working", "restart"): return []
        out = []
        dep = next((d for d in DEPS if d["id"] == cid), None)
        pl = plan_for(dep, i["mgr"], i["gpu"] is not None) if dep else None
        can_elevate = WIN or is_admin() or bool(shutil.which("pkexec"))
        auto = not pl or pl["kind"] in ("pip", "winget", "download") or (pl["kind"] == "sys" and (not pl["root"] or can_elevate))
        if status != READY:
            if auto: out.append(("Retry" if state in ("failed", "cancelled") else "Update" if status == OUTDATED else "Install",
                                 lambda: self.setup_install([cid])))
            if pl and (not auto or state == "failed"):
                out.append(("Copy command", lambda: self.copy_text(pl["text"])))
                if pl.get("url"): out.append(("Website", lambda: webbrowser.open(pl["url"])))
        elif c["updatable"]: out.append(("Update", lambda: self.setup_install([cid])))
        if cid == "ollama" and status == READY and not i["up"]: out.append(("Start", self.setup_start_ollama))
        return out

    def set_tick(self, cid, on):
        self.setup_ticks[cid] = on
        items = self.components()
        self.all_btn.setEnabled(not self.job_busy and bool(todo_ids(items, self.ticked(items))))

    def paint_progress(self, cid, state, frac, msg):
        bar, note = self.setup_widgets[cid]
        if frac is None: bar.setRange(0, 0)
        else: bar.setRange(0, 1000); bar.setValue(int(frac * 1000))
        note.setText(msg); note.setStyleSheet(f"color:{DANGER if state == 'failed' else WARN if state == 'restart' else MUTED};")

    def on_setup_item(self, cid, state, frac, msg):
        self.setup_prog[cid] = (state, frac, msg)
        if cid not in self.setup_widgets: return
        bar, note = self.setup_widgets[cid]
        self.paint_progress(cid, state, frac, msg)
        bar.setVisible(state == "working"); note.setVisible(bool(msg))

    # ───────── installing ─────────
    def setup_install(self, ids):
        i = self.setup_info
        if not i or not ids: return
        if self.job_busy: return self.start_job("", None)  # shows the "still running" message
        items = self.components()
        steps = build_steps(ids, items, i["mgr"], i["gpu"] is not None)
        esc, host, model = elevation(gui=True), self.get["ollama_host"]().rstrip("/"), self.get["ollama_model"]().strip()
        for cid in ordered(ids, items): self.setup_prog[cid] = ("waiting", None, "Waiting")
        def fn(emit, job):
            return run_steps(steps, lambda *a: self.emit("setup_item", *a), emit, esc, job, host, model)
        names = {c["id"]: c["name"] for c in items}
        self.start_job("Install " + ", ".join(names.get(c, c) for c in ordered(ids, items)), fn)
        self.render_setup()

    def setup_install_all(self):
        items = self.components()
        self.setup_install(todo_ids(items, self.ticked(items)))

    def on_setup_done(self, title, ok):
        self.guide_next = ok and not self.first_run.isHidden()  # first-run setup: lead on to the first clip
        self.job_busy = False; self.job_pb.hide(); self.job_stop.setEnabled(False); self.slog(("Done: " if ok else "FAILED: ") + title)
        if self.setup_info: self.render_setup()
        self.setup_check()  # no restart needed to see the new state

    def setup_whisper(self, name):
        def fn(emit, job):
            from clipper.setup import download_whisper
            emit(f"Downloading Whisper '{name}' ({size_text(WHISPER_MB[name])}). This can't be interrupted.")
            download_whisper(name); emit("Downloaded."); return True
        self.start_job(f"Download Whisper model {name}", fn, cancellable=False)
        if self.setup_info: self.render_setup()

    def setup_start_ollama(self):
        host = self.get["ollama_host"]().rstrip("/")
        self.start_job("Start Ollama", lambda emit, job: start_ollama(host, emit, job))
        if self.setup_info: self.render_setup()

    # ───────── doing it by hand ─────────
    def copy_text(self, t):
        QApplication.clipboard().setText(t); self.slog("Copied: " + t)

    def setup_copy_all(self):
        i = self.setup_info
        if not i: return
        items = self.components(); todo = todo_ids(items, self.ticked(items))
        deps = [d for d in DEPS if d["id"] in todo]
        if not deps: self.slog("There are no install commands to copy: the programs and packages you need are installed."); return
        self.copy_text("\n".join(pl["text"] for pl in merge_plans([plan_for(d, i["mgr"], i["gpu"] is not None) for d in deps], i["mgr"])))

    def setup_save_script(self):
        mgr = (self.setup_info or {}).get("mgr") or system_info()[1]
        name, flt = ("setup_clipper.ps1", "PowerShell script (*.ps1)") if WIN else ("setup_clipper.sh", "Shell script (*.sh)")
        path = QFileDialog.getSaveFileName(self, "Save setup script", name, flt)[0]
        if not path: return
        with open(path, "w", encoding="utf-8", newline="") as fh: fh.write(setup_script(mgr))
        if WIN: self.slog(f"Saved {path}. Run it with: powershell -ExecutionPolicy Bypass -File \"{Path(path).name}\"")
        else: os.chmod(path, 0o755); self.slog(f"Saved {path}. Run it with: bash {Path(path).name}")
