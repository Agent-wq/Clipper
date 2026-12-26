from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout
from clipper.sysutil import DEFAULT_FONT
from clipper.qt.editor import EditorPanel, _btn, show_shortcuts


class CutDialog(QDialog):
    """A window around one EditorPanel. After exec() returns Accepted: dlg.cuts = removed ranges in source seconds,
    dlg.overlays = the text and image overlays (times in source seconds)."""
    def __init__(self, parent, draft, start, end, cuts, segs, play=True, overlays=None, aspect="9:16", font=DEFAULT_FONT,
                 window=None, splits=(), cap_edit=None):
        super().__init__(parent)
        self.setWindowTitle("Edit clip")
        self.cuts, self.overlays = [tuple(c) for c in cuts], []
        self.trim, self.splits, self.cap_edit = (start, end), list(splits), None
        self.panel = EditorPanel(draft, start, end, cuts, segs, overlays, aspect, font, play, self, window=window, splits=splits, cap_edit=cap_edit)
        QShortcut(QKeySequence("F1"), self, activated=lambda: show_shortcuts(self))
        v = QVBoxLayout(self); v.setContentsMargins(20, 16, 20, 16); v.setSpacing(10)
        head = QLabel("Cut sections and add text or images"); head.setStyleSheet("font-size:11pt;font-weight:700;"); v.addWidget(head)
        v.addWidget(self.panel, 1)
        bar = QHBoxLayout(); bar.addStretch(1)
        bar.addWidget(_btn("Cancel", self.reject)); bar.addWidget(_btn("Done", self.accept, primary=True))
        v.addLayout(bar)
        screen = (parent.screen() if parent else None) or QApplication.primaryScreen()
        room = screen.availableGeometry()
        self.resize(min(1000, room.width() - 40), min(900, room.height() - 60))  # fits small laptop screens
        self.finished.connect(lambda _=0: self.panel.shutdown())

    def accept(self):
        res = self.panel.result()
        if res is None:
            QMessageBox.critical(self, "Edit clip", "These cuts remove the whole clip."); return
        self.cuts, self.overlays = res
        self.trim, self.splits = self.panel.trim(), self.panel.splits()
        self.cap_edit = self.panel.caption_edit()
        super().accept()
