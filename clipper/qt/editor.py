"""The clip editor as a reusable widget: the draft of the short with draggable overlays, and a timeline for cuts.
Everything inside works in clip time (0 = the clip's first second); clip dicts keep source seconds, converted at the edges."""
import math, re, shutil, subprocess, tempfile
from pathlib import Path
from PySide6.QtCore import QEvent, QPointF, QRectF, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QKeyEvent, QKeySequence, QPainter, QPainterPath, QPen, QPixmap,
                           QPolygonF, QShortcut, QTransform)
from PySide6.QtWidgets import (QApplication, QColorDialog, QFileDialog, QFrame, QGraphicsItem, QGraphicsPixmapItem, QGraphicsScene,
                               QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSlider, QVBoxLayout, QWidget)
from clipper.sysutil import DEFAULT_FONT, proc_kw, which
from clipper.settings import fmt_clip_t, fmt_t
from clipper.edit import ass_text, wrap_text
from clipper.timeline import (add_cut, edited_length, keep_from_cuts, restore_cuts, cuts_to_clip, cuts_to_source,
                              overlays_to_clip, overlays_to_source)
from clipper.qt.frameplayer import FramePlayer
from clipper.qt.theme import ACC, DANGER, FG, MUTED
try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
    HAVE_PLAYER, PLAYER_ERROR = True, ""
except Exception as exc:  # the optional PySide6-Addons package is missing or broken: frameplayer does the job instead
    HAVE_PLAYER, PLAYER_ERROR = False, str(exc)

SCENE_H = 576  # the preview's own coordinates: twice the 288 px canvas that ASS sizes are written for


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


class OverlayItem(QGraphicsItem):
    """One text or image overlay, laid out the way the final render draws it (build_overlay_ass and the overlay filter)."""
    def __init__(self, o, W, H, font, pixmap):
        super().__init__()
        self.o, self.W, self.H, self.family, self.load = o, W, H, font, pixmap
        self.key, self.path, self.pm, self.rect, self.selected = None, QPainterPath(), None, QRectF(), False

    def sync(self):
        o, W, H = self.o, self.W, self.H
        key = tuple(o.get(k) for k in ("text", "size", "color", "path", "scale", "x", "y"))
        if key == self.key: return
        self.key = key; self.prepareGeometryChange()
        if o["kind"] == "image":
            src = self.load(o["path"]); w = max(8, round(W * o["scale"]))
            self.pm = None if src.isNull() else src.scaledToWidth(w, Qt.SmoothTransformation)
            h = self.pm.height() if self.pm else w
            left = max(0.0, min(W - w, o["x"] * W - w / 2)); top = max(0.0, min(H - h, o["y"] * H - h / 2))  # ffmpeg keeps pictures inside the frame
            self.rect = QRectF(-w / 2, -h / 2, w, h); self.setPos(left + w / 2, top + h / 2); return
        # libass font sizes are the height of a line (ascent + descent), Qt pixel sizes are the em square
        size = o["size"] * H / 288.0
        f = QFont(self.family); f.setBold(True); f.setPixelSize(100)
        f.setPixelSize(max(1, round(size * 100 / max(1.0, QFontMetricsF(f).height()))))
        fm = QFontMetricsF(f)
        lines = wrap_text(ass_text(o["text"]), W * 0.86, fm.horizontalAdvance)
        self.path, top, width = QPainterPath(), -len(lines) * size / 2, 1.0
        for i, line in enumerate(lines):
            adv = fm.horizontalAdvance(line); width = max(width, adv)
            self.path.addText(-adv / 2, top + i * size + fm.ascent(), f, line)
        self.rect = QRectF(-width / 2, top, width, len(lines) * size); self.setPos(o["x"] * W, o["y"] * H)

    def box(self):
        return self.rect.translated(self.pos())

    def boundingRect(self):
        return self.rect.adjusted(-12, -12, 12, 12)

    def paint(self, p, *_):
        p.setRenderHint(QPainter.Antialiasing); p.setRenderHint(QPainter.SmoothPixmapTransform)
        if self.o["kind"] == "image":
            if self.pm: p.drawPixmap(self.rect.topLeft(), self.pm)
        else:
            edge = 2 * self.H / 288.0  # outline width, as in build_overlay_ass
            p.setPen(QPen(QColor("#000000"), 2 * edge, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)); p.setBrush(Qt.NoBrush); p.drawPath(self.path)
            p.fillPath(self.path, QColor("#" + self.o["color"]))
        if self.selected:
            pen = QPen(QColor(ACC), 2); pen.setStyle(Qt.DashLine); p.setPen(pen); p.setBrush(Qt.NoBrush); p.drawRect(self.rect)


