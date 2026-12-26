""""Clean up speech": the fillers and pauses found in a clip, with a tick box for each."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout)
from clipper import cleanup, settings
from clipper.settings import fmt_clip_t


class CleanupDialog(QDialog):
    def __init__(self, parent, tl):
        """tl is the editor's TimelineWidget."""
        super().__init__(parent)
        self.tl = tl
        self.path = settings.SETTINGS_FILE.parent / "cleanup.json"
        prefs = cleanup.load_prefs(self.path)
        self.setWindowTitle("Clean up speech")
        v = QVBoxLayout(self)
        self.note = QLabel(); self.note.setObjectName("hint"); self.note.setWordWrap(True); v.addWidget(self.note)
        self.list = QListWidget(); v.addWidget(self.list, 1)
        self.list.setToolTip("Click a row to move the playhead there")
        self.list.currentRowChanged.connect(self.show_item)
        form = QFormLayout()
        self.sure = QLineEdit(prefs["sure"]); self.maybe = QLineEdit(prefs["maybe"])
        self.pause = QDoubleSpinBox(); self.pause.setRange(0.3, 5.0); self.pause.setSingleStep(0.1); self.pause.setSuffix(" s")
        self.pause.setValue(prefs["min_pause"])
        form.addRow("Tick these fillers", self.sure); form.addRow("List these unticked", self.maybe)
        form.addRow("Pauses longer than", self.pause); v.addLayout(form)
        bar = QHBoxLayout()
        again = QPushButton("Find again"); again.clicked.connect(lambda _=False: self.fill())
        cancel = QPushButton("Cancel"); cancel.clicked.connect(lambda _=False: self.reject())
        self.go = QPushButton("Remove ticked"); self.go.setObjectName("primary"); self.go.clicked.connect(lambda _=False: self.accept())
        for b in (again, cancel, self.go): b.setAutoDefault(False)
        bar.addWidget(again); bar.addStretch(1); bar.addWidget(cancel); bar.addWidget(self.go); v.addLayout(bar)
        self.resize(520, 480)
        self.items = []
        self.fill()

    def prefs(self):
        return dict(sure=self.sure.text(), maybe=self.maybe.text(), min_pause=round(self.pause.value(), 2))

    def fill(self):
        tl, p = self.tl, self.prefs()
        self.items = cleanup.find(tl.script, tl.cuts, tl.trim_in, tl.trim_out, p["sure"], p["maybe"], p["min_pause"],
                                  tl.wave, tl.wave_rate)
        self.list.clear()
        for item in self.items:
            row = QListWidgetItem(f"{fmt_clip_t(item['a'] - tl.trim_in)}   {item['label']}")
            row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked if item["ticked"] else Qt.Unchecked)
            self.list.addItem(row)
        self.note.setText("Untick anything you want to keep. One Undo puts everything back." if self.items
                          else "No filler words or long pauses were found.")
        self.go.setEnabled(bool(self.items))

    def show_item(self, row):
        if 0 <= row < len(self.items): self.tl.move_head(self.items[row]["a"]); self.tl.changed.emit()

    def chosen(self):
        return [item for i, item in enumerate(self.items) if self.list.item(i).checkState() == Qt.Checked]

    def accept(self):
        try: cleanup.save_prefs(self.path, self.prefs())
        except OSError: pass  # the lists just aren't remembered
        chosen = self.chosen()
        if chosen:
            tl = self.tl
            tl.cuts = cleanup.apply(tl.cuts, chosen, tl.script, tl.trim_in, tl.trim_out)
            tl.sel = None; tl.record(); tl.touched()
        super().accept()
