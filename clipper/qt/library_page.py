"""The Library page: saved projects, to reopen or delete. Mixed into MainWindow; the files are handled in clipper/project.py."""
import time
from pathlib import Path
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget
from clipper.moments import score_report
from clipper.settings import fmt_clip_t
from clipper.project import delete_project, list_projects, load_project, project_settings


class LibraryPage:
    def build_library(self):
        page = QWidget(); v = QVBoxLayout(page); v.setContentsMargins(0, 8, 0, 20); v.setSpacing(14)
        t = QLabel("Library"); t.setObjectName("title")
        s = QLabel("Every job is saved here with its clips and edits. Open one to change and render it again."); s.setObjectName("subtitle")
        s.setWordWrap(True)
        self.library_note = QLabel("No saved projects yet. Make some clips and they show up here."); self.library_note.setObjectName("hint")
        self.library_list = QListWidget(); self.library_list.setIconSize(QSize(120, 68))
        self.library_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.library_list.itemActivated.connect(lambda _=None: self.library_open())
        self.library_list.itemSelectionChanged.connect(self.library_buttons)
        self.library_list.itemSelectionChanged.connect(self.library_show_scores)
        for w in (t, s, self.library_note): v.addWidget(w)
        v.addWidget(self.library_list, 1)
        self.library_scores = QPlainTextEdit(); self.library_scores.setReadOnly(True); self.library_scores.setFixedHeight(130)
        self.library_scores.hide(); v.addWidget(self.library_scores)
        bar = QHBoxLayout(); bar.addStretch(1)
        self.library_delete_btn = QPushButton("Delete"); self.library_delete_btn.clicked.connect(lambda _=False: self.library_delete())
        self.library_open_btn = QPushButton("Open"); self.library_open_btn.setObjectName("primary")
        self.library_open_btn.clicked.connect(lambda _=False: self.library_open())
        bar.addWidget(self.library_delete_btn); bar.addWidget(self.library_open_btn); v.addLayout(bar)
        self.pages["Library"] = page; self.stack.addWidget(page)
        self.library_buttons()

    def page_shown(self, name):
        super().page_shown(name)
        if name == "Library": self.library_refresh()

    def library_refresh(self):
        self.library_list.clear()
        for p in list_projects(self.projects_dir()):
            n = len(p["clips"])
            when = time.strftime("%d %b %Y, %H:%M", time.localtime(p.get("updated") or 0))
            item = QListWidgetItem(f"{p.get('title') or p['source']}\n{when}  ·  {n} clip{'' if n == 1 else 's'}")
            item.setData(Qt.UserRole, p["id"])
            thumb = self.projects_dir() / f"{p['id']}.jpg"
            if thumb.is_file(): item.setIcon(QIcon(QPixmap(str(thumb))))
            self.library_list.addItem(item)
        self.library_note.setVisible(not self.library_list.count())
        self.library_buttons()

    def library_show_scores(self):
        pid, text = self.library_choice(), ""
        if pid:
            try: clips = load_project(self.projects_dir() / f"{pid}.json")["clips"]
            except ValueError: clips = []
            text = "\n\n".join(f"{fmt_clip_t(c['start'])}  {c.get('title') or ''}\n{score_report(c)}" for c in clips)
        self.library_scores.setPlainText(text); self.library_scores.setVisible(bool(text))

    def library_buttons(self):
        chosen = bool(self.library_list.selectedItems())
        self.library_open_btn.setEnabled(chosen); self.library_delete_btn.setEnabled(chosen)

    def library_choice(self):
        items = self.library_list.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def library_delete(self):
        pid = self.library_choice()
        if not pid: return
        if self.running and self.pipe and (self.pipe.project or {}).get("id") == pid:
            QMessageBox.information(self, "Clipper", "This project is open right now."); return
        if QMessageBox.question(self, "Delete project", "Delete this project and its edits? Finished clips are kept.") != QMessageBox.Yes: return
        delete_project(self.projects_dir(), pid); self.library_refresh()

    def library_open(self):
        pid = self.library_choice()
        if not pid: return
        if self.running: QMessageBox.information(self, "Clipper", "Wait for the current job to finish first."); return
        try:
            project = load_project(self.projects_dir() / f"{pid}.json")
            cfg = project_settings(project["settings"], self.cfg())
        except ValueError as e: QMessageBox.critical(self, "Clipper", str(e)); return
        source = project["source"]
        if not project.get("is_url") and not Path(source).is_file():
            QMessageBox.information(self, "Clipper", f"The video has moved:\n{source}\n\nChoose where it is now.")
            source = QFileDialog.getOpenFileName(self, "Find the video", "", "Video (*.mp4 *.mkv *.mov *.webm *.avi);;All files (*)")[0]
            if not source: return
            project["source"] = source
        self.url.setText(source)
        self.run_job(cfg, source, project)
