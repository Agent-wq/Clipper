"""Window conveniences: the link field, recent videos, window size, error pop-ups and caption style previews.
Mixed into MainWindow."""
import base64, shutil, tempfile
from pathlib import Path
from PySide6.QtCore import QByteArray, QEvent, QObject, QSize, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox, QPushButton
from clipper.edit import CAP_PRESETS, SSA_ALIGN, build_caption_ass, cap_place, resolve_caption
from clipper.settings import SCHEMA, cast, link_problem, normalize_source, push_recent
from clipper.qt.theme import DANGER
from clipper.qt.widgets import Shot

PREVIEW_W, PREVIEW_H, BAND = 360, 640, 160
PREVIEW_WORDS = [(0.0, 0.5, "your"), (0.5, 1.0, "caption"), (1.0, 1.5, "here")]


def preview_args(cfg, preset, folder, name):
    """ffmpeg arguments that draw one sample frame of a caption style. Writes the subtitle file into `folder`."""
    c = dict(cfg, cap_preset=preset, captions=True, cap_position="middle")
    ass = build_caption_ass(c, PREVIEW_W, PREVIEW_H, 1.5, PREVIEW_WORDS)
    if ass:
        (Path(folder) / f"{name}.ass").write_text(ass, encoding="utf-8")
        draw = f"ass={name}.ass"
    else:  # "Classic" is drawn as ordinary subtitles, the way a render does it
        (Path(folder) / f"{name}.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nYour caption here\n", encoding="utf-8")
        p = resolve_caption(c); h = p["color"]; align, _ = cap_place(c, PREVIEW_H)
        font = "".join(x for x in str(c["cap_font"]) if x not in ",'\r\n").strip() or "Arial"
        draw = (f"subtitles={name}.srt:force_style='FontName={font},FontSize={c['cap_size']},Alignment={SSA_ALIGN[align]},"
                f"Outline={p['outline']:g},Bold={int(p['bold'])},PrimaryColour=&H00{h[4:6]}{h[2:4]}{h[0:2]}'")
    return ["-f", "lavfi", "-i", f"color=c=0x2a2a2a:s={PREVIEW_W}x{PREVIEW_H}:d=2", "-vf",
            f"{draw},crop={PREVIEW_W}:{BAND}:0:{(PREVIEW_H - BAND) // 2}", "-ss", "0.75", "-frames:v", "1"]


class _OnShow(QObject):
    def __init__(self, parent, call):
        super().__init__(parent); self.call = call

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show: self.call()
        return False


