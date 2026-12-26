import sys, threading, webbrowser
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout
from clipper import update
from clipper.sysutil import FROZEN, VERSION


class UpdateDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Update Clipper"); self.resize(560, 440)
        v = QVBoxLayout(self); v.setContentsMargins(24, 20, 24, 20); v.setSpacing(10)
        self.versions = QLabel(); v.addWidget(self.versions)
        self.notes = QTextBrowser(); self.notes.setOpenExternalLinks(True); v.addWidget(self.notes, 1)
        self.state = QLabel(); self.state.setObjectName("hint"); self.state.setWordWrap(True); v.addWidget(self.state)
        self.pb = QProgressBar(); self.pb.setRange(0, 1000); self.pb.setTextVisible(False); self.pb.hide(); v.addWidget(self.pb)
        row = QHBoxLayout(); v.addLayout(row)
        self.page_btn = QPushButton("Release page"); self.again_btn = QPushButton("Check again")
        self.go_btn = QPushButton("Update and restart"); self.go_btn.setObjectName("primary")
        self.close_btn = QPushButton("Close")
        row.addWidget(self.page_btn); row.addWidget(self.again_btn); row.addStretch(1)
        row.addWidget(self.go_btn); row.addWidget(self.close_btn)
        self.page_btn.clicked.connect(lambda _=False: win.open_release_page())
        self.again_btn.clicked.connect(lambda _=False: win.check_updates())
        self.go_btn.clicked.connect(lambda _=False: win.start_update())
        self.close_btn.clicked.connect(lambda _=False: self.reject())
        self.finished.connect(lambda _=0: win.cancel_update())
        self.show_release(None, "Checking for updates...")

    def show_release(self, rel, message=""):
        newer = bool(rel) and update.is_newer(rel["version"])
        self.versions.setText(f"Current version: {VERSION}\nLatest version: {rel['version'] if rel else 'unknown'}")
        self.notes.setMarkdown(rel["notes"] if rel else "")
        if not message and rel:
            if not newer: message = "You have the latest version."
            elif not FROZEN: message = "Clipper is running from source. Get the new code from the release page."
            elif not rel["asset"]: message = "This release has no download for your version of Clipper."
        self.state.setText(message)
        self.go_btn.setVisible(newer and FROZEN and bool(rel["asset"])); self.go_btn.setEnabled(True)
        self.close_btn.setText(self.close_text())
        self.page_btn.setEnabled(bool(update.get_repo()))
        self.again_btn.setEnabled(True)

    def close_text(self):
        """"Later" while there is an update to put off."""
        return "Later" if not self.go_btn.isHidden() else "Close"

    def show_working(self, message):
        self.go_btn.setEnabled(False); self.again_btn.setEnabled(False); self.close_btn.setText("Cancel")
        self.pb.setRange(0, 1000); self.pb.setValue(0); self.pb.show(); self.state.setText(message)

    def show_stopped(self, message):
        self.pb.hide(); self.close_btn.setText(self.close_text()); self.go_btn.setEnabled(True); self.again_btn.setEnabled(True)
        self.state.setText(message)


