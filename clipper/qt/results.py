"""The finished clips shown on the Progress page, and the user's own presets. Mixed into MainWindow."""
import shutil, tempfile
from pathlib import Path
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QInputDialog, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QWidget
from clipper.settings import PRESETS, delete_preset, load_presets, save_preset
from clipper.qt.widgets import Shot

SAVE_PRESET, DELETE_PRESET = "Save current settings...", "Delete a preset..."


class Results:
    def build_results(self):
        box = QWidget(); h = QHBoxLayout(box); h.setContentsMargins(0, 0, 0, 0)
        self.result_list = QListWidget(); self.result_list.setFlow(QListWidget.LeftToRight); self.result_list.setWrapping(False)
        self.result_list.setIconSize(QSize(48, 56)); self.result_list.setFixedHeight(96)
        self.result_list.itemActivated.connect(lambda _=None: self.result_play())
        h.addWidget(self.result_list, 1)
        grid = QGridLayout()
        for n, (label, call) in enumerate((("Play", self.result_play), ("Show in folder", self.result_folder),
                                           ("Edit", self.result_edit), ("Run again", self.run_again))):
            b = QPushButton(label); b.clicked.connect(lambda _=False, f=call: f()); grid.addWidget(b, n // 2, n % 2)
        h.addLayout(grid)
        self.results_box = box; box.hide()
        self.thumbs_dir, self.result_queue, self.result_shot = None, [], Shot(self)
        self.last_source = ""
        return box

    def show_results(self, files):
        self.result_list.clear(); self.result_queue = []
        for f in files:
            if not isinstance(f, dict): continue
            item = QListWidgetItem(f["title"][:28]); item.setToolTip(f["title"]); item.setData(Qt.UserRole, f["path"])
            self.result_list.addItem(item)
            if f.get("cover") and Path(f["cover"]).is_file(): item.setIcon(QIcon(QPixmap(f["cover"])))
            else: self.result_queue.append(self.result_list.count() - 1)
        self.results_box.setVisible(self.result_list.count() > 0)
        self.progress_hint.setVisible(not self.result_list.count())  # room for the clips on a small screen
        if self.result_list.count(): self.result_list.setCurrentRow(0)
        self.next_result_thumb()

    def next_result_thumb(self):
        if not self.result_queue or self.result_shot.done: return
        row = self.result_queue.pop(0); item = self.result_list.item(row)
        if not item: return
        if not self.thumbs_dir: self.thumbs_dir = Path(tempfile.mkdtemp(prefix="clipper_done_"))
        out = self.thumbs_dir / f"{row}.png"

        def done(ok):
            current = self.result_list.item(row)
            if ok and current: current.setIcon(QIcon(QPixmap(str(out))))
            self.next_result_thumb()

        self.result_shot.start(["-ss", "1", "-i", item.data(Qt.UserRole), "-frames:v", "1", "-vf", "scale=-2:112"], out, done, 30)

    def hide_results(self):
        self.result_queue = []; self.result_list.clear(); self.results_box.hide(); self.progress_hint.show()

    def remove_result_thumbs(self):
        if self.thumbs_dir: shutil.rmtree(self.thumbs_dir, ignore_errors=True); self.thumbs_dir = None

    def result_path(self):
        item = self.result_list.currentItem()
        path = Path(item.data(Qt.UserRole)) if item else None
        if path and not path.is_file():
            QMessageBox.information(self, "Clipper", f"That clip was moved or deleted:\n{path}"); return None
        return path

    def result_play(self):
        path = self.result_path()
        if path: self.open_file_outside(path)

    def result_folder(self):
        path = self.result_path()
        if path: self.open_path(path.parent)

    def result_edit(self):
        path = self.result_path()
        if path: self.show_page("Editor"); self.editor_page.open_file(path)

    def run_again(self):
        if self.last_source: self.url.setText(self.last_source); self.start()

    # ───────── the user's own presets ─────────
    def presets_file(self): return self.projects_dir().parent / "presets.json"

    def fill_presets(self):
        combo = self.preset_combo
        mine = load_presets(self.presets_file())
        combo.clear(); combo.addItems(["Choose a preset", *PRESETS, *mine, SAVE_PRESET])
        if mine: combo.addItem(DELETE_PRESET)

    def preset_chosen(self, name):
        if name == SAVE_PRESET: self.save_my_preset()
        elif name == DELETE_PRESET: self.delete_my_preset()
        else: self.preset(name)

    def save_my_preset(self):
        name, ok = QInputDialog.getText(self, "Save preset", "Name for the current settings:")
        name = name.strip()
        if not ok or not name: return
        if name in PRESETS or name in (SAVE_PRESET, DELETE_PRESET, "Choose a preset"):
            QMessageBox.information(self, "Save preset", "That name is taken. Choose another."); return
        if name in load_presets(self.presets_file()) and QMessageBox.question(self, "Save preset", f"Replace '{name}'?") != QMessageBox.Yes:
            return
        try: save_preset(self.presets_file(), name, self.cfg())
        except (OSError, ValueError) as e: QMessageBox.critical(self, "Save preset", str(e)); return
        self.fill_presets(); self.on_log(f"Preset saved: {name}")

    def delete_my_preset(self):
        names = list(load_presets(self.presets_file()))
        name, ok = QInputDialog.getItem(self, "Delete preset", "Preset:", names, 0, False)
        if not ok or not name: return
        try: delete_preset(self.presets_file(), name)
        except OSError as e: QMessageBox.critical(self, "Delete preset", str(e)); return
        self.fill_presets()