class Usability:
    def init_usability(self):
        self.recent, self.preview_key, self.preview_queue = [], None, []
        self.preview_dir = None
        self.link_timer = QTimer(self); self.link_timer.setSingleShot(True); self.link_timer.setInterval(700)
        self.link_timer.timeout.connect(self.check_link)

    # ───────── the link field ─────────
    def build_link_tools(self, top):
        """The buttons beside the link field and the line under it."""
        self.url.setClearButtonEnabled(True)
        self.paste_btn = QPushButton("Paste"); self.paste_btn.clicked.connect(lambda _=False: self.url.setText(self.clip_link()))
        self.recent_btn = QPushButton("Recent"); self.recent_btn.clicked.connect(lambda _=False: self.show_recent())
        for b in (self.paste_btn, self.recent_btn):
            b.setMinimumHeight(44); top.addWidget(b)
        self.link_note = QLabel(); self.link_note.setStyleSheet(f"color:{DANGER};"); self.link_note.hide()
        self.url.textChanged.connect(self.link_changed)
        QApplication.clipboard().dataChanged.connect(self.link_buttons)
        self.link_buttons()

    @staticmethod
    def clip_link():
        text = QApplication.clipboard().text().strip()
        return text if text.startswith(("http://", "https://")) and len(text.split()) == 1 else ""

    def link_buttons(self):
        self.paste_btn.setVisible(not self.url.text() and bool(self.clip_link()))
        self.recent_btn.setVisible(bool(self.recent))

    def link_changed(self, _text):
        self.link_note.hide(); self.link_timer.start(); self.link_buttons()

    def check_link(self):
        problem = link_problem(self.url.text())
        self.link_note.setText(problem); self.link_note.setVisible(bool(problem))

    def show_recent(self):
        menu = QMenu(self)
        for src in self.recent:
            label = src if len(src) <= 80 else src[:38] + "…" + src[-40:]
            menu.addAction(label.replace("&", "&&"), lambda s=src: self.url.setText(s))
        menu.addSeparator(); menu.addAction("Clear this list", self.clear_recent)
        menu.exec(self.recent_btn.mapToGlobal(self.recent_btn.rect().bottomLeft()))

    def clear_recent(self):
        self.recent = []; self.link_buttons()

    def add_recent(self, source):
        self.recent = push_recent(self.recent, normalize_source(source)); self.link_buttons()

    # ───────── remembered between sessions ─────────
    def session_data(self):
        return {"_geometry": base64.b64encode(bytes(self.saveGeometry())).decode(), "_recent": self.recent}

    def load_session(self, data):
        recent = data.get("_recent")
        self.recent = [r for r in recent if isinstance(r, str)][:8] if isinstance(recent, list) else []
        try: self.restoreGeometry(QByteArray(base64.b64decode(data.get("_geometry") or "", validate=True)))
        except (ValueError, TypeError): pass
        self.link_buttons()

    def fit_to_screen(self):
        screen = self.screen().availableGeometry()
        self.setMinimumSize(min(940, screen.width()), min(520, screen.height() - 40))
        self.resize(min(1280, screen.width() - 20), min(860, screen.height() - 50))

    # ───────── errors ─────────
    def error_popup(self, message):
        """Say what went wrong, with a button to the page that can fix it."""
        box = QMessageBox(QMessageBox.Warning, "Clipper", "Something went wrong", QMessageBox.Close, self)
        box.setInformativeText(message if len(message) <= 600 else message[:600] + "…")
        page = self.error_page(message)
        if page:
            go = box.addButton(f"Open {page}", QMessageBox.AcceptRole)
            go.clicked.connect(lambda _=False, p=page: self.show_page(p))
        self.error_box = box; box.open()

    def error_page(self, message):
        """The page whose settings or buttons can fix this error, or None."""
        row = lambda key: next((e["page"] for e in self.index if e["key"] == key), None)
        if "No speech found" in message: return row("language")
        if "No usable clips" in message: return row("min_len")
        if "Download it on the AI picker page" in message: return row("ollama_model")
        if any(x in message for x in ("Setup page", "not installed or not on PATH", "Ollama request failed", "PyAV", "Download failed")): return "Setup"
        return None

    # ───────── caption style previews ─────────
    def build_previews(self):
        combo = self.ctl["cap_preset"]; combo.setIconSize(QSize(135, 60)); combo.setMinimumWidth(300)
        self.preview_shot = Shot(self)
        self.preview_filter = _OnShow(self, self.make_previews); combo.view().installEventFilter(self.preview_filter)

    def page_shown(self, name):
        super().page_shown(name)
        if any(e["key"] == "cap_preset" and e["page"] == name for e in self.index): self.make_previews()

    def make_previews(self):
        cfg = {}
        for key, _, kind, default, *_ in SCHEMA["Captions"]:
            try: cfg[key] = cast(kind, default, self.get[key]())
            except ValueError: cfg[key] = default
        look = tuple(cfg[k] for k in ("cap_font", "cap_size", "cap_color", "cap_hl_color"))
        if look == self.preview_key: return
        self.preview_key, self.preview_cfg = look, cfg
        if not self.preview_dir: self.preview_dir = Path(tempfile.mkdtemp(prefix="clipper_styles_"))
        running = bool(self.preview_queue)
        self.preview_queue = list(enumerate(CAP_PRESETS))
        if not running: self.next_preview()

    def next_preview(self):
        if not self.preview_queue: return
        i, preset = self.preview_queue[0]
        out = self.preview_dir / f"p{i}.png"
        def done(ok):
            combo = self.ctl["cap_preset"]; at = combo.findText(preset)
            if ok and at >= 0: combo.setItemIcon(at, QIcon(QPixmap(str(out))))
            if self.preview_queue and self.preview_queue[0] == (i, preset): self.preview_queue.pop(0)
            self.next_preview()
        try: args = preview_args(self.preview_cfg, preset, self.preview_dir, f"p{i}")
        except (OSError, ValueError): self.preview_queue = []; return
        self.preview_shot.start(args, out, done, 30, cwd=str(self.preview_dir))

    def remove_previews(self):
        if self.preview_dir: shutil.rmtree(self.preview_dir, ignore_errors=True); self.preview_dir = None