class Updates:
    """The Update button, the startup notice and the update itself. Mixed into MainWindow."""

    def init_updates(self):
        self.update_dialog, self.release, self.update_cancel = None, None, None
        self.update_checking, self.restarting = False, False
        self.offer_update = False  # set for the check made at startup: show the window if there is something new
        if FROZEN:  # a source checkout only checks when the button is pressed
            threading.Thread(target=update.cleanup, daemon=True).start()
            QTimer.singleShot(1200, self.check_at_startup)

    def check_at_startup(self):
        self.offer_update = True
        self.check_updates(quiet=True)

    def build_update_button(self):
        self.update_btn = QPushButton("Update"); self.update_btn.clicked.connect(lambda _=False: self.open_updates())
        return self.update_btn

    def open_updates(self):
        if self.update_dialog is None: self.update_dialog = UpdateDialog(self)
        self.update_dialog.open()
        if self.update_cancel is None: self.check_updates()

    def check_updates(self, quiet=False):
        if self.update_checking or self.update_cancel is not None: return
        self.update_checking = True
        if self.update_dialog and not quiet:
            self.update_dialog.again_btn.setEnabled(False); self.update_dialog.state.setText("Checking for updates...")
        def run():
            try: self.emit("update_checked", update.latest_release(update.get_repo()), "")
            except Exception as e: self.emit("update_checked", None, str(e))
        threading.Thread(target=run, daemon=True).start()

    def on_update_checked(self, rel, error):
        self.update_checking = False
        if rel: self.release = rel
        newer = bool(self.release) and update.is_newer(self.release["version"])
        self.update_btn.setText(f"Update to {self.release['version']}  ●" if newer else "Update")  # a notice, nothing more
        if self.update_dialog and self.update_cancel is None: self.update_dialog.show_release(rel, error)
        offer, self.offer_update = self.offer_update, False
        if offer and newer and rel and rel["asset"]: self.offer_release(rel)

    def offer_release(self, rel):
        """The startup pop-up. It stays out of the way of work already begun; the button keeps its dot."""
        if self.busy_reason() or QApplication.activeModalWidget() is not None: return
        if self.update_dialog is None: self.update_dialog = UpdateDialog(self)
        self.update_dialog.show_release(rel)
        self.update_dialog.open()

    def open_release_page(self):
        repo = update.get_repo()
        if repo: webbrowser.open((self.release or {}).get("page") or update.releases_page(repo))

    def busy_reason(self):
        """Why the app can't restart right now, or ''."""
        if self.running: return "a clip job is running"
        if self.editor_page.job is not None: return "the editor is still working on a video"
        if self.job_busy: return "the Setup page is still installing"
        if self.pulling: return "an AI model is downloading"
        if self.yt_running: return "a YouTube upload is running"
        return ""

    def start_update(self):
        d = self.update_dialog
        if self.update_cancel is not None or not self.release: return
        why = self.busy_reason()
        if why: d.show_stopped(f"Can't update while {why}. Try again when it has finished."); return
        cancel = self.update_cancel = threading.Event()
        asset, exe = self.release["asset"], Path(sys.executable)
        d.show_working("Downloading...")
        def run():
            shown = [-1]
            def progress(done, total):
                step = int(done * 1000 / total) if total else 0
                if step != shown[0]: shown[0] = step; self.emit("update_progress", step, done, total)
            try:
                new = update.download(asset, exe, progress, cancel.is_set)
                self.emit("update_status", "Checking that the new version starts...")
                update.check_starts(new, cancel.is_set)
                self.emit("update_ready", new, exe, cancel)
            except Exception as e:
                update.new_path(exe).unlink(missing_ok=True)
                self.emit("update_failed", str(e))
        threading.Thread(target=run, daemon=True).start()

    def cancel_update(self):
        if self.update_cancel is not None: self.update_cancel.set()

    def on_update_progress(self, step, done, total):
        self.update_dialog.pb.setValue(step)
        self.update_dialog.state.setText(f"Downloading... {done / 1e6:.0f} of {total / 1e6:.0f} MB" if total else f"Downloading... {done / 1e6:.0f} MB")

    def on_update_status(self, text):
        self.update_dialog.pb.setRange(0, 0); self.update_dialog.state.setText(text)

    def on_update_failed(self, message):
        self.update_cancel = None; self.update_dialog.show_stopped(message); self.on_log("Update: " + message)

    def on_update_ready(self, new, exe, cancel):
        why = self.busy_reason()
        if cancel.is_set() or why or not self.editor_page.may_discard():
            new.unlink(missing_ok=True)
            self.on_update_failed(f"Can't update while {why}." if why else "Update cancelled.")
            return
        try:
            self.save()  # the new version reads these settings as it starts
            update.install(new, exe)
        except (update.UpdateError, OSError) as e:
            new.unlink(missing_ok=True); self.on_update_failed(str(e)); return
        self.restarting = True
        self.close()
