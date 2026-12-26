"""The clip's words beside the preview. Deleting words cuts their time; the cuts stay the timeline's, so both always agree."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QInputDialog, QTextEdit
from clipper.timeline import add_cut, keep_from_cuts, subtract_cut, word_removed, words_range
from clipper.qt.theme import ACC, FG, MUTED


class Transcript(QTextEdit):
    """Click a word to jump there, select and press Delete to cut, R to restore, double-click to fix the spelling.
    tl is the TimelineWidget: its .script holds the words as (start, end, text) in its own time."""

    def __init__(self, tl, parent=None):
        super().__init__(parent)
        self.tl, self.spans, self.shown, self.now = tl, [], None, None
        self.setReadOnly(True); self.setObjectName("log"); self.setMinimumHeight(72)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.setToolTip("Click a word to jump to it. Select words and press Delete to cut them, or R to restore.\n"
                        "Double-click a word to fix its spelling in the captions.")

    def sync(self):
        """Redraw when the words or cuts changed, and mark the word at the playhead."""
        keep = keep_from_cuts(self.tl.play_cuts(), 0.0, self.tl.end)
        key = (tuple(self.tl.script), tuple(keep))
        if key != self.shown:
            self.shown = key
            chosen, at = self.selected_words(), self.verticalScrollBar().value()
            self.clear(); self.spans = []
            cursor = self.textCursor()
            for word in self.tl.script:
                style = QTextCharFormat()
                gone = word_removed(word, keep)
                style.setFontStrikeOut(gone); style.setForeground(QColor(MUTED if gone else FG))
                start = cursor.position()
                cursor.insertText(word[2], style)
                self.spans.append((start, cursor.position()))
                cursor.insertText(" ", QTextCharFormat())
            if chosen: self.select_words(*chosen)
            self.verticalScrollBar().setValue(at)
            self.now = None
        self.mark_now()

    def mark_now(self):
        t = self.tl.head
        now = next((i for i, w in enumerate(self.tl.script) if w[0] <= t < w[1]), None)
        if now == self.now: return
        self.now = now
        if now is None: self.setExtraSelections([]); return
        mark = QTextEdit.ExtraSelection()
        mark.cursor = self.span_cursor(*self.spans[now])
        mark.format.setBackground(QColor(ACC)); mark.format.setForeground(QColor("#0a0a0a"))
        self.setExtraSelections([mark])
        if not self.textCursor().hasSelection() and not self.underMouse():  # follow playback, but never under the pointer
            here = self.cursorRect(self.span_cursor(self.spans[now][0], self.spans[now][0]))
            if not self.viewport().rect().contains(here):
                bar = self.verticalScrollBar(); bar.setValue(bar.value() + here.top() - self.viewport().height() // 3)

    def span_cursor(self, a, b):
        cursor = QTextCursor(self.document())
        cursor.setPosition(a); cursor.setPosition(b, QTextCursor.KeepAnchor)
        return cursor

    def word_at(self, position):
        return next((i for i, (a, b) in enumerate(self.spans) if a <= position <= b), None)

    def selected_words(self):
        """(first, last) of the words the selection touches, or None."""
        cursor = self.textCursor()
        if not cursor.hasSelection(): return None
        hit = [i for i, (a, b) in enumerate(self.spans) if a < cursor.selectionEnd() and b > cursor.selectionStart()]
        return (hit[0], hit[-1]) if hit else None

    def select_words(self, first, last):
        if last < len(self.spans): self.setTextCursor(self.span_cursor(self.spans[first][0], self.spans[last][1]))

    def cut(self, restore=False):
        chosen = self.selected_words()
        if not chosen: return
        a, b = words_range(self.tl.script, *chosen) if restore else (self.tl.script[chosen[0]][0], self.tl.script[chosen[1]][1])
        self.tl.cuts = subtract_cut(self.tl.cuts, a, b) if restore else add_cut(self.tl.cuts, a, b)
        self.tl.sel = None; self.tl.record(); self.tl.touched()

    def restore(self): self.cut(restore=True)

    def fix_word(self, i, text):
        """Change what the captions say for word i. Its time, and the sound, stay the same."""
        parts = str(text).split()
        if not parts: return
        a, b, _ = self.tl.script[i]; step = (b - a) / len(parts)
        self.tl.script[i:i + 1] = [(a + n * step, a + (n + 1) * step, part) for n, part in enumerate(parts)]
        self.tl.record(); self.tl.touched()

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if e.button() == Qt.LeftButton and not self.textCursor().hasSelection():
            i = self.word_at(self.cursorForPosition(e.position().toPoint()).position())
            if i is not None: self.tl.move_head(self.tl.script[i][0]); self.tl.changed.emit()

    def mouseDoubleClickEvent(self, e):
        i = self.word_at(self.cursorForPosition(e.position().toPoint()).position())
        if i is None: return
        text, ok = QInputDialog.getText(self, "Fix caption", "The captions should say:", text=self.tl.script[i][2])
        if ok: self.fix_word(i, text)
