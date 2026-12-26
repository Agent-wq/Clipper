"""Choosing the frame that becomes a clip's cover picture."""
import shutil, tempfile
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout
from clipper.settings import fmt_clip_t
from clipper.qt.widgets import Shot


class CoverDialog(QDialog):
    """A slider over the clip with the frame under it. .choice: source seconds, or None for automatic."""

    def __init__(self, parent, source, offset, start, end, current=None):
        """source is read at (t - offset): 0 for the video itself, the clip's start for its draft."""
        super().__init__(parent)
        self.setWindowTitle("Choose the cover frame")
        self.source, self.offset, self.choice = str(source), offset, current
        v = QVBoxLayout(self)
        self.pic = QLabel("Reading the frame..."); self.pic.setAlignment(Qt.AlignCenter); self.pic.setFixedSize(480, 360)
        self.slider = QSlider(Qt.Horizontal); self.slider.setRange(int(round(start * 10)), int((end - 0.1) * 10))
        self.slider.setValue(int(round((current if current is not None else start + (end - start) * 0.3) * 10)))
        self.when = QLabel(); self.when.setObjectName("hint")
        for w in (self.pic, self.slider, self.when): v.addWidget(w)
        bar = QHBoxLayout()
        auto = QPushButton("Automatic"); use = QPushButton("Use this frame"); use.setObjectName("primary")
        cancel = QPushButton("Cancel")
        auto.clicked.connect(lambda _=False: self.pick(None)); use.clicked.connect(lambda _=False: self.pick(self.slider.value() / 10))
        cancel.clicked.connect(lambda _=False: self.reject())
        bar.addWidget(auto); bar.addStretch(1); bar.addWidget(cancel); bar.addWidget(use); v.addLayout(bar)
        self.dir = Path(tempfile.mkdtemp(prefix="clipper_cover_")); self.shot = Shot(self)
        folder = self.dir; self.finished.connect(lambda *_: shutil.rmtree(folder, ignore_errors=True))
        self.slider.valueChanged.connect(self.show_frame); self.show_frame()

    def show_frame(self, *_):
        t = self.slider.value() / 10
        self.when.setText(fmt_clip_t(t))
        out = self.dir / "frame.png"

        def done(ok):
            pix = QPixmap(str(out)) if ok else QPixmap()
            if pix.isNull(): self.pic.setText("Couldn't read this frame")
            else: self.pic.setPixmap(pix.scaled(self.pic.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

        self.shot.start(["-ss", f"{max(0.0, t - self.offset):.2f}", "-i", self.source, "-frames:v", "1"], out, done, 30)

    def pick(self, value):
        self.choice = value; self.accept()
