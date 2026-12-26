"""The Editor tab: one EditorPanel as its own workspace, for a clip under review or any video file the user opens."""
import shutil, tempfile, threading
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QVBoxLayout, QWidget
from clipper.sysutil import DEFAULT_FONT
from clipper.pipeline import Cancelled, Pipeline
from clipper.qt.editor import EditorPanel, _btn

VIDEO_TYPES = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v")
EMPTY = "Open a video to cut it and add text or pictures. You can also drop a file here."


class EditorPage(QWidget):
    """win is the main window: it supplies the settings (cfg), the log (on_log) and show_page."""
    progressed = Signal(object, float)        # from the worker thread: its pipeline and 0..1
    ended = Signal(object, object, str)       # its pipeline, the result and an error message ("" when it worked)

    def __init__(self, win):
        super().__init__()
        self.win, self.panel, self.review, self.index = win, None, None, None
        self.source, self.saved, self.tmp = None, None, None
        self.job, self.thread, self.after = None, None, None  # the running ffmpeg job: its pipeline, thread and what to do next
        self.setAcceptDrops(True)
        v = QVBoxLayout(self); v.setContentsMargins(0, 8, 0, 16); v.setSpacing(10)
        bar = QHBoxLayout()
        title = QLabel("Editor"); title.setObjectName("title"); bar.addWidget(title); bar.addStretch(1)
        self.open_btn = _btn("Open clip…", self.choose); self.export_btn = _btn("Export…", self.choose_export)
        self.apply_btn = _btn("Apply to clip", self.apply); self.back_btn = _btn("Back to review", self.back, primary=True)
        for b in (self.open_btn, self.export_btn, self.apply_btn, self.back_btn): bar.addWidget(b)
        v.addLayout(bar)
        self.what = QLabel(""); self.what.setObjectName("subtitle"); self.what.setWordWrap(True); v.addWidget(self.what)
        row = QHBoxLayout()
        self.pb = QProgressBar(); self.pb.setRange(0, 1000); self.pb.setTextVisible(False)
        self.cancel_btn = _btn("Cancel", self.cancel_job)
        row.addWidget(self.pb, 1); row.addWidget(self.cancel_btn); v.addLayout(row)
        self.body = QVBoxLayout(); v.addLayout(self.body, 1)
        self.empty = QLabel(EMPTY); self.empty.setObjectName("hint"); self.empty.setAlignment(Qt.AlignCenter); self.empty.setWordWrap(True)
        self.body.addWidget(self.empty, 1)
        self.progressed.connect(self.on_progress); self.ended.connect(self.on_ended)
        self.update_bar()

    def update_bar(self):
        review, busy = self.review is not None, self.job is not None
        self.apply_btn.setVisible(review); self.back_btn.setVisible(review)
        self.open_btn.setEnabled(not review and not busy)
        self.open_btn.setToolTip("Go back to the review first" if review else "")
        self.export_btn.setEnabled(self.source is not None and not busy)
        self.export_btn.setToolTip("Clips under review are rendered with Render selected" if review else "")
        self.pb.setVisible(busy); self.cancel_btn.setVisible(busy)

    # ───────── what is being edited ─────────
    def dirty(self):
        """True when an opened file has edits that were never exported."""
        return self.source is not None and self.panel is not None and self.panel.snapshot() != self.saved

    def may_discard(self):
        if not self.dirty(): return True
        return QMessageBox.question(self, "Editor", f"Discard the edits to {self.source.name} that weren't exported?") == QMessageBox.Yes

    def close_session(self):
        if self.panel is not None:
            self.panel.shutdown(); self.body.removeWidget(self.panel); self.panel.hide(); self.panel.deleteLater(); self.panel = None
        if self.tmp: shutil.rmtree(self.tmp, ignore_errors=True); self.tmp = None
        self.review = self.index = self.source = self.saved = None
        self.empty.show(); self.what.setText(""); self.update_bar()

    def show_panel(self, draft, start, end, cuts, segs, overlays, aspect, font, window=None, splits=(), cap_edit=None):
        self.panel = EditorPanel(draft, start, end, cuts, segs, overlays, aspect, font, parent=self, window=window, splits=splits, cap_edit=cap_edit)
        self.empty.hide(); self.body.addWidget(self.panel, 1); self.panel.tl.setFocus()

    def load_review(self, dialog, i):
        """Edit clip i of the review window. Returns False when the user keeps the unexported edits of an opened file instead."""
        if not self.may_discard(): return False
        if self.job and self.job.kind == "open": self.cancel_job()
        self.close_session()
        c, cfg = dialog.clips[i], dialog.holder.get("cfg") or {}
        self.review, self.index = dialog, i
        draft, window = dialog.edit_source(i)
        self.show_panel(draft, c["start"], c["end"], c.get("cuts") or [], dialog.segs, c.get("overlays"),
                        cfg.get("aspect", "9:16"), cfg.get("cap_font", DEFAULT_FONT), window, c.get("splits") or (), c.get("cap_edit"))
        self.what.setText(f"Clip {i + 1} from the review: {c.get('title') or 'untitled'}"); self.update_bar()
        return True

    def apply(self):
        """Store the edits in the clip under review. False when they can't be stored."""
        if self.review is None: return False
        res = self.panel.result()
        if res is None:
            QMessageBox.critical(self, "Editor", "These cuts remove the whole clip."); return False
        self.review.store_edit(self.index, *res, self.panel.trim(), self.panel.splits(), self.panel.caption_edit())
        self.what.setText("Applied to the clip."); return True

    def back(self):
        dialog = self.review
        if dialog is None or not self.apply(): return
        self.close_session()
        self.win.back_to_review(dialog)

    def end_review(self):
        """The review window is gone (rendering started, or the job was cancelled): nothing is left to apply to."""
        if self.review is not None: self.close_session()

    # ───────── opening and exporting files ─────────
    def choose(self):
        p = QFileDialog.getOpenFileName(self, "Open clip", "", "Video (*.mp4 *.mkv *.mov *.webm *.avi *.m4v);;All files (*)")[0]
        if p: self.open_file(p)

    def open_file(self, path):
        """Make a small proxy of the file on a worker thread, then edit on that. Export works from the original."""
        if self.review is not None or self.job or not self.may_discard(): return
        path = Path(path).resolve()
        if not path.is_file(): QMessageBox.critical(self, "Open clip", "That file doesn't exist."); return
        self.close_session()
        tmp = Path(tempfile.mkdtemp(prefix="clipper_edit_"))
        self.what.setText(f"Preparing {path.name}…")
        self.start_job("open", lambda pipe, on: pipe.proxy(path, tmp / "proxy.mp4", on), lambda got: self.opened(path, tmp, got), tmp)

    def opened(self, path, tmp, got):
        length, (W, H), font = got
        self.source, self.tmp = path, tmp
        self.show_panel(tmp / "proxy.mp4", 0.0, length, [], [], [], f"{W}:{H}", font)
        self.saved = self.panel.snapshot()
        self.what.setText(str(path)); self.update_bar()

    def choose_export(self):
        if self.source is None: return
        suggested = str(self.source.with_name(self.source.stem + "_edited.mp4"))
        p = QFileDialog.getSaveFileName(self, "Export", suggested, "MP4 video (*.mp4)")[0]
        if p: self.export(p)

    def export(self, out):
        if self.source is None or self.job: return
        res = self.panel.result()
        if res is None: QMessageBox.critical(self, "Export", "These cuts remove the whole video."); return
        out = Path(out).resolve()
        if out.suffix.lower() != ".mp4": out = out.with_name(out.name + ".mp4")
        if out == self.source: QMessageBox.critical(self, "Export", "Pick a different name, so the original file is kept."); return
        cuts, overlays = self.panel.export_cuts(), res[1]; source, state = self.source, self.panel.snapshot()
        def done(_):
            if self.source == source: self.saved = state
            self.what.setText(f"Exported to {out}"); self.win.on_log(f"Saved {out}")
        self.what.setText(f"Exporting {out.name}…")
        self.start_job("export", lambda pipe, on: pipe.export_edited(source, cuts, overlays, out, on), done)

    # ───────── the worker thread ─────────
    def start_job(self, kind, work, after, tmp=None):
        try: cfg = self.win.cfg()
        except ValueError as e:
            QMessageBox.critical(self, "Invalid setting", str(e)); self.what.setText(""); return
        pipe = Pipeline(cfg, "", lambda k, *a: k == "log" and self.win.emit("log", *a), threading.Event())
        pipe.kind, pipe.tmp = kind, tmp
        self.job, self.after = pipe, after
        def run():
            res, err = None, ""
            try: res = work(pipe, lambda f: self.progressed.emit(pipe, f))
            except Cancelled: err = "Cancelled."
            except Exception as e: err = str(e)
            if pipe.cancel.is_set() and pipe.tmp: shutil.rmtree(pipe.tmp, ignore_errors=True)
            try: self.ended.emit(pipe, res, err)
            except RuntimeError: pass  # the app closed meanwhile
        self.pb.setValue(0); self.update_bar()
        self.thread = threading.Thread(target=run, daemon=True); self.thread.start()

    def on_progress(self, pipe, f):
        if pipe is self.job: self.pb.setValue(int(max(0.0, min(1.0, f)) * 1000))

    def on_ended(self, pipe, res, err):
        if pipe is not self.job: return  # a cancelled job that has just finished
        self.job = None
        if not err: self.after(res)
        else:
            if pipe.tmp: shutil.rmtree(pipe.tmp, ignore_errors=True)
            self.what.setText(err); self.win.on_log(f"Editor: {err}")
        self.update_bar()

    def cancel_job(self):
        pipe, self.job = self.job, None
        if pipe is None: return
        pipe.cancel.set(); pipe.kill()
        self.what.setText("Cancelled."); self.update_bar()

    def shutdown(self):
        """The app is closing."""
        self.cancel_job()
        if self.thread: self.thread.join(timeout=5)  # lets it remove its half-written file
        self.close_session()

    # ───────── drag and drop, leaving the page ─────────
    def dragEnterEvent(self, e):
        if any(u.isLocalFile() and u.toLocalFile().lower().endswith(VIDEO_TYPES) for u in e.mimeData().urls()): e.acceptProposedAction()
        else: e.ignore()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile() and u.toLocalFile().lower().endswith(VIDEO_TYPES):
                e.acceptProposedAction(); self.open_file(u.toLocalFile()); return

    def hideEvent(self, e):
        if self.panel is not None: self.panel.pause()
        super().hideEvent(e)
