import os, re, threading, webbrowser
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QVBoxLayout
from clipper.sysutil import kill_tree
from clipper.setup import SUGGESTED, have_mod, ollama_models, pull_ollama_model
from clipper.settings import SETTINGS_FILE
from clipper.moments import YT_CATEGORIES
from clipper.qt.dialogs import UploadDialog
from clipper.qt.widgets import Combo


class Extras:
    """Ollama model download and YouTube upload (the Setup page is in setup_page.py). Mixed into MainWindow."""

    def init_extras(self):
        self.model_cbs, self.models_loaded = [], False
        self.pulling, self.pull_cancel = False, threading.Event()
        self.job, self.job_busy, self.setup_info, self.asked_setup = None, False, None, False
        self.setup_prog, self.setup_ticks, self.setup_widgets = {}, {}, {}
        self.uploaded, self.yt_cancel, self.yt_running = set(), None, False
        QTimer.singleShot(600, self.setup_check)

    def page_shown(self, name):
        if name == "Picking" and not self.models_loaded:
            self.models_loaded = True; self.refresh_models(quiet=True)

    # ───────── small UI helpers ─────────
    def _card(self, title=None, sub=None):
        card = QFrame(); card.setObjectName("card")
        v = QVBoxLayout(card); v.setContentsMargins(24, 18, 24, 18); v.setSpacing(8)
        if title:
            t = QLabel(title); t.setStyleSheet("font-size:11pt;font-weight:700;"); v.addWidget(t)
        if sub:
            s = QLabel(sub); s.setObjectName("hint"); s.setWordWrap(True); v.addWidget(s)
        return card, v

    @staticmethod
    def _clear(layout):
        while layout.count():
            w = layout.takeAt(0).widget()
            if w: w.hide(); w.deleteLater()

    @staticmethod
    def _btn(text, fn, primary=False):
        b = QPushButton(text); b.setCursor(Qt.PointingHandCursor)
        if primary: b.setObjectName("primary")
        b.clicked.connect(lambda _=False: fn())
        return b

    def start_job(self, title, fn, cancellable=True):
        if self.job_busy: QMessageBox.information(self, "Setup", "Another task is still running. Wait for it, or press Cancel on the Setup page."); return
        self.job_busy = True; job = self.job = {"cancel": False, "p": None}
        self.job_pb.show(); self.job_stop.setEnabled(cancellable); self.slog("— " + title)
        def run():
            ok = False
            try: ok = bool(fn(lambda t: self.emit("setup_log", t), job))
            except Exception as e: self.emit("setup_log", f"Error: {e}")
            self.emit("setup_done", title, ok)
        threading.Thread(target=run, daemon=True).start()

    def job_cancel(self):
        if not self.job: return
        self.job["cancel"] = True; p = self.job.get("p")
        if p and p.poll() is None: kill_tree(p)

    def on_setup_done(self, title, ok):
        self.job_busy = False; self.job_pb.hide(); self.job_stop.setEnabled(False); self.slog(("Done: " if ok else "FAILED: ") + title)
        if ok and "CUDA" in title: self.slog("Restart Clipper so the GPU libraries are loaded.")
        self.setup_check()

    # ───────── AI picker: download more Ollama models ─────────
    def build_models_card(self):
        card, v = self._card("Download more models")
        self.gpu_note = QLabel("Checking your GPU..."); self.gpu_note.setObjectName("hint"); self.gpu_note.setWordWrap(True); v.addWidget(self.gpu_note)
        v.addWidget(QLabel("Installed"))
        self.installed_lbl = QLabel("Press Refresh in the Ollama model row to list them."); self.installed_lbl.setObjectName("hint"); self.installed_lbl.setWordWrap(True)
        v.addWidget(self.installed_lbl); v.addWidget(QLabel("Model to download"))
        ctl = QHBoxLayout(); ctl.setSpacing(8)
        self.pull_combo = Combo(); self.pull_combo.setEditable(True); self.pull_combo.addItems(list(SUGGESTED)); self.pull_combo.setCurrentText("llama3.2:3b")
        self.pull_combo.setMinimumWidth(260)
        self.pull_btn = self._btn("Download", self.pull_model, primary=True)
        self.pull_stop = self._btn("Cancel", self.pull_cancel.set); self.pull_stop.setEnabled(False)
        ctl.addWidget(self.pull_combo); ctl.addWidget(self.pull_btn); ctl.addWidget(self.pull_stop); ctl.addStretch(1); v.addLayout(ctl)
        self.pull_hint = QLabel(); self.pull_hint.setObjectName("hint"); self.pull_hint.setWordWrap(True); v.addWidget(self.pull_hint)
        self.pull_pb = QProgressBar(); self.pull_pb.setRange(0, 1000); self.pull_pb.setTextVisible(False); v.addWidget(self.pull_pb)
        self.pull_status = QLabel(); self.pull_status.setObjectName("hint"); v.addWidget(self.pull_status)
        self.pull_combo.editTextChanged.connect(self.pull_hint_update); self.pull_hint_update()
        return card

    def pull_hint_update(self, *_):
        g = SUGGESTED.get(self.pull_combo.currentText().strip())
        self.pull_hint.setText(f"About {g[0]} GB. {g[1]}" if g else "Any model name from ollama.com/library works, for example llama3.2:1b.")

    def pull_model(self):
        name = self.pull_combo.currentText().strip()
        if not name or self.pulling: return
        self.pulling = True; self.pull_cancel.clear(); self.pull_btn.setEnabled(False); self.pull_stop.setEnabled(True)
        self.pull_pb.setRange(0, 1000); self.pull_pb.setValue(0); self.pull_status.setText("Starting...")
        host = self.get["ollama_host"]().rstrip("/")
        def run():
            err = pull_ollama_model(host, name, lambda f, t: self.emit("pull_prog", f, t), self.pull_cancel.is_set)
            self.emit("pull_done", name, err)
        threading.Thread(target=run, daemon=True).start()

    def on_pull_prog(self, frac, text):
        if frac is None: self.pull_pb.setRange(0, 0)
        else: self.pull_pb.setRange(0, 1000); self.pull_pb.setValue(int(frac * 1000))
        self.pull_status.setText(text)

    def on_pull_done(self, name, err):
        self.pulling = False; self.pull_btn.setEnabled(True); self.pull_stop.setEnabled(False)
        self.pull_pb.setRange(0, 1000); self.pull_pb.setValue(0 if err else 1000)
        self.pull_status.setText(err or f"Downloaded {name}. Pick it in the Ollama model row above to use it.")
        if not err: self.refresh_models(quiet=True)

    def refresh_models(self, quiet=False):
        host = self.get["ollama_host"]().rstrip("/")
        threading.Thread(target=lambda: self.emit("models", ollama_models(host), quiet), daemon=True).start()

    def on_models(self, models, quiet):
        if models is None:
            self.installed_lbl.setText("Couldn't reach Ollama. Start it on the Setup page.")
            if not quiet: QMessageBox.warning(self, "Ollama", "Couldn't reach Ollama. Is it running? You can start it on the Setup page.")
            return
        names = [n for n, _ in models]
        values = names + [s for s in SUGGESTED if s not in names]  # installed first, then suggestions
        for cb in self.model_cbs:
            cur = cb.currentText(); cb.clear(); cb.addItems(values); cb.setCurrentText(cur)
        self.installed_lbl.setText(", ".join(f"{n} ({s / 1e9:.1f} GB)" for n, s in models) if names
                                   else "No models installed yet. Pick a suggestion from the dropdown, or download one below.")

    # ───────── YouTube ─────────
    def build_yt_card(self):
        card, v = self._card("Get YouTube upload credentials", "Clipper needs a client_secret.json from Google Cloud to upload. Here is how to get one:")
        for s in ("1.  Go to console.cloud.google.com  →  create a new project (or pick an existing one).",
                  "2.  APIs & Services  →  Library  →  search 'YouTube Data API v3'  →  Enable it.",
                  "3.  APIs & Services  →  OAuth consent screen  →  External  →  fill in a name. Add yourself as a Test user.",
                  "4.  APIs & Services  →  Credentials  →  Create Credentials  →  OAuth client ID.",
                  "5.  Application type: Desktop app.  Give it a name, then Create.",
                  "6.  Click 'Download JSON'.  Rename the file to client_secret.json.",
                  "7.  Put client_secret.json in your home folder (or set its path above).",
                  "8.  Turn on 'Upload clips to YouTube' above. The first upload opens a browser to sign in."):
            l = QLabel(s); l.setWordWrap(True); v.addWidget(l)
        bt = QHBoxLayout(); bt.setSpacing(8)
        bt.addWidget(self._btn("Open Google Cloud Console", lambda: webbrowser.open("https://console.cloud.google.com/"), primary=True))
        bt.addWidget(self._btn("Test connection", self.yt_test_connection)); bt.addStretch(1); v.addLayout(bt)
        return card

    def yt_test_connection(self):
        if not have_mod("googleapiclient") or not have_mod("google_auth_oauthlib"):
            QMessageBox.warning(self, "YouTube", "The YouTube packages aren't installed.\nGo to the Setup page and install 'YouTube upload packages', then try again."); return
        cs = Path(self.get["yt_client_secret"]()).expanduser()
        if not cs.is_file():
            QMessageBox.warning(self, "YouTube", f"client_secret.json not found at:\n{cs}\n\nDownload it from Google Cloud Console (see the steps above) and place it there, or set its path in the YouTube settings."); return
        QMessageBox.information(self, "YouTube", f"client_secret.json found at:\n{cs}\n\nEverything looks ready. The first upload will open a browser to sign in to Google.")

    def upload_button_clicked(self):
        if self.running: QMessageBox.information(self, "Clipper", "Wait for the current job to finish, or cancel it first."); return
        if self.yt_running: QMessageBox.information(self, "Clipper", "An upload is already running."); return
        files = [f for f in (self.last_files or []) if Path(f["path"] if isinstance(f, dict) else f).is_file()]
        files = [f if isinstance(f, dict) else {"path": str(f), "title": Path(f).stem} for f in files]
        self.upload_win = UploadDialog(self, files, self.uploaded, self.upload_youtube); self.upload_win.open()

    def upload_youtube(self, files):
        """Upload clips in a background thread. 'files' is a list of dicts with path/title/description."""
        try: c = self.cfg()
        except ValueError as e: self.on_log("Error: " + str(e)); return
        if not have_mod("googleapiclient") or not have_mod("google_auth_oauthlib"):
            self.on_log("YouTube upload: packages not installed. Go to Setup to install them."); return
        cs_path = Path(c["yt_client_secret"]).expanduser()
        if not cs_path.is_file():
            self.on_log(f"YouTube upload: client_secret.json not found at {cs_path}. See the YouTube settings page for steps."); return
        token_path = SETTINGS_FILE.parent / "youtube_token.json"
        privacy, hashtags_in_title = c["yt_privacy"], c["yt_hashtags_in_title"]
        default_tags = [t.strip() for t in c["yt_default_tags"].split(",") if t.strip()]
        cancel_ev = threading.Event(); self.yt_cancel = cancel_ev; self.yt_running = True
        self.yt_btn.setEnabled(False); self.yt_stop.setEnabled(True); self.yt_stop.show()
        self.status.setText(f"Uploading {len(files)} clip(s) to YouTube...")
        def run():
            try:
                from google.oauth2.credentials import Credentials
                from google_auth_oauthlib.flow import InstalledAppFlow
                from google.auth.transport.requests import Request
                from googleapiclient.discovery import build
                from googleapiclient.http import MediaFileUpload
            except ImportError as e:
                self.emit("log", f"YouTube upload: missing package ({e}). Install 'YouTube upload packages' on the Setup page."); self.emit("yt_done"); return
            SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
            creds = None
            if token_path.is_file():
                try: creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
                except Exception: creds = None
            if creds and creds.expired and creds.refresh_token:
                try: creds.refresh(Request())
                except Exception: creds = None
            if not creds or not creds.valid:
                try:
                    creds = InstalledAppFlow.from_client_secrets_file(str(cs_path), SCOPES).run_local_server(port=0)  # opens the default browser
                except Exception as e:
                    self.emit("log", f"YouTube auth failed: {e}"); self.emit("yt_done"); return
                try:
                    token_path.parent.mkdir(parents=True, exist_ok=True); token_path.write_text(creds.to_json(), encoding="utf-8")
                    os.chmod(token_path, 0o600)  # the token grants upload access; keep it private
                except OSError: pass
            try: youtube = build("youtube", "v3", credentials=creds, static_discovery=False)
            except Exception as e:
                self.emit("log", f"YouTube: couldn't connect to the API: {e}"); self.emit("yt_done"); return
            uploaded = 0
            for i, f in enumerate(files, 1):
                if cancel_ev.is_set(): break
                path = f["path"] if isinstance(f, dict) else str(f)
                title = (f.get("yt_title") or f.get("title") or Path(path).stem) if isinstance(f, dict) else Path(path).stem
                desc = (f.get("yt_description") or f.get("description") or "") if isinstance(f, dict) else ""
                desc_tags = re.findall(r"#\w+", desc)
                if hashtags_in_title and desc_tags:
                    tag_str = " " + " ".join(desc_tags[:5])
                    if tag_str.strip() not in title: title = (title + tag_str)[:100]  # YouTube title limit is 100 chars
                tags, size = [], 0
                for t in (list(f.get("yt_tags") or []) if isinstance(f, dict) else []) + default_tags + [t.lstrip("#") for t in desc_tags]:
                    if t and t.lower() not in {x.lower() for x in tags} and size + len(t) + 1 <= 450: tags.append(t); size += len(t) + 1
                body = {"snippet": {"title": title[:100], "description": desc[:5000], "tags": tags, "categoryId": YT_CATEGORIES.get(c["yt_category"], "22")},
                        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
                self.emit("log", f"YouTube: uploading {Path(path).name} ({i}/{len(files)}) as {privacy}...")
                try:
                    media = MediaFileUpload(path, mimetype="video/mp4", resumable=True, chunksize=10 * 1024 * 1024)
                    request = youtube.videos().insert(part=",".join(body.keys()), body=body, media_body=media)
                    response = None
                    while response is None:
                        if cancel_ev.is_set(): break
                        status, response = request.next_chunk()
                        if status: self.emit("log", f"  {Path(path).name}: {int(status.progress() * 100)}%")
                    if response and response.get("id"):
                        self.emit("log", f"YouTube: uploaded {Path(path).name} → https://www.youtube.com/watch?v={response['id']}")
                        uploaded += 1; self.emit("yt_uploaded", path)
                    elif response and response.get("error"):
                        self.emit("log", f"YouTube: error uploading {Path(path).name}: {response['error'].get('message', '?')}")
                except Exception as e:
                    self.emit("log", f"YouTube: error uploading {Path(path).name}: {e}")
            note = " (cancelled)" if cancel_ev.is_set() else ""
            self.emit("log", f"YouTube: done{note}. {uploaded} of {len(files)} clip(s) uploaded." if uploaded else "YouTube: no clips were uploaded.")
            self.emit("yt_done")
        threading.Thread(target=run, daemon=True).start()

    def yt_stop_clicked(self):
        if self.yt_cancel: self.yt_cancel.set()
        self.yt_stop.setEnabled(False); self.on_log("YouTube upload: stopping after the current chunk...")

    def on_yt_done(self):
        self.yt_running = False; self.yt_btn.setEnabled(True); self.yt_stop.setEnabled(False); self.yt_stop.hide(); self.status.setText("Ready.")

    def on_yt_uploaded(self, path):
        self.uploaded.add(str(Path(path)))