class Preview(QGraphicsView):
    """The short at its real shape. Overlays that show at the playhead are drawn on it and can be dragged."""
    moved = Signal()
    picked = Signal()

    def __init__(self, tl, aspect, font):
        super().__init__()
        rw, rh = map(int, str(aspect).split(":"))
        self.tl, self.W, self.H = tl, round(SCENE_H * rw / rh), SCENE_H
        self.family = re.sub(r"[,\r\n]", " ", str(font)).strip() or DEFAULT_FONT
        self.items_, self.pix, self.drag = [], {}, None
        sc = QGraphicsScene(0, 0, self.W, self.H, self); sc.setBackgroundBrush(QColor("#000000")); self.setScene(sc)
        self.setFrameShape(QFrame.NoFrame); self.setStyleSheet("background:transparent;")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff); self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.Antialiasing); self.setFocusPolicy(Qt.ClickFocus); self.setAcceptDrops(False); self.setMinimumSize(200, 240)

    def fit(self):
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, e):
        super().resizeEvent(e); self.fit()

    def showEvent(self, e):
        super().showEvent(e); self.fit()

    def pixmap(self, path):
        if path not in self.pix: self.pix[path] = QPixmap(path)
        return self.pix[path]

    def sync(self):
        ovs = self.tl.overlays
        if len(ovs) != len(self.items_) or any(it.o is not o for it, o in zip(self.items_, ovs)):
            for it in self.items_: self.scene().removeItem(it)
            self.items_ = [OverlayItem(o, self.W, self.H, self.family, self.pixmap) for o in ovs]
            for it in self.items_: self.scene().addItem(it)
        for i, it in enumerate(self.items_):
            live, sel = it.o["t0"] <= self.tl.head < it.o["t1"], i == self.tl.sel_ov
            it.sync(); it.setVisible(live or sel); it.setOpacity(1.0 if live else 0.35); it.selected = sel
            it.setZValue(i + (1000 if it.o["kind"] == "image" else 1)); it.update()  # pictures go on top, like in the render

    def item_at(self, p):
        hits = [(it.zValue(), i) for i, it in enumerate(self.items_) if it.isVisible() and it.box().contains(p)]
        return max(hits)[1] if hits else None

    def grab_at(self, p):
        i = self.item_at(p)
        self.tl.sel_ov = i; self.drag = None if i is None else self.items_[i].pos() - p
        self.tl.update(); self.picked.emit()

    def drag_to(self, p):
        i = self.tl.sel_ov
        if self.drag is None or i is None: return
        it, c = self.items_[i], p + self.drag
        it.o["x"] = min(max(c.x() / self.W, 0.0), 1.0); it.o["y"] = min(max(c.y() / self.H, 0.0), 1.0); it.sync()
        it.o["x"], it.o["y"] = it.pos().x() / self.W, it.pos().y() / self.H  # a picture stopped at the edge stores where it stopped
        it.sync(); self.moved.emit()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton: self.grab_at(self.mapToScene(e.position().toPoint()))

    def mouseMoveEvent(self, e):
        p = self.mapToScene(e.position().toPoint())
        if e.buttons() & Qt.LeftButton: self.drag_to(p)
        else: self.viewport().setCursor(Qt.SizeAllCursor if self.item_at(p) is not None else Qt.ArrowCursor)

    def mouseReleaseEvent(self, _):
        self.drag = None


