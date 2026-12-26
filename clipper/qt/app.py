import html, json, os, shutil, subprocess, sys, threading, time, traceback
from pathlib import Path
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QToolButton, QMenu, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)
from clipper.sysutil import VERSION, WIN, which
from clipper.setup import SUGGESTED
from clipper.settings import HIDDEN, PICK_AI, PRESETS, SCHEMA, SETTINGS_FILE, STEPS, WEIGHTS, cast, fmt_t, migrate_settings, normalize_source, load_presets
from clipper.pipeline import Cancelled, Pipeline
from clipper.qt import theme
from clipper.qt.editor import show_shortcuts
from clipper.qt.icon import app_icon
from clipper.qt.theme import ACC, DANGER, FG, MUTED, SUBTITLES, SUCCESS
from clipper.qt.widgets import Combo, DSpin, Spin, Switch, ClickFilter
from clipper.qt.dialogs import RegionDialog, ReviewDialog
from clipper.qt.extras import Extras
from clipper.qt.setup_page import SetupPage
from clipper.qt.usability import Usability
from clipper.qt.library_page import LibraryPage
from clipper.project import new_log
from clipper.qt.results import Results
from clipper.qt.updates import Updates
from clipper.qt.editor_page import EditorPage

GATES = {"Captions": "captions", "Watermark": "wm_enabled",
         "Split screen": "split_enabled", "YouTube": "yt_enabled"}

GROUPS = {
    "Input": ("Where the video comes from and how its speech is read.", ["Source", "Transcribe"]),
    "Picking": ("How moments are chosen, and how many clips you get.", ["AI picker", "Growth", "Clips"]),
    "Look": ("Captions and the creator credit.", ["Captions", "Watermark"]),
    "Layout": ("The shape of the finished clips and the split-screen layout.", ["Split screen", "Video"]),
    "Output": ("Where files are saved, and uploading to YouTube.", ["Output", "YouTube"]),
}

class Bridge(QObject):
    """Carries events from the worker thread to the UI thread."""
    event = Signal(object)


