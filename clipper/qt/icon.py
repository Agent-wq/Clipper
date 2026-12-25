"""Clipper's icon, drawn in code so the builds need no picture files. assets/clipper.ico (the .exe's own icon) is made from it."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPixmap, QPolygonF
from clipper.qt.theme import ACC, ACC_HI

SIZES = (16, 24, 32, 48, 64, 128, 256)


def icon_pixmap(size):
    """An orange tile holding a tall short-video frame: a play mark and a caption line."""
    pix = QPixmap(size, size); pix.fill(Qt.transparent)
    p = QPainter(pix); p.setRenderHint(QPainter.Antialiasing); p.setPen(Qt.NoPen); p.scale(size / 256, size / 256)
    fill = QLinearGradient(0, 0, 256, 256); fill.setColorAt(0, QColor(ACC_HI)); fill.setColorAt(1, QColor(ACC))
    p.setBrush(fill); p.drawRoundedRect(QRectF(8, 8, 240, 240), 54, 54)
    p.setBrush(QColor("#141414")); p.drawRoundedRect(QRectF(66, 36, 124, 184), 24, 24)
    small = size < 32  # the caption line turns to mush at taskbar sizes
    y = 128 if small else 108
    p.setBrush(QColor("#ffffff")); p.drawPolygon(QPolygonF([QPointF(102, y - 40), QPointF(166, y), QPointF(102, y + 40)]))
    if not small:
        p.drawRoundedRect(QRectF(86, 174, 84, 18), 9, 9)
    p.end()
    return pix


def app_icon():
    icon = QIcon()
    for s in SIZES: icon.addPixmap(icon_pixmap(s))
    return icon