class EditorPanel(QWidget):
    """Edits one clip on its draft. It can sit in any window: call shutdown() when done with it, and result() for the edits."""
    def __init__(self, draft, start, end, cuts, segs, overlays=None, aspect="9:16", font=DEFAULT_FONT, play=True, parent=None):
        super().__init__(parent)
        self.draft, self.start, self.length, self.segs = str(draft), float(start), float(end) - float(start), segs or []
        self.use_player, self.ready, self.pending = HAVE_PLAYER and play, False, 0.0
        self.tmp = Path(tempfile.mkdtemp(prefix="clipper_cut_"))
        self.timer = QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(60); self.timer.timeout.connect(self.apply_seek)
        self.tl = TimelineWidget(0.0, self.length, cuts_to_clip(cuts, self.start), overlays_to_clip(overlays or [], self.start))
        self.view = Preview(self.tl, aspect, font)
        if self.use_player:
            self.video_item = QGraphicsVideoItem(); self.video_item.setAspectRatioMode(Qt.IgnoreAspectRatio)
            self.video_item.setSize(QSizeF(self.view.W, self.view.H)); self.view.scene().addItem(self.video_item)

        # the video gets the full height on the left (a short is tall); everything else stacks beside it
        main = QHBoxLayout(self); main.setContentsMargins(0, 0, 0, 0); main.setSpacing(18); main.addWidget(self.view, 2)
        v = QVBoxLayout(); v.setSpacing(8); main.addLayout(v, 3)
        self.err = QLabel(""); self.err.setWordWrap(True); self.err.setStyleSheet(f"color:{DANGER};"); self.err.hide(); v.addWidget(self.err)
        tip = QLabel("Drag text and pictures on the video to place them. On the timeline, drag across the top bar to select a part, then Remove. "
                     "Drag a block below it to change when it shows, or drag its ends. Space plays and skips removed parts.")
        tip.setObjectName("hint"); tip.setWordWrap(True); v.addWidget(tip)
        add = QHBoxLayout(); add.addWidget(_btn("Add text", self.add_text)); add.addWidget(_btn("Add image…", self.add_image)); add.addStretch(1); v.addLayout(add)
        self.p_what = QLabel(""); self.p_what.setObjectName("hint"); self.p_what.setWordWrap(True); v.addWidget(self.p_what)
        self.p_text = QLineEdit(); self.p_text.setPlaceholderText("Text"); self.p_text.textEdited.connect(self.on_text); v.addWidget(self.p_text)
        props = QHBoxLayout()
        self.p_size = QSlider(Qt.Horizontal); self.p_size.setRange(6, 40); self.p_size.valueChanged.connect(self.on_size)
        self.p_color = _btn("Color", self.pick_color); self.p_del = _btn("Delete overlay", self.tl.delete_overlay)
        props.addWidget(self.p_size, 1); props.addWidget(self.p_color); props.addWidget(self.p_del); v.addLayout(props)
        v.addStretch(1)
        self.said = QLabel(""); self.said.setObjectName("hint"); self.said.setWordWrap(True); v.addWidget(self.said)
        self.when = QLabel(""); self.when.setWordWrap(True); v.addWidget(self.when)
        lane = QScrollArea(); lane.setWidgetResizable(True); lane.setFrameShape(QFrame.NoFrame); lane.setWidget(self.tl)
        lane.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff); lane.setFixedHeight(TimelineWidget.LANE + 3 * (TimelineWidget.ROW + TimelineWidget.GAP) + 8)
        lane.setMinimumWidth(480); v.addWidget(lane)
        self.info = QLabel(""); self.info.setObjectName("hint"); v.addWidget(self.info)
        self.basic_note = QLabel(""); self.basic_note.setObjectName("hint"); self.basic_note.setWordWrap(True); self.basic_note.hide(); v.addWidget(self.basic_note)
        bar = QHBoxLayout()
        self.play_btn = _btn("Play (Space)", self.toggle_play)
        bar.addWidget(self.play_btn)
        bar.addWidget(_btn("Remove selection", self.tl.remove_selection)); bar.addWidget(_btn("Restore", self.tl.restore))
        bar.addWidget(_btn("Undo", self.tl.undo)); bar.addWidget(_btn("Reset", self.tl.reset)); bar.addStretch(1)
        v.addLayout(bar)

        self.tl.seek.connect(self.on_seek); self.tl.changed.connect(self.refresh); self.tl.ov_changed.connect(self.sync_props)
        self.view.picked.connect(self.sync_props); self.view.moved.connect(self.tl.update)
        self.guarded("Delete", self.tl.remove_selection)
        self.guarded("Shift+Delete", self.tl.delete_overlay)
        self.guarded("R", self.tl.restore)
        self.guarded("Ctrl+Z", self.tl.undo)
        self.guarded("Space", self.toggle_play)
        self.refresh(); self.sync_props()
        if self.use_player: self.setup_player()
        else: self.setup_basic(PLAYER_ERROR)
        self.tl.setFocus()

    def guarded(self, seq, fn):
        """A shortcut for this panel. While a text box has focus, the key goes to the text box instead of running fn."""
        def run():
            fw = QApplication.focusWidget()
            if isinstance(fw, (QLineEdit, QPlainTextEdit)):
                combo = QKeySequence(seq)[0]
                text = {"Space": " ", "R": "r"}.get(seq, "")
                QApplication.sendEvent(fw, QKeyEvent(QEvent.KeyPress, combo.key(), combo.keyboardModifiers(), text))
                return
            fn()
        QShortcut(QKeySequence(seq), self, activated=run, context=Qt.WidgetWithChildrenShortcut)

    def result(self):
        """(cuts, overlays) in source seconds, or None when the cuts remove the whole clip."""
        if not keep_from_cuts(self.tl.cuts, 0.0, self.length): return None
        ovs = [o for o in self.tl.overlays if o["kind"] == "image" or str(o.get("text", "")).strip()]
        return cuts_to_source(self.tl.cuts, self.start), overlays_to_source(ovs, self.start)

    # ───────── overlays ─────────
    def cur_ov(self):
        i = self.tl.sel_ov
        return self.tl.overlays[i] if i is not None else None

    def sync_props(self):
        o = self.cur_ov(); text = bool(o) and o["kind"] == "text"
        self.p_text.blockSignals(True); self.p_size.blockSignals(True)
        self.p_text.setEnabled(text); self.p_color.setEnabled(text); self.p_size.setEnabled(o is not None); self.p_del.setEnabled(o is not None)
        if o is None: self.p_text.setText(""); self.p_what.setText("Click an overlay on the video or the timeline to edit it")
        elif text: self.p_text.setText(o["text"]); self.p_size.setRange(6, 40); self.p_size.setValue(int(o["size"])); self.p_what.setText("Text size")
        else: self.p_text.setText(Path(o["path"]).name); self.p_size.setRange(5, 100); self.p_size.setValue(int(round(o["scale"] * 100))); self.p_what.setText("Picture size (% of width)")
        self.p_text.blockSignals(False); self.p_size.blockSignals(False); self.view.sync()

    def on_text(self, s):
        o = self.cur_ov()
        if o and o["kind"] == "text": o["text"] = s; self.tl.update(); self.view.sync()

    def on_size(self, val):
        o = self.cur_ov()
        if not o: return
        if o["kind"] == "text": o["size"] = val
        else: o["scale"] = val / 100.0
        self.view.sync()

    def pick_color(self):
        o = self.cur_ov()
        if not o or o["kind"] != "text": return
        col = QColorDialog.getColor(QColor("#" + o["color"]), self, "Text color")
        if col.isValid(): o["color"] = col.name()[1:].upper(); self.view.sync()

    def new_times(self):
        t0 = max(0.0, min(self.tl.head, self.length - 0.5))
        return t0, min(t0 + 3.0, self.length)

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

    # ───────── playback (positions in the draft are clip time) ─────────
    def setup_player(self):
        self.audio = QAudioOutput(self); self.audio.setVolume(0.8)
        self.player = QMediaPlayer(self); self.player.setAudioOutput(self.audio); self.player.setVideoOutput(self.video_item)
        self.player.positionChanged.connect(self.on_position)
        self.player.playbackStateChanged.connect(self.on_state)
        self.player.mediaStatusChanged.connect(self.on_status)
        self.player.errorOccurred.connect(self.on_error)
        self.player.setSource(QUrl.fromLocalFile(self.draft)); self.player.pause()

    def on_status(self, status):
        if not self.ready and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self.ready = True; self.player.setPosition(int(self.tl.head * 1000))
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:  # stay on the last picture instead of going black
            self.player.pause(); self.player.setPosition(max(0, int(self.length * 1000) - 100)); self.tl.follow(self.length); self.refresh()

    def on_error(self, _err, text):
        if not self.use_player: return  # already switched over
        self.player.stop(); self.player.setSource(QUrl()); self.view.scene().removeItem(self.video_item)
        self.use_player = False; self.on_state(None); self.setup_basic(text or "unknown error")

    def on_state(self, state):
        self.set_playing(self.use_player and state == QMediaPlayer.PlaybackState.PlayingState)

    def on_position(self, ms):
        if self.tl.press is not None: return  # the user is dragging on the bar
        t = ms / 1000.0
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            skip = next((b for a, b in self.tl.cuts if a <= t < b), None)  # a removed part: jump over it
            if t >= self.length or (skip is not None and skip >= self.length): self.player.pause(); t = self.length
            elif skip is not None: self.player.setPosition(int(skip * 1000) + 1); return
        elif self.tl.head >= self.length - 0.05 and t >= self.length - 0.2: return  # parked on the last picture
        self.tl.follow(min(max(t, 0.0), self.length)); self.refresh()

    def toggle_play(self):
        if not self.use_player: self.toggle_basic(); return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState: self.player.pause(); return
        if self.tl.head >= self.length - 0.05: self.tl.follow(0.0); self.player.setPosition(0)
        self.player.play()

    def on_seek(self, t):
        self.pending = t
        if not self.use_player and self.basic.playing: self.stop_basic(); self.resume = True  # carry on from the new place
        self.refresh(); self.timer.start()

    def apply_seek(self):
        if self.use_player: self.player.setPosition(int(self.pending * 1000))
        elif self.resume and self.tl.press is None: self.resume = False; self.start_basic(self.pending)
        elif not self.basic.playing: self.frame()

    def pause(self):
        if self.use_player: self.player.pause()
        else: self.resume = False; self.stop_basic()

    def shutdown(self):
        """Stop playing and let go of the draft file."""
        self.timer.stop(); self.pause()
        if self.use_player: self.player.stop(); self.player.setSource(QUrl())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_playing(self, on):
        self.play_btn.setText("Pause (Space)" if on else "Play (Space)")

    # ───────── without Qt's video player: the same preview, fed by ffmpeg ─────────
    def setup_basic(self, reason):
        self.still = QGraphicsPixmapItem(); self.still.setTransformationMode(Qt.SmoothTransformation); self.view.scene().addItem(self.still)
        self.basic, self.resume, self.played_cuts = FramePlayer(self), False, []
        self.basic.frame.connect(self.show_picture); self.basic.moved.connect(self.on_basic_position); self.basic.ended.connect(self.on_basic_end)
        self.tl.changed.connect(self.basic_changed)
        if reason:
            silent = "" if which("ffplay") else " There is no sound because ffplay wasn't found."
            self.basic_note.setText("Using the basic player. For smoother playback, install “PySide6 Addons (video player)” on the Setup page." + silent)
            self.basic_note.setToolTip(reason); self.basic_note.show()
        self.timer.start()

    def show_picture(self, pix):
        self.still.setPixmap(pix)
        if not pix.isNull(): self.still.setTransform(QTransform.fromScale(self.view.W / pix.width(), self.view.H / pix.height()))

    def start_basic(self, t):
        self.err.hide(); self.played_cuts = list(self.tl.cuts)
        keep = keep_from_cuts(self.tl.cuts, 0.0, self.length)
        ok = self.basic.play(self.draft, keep, t, self.view.W, self.view.H)
        self.set_playing(ok)
        if not ok and not which("ffmpeg"):
            self.err.setText("ffmpeg wasn't found. Install it from the Setup page to play."); self.err.show()

    def stop_basic(self):
        self.basic.stop(); self.set_playing(False)

    def toggle_basic(self):
        if self.basic.playing or self.resume: self.resume = False; self.stop_basic(); return
        keep = keep_from_cuts(self.tl.cuts, 0.0, self.length)
        if keep and self.tl.head >= keep[-1][1] - 0.05: self.tl.follow(0.0); self.refresh()
        self.timer.stop(); self.start_basic(self.tl.head)

    def basic_changed(self):
        """A drag on the timeline ended, or the cuts changed: playback has to follow."""
        if self.tl.press is not None: return
        if self.resume and not self.timer.isActive(): self.resume = False; self.start_basic(self.tl.head)
        elif self.basic.playing and self.tl.cuts != self.played_cuts: self.start_basic(self.tl.head)

    def on_basic_position(self, t):
        if self.tl.press is None: self.tl.follow(t); self.refresh()

    def on_basic_end(self, ok):
        self.set_playing(False)
        if not ok: self.err.setText("This clip couldn't be played. Try making its preview again."); self.err.show(); return
        self.tl.follow(self.length); self.refresh()

    def frame(self):
        """The still picture at the playhead."""
        out = self.tmp / "frame.png"; out.unlink(missing_ok=True)
        t = max(0.0, min(self.tl.head, self.length - 0.1))
        try:
            r = subprocess.run([which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", self.draft, "-frames:v", "1", str(out)],
                               capture_output=True, timeout=20, **proc_kw())
            ok = r.returncode == 0 and out.is_file()
        except (OSError, subprocess.SubprocessError): ok = False
        self.show_picture(QPixmap(str(out)) if ok else QPixmap())

    # ───────── labels ─────────
    def refresh(self):
        t, sel = self.tl.head, self.tl.sel
        self.when.setText(f"Playhead {fmt_clip_t(t)}" + (f"    ·    selected {fmt_clip_t(sel[0])} to {fmt_clip_t(sel[1])}  ({sel[1] - sel[0]:.1f} s)" if sel else ""))
        seg = next((s for s in self.segs if s["start"] <= self.start + t < s["end"]), None)
        self.said.setText(str(seg["text"]).strip() if seg else "")
        keep = keep_from_cuts(self.tl.cuts, 0.0, self.length)
        self.info.setText(f"Clip {self.length:.1f} s  →  {edited_length(keep):.1f} s after cuts  ·  {len(self.tl.cuts)} removed" if keep
                          else "These cuts remove the whole clip.")
        self.view.sync()