class MainWindow(Results, LibraryPage, Usability, SetupPage, Extras, Updates, QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Clipper {VERSION} — Video to Short Clips"); self.setWindowIcon(app_icon())
        self.fit_to_screen()
        self.setAcceptDrops(True)
        self.get, self.set, self.rows, self.pages, self.nav, self.chips, self.ctl = {}, {}, [], {}, {}, [], {}
        self.index, self.cur_page, self.row_of = [], "Progress", {}
        self.t_start = time.time()
        self.log_file, self.saved_paths = None, []
        self.cancel_ev, self.pipe, self.running, self.last_files, self.t_step = threading.Event(), None, False, [], time.time()
        self.fonts = sorted({f for f in QFontDatabase.families() if f and not f.startswith("@")}, key=str.lower)
        self.bridge = Bridge(); self.bridge.event.connect(self.dispatch)
        self.emit = lambda *a: self.bridge.event.emit(a)
        self.init_extras(); self.init_updates(); self.init_usability()
        self.build(); self.load(); self.toggle_adv(); self.show_page("Progress")
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.browse)
        QShortcut(QKeySequence("F1"), self, activated=self.show_keys)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.start)
        QShortcut(QKeySequence("Esc"), self, activated=self.esc_stop)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: self.search.setFocus())

    # ───────── layout ─────────
    def build(self):
        root = QWidget(); root.setObjectName("root"); self.setCentralWidget(root)
        lay = QHBoxLayout(root); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self.build_side()); lay.addWidget(self.build_main(), 1)

    def build_side(self):
        side = QFrame(); side.setObjectName("side"); side.setFixedWidth(220)
        v = QVBoxLayout(side); v.setContentsMargins(0, 24, 0, 0); v.setSpacing(0)
        brand = QLabel("CLIPPER"); brand.setObjectName("brand"); brand.setIndent(22)
        sub = QLabel("VIDEO WORKSPACE"); sub.setObjectName("section"); sub.setIndent(22); sub.setContentsMargins(0, 4, 0, 18)
        v.addWidget(brand); v.addWidget(sub)
        self.search = QLineEdit(); self.search.setPlaceholderText("Search settings"); self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Ctrl+F"); self.search.textChanged.connect(self.on_search); self.search.returnPressed.connect(self.search_first)
        sbox = QWidget(); sl = QVBoxLayout(sbox); sl.setContentsMargins(16, 0, 16, 10); sl.addWidget(self.search); v.addWidget(sbox)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget(); nv = QVBoxLayout(body); nv.setContentsMargins(0, 0, 0, 0); nv.setSpacing(0)
        self.group = QButtonGroup(self); self.group.setExclusive(True)

        def nav(name):
            b = QPushButton(name); b.setObjectName("nav"); b.setCheckable(True); b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=name: self.show_page(n))
            self.group.addButton(b); self.nav[name] = b; nv.addWidget(b)

        def label(text):
            l = QLabel(text); l.setObjectName("section"); l.setIndent(22); l.setContentsMargins(0, 18, 0, 8); nv.addWidget(l)
        nav("Progress"); nav("Editor"); nav("Library"); label("WORKSPACE SETTINGS")
        for name in GROUPS: nav(name)
        label("TOOLS"); nav("Setup")
        nv.addStretch(1)
        scroll.setWidget(body); v.addWidget(scroll, 1)

        bot = QWidget(); bv = QVBoxLayout(bot); bv.setContentsMargins(20, 14, 20, 20); bv.setSpacing(6)
        lab = QLabel("QUICK PRESET"); lab.setObjectName("section"); bv.addWidget(lab)
        pc = Combo(); pc.addItem("Choose a preset"); pc.addItems(list(PRESETS))
        def picked(i):
            if i > 0: self.preset_chosen(pc.itemText(i)); pc.setCurrentIndex(0)  # so the same one can be applied again
        self.preset_combo = pc; pc.activated.connect(picked); bv.addWidget(pc)
        row = QHBoxLayout(); row.setContentsMargins(0, 12, 0, 0); row.addWidget(QLabel("Advanced options")); row.addStretch(1)
        self.adv = Switch(); self.adv.toggled.connect(lambda _: self.toggle_adv()); row.addWidget(self.adv); bv.addLayout(row)
        bv.addSpacing(8); bv.addWidget(self.build_update_button())
        v.addWidget(bot)
        return side

    def build_main(self):
        main = QWidget(); v = QVBoxLayout(main); v.setContentsMargins(30, 24, 30, 0); v.setSpacing(18)
        top = QHBoxLayout(); top.setSpacing(10)
        self.url = QLineEdit(); self.url.setPlaceholderText("Paste a video URL or select a local video file")
        self.url.setMinimumHeight(44); self.url.returnPressed.connect(self.start)
        self.url.setAcceptDrops(False)
        b_file = QPushButton("Choose file"); b_file.clicked.connect(self.browse)
        self.go_btn = QPushButton("Make clips"); self.go_btn.setObjectName("primary"); self.go_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton("Cancel"); self.stop_btn.setEnabled(False); self.stop_btn.clicked.connect(self.stop)
        top.addWidget(self.url, 1)
        self.more_btn = QToolButton(); self.more_btn.setText("▾"); self.more_btn.setToolTip("Other ways to start")
        self.more_btn.setPopupMode(QToolButton.InstantPopup); menu = QMenu(self.more_btn)
        menu.addAction("Pick moments only, don't render", lambda: self.start(pick_only=True)); self.more_btn.setMenu(menu)
        for b in (b_file, self.go_btn, self.more_btn, self.stop_btn):
            b.setMinimumHeight(44); b.setCursor(Qt.PointingHandCursor); top.addWidget(b)
        self.build_link_tools(top)
        self.stack = QStackedWidget()
        v.addLayout(top); v.addWidget(self.link_note); v.addWidget(self.stack, 1)
        self.build_progress()
        for page, (sub, sections) in GROUPS.items(): self.build_group(page, sub, sections)
        self.build_search_page(); self.build_library(); self.fill_presets()
        self.build_setup()
        self.editor_page = EditorPage(self); self.pages["Editor"] = self.editor_page; self.stack.addWidget(self.editor_page)
        self.wire_rules(); self.build_previews()
        return main

    def make_page(self, title, sub):
        sc = QScrollArea(); sc.setWidgetResizable(True); sc.setFrameShape(QFrame.NoFrame)
        body = QWidget(); lay = QVBoxLayout(body); lay.setContentsMargins(0, 8, 14, 28); lay.setSpacing(18)
        t = QLabel(title); t.setObjectName("title"); s = QLabel(sub); s.setObjectName("subtitle"); s.setWordWrap(True)
        lay.addWidget(t); lay.addWidget(s); lay.addSpacing(4)
        sc.setWidget(body); return sc, lay

    def build_group(self, page, sub, sections):
        sc, lay = self.make_page(page, sub)
        for name in sections:
            head = QLabel(name); head.setStyleSheet("font-size:13pt;font-weight:700;"); head.setContentsMargins(0, 10, 0, 0); lay.addWidget(head)
            if SUBTITLES.get(name):
                h = QLabel(SUBTITLES[name]); h.setObjectName("hint"); h.setWordWrap(True); lay.addWidget(h)
            card = QFrame(); card.setObjectName("card")
            cl = QVBoxLayout(card); cl.setContentsMargins(24, 4, 24, 4); cl.setSpacing(0)
            rws = []
            for i, it in enumerate(SCHEMA[name]):
                if it[0] in HIDDEN: self.keep_value(it[0], it[3]); continue
                row = self.add_row(i, *it); rws.append(row); cl.addWidget(row); self.row_of[it[0]] = row
                self.index.append(dict(key=it[0], label=it[1], hint=it[5], page=page, section=name, row=row, adv=it[6]))
            if name in GATES:
                sw = self.ctl[GATES[name]]
                def apply(on, rest=rws[1:]):
                    for r in rest: r.setEnabled(bool(on))
                sw.toggled.connect(apply); apply(sw.isChecked())
            if name == "Captions":  # the highlight color only matters for animated captions
                def animated_only(*_):
                    self.row_of["cap_hl_color"].setEnabled(self.ctl["captions"].isChecked() and self.ctl["cap_preset"].currentText() != "Classic")
                self.ctl["captions"].toggled.connect(animated_only); self.ctl["cap_preset"].currentTextChanged.connect(animated_only); animated_only()
            lay.addWidget(card)
            if name == "AI picker": lay.addWidget(self.build_models_card())
            if name == "YouTube": lay.addWidget(self.build_yt_card())
        lay.addStretch(1)
        self.pages[page] = sc; self.stack.addWidget(sc)

    def keep_value(self, key, default):
        """A setting with no control: it is still read, saved and loaded."""
        box = [str(default)]
        self.get[key] = lambda: box[0]
        self.set[key] = lambda v: box.__setitem__(0, str(v))

    def wire_rules(self):
        """Settings that depend on another setting. Wired after every page exists, so the order of the sections doesn't matter."""
        mode, face, split = self.ctl["pick_mode"], self.ctl["face_track"], self.ctl["split_enabled"]
        def picking(*_):
            ai = mode.currentText() == PICK_AI
            for it in SCHEMA["AI picker"]:
                if it[0] != "pick_mode": self.row_of[it[0]].setEnabled(ai)
            self.row_of["pick_min_score"].setVisible(ai)
        def framing(*_):  # face tracking and split screen exclude each other; if old settings have both on, split screen wins
            face.setEnabled(not split.isChecked())
            split.setEnabled(split.isChecked() or not face.isChecked())
            self.toggle_adv()
        mode.currentTextChanged.connect(picking); face.toggled.connect(framing); split.toggled.connect(framing)
        picking(); framing()
        tab = self.ctl["editor_tab"]; tab.toggled.connect(self.editor_tab_changed); self.editor_tab_changed(tab.isChecked())

    # ───────── the Editor tab ─────────
    def editor_tab_changed(self, on):
        self.nav["Editor"].setVisible(bool(on))
        if not on:
            self.editor_page.back()  # a clip from the review goes back with its edits
            if self.cur_page == "Editor": self.show_page("Progress")

    def edit_in_tab(self, dialog, i):
        """Called by the review window. False when the tab is off, so it opens its own editor window."""
        if not self.get["editor_tab"](): return False
        if self.editor_page.load_review(dialog, i):
            dialog.hide()  # a dialog stays on top of its parent, so it has to get out of the way
            self.status.setText("Editing a clip. Use Back to review on the Editor tab to continue.")
            self.show_page("Editor"); self.raise_(); self.activateWindow(); self.editor_page.panel.tl.setFocus()
        return True

    def back_to_review(self, dialog):
        self.status.setText("Waiting for your review..."); self.show_page("Progress")
        dialog.show(); dialog.raise_(); dialog.activateWindow()

    def show_keys(self): show_shortcuts(self, app=True)

    def build_search_page(self):
        pg = QWidget(); v = QVBoxLayout(pg); v.setContentsMargins(0, 8, 0, 20); v.setSpacing(14)
        t = QLabel("Search"); t.setObjectName("title")
        self.search_sub = QLabel(""); self.search_sub.setObjectName("subtitle")
        self.results = QListWidget(); self.results.itemClicked.connect(lambda it: self.go_to(it.data(Qt.UserRole)))
        v.addWidget(t); v.addWidget(self.search_sub); v.addWidget(self.results, 1)
        self.pages["Search"] = pg; self.stack.addWidget(pg)

    def on_search(self, text):
        words = text.lower().split()
        if not words: self.show_page(self.cur_page); return
        self.results.clear(); n = 0
        for i, e in enumerate(self.index):
            blob = f"{e['label']} {e['hint']} {e['section']} {e['page']} {e['key']}".lower()
            if all(w in blob for w in words):
                it = QListWidgetItem(f"{e['label']}\n{e['page']} › {e['section']}"); it.setData(Qt.UserRole, i); self.results.addItem(it); n += 1
        self.search_sub.setText(f"{n} setting(s) match." if n else "Nothing matches. Try a shorter word.")
        self.show_page("Search")

    def search_first(self):
        if self.results.count(): self.go_to(self.results.item(0).data(Qt.UserRole))

    def go_to(self, i):
        e = self.index[i]
        if e["adv"] and not self.adv.isChecked(): self.adv.setChecked(True)  # the setting lives under Advanced options
        self.show_page(e["page"])
        row, sc = e["row"], self.pages[e["page"]]
        def flash():
            sc.ensureWidgetVisible(row, 0, 80)
            old = row.objectName(); row.setObjectName("hit"); row.setStyleSheet("QWidget#hit { background: #1f1f1f; border-radius: 8px; }")
            QTimer.singleShot(1400, lambda: (row.setStyleSheet(""), row.setObjectName("" if old == "hit" else old)))
        QTimer.singleShot(60, flash)

    def add_row(self, idx, key, label, kind, default, opts, hint, adv):
        row = QWidget(); outer = QVBoxLayout(row); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
        if idx:
            d = QFrame(); d.setObjectName("divider"); d.setFixedHeight(1); outer.addWidget(d)
        inner = QHBoxLayout(); inner.setContentsMargins(0, 14, 0, 14); inner.setSpacing(30); outer.addLayout(inner)
        left = QVBoxLayout(); left.setSpacing(3); left.addWidget(QLabel(label))
        if hint:
            h = QLabel(hint); h.setObjectName("hint"); h.setWordWrap(True); left.addWidget(h)
        inner.addLayout(left, 1)
        inner.addWidget(self.make_control(key, kind, default, opts), 0, Qt.AlignRight | Qt.AlignTop)
        self.rows.append((row, adv)); return row

    def make_control(self, key, kind, default, opts):
        g, s = self.get, self.set
        if kind == "bool":
            w = Switch(bool(default)); g[key] = w.isChecked; s[key] = lambda v, w=w: w.setChecked(bool(v)); self.ctl[key] = w
        elif kind == "choice":
            w = Combo(); w.addItems([str(o) for o in opts]); w.setCurrentText(str(default)); w.setMinimumWidth(220)
            g[key] = w.currentText; s[key] = lambda v, w=w: w.setCurrentText(str(v)); self.ctl[key] = w
        elif kind == "int":
            w = Spin(); w.setRange(int(opts[0]), int(opts[1])); w.setSingleStep(int(opts[2]) if len(opts) > 2 else 1)
            w.setValue(int(default)); w.setMinimumWidth(110)
            g[key] = w.value; s[key] = lambda v, w=w: w.setValue(int(float(v)))
        elif kind == "float":
            w = DSpin(); w.setDecimals(2); w.setRange(float(opts[0]), float(opts[1])); w.setSingleStep(float(opts[2]) if len(opts) > 2 else 0.1)
            w.setValue(float(default)); w.setMinimumWidth(110)
            g[key] = w.value; s[key] = lambda v, w=w: w.setValue(float(v))
        elif kind == "text":
            w = QPlainTextEdit(); w.setFixedSize(300, 76)
            g[key] = lambda w=w: w.toPlainText().strip(); s[key] = lambda v, w=w: w.setPlainText(str(v))
        elif kind == "ollama":
            w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
            cb = Combo(); cb.setEditable(True); cb.addItems(list(SUGGESTED)); cb.setCurrentText(str(default)); cb.setMinimumWidth(240)
            b = QPushButton("Refresh"); b.clicked.connect(lambda _=False: self.refresh_models())
            h.addWidget(cb); h.addWidget(b); self.model_cbs.append(cb)
            g[key] = cb.currentText; s[key] = cb.setCurrentText
        elif kind == "font":
            w = Combo(); w.setEditable(True); w.addItems(self.fonts); w.setCurrentText(str(default)); w.setMinimumWidth(240)
            g[key] = w.currentText; s[key] = w.setCurrentText
        elif kind == "path":
            w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
            e = QLineEdit(str(default)); e.setMinimumWidth(240); b = QPushButton("Browse")
            b.clicked.connect(lambda _=False, e=e, d=str(default): self.browse_path(e, d))
            h.addWidget(e); h.addWidget(b)
            g[key] = e.text; s[key] = lambda v, e=e: e.setText(str(v))
        else:
            w = QLineEdit(str(default)); w.setMinimumWidth(300)
            g[key] = w.text; s[key] = lambda v, w=w: w.setText(str(v))
        return w

    def browse_path(self, e, default):
        if default.lower().endswith(".json"): p = QFileDialog.getOpenFileName(self, "Choose file", e.text(), "JSON (*.json);;All files (*)")[0]
        else: p = QFileDialog.getExistingDirectory(self, "Choose folder", e.text())
        if p: e.setText(p)

    def toggle_adv(self):
        for row, adv in self.rows:
            if adv: row.setVisible(self.adv.isChecked())
        debug = self.row_of.get("face_debug")
        if debug: debug.setVisible(self.adv.isChecked() and self.get["face_track"]())

    def show_page(self, name):
        self.stack.setCurrentWidget(self.pages[name])
        if name in self.nav: self.nav[name].setChecked(True); self.cur_page = name
        self.page_shown(name)

    def build_progress(self):
        pg = QWidget(); v = QVBoxLayout(pg); v.setContentsMargins(0, 8, 0, 20); v.setSpacing(12)
        t = QLabel("Progress"); t.setObjectName("title")
        s = QLabel("Each step shows its own progress and an estimate of the time left."); s.setObjectName("subtitle"); self.progress_hint = s
        v.addWidget(t); v.addWidget(s)
        card = QFrame(); card.setObjectName("card"); c = QVBoxLayout(card); c.setContentsMargins(24, 20, 24, 20); c.setSpacing(6)
        self.status = QLabel("Ready."); self.status.setObjectName("status")
        self.eta = QLabel(""); self.eta.setObjectName("hint")
        self.step_pb = QProgressBar(); self.step_pb.setRange(0, 1000); self.step_pb.setTextVisible(False)
        self.all_pb = QProgressBar(); self.all_pb.setRange(0, 1000); self.all_pb.setTextVisible(False)
        chips = QHBoxLayout(); chips.setSpacing(16); chips.setContentsMargins(0, 10, 0, 0)
        for i, n in enumerate(STEPS, 1):
            l = QLabel(f"{i}  {n}"); l.setStyleSheet(f"color:{MUTED};"); chips.addWidget(l); self.chips.append(l)
        chips.addStretch(1)
        ov = QLabel("Overall"); ov.setObjectName("hint"); ov.setContentsMargins(0, 14, 0, 2)
        for w in (self.status, self.eta, self.step_pb): c.addWidget(w)
        c.addLayout(chips); c.addWidget(ov); c.addWidget(self.all_pb)
        v.addWidget(card)
        self.logbox = QPlainTextEdit(); self.logbox.setObjectName("log"); self.logbox.setReadOnly(True); self.logbox.setMaximumBlockCount(4000)
        f = QFontDatabase.systemFont(QFontDatabase.FixedFont); f.setPointSize(9); self.logbox.setFont(f); self.logbox.setMinimumHeight(60)
        self.log_clicks = ClickFilter(self, self.log_clicked); self.logbox.viewport().installEventFilter(self.log_clicks)
        v.addWidget(self.build_results())
        v.addWidget(self.logbox, 1)
        bt = QHBoxLayout(); bt.addStretch(1)
        self.yt_btn = QPushButton("Upload to YouTube"); self.yt_btn.clicked.connect(self.upload_button_clicked)
        self.yt_stop = QPushButton("Stop upload"); self.yt_stop.setEnabled(False); self.yt_stop.clicked.connect(self.yt_stop_clicked); self.yt_stop.hide()
        bt.addWidget(self.yt_btn); bt.addWidget(self.yt_stop)
        for b in (self.yt_btn, self.yt_stop): b.setStyleSheet("padding:8px 10px;")
        for text, fn in (("Copy log", lambda: QApplication.clipboard().setText(self.logbox.toPlainText())), ("Save log", self.save_log), ("Open output folder", lambda: self.open_path(self.last_out())), ("Clear cache", self.clear_cache), ("Reset settings", self.reset)):
            b = QPushButton(text); b.setCursor(Qt.PointingHandCursor); b.setStyleSheet("padding:8px 10px;"); b.clicked.connect(lambda _=False, fn=fn: fn()); bt.addWidget(b)
        v.addLayout(bt)
        self.pages["Progress"] = pg; self.stack.addWidget(pg)

    # ───────── settings ─────────
    def cfg(self):
        d = {}
        for items in SCHEMA.values():
            for key, label, kind, default, *_ in items:
                try: d[key] = cast(kind, default, self.get[key]())
                except ValueError: raise ValueError(f"'{label}' needs a number.") from None
        return d

    def save(self):
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {k: self.get[k]() for k in self.get}; data["_adv"] = self.adv.isChecked(); data["_version"] = VERSION; data.update(self.session_data())
        tmp = SETTINGS_FILE.with_suffix(".tmp"); tmp.write_text(json.dumps(data, indent=2), encoding="utf-8"); os.replace(tmp, SETTINGS_FILE)

    def load(self):
        try: data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError): return
        data = migrate_settings(data)
        if "ollama_host" in data and "localhost" in str(data["ollama_host"]): data["ollama_host"] = "http://127.0.0.1:11434"
        for k, v in data.items():
            if k in self.set:
                try: self.set[k](v)
                except (ValueError, TypeError): pass
        self.adv.setChecked(bool(data.get("_adv", False))); self.load_session(data)

    def open_file_outside(self, path):
        """Play a finished clip in the computer's own player."""
        opener = None if WIN else which("xdg-open")
        try:
            if WIN: os.startfile(str(path))
            elif opener: subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else: self.on_log("Couldn't play the clip: xdg-open is not installed.")
        except OSError as e: self.on_log(f"Couldn't play the clip: {e}")

    def preset(self, name):
        for k, v in {**PRESETS, **load_presets(self.presets_file())}.get(name, {}).items():
            if k in self.set: self.set[k](v)
        self.on_log(f"Preset applied: {name}")

    def reset(self):
        if QMessageBox.question(self, "Reset settings", "Restore every setting to its default?") != QMessageBox.Yes: return
        for items in SCHEMA.values():
            for key, _, _, default, *_ in items: self.set[key](default)

    # ───────── actions ─────────
    def browse(self):
        p = QFileDialog.getOpenFileName(self, "Choose a video", "", "Video (*.mp4 *.mkv *.mov *.webm *.avi);;All files (*)")[0]
        if p: self.url.setText(p)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().text().strip().startswith("http"): e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            self.url.setText(u.toLocalFile() if u.isLocalFile() else u.toString()); return
        text = e.mimeData().text().strip()  # a link dragged as plain text
        if text.startswith("http"): self.url.setText(text.split()[0])

    def last_out(self): return Path(self.get["output_dir"]()).expanduser()

    def open_path(self, p):
        Path(p).mkdir(parents=True, exist_ok=True)
        if WIN:
            try: os.startfile(str(p))
            except OSError as e: self.on_log(f"Couldn't open the folder: {e}")
            return
        opener = which("xdg-open")
        if not opener: self.on_log(f"Saved folder: {p} (xdg-open is not installed)."); return
        subprocess.Popen([opener, str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def clear_cache(self):
        if self.running: QMessageBox.information(self, "Clipper", "Wait for the current job to finish first."); return
        cache = self.last_out() / ".cache"
        try: size = sum(f.stat().st_size for f in cache.rglob("*") if f.is_file())
        except OSError: size = 0
        if not size: QMessageBox.information(self, "Clear cache", "The cache is already empty."); return
        text = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(1, round(size / 1e6))} MB"
        if QMessageBox.question(self, "Clear cache", f"Delete downloaded videos and transcripts ({text})? Finished clips and saved projects are kept.") == QMessageBox.Yes:
            shutil.rmtree(cache, ignore_errors=True); self.on_log(f"Cache cleared ({text}).")

    def start(self, _checked=False, pick_only=False):
        src = normalize_source(self.url.text())
        if self.running: return
        if not src: QMessageBox.information(self, "Clipper", "Paste a video link or choose a file first."); return
        try: cfg = self.cfg()
        except ValueError as e: QMessageBox.critical(self, "Invalid setting", str(e)); return
        if cfg["min_len"] >= cfg["max_len"]: QMessageBox.critical(self, "Invalid setting", "The shortest clip must be shorter than the longest."); return
        if pick_only: cfg["pick_only"] = True
        self.url.setText(src); self.add_recent(src)
        self.run_job(cfg, src)

    def projects_dir(self): return SETTINGS_FILE.parent / "projects"

    def run_job(self, cfg, src, project=None):
        """Start the pipeline on a new source, or on a saved project."""
        self.save(); self.cancel_ev.clear(); self.running, self.t_start = True, time.time()
        self.last_source = src; self.hide_results(); self.more_btn.setEnabled(False)
        self.pipe = Pipeline(cfg, src, self.emit, self.cancel_ev, self.projects_dir(), project)
        self.go_btn.setEnabled(False); self.stop_btn.setEnabled(True); self.show_page("Progress")
        self.logbox.clear(); self.saved_paths = []
        try: self.log_file = new_log(SETTINGS_FILE.parent / "logs")
        except OSError: self.log_file = None
        self.step_pb.setRange(0, 1000); self.step_pb.setValue(0); self.all_pb.setValue(0); self.eta.setText(""); self.paint_chips(0)
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try: out, files = self.pipe.go(); self.emit("done", str(out), files)
        except Cancelled: self.emit("cancelled")
        except Exception as e: self.emit("error", str(e), traceback.format_exc())

    def stop(self):
        if not self.running: return
        self.cancel_ev.set(); self.stop_btn.setEnabled(False); self.status.setText("Cancelling...")
        if self.pipe: self.pipe.kill()

    def esc_stop(self):
        if self.running and QMessageBox.question(self, "Clipper", "Cancel the running job?") == QMessageBox.Yes: self.stop()

    def closeEvent(self, e):
        if self.running and QMessageBox.question(self, "Clipper", "A job is running. Cancel it and quit?") != QMessageBox.Yes:
            e.ignore(); return
        if not self.restarting and not self.editor_page.may_discard(): e.ignore(); return  # asked before updating
        window = getattr(self, "review_window", None)
        if hasattr(window, "save_now"):
            try: window.save_now()
            except RuntimeError: pass  # already closed
        self.editor_page.shutdown(); self.remove_previews(); self.remove_result_thumbs()
        self.cancel_ev.set()
        self.pull_cancel.set()
        if self.yt_cancel: self.yt_cancel.set()
        if self.job: self.job["cancel"] = True
        if self.pipe: self.pipe.kill()
        try: self.save()
        except OSError: pass
        e.accept()

    # ───────── events from the worker thread ─────────
    def dispatch(self, m):
        try: getattr(self, "on_" + m[0])(*m[1:])
        except Exception as e: self.on_log(f"UI event error ({m[0]}): {e}")

    def paint_chips(self, cur):
        for k, lab in enumerate(self.chips, 1): lab.setStyleSheet(f"color:{ACC if k < cur else (FG if k == cur else MUTED)};")

    def on_log(self, t):
        col = DANGER if t.startswith(("Error", "Couldn't", "GPU failed")) else SUCCESS if t.startswith("Saved") else FG
        stamped = f"{time.strftime('%H:%M:%S')}  {t}"
        if self.log_file:
            try:
                with open(self.log_file, "a", encoding="utf-8") as fh: fh.write(stamped + "\n")
            except OSError: self.log_file = None
        line = html.escape(stamped)
        if t.startswith("Saved ") and Path(t[6:]).is_file():  # click it to open the folder
            self.saved_paths.append(Path(t[6:]))
            line = f'<a href="{len(self.saved_paths) - 1}" style="color:{col}">{line}</a>'
        self.logbox.appendHtml(f'<pre style="margin:0;color:{col}">{line}</pre>')

    def log_clicked(self, pos):
        href = self.logbox.anchorAt(pos)
        if href.isdigit() and int(href) < len(self.saved_paths): self.open_path(self.saved_paths[int(href)].parent)

    def save_log(self):
        path = QFileDialog.getSaveFileName(self, "Save log", "clipper-log.txt", "Text (*.txt *.log);;All files (*)")[0]
        if not path: return
        try: Path(path).write_text(self.logbox.toPlainText(), encoding="utf-8")
        except OSError as e: self.on_log(f"Couldn't save the log: {e}")

    def on_step(self, i, name):
        self.t_step = time.time(); self.status.setText(f"Step {i} of {len(STEPS)}: {name}")
        self.step_pb.setRange(0, 1000); self.step_pb.setValue(0); self.all_pb.setValue(int(sum(WEIGHTS[:i - 1]) * 1000)); self.eta.setText(""); self.paint_chips(i)

    def on_prog(self, i, frac, text):
        if frac is None: self.step_pb.setRange(0, 0); self.eta.setText(text); return
        self.step_pb.setRange(0, 1000)
        frac = max(0.0, min(1.0, frac)); el = time.time() - self.t_step
        left = f"   about {fmt_t(el / frac - el)} left" if 0.03 < frac < 1 else ""
        self.step_pb.setValue(int(frac * 1000)); self.eta.setText(f"{frac * 100:.0f}%   {text}{left}")
        self.all_pb.setValue(int((sum(WEIGHTS[:i - 1]) + WEIGHTS[i - 1] * frac) * 1000))

    def on_review(self, clips, video, holder):
        self.status.setText("Waiting for your review..."); self.eta.setText("Choose which clips to render")
        self.review_window = w = ReviewDialog(self, clips, video, holder)
        w.finished.connect(lambda _=0: self.editor_page.end_review())
        if self.get["editor_tab"](): w.setWindowModality(Qt.NonModal); w.show()  # so the Editor tab can be used meanwhile
        else: w.open()

    def on_regions(self, holder):
        self.status.setText("Waiting for you to mark the face cam and content...")
        self.eta.setText("The content box is optional: unmarked uses the full video frame")
        self.review_window = RegionDialog(self, holder); self.review_window.open()

    def close_dialog(self):
        w, self.review_window = getattr(self, "review_window", None), None
        if w is not None:
            try: w.close_with_none()  # the pipeline is already cancelled; closing just tidies up
            except RuntimeError: pass  # the dialog was already deleted

    def on_review_cancel(self): self.close_dialog()
    def on_regions_cancel(self): self.close_dialog()

    def finished(self, msg):
        self.running = False; self.go_btn.setEnabled(True); self.more_btn.setEnabled(True); self.stop_btn.setEnabled(False); self.step_pb.setRange(0, 1000); self.status.setText(msg)

    def on_done(self, out, files):
        self.step_pb.setValue(1000); self.all_pb.setValue(1000); self.eta.setText(""); self.paint_chips(len(STEPS) + 1)
        self.finished(f"Done. {len(files)} clip(s) saved in {fmt_t(time.time() - self.t_start)}."); self.last_files = files
        for f in files: self.on_log("Saved " + (f["path"] if isinstance(f, dict) else str(f)))
        self.show_results(files)
        if self.pipe and self.pipe.c.get("pick_only"): self.status.setText("Moments saved. Open them from the Library to render.")
        if files and self.get["open_done"](): self.open_path(out)
        if files and self.get["yt_enabled"]() and self.get["yt_auto_upload"](): self.upload_youtube(files)
        QApplication.alert(self)

    def on_cancelled(self): self.finished("Cancelled."); self.eta.setText(""); self.on_log("Cancelled.")

    def on_error(self, msg, tb):
        self.finished("Something went wrong."); self.eta.setText(""); self.on_log("Error: " + msg); self.on_log(tb); self.error_popup(msg)


def run():
    if WIN:  # without its own ID, Windows shows Python's icon on the taskbar when run from source
        import ctypes
        try: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Clipper")
        except (AttributeError, OSError): pass
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setWindowIcon(app_icon())
    theme.apply(app)
    win = MainWindow(); win.show()
    return app.exec()
