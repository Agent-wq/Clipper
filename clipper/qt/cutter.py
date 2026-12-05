import math, shutil, subprocess, tempfile
from pathlib import Path
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QKeyEvent, QKeySequence, QPainter, QPen, QPixmap, QPolygonF, QShortcut
from PySide6.QtWidgets import (QApplication, QColorDialog, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QSlider, QVBoxLayout, QWidget)
from clipper.sysutil import proc_kw, quiet_kw, which
from clipper.settings import fmt_clip_t, fmt_t
from clipper.timeline import add_cut, edited_length, keep_from_cuts, restore_cuts
from clipper.qt.theme import ACC, BORDER, DANGER, FG, MUTED
try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAVE_PLAYER = True
except Exception:  # the optional PySide6-Addons package is missing: the editor shows still pictures instead
    HAVE_PLAYER = False


def _btn(text, fn, primary=False):
    b = QPushButton(text); b.setAutoDefault(False); b.setDefault(False); b.setCursor(Qt.PointingHandCursor)
    if primary: b.setObjectName("primary")
    b.clicked.connect(lambda _=False: fn())
    return b


class TimelineWidget(QWidget):
    """The clip as a bar (orange = kept, hatched = removed) with a lane below it for text and image overlays."""
    seek = Signal(float)
    changed = Signal()      # the cuts, the selection or the playhead changed
    ov_changed = Signal()   # an overlay was added, removed, selected, moved or resized
    PAD, TOP, BAR, LANE, ROW, GAP = 14, 20, 56, 110, 18, 4
    STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600)
    KIND_COLOR = {"text": "#4ade80", "image": "#e8b86d"}

    def __init__(self, start, end, cuts, overlays=()):
        super().__init__()
        self.start, self.end = float(start), float(end)
        self.cuts, self.history = [tuple(c) for c in cuts], []
        self.overlays, self.sel_ov, self.drag = [dict(o) for o in overlays], None, None
        self.head, self.sel, self.press = self.start, None, None
        self.setFocusPolicy(Qt.StrongFocus); self.fit_height()

    def fit_height(self):
        self.setMinimumHeight(self.LANE + max(1, len(self.overlays)) * (self.ROW + self.GAP) + 8)

    def x_of(self, t):
        return self.PAD + (t - self.start) / (self.end - self.start) * (self.width() - 2 * self.PAD)

    def t_of(self, x):
        f = (x - self.PAD) / max(1, self.width() - 2 * self.PAD)
        return self.start + min(max(f, 0.0), 1.0) * (self.end - self.start)

    def span_x(self, o):
        a, b = max(o["t0"], self.start), min(o["t1"], self.end)
        return (self.x_of(a), self.x_of(b)) if b > a else None

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        L, R, y0, h = self.PAD, self.width() - self.PAD, self.TOP, self.BAR
        p.setPen(Qt.NoPen); p.setBrush(QColor(ACC)); p.drawRect(QRectF(L, y0, R - L, h))
        for a, b in self.cuts:
            a, b = max(a, self.start), min(b, self.end)
            if b <= a: continue
            r = QRectF(self.x_of(a), y0, self.x_of(b) - self.x_of(a), h)
            p.setBrush(QColor(15, 15, 15)); p.drawRect(r)
            p.setBrush(QBrush(QColor(DANGER), Qt.BDiagPattern)); p.drawRect(r)
        if self.sel:
            a, b = self.sel
            p.setBrush(QColor(255, 255, 255, 60)); p.setPen(QPen(QColor(FG), 1))
            p.drawRect(QRectF(self.x_of(a), y0 - 2, self.x_of(b) - self.x_of(a), h + 4))
        span = self.end - self.start
        step = next((s for s in self.STEPS if (R - L) * s / span >= 70), self.STEPS[-1])
        f = self.font(); f.setPointSize(8); p.setFont(f); p.setPen(QColor(MUTED))
        t = math.ceil(self.start / step) * step
        while t <= self.end + 1e-6:
            x = int(self.x_of(t)); p.drawLine(x, y0 + h + 2, x, y0 + h + 7); p.drawText(x - 14, y0 + h + 22, fmt_t(t)); t += step
        if not self.overlays:
            p.drawText(L, self.LANE + 13, "No text or images yet. Use Add text or Add image.")
        for i, o in enumerate(self.overlays):
            sx = self.span_x(o)
            if not sx: continue
            r = QRectF(sx[0], self.LANE + i * (self.ROW + self.GAP), max(4.0, sx[1] - sx[0]), self.ROW)
            p.setPen(QPen(QColor(FG), 2) if i == self.sel_ov else Qt.NoPen); p.setBrush(QColor(self.KIND_COLOR[o["kind"]])); p.drawRoundedRect(r, 4, 4)
            p.save(); p.setClipRect(r); p.setPen(QColor("#0a0a0a"))
            p.drawText(r.adjusted(6, 0, -3, 0), Qt.AlignVCenter | Qt.AlignLeft, o["text"] if o["kind"] == "text" else Path(o["path"]).name); p.restore()
        x = self.x_of(self.head)
        p.setPen(QPen(QColor(FG), 2)); p.drawLine(int(x), y0 - 2, int(x), self.height() - 4)
        p.setPen(Qt.NoPen); p.setBrush(QColor(FG)); p.drawPolygon(QPolygonF([QPointF(x - 6, 4), QPointF(x + 6, 4), QPointF(x, y0 - 2)]))

    def follow(self, t):
        """Move the playhead because the video moved (does not ask the video to seek)."""
        self.head = t; self.update()

    def move_head(self, t):
        self.head = t; self.seek.emit(t); self.update()

    def lane_hit(self, x, y):
        row = int((y - self.LANE) // (self.ROW + self.GAP))
        if y < self.LANE or not 0 <= row < len(self.overlays): return None, None
        sx = self.span_x(self.overlays[row])
        if not sx or not sx[0] - 3 <= x <= sx[1] + 3: return None, None
        return row, ("l" if x - sx[0] < 6 else "r" if sx[1] - x < 6 else "move")

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton: return
        self.setFocus(); x, y = e.position().x(), e.position().y()
        if y >= self.LANE - 4:  # the overlay lane
            row, mode = self.lane_hit(x, y)
            self.sel_ov, self.sel = row, None
            if row is not None:
                o = self.overlays[row]; self.drag = (mode, self.t_of(x), o["t0"], o["t1"])
            self.update(); self.ov_changed.emit(); return
        self.press = self.t_of(x); self.sel = None
        self.move_head(self.press)

    def mouseMoveEvent(self, e):
        t = self.t_of(e.position().x())
        if self.drag and self.sel_ov is not None:
            mode, t0, a, b = self.drag; o = self.overlays[self.sel_ov]; d = t - t0
            if mode == "move":
                d = min(max(d, self.start - a), self.end - b); o["t0"], o["t1"] = a + d, b + d
            elif mode == "l": o["t0"] = min(max(a + d, self.start), b - 0.3)
            else: o["t1"] = max(min(b + d, self.end), a + 0.3)
            self.update(); self.ov_changed.emit(); return
        if self.press is None: return
        if abs(t - self.press) > 0.15: self.sel = (min(t, self.press), max(t, self.press))
        self.move_head(t)

    def mouseReleaseEvent(self, _):
        self.press = self.drag = None; self.changed.emit()

    def keyPressEvent(self, e):
        d = {Qt.Key_Left: -1, Qt.Key_Right: 1}.get(e.key())
        if d is None: return super().keyPressEvent(e)
        self.move_head(min(max(self.head + d * (1.0 if e.modifiers() & Qt.ShiftModifier else 0.1), self.start), self.end))
        self.changed.emit()

    def touched(self):
        self.update(); self.changed.emit()

    def remove_selection(self):
        if not self.sel: return
        self.history.append(list(self.cuts)); self.cuts = add_cut(self.cuts, *self.sel); self.sel = None; self.touched()

    def restore(self):
        a, b = self.sel or (self.head, self.head)
        new = restore_cuts(self.cuts, a, b)
        if new != self.cuts: self.history.append(list(self.cuts)); self.cuts = new; self.sel = None; self.touched()

    def undo(self):
        if self.history: self.cuts = self.history.pop(); self.sel = None; self.touched()

    def reset(self):
        if self.cuts: self.history.append(list(self.cuts)); self.cuts = []; self.sel = None; self.touched()

    def add_overlay(self, o):
        self.overlays.append(o); self.sel_ov = len(self.overlays) - 1; self.fit_height(); self.update(); self.ov_changed.emit()

    def delete_overlay(self):
        if self.sel_ov is None: return
        self.overlays.pop(self.sel_ov); self.sel_ov = None; self.fit_height(); self.update(); self.ov_changed.emit()


class OverlayCanvas(QWidget):
    """The finished 9:16 picture. Overlays that show at the playhead are drawn here; drag with the mouse to place the selected one."""
    moved = Signal()

    def __init__(self, tl):
        super().__init__()
        self.tl, self.pix = tl, {}
        self.setFixedSize(180, 320); self.setCursor(Qt.CrossCursor)

    def pixmap(self, path):
        if path not in self.pix: self.pix[path] = QPixmap(path)
        return self.pix[path]

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#000000"))
        p.setPen(QPen(QColor("#222222"), 1)); p.drawLine(w // 2, 0, w // 2, h); p.drawLine(0, h // 2, w, h // 2)
        p.setPen(QPen(QColor(BORDER), 1)); p.setBrush(Qt.NoBrush); p.drawRect(0, 0, w - 1, h - 1)
        t, sel = self.tl.head, self.tl.sel_ov
        flags = Qt.AlignCenter.value | Qt.TextWordWrap.value
        for i, o in enumerate(self.tl.overlays):
            live = o["t0"] <= t < o["t1"]
            if not live and i != sel: continue
            p.setOpacity(1.0 if live else 0.35)
            cx, cy = o["x"] * w, o["y"] * h
            if o["kind"] == "image":
                pm = self.pixmap(o["path"])
                if pm.isNull(): continue
                pm = pm.scaledToWidth(max(8, int(o["scale"] * w)), Qt.SmoothTransformation)
                box = QRectF(cx - pm.width() / 2, cy - pm.height() / 2, pm.width(), pm.height())
                p.drawPixmap(box.toRect().topLeft(), pm)
            else:
                f = p.font(); f.setBold(True); f.setPixelSize(max(6, int(o["size"] * h / 288))); p.setFont(f)
                box = QRectF(cx - w * 0.43, cy - h * 0.15, w * 0.86, h * 0.30)
                p.setPen(QColor("#000000"))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)): p.drawText(box.translated(dx, dy), flags, o["text"])
                p.setPen(QColor("#" + o["color"])); p.drawText(box, flags, o["text"])
                box = p.boundingRect(box, flags, o["text"])
            if i == sel:
                p.setOpacity(1.0); pen = QPen(QColor(ACC), 1); pen.setStyle(Qt.DashLine); p.setPen(pen); p.setBrush(Qt.NoBrush); p.drawRect(box)
        p.setOpacity(1.0)

    def place(self, e):
        i = self.tl.sel_ov
        if i is None: return
        o = self.tl.overlays[i]
        o["x"] = min(max(e.position().x() / self.width(), 0.0), 1.0); o["y"] = min(max(e.position().y() / self.height(), 0.0), 1.0)
        self.update(); self.moved.emit()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton: self.place(e)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton: self.place(e)


class CutDialog(QDialog):
    """Cut sections out of a clip and add text or images. After exec() returns Accepted: dlg.cuts = removed ranges in source seconds,
    dlg.overlays = the text and image overlays (times in source seconds)."""
    def __init__(self, parent, video, start, end, cuts, segs, play=True, overlays=None):
        super().__init__(parent)
        self.setWindowTitle("Cuts and overlays"); self.resize(1000, 900)
        self.video, self.start, self.end, self.segs = video, float(start), float(end), segs or []
        self.cuts, self.overlays = [tuple(c) for c in cuts], []
        self.use_player, self.ready, self.pending = HAVE_PLAYER and play, False, float(start)
        self.tmp = Path(tempfile.mkdtemp(prefix="clipper_cut_"))
        self.timer = QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(60); self.timer.timeout.connect(self.apply_seek)
        self.tl = TimelineWidget(start, end, cuts, overlays or []); self.canvas = OverlayCanvas(self.tl)

        v = QVBoxLayout(self); v.setContentsMargins(20, 16, 20, 16); v.setSpacing(10)
        head = QLabel("Cut sections and add text or images"); head.setStyleSheet("font-size:11pt;font-weight:700;"); v.addWidget(head)
        tip = QLabel("Top bar: drag to select a part, then Remove (Delete). Click it to move the playhead. Space plays and skips removed parts. "
                     "Lower lane: Add text or Add image puts a block at the playhead. Drag the block to change when it shows (drag its ends to resize), "
                     "and drag on the small picture on the right to place it.")
        tip.setObjectName("hint"); tip.setWordWrap(True); v.addWidget(tip)
        self.err = QLabel(""); self.err.setWordWrap(True); self.err.setStyleSheet(f"color:{DANGER};"); self.err.hide(); v.addWidget(self.err)
        top = QHBoxLayout(); top.setSpacing(18); top.addStretch(1)
        if self.use_player:
            self.vw = QVideoWidget(); self.vw.setFixedSize(560, 315); top.addWidget(self.vw)
        else:
            self.pv = QLabel("Loading..."); self.pv.setAlignment(Qt.AlignCenter); self.pv.setFixedSize(480, 270)
            self.pv.setStyleSheet("background:#000000;color:#8a8a8a;"); top.addWidget(self.pv)
        top.addWidget(self.canvas); top.addStretch(1); v.addLayout(top)
        self.said = QLabel(""); self.said.setObjectName("hint"); self.said.setWordWrap(True); self.said.setAlignment(Qt.AlignCenter); v.addWidget(self.said)
        self.when = QLabel(""); v.addWidget(self.when)
        v.addWidget(self.tl)
        self.info = QLabel(""); self.info.setObjectName("hint"); v.addWidget(self.info)

        pr = QHBoxLayout(); pr.setSpacing(10)
        self.p_text = QLineEdit(); self.p_text.setPlaceholderText("Text"); self.p_text.textEdited.connect(self.on_text)
        self.p_what = QLabel(""); self.p_what.setObjectName("hint")
        self.p_size = QSlider(Qt.Horizontal); self.p_size.setRange(6, 40); self.p_size.setFixedWidth(160); self.p_size.valueChanged.connect(self.on_size)
        self.p_color = _btn("Color", self.pick_color); self.p_del = _btn("Delete overlay", self.tl.delete_overlay)
        pr.addWidget(self.p_text, 1); pr.addWidget(self.p_what); pr.addWidget(self.p_size); pr.addWidget(self.p_color); pr.addWidget(self.p_del)
        v.addLayout(pr)

        bar = QHBoxLayout()
        self.play_btn = _btn("Play (Space)" if self.use_player else "Play 8 s from playhead", self.toggle_play)
        bar.addWidget(self.play_btn)
        bar.addWidget(_btn("Remove selection", self.tl.remove_selection)); bar.addWidget(_btn("Restore", self.tl.restore))
        bar.addWidget(_btn("Undo", self.tl.undo)); bar.addWidget(_btn("Reset", self.tl.reset)); bar.addStretch(1)
        v.addLayout(bar)
        bar2 = QHBoxLayout()
        bar2.addWidget(_btn("Add text", self.add_text)); bar2.addWidget(_btn("Add image…", self.add_image)); bar2.addStretch(1)
        bar2.addWidget(_btn("Cancel", self.reject)); bar2.addWidget(_btn("Done", self.accept, primary=True))
        v.addLayout(bar2)

        self.tl.seek.connect(self.on_seek); self.tl.changed.connect(self.refresh); self.tl.ov_changed.connect(self.sync_props)
        self.guarded("Delete", self.tl.remove_selection)
        self.guarded("Shift+Delete", self.tl.delete_overlay)
        self.guarded("R", self.tl.restore)
        self.guarded("Ctrl+Z", self.tl.undo)
        self.guarded("Space", self.toggle_play)
        self.finished.connect(self.cleanup)
        self.refresh(); self.sync_props()
        if self.use_player: self.setup_player()
        else: self.timer.start()
        self.tl.setFocus()

    def guarded(self, seq, fn):
        """A window-wide shortcut. While a text box has focus, the key goes to the text box instead of running fn."""
        def run():
            fw = QApplication.focusWidget()
            if isinstance(fw, (QLineEdit, QPlainTextEdit)):
                combo = QKeySequence(seq)[0]
                text = {"Space": " ", "R": "r"}.get(seq, "")
                QApplication.sendEvent(fw, QKeyEvent(QEvent.KeyPress, combo.key(), combo.keyboardModifiers(), text))
                return
            fn()
        QShortcut(QKeySequence(seq), self, activated=run)

    # ───────── overlays ─────────
    def cur_ov(self):
        i = self.tl.sel_ov
        return self.tl.overlays[i] if i is not None else None

    def sync_props(self):
        o = self.cur_ov(); text = bool(o) and o["kind"] == "text"
        self.p_text.blockSignals(True); self.p_size.blockSignals(True)
        self.p_text.setEnabled(text); self.p_color.setEnabled(text); self.p_size.setEnabled(o is not None); self.p_del.setEnabled(o is not None)
        if o is None: self.p_text.setText(""); self.p_what.setText("Click a block on the lower lane to edit it")
        elif text: self.p_text.setText(o["text"]); self.p_size.setRange(6, 40); self.p_size.setValue(int(o["size"])); self.p_what.setText("Text size")
        else: self.p_text.setText(Path(o["path"]).name); self.p_size.setRange(5, 100); self.p_size.setValue(int(round(o["scale"] * 100))); self.p_what.setText("Picture size (% of width)")
        self.p_text.blockSignals(False); self.p_size.blockSignals(False); self.canvas.update()

    def on_text(self, s):
        o = self.cur_ov()
        if o and o["kind"] == "text": o["text"] = s; self.tl.update(); self.canvas.update()

    def on_size(self, val):
        o = self.cur_ov()
        if not o: return
        if o["kind"] == "text": o["size"] = val
        else: o["scale"] = val / 100.0
        self.canvas.update()

    def pick_color(self):
        o = self.cur_ov()
        if not o or o["kind"] != "text": return
        col = QColorDialog.getColor(QColor("#" + o["color"]), self, "Text color")
        if col.isValid(): o["color"] = col.name()[1:].upper(); self.canvas.update()

    def new_times(self):
        t0 = min(max(self.tl.head, self.start), self.end - 0.5)
        return t0, min(t0 + 3.0, self.end)

    def add_text(self):
        txt, ok = QInputDialog.getText(self, "Add text", "Text on the video:")
        if not ok or not txt.strip(): return
        t0, t1 = self.new_times()
        self.tl.add_overlay({"kind": "text", "t0": t0, "t1": t1, "text": txt.strip(), "x": 0.5, "y": 0.3, "size": 16, "color": "FFFFFF"})

    def add_image(self):
        path = QFileDialog.getOpenFileName(self, "Add image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")[0]
        if not path: return
        if QPixmap(path).isNull(): QMessageBox.critical(self, "Add image", "That file can't be read as a picture."); return
        t0, t1 = self.new_times()
        self.tl.add_overlay({"kind": "image", "t0": t0, "t1": t1, "path": path, "x": 0.5, "y": 0.5, "scale": 0.5})

    # ───────── playback ─────────
    def setup_player(self):
        self.audio = QAudioOutput(self); self.audio.setVolume(0.8)
        self.player = QMediaPlayer(self); self.player.setAudioOutput(self.audio); self.player.setVideoOutput(self.vw)
        self.player.positionChanged.connect(self.on_position)
        self.player.playbackStateChanged.connect(self.on_state)
        self.player.mediaStatusChanged.connect(self.on_status)
        self.player.errorOccurred.connect(self.on_error)
        self.player.setSource(QUrl.fromLocalFile(str(self.video))); self.player.pause()

    def on_status(self, status):
        if not self.ready and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self.ready = True; self.player.setPosition(int(self.tl.head * 1000))

    def on_error(self, _err, text):
        self.err.setText("The video can't be played in this window: " + (text or "unknown error")); self.err.show()

    def on_state(self, state):
        self.play_btn.setText("Pause (Space)" if state == QMediaPlayer.PlaybackState.PlayingState else "Play (Space)")

    def on_position(self, ms):
        if self.tl.press is not None: return  # the user is dragging on the bar
        t = ms / 1000.0
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            if t >= self.end: self.player.pause(); t = self.end
            else:
                skip = next((b for a, b in self.tl.cuts if a <= t < b), None)  # a removed part: jump over it
                if skip is not None: self.player.setPosition(int(skip * 1000) + 1); return
        self.tl.follow(min(max(t, self.start), self.end)); self.refresh()

    def toggle_play(self):
        if not self.use_player: self.play_external(); return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState: self.player.pause(); return
        if self.tl.head >= self.end - 0.05: self.tl.follow(self.start); self.player.setPosition(int(self.start * 1000))
        self.player.play()

    def on_seek(self, t):
        self.pending = t; self.refresh(); self.timer.start()

    def apply_seek(self):
        if self.use_player: self.player.setPosition(int(self.pending * 1000))
        else: self.frame()

    def cleanup(self, _=0):
        if self.use_player: self.player.stop(); self.player.setSource(QUrl())
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ───────── fallback without the video player: still pictures and ffplay ─────────
    def frame(self):
        out = self.tmp / "frame.png"
        try:
            r = subprocess.run([which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{self.tl.head:.2f}", "-i", self.video, "-frames:v", "1",
                                "-vf", "scale=640:360:force_original_aspect_ratio=decrease", str(out)], capture_output=True, timeout=20, **proc_kw())
            ok = r.returncode == 0 and out.is_file()
        except (OSError, subprocess.SubprocessError): ok = False
        pix = QPixmap(str(out)) if ok else None
        if pix and not pix.isNull(): self.pv.setPixmap(pix.scaled(self.pv.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else: self.pv.setPixmap(QPixmap()); self.pv.setText("No picture here")

    def play_external(self):
        ffplay = which("ffplay")
        if not ffplay:
            QMessageBox.critical(self, "ffplay not found", "ffplay ships with ffmpeg. Install ffmpeg from the Setup page to play."); return
        try: subprocess.Popen([ffplay, "-hide_banner", "-loglevel", "error", "-autoexit", "-ss", str(self.tl.head), "-t", "8", self.video], **quiet_kw())
        except OSError as e: QMessageBox.critical(self, "Couldn't start ffplay", str(e))

    # ───────── text and buttons ─────────
    def refresh(self):
        t, sel = self.tl.head, self.tl.sel
        self.when.setText(f"Playhead {fmt_clip_t(t)}" + (f"    ·    selected {fmt_clip_t(sel[0])} to {fmt_clip_t(sel[1])}  ({sel[1] - sel[0]:.1f} s)" if sel else ""))
        seg = next((s for s in self.segs if s["start"] <= t < s["end"]), None)
        self.said.setText(str(seg["text"]).strip() if seg else "")
        keep = keep_from_cuts(self.tl.cuts, self.start, self.end)
        self.info.setText(f"Clip {self.end - self.start:.1f} s  →  {edited_length(keep):.1f} s after cuts  ·  {len(self.tl.cuts)} removed" if keep
                          else "These cuts remove the whole clip.")
        self.canvas.update()

    def accept(self):
        if not keep_from_cuts(self.tl.cuts, self.start, self.end):
            QMessageBox.critical(self, "Cuts and overlays", "These cuts remove the whole clip."); return
        self.cuts = list(self.tl.cuts)
        self.overlays = [dict(o) for o in self.tl.overlays if o["kind"] == "image" or str(o.get("text", "")).strip()]
        super().accept()
