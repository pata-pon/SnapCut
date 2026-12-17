"""SnapCut — a tiny, simple video editor with a headline feature:
fit a video under a maximum file size (SnapCut decides whether to compress
harder or drop resolution).  Trim, aspect-ratio crop / letterbox, B&W looks,
brightness/contrast, rotate/flip, speed, text overlay, audio volume/normalize
or removal, and export to MP4 / MOV / WebM (VP9 or AV1) / GIF / MP3 / M4A.

Flat, minimal frameless Qt (PySide6) interface in the SnapScale / FormatQR
family.  All encoding is done by ffmpeg, which the portable build bundles.

Run:  python snapcut_qt.py [video]
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace

import numpy as np

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetricsF, QIcon, QImage,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QButtonGroup, QCheckBox,
                               QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSlider, QSpinBox, QVBoxLayout, QWidget)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

import snapcut as core
from snapcut import THEMES, EditSettings

try:
    from shiboken6 import isValid as _qt_is_valid
except Exception:  # pragma: no cover
    def _qt_is_valid(_obj):
        return True


RADIUS = 10
SIDEBAR_W = 358
PREVIEW_MAX = 1024          # preview frames are processed at most this many pixels on the long side
APP_TITLE = "SnapCut — Simple Video Editor"
VIDEO_FILTER = ("Video files (*.mp4 *.m4v *.mov *.mkv *.webm *.avi *.wmv *.flv *.mpg *.mpeg *.ts *.m2ts "
                "*.mts *.3gp *.ogv *.vob *.asf);;All files (*.*)")


# ---------------------------------------------------------------------------
# Settings persistence (snapcut_settings.json next to the app / exe)
# ---------------------------------------------------------------------------
def settings_path() -> str:
    return os.path.join(str(core.app_dir()), "snapcut_settings.json")


def load_settings_data() -> dict:
    try:
        with open(settings_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings_data(data: dict) -> None:
    try:
        with open(settings_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        pass


def repolish(widget: QWidget) -> None:
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
    except Exception:
        pass


def set_prop(widget: QWidget, name: str, value) -> None:
    widget.setProperty(name, value)
    repolish(widget)


def elide_label(label: QLabel, full_text: str, width: int | None = None) -> None:
    w = width if width is not None else label.width()
    if w <= 10:
        label.setText(full_text)
        return
    label.setText(label.fontMetrics().elidedText(full_text, Qt.ElideMiddle, w))


# ---------------------------------------------------------------------------
# Application style sheet (SnapScale-family palette)
# ---------------------------------------------------------------------------
def app_qss(t: dict) -> str:
    return f"""
* {{ font-family: "Segoe UI"; font-size: 10pt; color: {t['text']}; }}
QMainWindow {{ background: {t['bg']}; }}
QWidget#appFrame, QWidget#sidebarInner, QWidget#sidebarWrap, QWidget#centerPane {{ background: {t['panel']}; }}
QScrollArea#sidebarScroll {{ background: {t['panel']}; border: none; border-right: 1px solid {t['line']}; }}
QScrollArea#sidebarScroll > QWidget > QWidget {{ background: {t['panel']}; }}
QLabel {{ background: transparent; }}
QLabel[section="true"] {{ font-size: 8pt; font-weight: 700; color: {t['muted']}; padding-left: 4px; }}
QLabel[muted="true"], QLabel[hint="true"] {{ color: {t['muted']}; font-size: 8.5pt; }}
QFrame[card="true"] {{ background: {t['card']}; border: 2px solid {t['line']}; border-radius: 10px; }}
QFrame[hline="true"] {{ background: {t['line']}; border: none; max-height: 2px; min-height: 2px; }}
QPushButton {{ background: {t['panel2']}; border: 2px solid {t['line']}; border-radius: 10px; padding: 5px 10px; min-height: 18px; text-align: center; }}
QPushButton:hover {{ background: {t['hover']}; }}
QPushButton:pressed {{ background: {t['hover']}; }}
QPushButton[active="true"], QPushButton[accent="true"] {{ background: {t['accent']}; color: #ffffff; border-color: {t['accent']}; font-weight: 600; }}
QPushButton[active="true"]:hover, QPushButton[accent="true"]:hover {{ background: {t['accent_dark']}; border-color: {t['accent_dark']}; }}
QPushButton:disabled {{ color: {t['muted']}; background: {t['trough']}; border-color: {t['line']}; }}
QPushButton[chip="true"] {{ padding: 2px 9px; min-height: 14px; border-radius: 8px; font-size: 8.5pt; background: {t['inset']}; }}
QPushButton[chip="true"]:hover {{ background: {t['hover']}; }}
QPushButton[chip="true"]:disabled {{ background: {t['trough']}; }}
QPushButton[seg="true"] {{ padding: 4px 6px; min-height: 16px; }}
QPushButton[pos="true"] {{ padding: 0; min-height: 0; min-width: 0; border-radius: 6px; background: {t['inset']}; border: 2px solid {t['line']}; }}
QPushButton[pos="true"]:hover {{ background: {t['hover']}; }}
QPushButton[pos="true"][active="true"] {{ background: {t['accent']}; border-color: {t['accent']}; }}
QLineEdit, QComboBox, QAbstractSpinBox {{ background: {t['inset']}; border: 2px solid {t['line']}; border-radius: 10px; padding: 5px 9px; min-height: 20px; selection-background-color: {t['accent']}; selection-color: #ffffff; }}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus {{ border-color: {t['accent']}; }}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ background: {t['trough']}; color: {t['muted']}; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox QAbstractItemView {{ background: {t['panel']}; border: 2px solid {t['line']}; outline: none; padding: 4px; selection-background-color: {t['accent']}; selection-color: #ffffff; }}
QComboBox QAbstractItemView::item {{ padding: 5px 8px; min-height: 22px; }}
QSlider::groove:horizontal {{ height: 6px; background: {t['trough']}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {t['accent']}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 18px; height: 18px; margin: -6px 0; border-radius: 9px; background: #ffffff; border: 2px solid {t['line']}; }}
QSlider::handle:horizontal:hover {{ border-color: {t['accent']}; }}
QSlider::handle:horizontal:disabled {{ background: {t['trough']}; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 5px; border: 2px solid {t['line']}; background: {t['inset']}; }}
QCheckBox::indicator:hover {{ border-color: {t['accent']}; }}
QCheckBox::indicator:checked {{ background: {t['accent']}; border-color: {t['accent']}; }}
QCheckBox::indicator:disabled {{ background: {t['trough']}; border-color: {t['line']}; }}
QCheckBox:disabled {{ color: {t['muted']}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: {t['scroll_thumb']}; border-radius: 5px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {t['muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; background: transparent; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QToolTip {{ background: {t['panel']}; color: {t['text']}; border: 1px solid {t['line']}; padding: 4px 6px; }}
"""


# ---------------------------------------------------------------------------
# Small custom controls
# ---------------------------------------------------------------------------
class SoftCombo(QComboBox):
    """QComboBox with a painted chevron that follows the active theme."""

    def __init__(self, theme_getter, parent=None):
        super().__init__(parent)
        self._theme = theme_getter
        self.setCursor(Qt.PointingHandCursor)
        self.setMaxVisibleItems(14)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, event):
        super().paintEvent(event)
        t = self._theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        col = QColor(t["muted"] if self.isEnabled() else t["line"])
        pen = QPen(col, 1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 17
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 5, cy - 2.5), QPointF(cx, cy + 2.5))
        p.drawLine(QPointF(cx, cy + 2.5), QPointF(cx + 5, cy - 2.5))
        p.end()


class CaptionButton(QAbstractButton):
    """Painted minimise / maximise / restore / close button for the title bar."""

    def __init__(self, kind: str, window, parent=None):
        super().__init__(parent)
        self.kind = kind
        self._win = window
        self._hover = False
        self.setFixedSize(40, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        tips = {"min": "Minimise", "max": "Maximise", "restore": "Restore", "close": "Close"}
        self.setToolTip(tips.get(kind, ""))

    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()

    def paintEvent(self, event):
        t = THEMES[self._win.theme_name]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._hover:
            if self.kind == "close":
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#e81123"))
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(t["hover"]))
            p.drawRoundedRect(QRectF(2, 2, self.width() - 4, self.height() - 4), 8, 8)
        color = QColor("#ffffff") if (self._hover and self.kind == "close") else QColor(t["text"])
        pen = QPen(color, 1.5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self.kind == "min":
            p.drawLine(QPointF(cx - 5, cy), QPointF(cx + 5, cy))
        elif self.kind == "max":
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(cx - 4.5, cy - 4.5, 9, 9), 1.5, 1.5)
        elif self.kind == "restore":
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(cx - 5, cy - 3, 8, 8), 1.5, 1.5)
            p.drawLine(QPointF(cx - 2.5, cy - 5), QPointF(cx + 4, cy - 5))
            p.drawLine(QPointF(cx + 4.5, cy - 4.5), QPointF(cx + 4.5, cy + 2))
        else:  # close
            p.drawLine(QPointF(cx - 5, cy - 5), QPointF(cx + 5, cy + 5))
            p.drawLine(QPointF(cx + 5, cy - 5), QPointF(cx - 5, cy + 5))
        p.end()


class ThemeButton(QAbstractButton):
    """Painted sun / moon button that toggles light and dark mode."""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._win = window
        self._hover = False
        self.setFixedSize(40, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip("Switch to dark theme")

    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()

    def paintEvent(self, event):
        t = THEMES[self._win.theme_name]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["hover"]))
            p.drawRoundedRect(QRectF(2, 2, self.width() - 4, self.height() - 4), 8, 8)
        pen = QPen(QColor(t["text"]), 1.6)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self._win.theme_name == "light":
            # moon (switch to dark)
            path = QPainterPath()
            path.addEllipse(QPointF(cx, cy), 6.2, 6.2)
            cut = QPainterPath()
            cut.addEllipse(QPointF(cx + 3.4, cy - 2.2), 5.2, 5.2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["text"]))
            p.drawPath(path.subtracted(cut))
        else:
            # sun (switch to light)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 3.4, 3.4)
            for i in range(8):
                ang = math.radians(i * 45)
                p.drawLine(QPointF(cx + math.cos(ang) * 5.6, cy + math.sin(ang) * 5.6),
                           QPointF(cx + math.cos(ang) * 7.4, cy + math.sin(ang) * 7.4))
        p.end()


class SegmentedControl(QWidget):
    """Exclusive row of pill buttons with an accent active state."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self._keys: list[str] = []
        self._buttons: dict[str, QPushButton] = {}
        self._value = options[0][0] if options else ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, label in options:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setProperty("seg", True)
            btn.setProperty("active", False)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.clicked.connect(lambda _checked=False, k=key: self._on_click(k))
            group.addButton(btn)
            lay.addWidget(btn)
            self._keys.append(key)
            self._buttons[key] = btn
        self._group = group
        self.set_value(self._value)

    def value(self) -> str:
        return self._value

    def set_value(self, key: str, emit: bool = False) -> None:
        if key not in self._buttons:
            return
        self._value = key
        for k, btn in self._buttons.items():
            btn.setChecked(k == key)
            set_prop(btn, "active", k == key)
        if emit:
            self.changed.emit(key)

    def _on_click(self, key: str) -> None:
        if key == self._value:
            for k, btn in self._buttons.items():
                btn.setChecked(k == key)
            return
        self.set_value(key)
        self.changed.emit(key)


class PositionGrid(QWidget):
    """3x3 picker for the text overlay anchor position."""

    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._buttons: dict[str, QPushButton] = {}
        self._value = "bottom-center"
        grid = QHBoxLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        group = QButtonGroup(self)
        group.setExclusive(True)
        for row in range(3):
            col_box = QVBoxLayout()
            col_box.setSpacing(4)
            for col in range(3):
                pos = core.TEXT_POSITIONS[row * 3 + col]
                btn = QPushButton("")
                btn.setCheckable(True)
                btn.setProperty("pos", True)
                btn.setProperty("active", False)
                btn.setFixedSize(26, 21)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip(core.TEXT_POSITION_LABELS[pos])
                btn.clicked.connect(lambda _checked=False, p=pos: self._on_click(p))
                group.addButton(btn)
                col_box.addWidget(btn)
                self._buttons[pos] = btn
            grid.addLayout(col_box)
        self._group = group
        self.set_value(self._value)

    def value(self) -> str:
        return self._value

    def set_value(self, pos: str, emit: bool = False) -> None:
        if pos not in self._buttons:
            return
        self._value = pos
        for p, btn in self._buttons.items():
            btn.setChecked(p == pos)
            set_prop(btn, "active", p == pos)
        if emit:
            self.changed.emit(pos)

    def _on_click(self, pos: str) -> None:
        if pos == self._value:
            self._buttons[pos].setChecked(True)
            return
        self.set_value(pos)
        self.changed.emit(pos)


class SoftCheckBox(QCheckBox):
    """QCheckBox whose indicator gets a painted white tick when checked."""

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor("#ffffff"), 2.2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        cy = self.height() / 2.0
        x0 = 2.0
        p.drawLine(QPointF(x0 + 4.6, cy + 0.2), QPointF(x0 + 8.0, cy + 3.8))
        p.drawLine(QPointF(x0 + 8.0, cy + 3.8), QPointF(x0 + 14.2, cy - 3.8))
        p.end()


class ExportBar(QFrame):
    """Dark bottom bar: live export summary on the left, primary action on the right."""

    exportClicked = Signal()
    cancelClicked = Signal()
    openFolderClicked = Signal()

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._win = window
        self.setObjectName("exportBar")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(22, 12, 20, 12)
        lay.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(3)
        self.title_lbl = QLabel("Open a video to get started")
        self.title_lbl.setObjectName("barTitle")
        self.detail_lbl = QLabel("")
        self.detail_lbl.setObjectName("barDetail")
        self.detail_lbl.setMinimumWidth(60)
        self.detail_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setVisible(False)
        left.addWidget(self.title_lbl)
        left.addWidget(self.detail_lbl)
        left.addWidget(self.progress)
        lay.addLayout(left, 1)

        right = QHBoxLayout()
        right.setSpacing(8)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("barGhost")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.setFocusPolicy(Qt.NoFocus)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self.cancelClicked.emit)
        self.open_btn = QPushButton("Open folder")
        self.open_btn.setObjectName("barGhost")
        self.open_btn.setCursor(Qt.PointingHandCursor)
        self.open_btn.setFocusPolicy(Qt.NoFocus)
        self.open_btn.setVisible(False)
        self.open_btn.clicked.connect(self.openFolderClicked.emit)
        self.export_btn = QPushButton("Export…")
        self.export_btn.setObjectName("exportBtn")
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.setFocusPolicy(Qt.NoFocus)
        self.export_btn.setMinimumWidth(150)
        self.export_btn.setToolTip("Export the edited clip (Ctrl+E)")
        self.export_btn.clicked.connect(self.exportClicked.emit)
        right.addWidget(self.cancel_btn)
        right.addWidget(self.open_btn)
        right.addWidget(self.export_btn)
        lay.addLayout(right)
        self._full_detail = ""
        self._state = "idle"
        self.apply_theme(self._win._tokens())

    def apply_theme(self, t: dict) -> None:
        self.setStyleSheet(f"""
QFrame#exportBar {{ background: {t['bar']}; border-top: 1px solid {t['bar_line']}; }}
QLabel#barTitle {{ color: {t['bar_text']}; font-size: 11pt; font-weight: 700; background: transparent; }}
QLabel#barDetail {{ color: {t['bar_muted']}; font-size: 9pt; background: transparent; }}
QProgressBar {{ background: {t['bar_line']}; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }}
QProgressBar::chunk {{ background: {t['accent']}; border-radius: 4px; }}
QPushButton#exportBtn {{ background: {t['accent']}; color: #ffffff; border: 2px solid {t['accent']}; border-radius: 10px; padding: 8px 22px; font-size: 11pt; font-weight: 700; min-height: 24px; }}
QPushButton#exportBtn:hover {{ background: {t['accent_dark']}; border-color: {t['accent_dark']}; }}
QPushButton#exportBtn:disabled {{ background: {t['bar_line']}; border-color: {t['bar_line']}; color: {t['bar_muted']}; }}
QPushButton#barGhost {{ background: transparent; color: {t['bar_text']}; border: 2px solid {t['bar_line']}; border-radius: 10px; padding: 5px 14px; min-height: 18px; }}
QPushButton#barGhost:hover {{ background: {t['bar_line']}; }}
QPushButton#barGhost:disabled {{ color: {t['bar_muted']}; }}
""")

    def _set_text(self, title: str, detail: str) -> None:
        self.title_lbl.setText(title)
        self._full_detail = detail
        self.detail_lbl.setToolTip(detail)
        self._elide_detail()

    def _elide_detail(self) -> None:
        w = self.detail_lbl.width()
        if w > 20:
            self.detail_lbl.setText(self.detail_lbl.fontMetrics().elidedText(self._full_detail, Qt.ElideRight, w))
        else:
            self.detail_lbl.setText(self._full_detail)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide_detail()

    # states ---------------------------------------------------------------
    def set_idle(self, title: str, detail: str, enabled: bool) -> None:
        self._state = "idle"
        self._set_text(title, detail)
        self.progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.open_btn.setVisible(False)
        self.export_btn.setVisible(True)
        self.export_btn.setEnabled(bool(enabled))

    def set_busy(self, phase: str, frac: float) -> None:
        self._state = "busy"
        pct = int(round(core.clamp(frac, 0.0, 1.0) * 100))
        self.title_lbl.setText(f"Exporting… {pct}%")
        self.detail_lbl.setToolTip(phase)
        self._full_detail = phase
        self._elide_detail()
        self.progress.setVisible(True)
        self.progress.setValue(int(round(core.clamp(frac, 0.0, 1.0) * 1000)))
        self.cancel_btn.setVisible(True)
        self.cancel_btn.setEnabled(True)
        self.open_btn.setVisible(False)
        self.export_btn.setVisible(False)

    def set_result(self, title: str, detail: str, show_open: bool) -> None:
        self._state = "result"
        self._set_text(title, detail)
        self.progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.open_btn.setVisible(bool(show_open))
        self.export_btn.setVisible(True)
        self.export_btn.setEnabled(True)


# ---------------------------------------------------------------------------
# Preview canvas: live frames + filters + crop overlay + text overlay
# ---------------------------------------------------------------------------
class PreviewCanvas(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self.setMinimumSize(420, 250)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self._frame_rect = QRectF()
        self._crop_screen = QRectF()
        self._canvas_rect = QRectF()
        self._content_screen = QRectF()
        self._drag = None
        self._hover_key = None

    # ---- layout helpers ---------------------------------------------------
    def _can_interact(self) -> bool:
        win = self._win
        if self._win.geom is None or self._win._view_img is None or win._exporting:
            return False
        s = win.settings
        if s.crop_mode == "pad" and s.ratio is not None:
            return False  # WYSIWYG output mode: the canvas is padded, the box is not dragged
        return True

    def _layout_info(self):
        win = self._win
        if win.geom is None or win._view_img is None:
            return None
        geom, s = win.geom, win.settings
        inner = QRectF(self.rect()).adjusted(22, 16, -22, -16)
        if inner.width() < 20 or inner.height() < 20:
            return None
        img = win._view_img
        if s.crop_mode == "pad" and s.ratio is not None:
            aspect = geom.out_w / geom.out_h
            cw = inner.width()
            ch = cw / aspect
            if ch > inner.height():
                ch = inner.height()
                cw = ch * aspect
            canvas = QRectF(inner.center().x() - cw / 2.0, inner.center().y() - ch / 2.0, cw, ch)
            sx = canvas.width() / geom.out_w
            sy = canvas.height() / geom.out_h
            ox, oy, owc, ohc = geom.content_out
            content = QRectF(canvas.x() + ox * sx, canvas.y() + oy * sy, owc * sx, ohc * sy)
            return {"kind": "pad", "canvas": canvas, "content": content, "img": img}
        iw, ih = img.width(), img.height()
        sc = min(inner.width() / iw, inner.height() / ih)
        dw, dh = iw * sc, ih * sc
        frame = QRectF(inner.center().x() - dw / 2.0, inner.center().y() - dh / 2.0, dw, dh)
        sx = frame.width() / geom.view_w
        sy = frame.height() / geom.view_h
        cx, cy, cw, ch = geom.crop
        crop_scr = QRectF(frame.x() + cx * sx, frame.y() + cy * sy, cw * sx, ch * sy)
        return {"kind": "view", "frame": frame, "crop": crop_scr, "sx": sx, "sy": sy, "img": img}

    @staticmethod
    def _handle_at(pos: QPointF, crop: QRectF) -> str | None:
        r = 11.0
        for name, pt in (("nw", crop.topLeft()), ("ne", crop.topRight()),
                         ("se", crop.bottomRight()), ("sw", crop.bottomLeft())):
            if abs(pos.x() - pt.x()) <= r and abs(pos.y() - pt.y()) <= r:
                return name
        return None

    # ---- painting ---------------------------------------------------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        t = THEMES[self._win.theme_name]
        p.fillRect(self.rect(), QColor(t["preview_bg"]))
        info = self._layout_info()
        self._frame_rect = QRectF()
        self._crop_screen = QRectF()
        self._canvas_rect = QRectF()
        self._content_screen = QRectF()
        if info is None:
            self._paint_empty(p, t)
            p.end()
            return
        win = self._win
        geom, s = win.geom, win.settings
        if info["kind"] == "view":
            frame, crop_scr, img = info["frame"], info["crop"], info["img"]
            self._frame_rect, self._crop_screen = frame, crop_scr
            p.drawImage(frame, img)
            # dim everything outside the crop box
            path = QPainterPath()
            path.setFillRule(Qt.OddEvenFill)
            path.addRect(frame)
            path.addRect(crop_scr)
            p.fillPath(path, QColor(0, 0, 0, 125))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(t["accent"]), 2))
            p.drawRect(crop_scr)
            if self._can_interact():
                self._paint_handles(p, crop_scr, t)
            self._paint_text(p, crop_scr, s)
            # thin frame outline
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 28), 1))
            p.drawRect(frame)
        else:
            canvas, content, img = info["canvas"], info["content"], info["img"]
            self._canvas_rect, self._content_screen = canvas, content
            p.fillRect(canvas, QColor("#000000"))
            cx, cy, cw, ch = geom.crop
            iw, ih = img.width(), img.height()
            src = QRectF(cx * iw / geom.view_w, cy * ih / geom.view_h,
                         cw * iw / geom.view_w, ch * ih / geom.view_h)
            p.save()
            p.setClipRect(canvas)
            p.drawImage(content, img, src)
            p.restore()
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 36), 1))
            p.drawRect(canvas)
            self._paint_text(p, canvas, s)
        p.end()

    def _paint_handles(self, p: QPainter, crop: QRectF, t: dict) -> None:
        p.save()
        p.setPen(QPen(QColor(t["accent"]), 2))
        p.setBrush(QColor("#ffffff"))
        r = 5.5
        for pt in (crop.topLeft(), crop.topRight(), crop.bottomRight(), crop.bottomLeft()):
            p.drawRoundedRect(QRectF(pt.x() - r, pt.y() - r, r * 2, r * 2), 3, 3)
        p.restore()

    def _paint_text(self, p: QPainter, rect: QRectF, s: EditSettings) -> None:
        text = s.text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() or rect.width() < 20 or rect.height() < 20:
            return
        frac = core.clamp(float(s.text_size), 1.0, 30.0) / 100.0
        px = max(7.0, rect.height() * frac)
        font = QFont("Arial")
        font.setBold(True)
        font.setPixelSize(max(6, int(round(px))))
        fm = QFontMetricsF(font)
        lines = text.split("\n")
        line_h = fm.height() + px * 0.20
        total_h = fm.height() + line_h * (len(lines) - 1)
        margin = rect.height() * 0.05
        pos = s.text_pos if s.text_pos in core.TEXT_POSITIONS else "bottom-center"
        if pos == "center":
            vpos, hpos = "middle", "center"
        else:
            vpos, hpos = pos.split("-", 1)
        if vpos == "top":
            y0 = rect.top() + margin
        elif vpos == "middle":
            y0 = rect.center().y() - total_h / 2.0
        else:
            y0 = rect.bottom() - margin - total_h
        color = core.hex_to_rgb(s.text_color) or (255, 255, 255)
        outline_w = max(1.6, rect.height() * 0.0035 * 2.0)
        p.save()
        p.setFont(font)
        p.setRenderHint(QPainter.Antialiasing, True)
        for i, line in enumerate(lines):
            lw = fm.horizontalAdvance(line)
            if hpos == "left":
                x = rect.left() + margin
            elif hpos == "right":
                x = rect.right() - margin - lw
            else:
                x = rect.center().x() - lw / 2.0
            baseline = y0 + fm.ascent() + i * line_h
            if outline_w > 0.2:
                pen = QPen(QColor(0, 0, 0, 217), outline_w)
                pen.setJoinStyle(Qt.RoundJoin)
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                p.drawText(QPointF(x, baseline), line)
            p.setPen(QColor(*color))
            p.drawText(QPointF(x, baseline), line)
        p.restore()

    def _paint_empty(self, p: QPainter, t: dict) -> None:
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0 - 10
        win = self._win
        if win._preview_error and win.info is not None:
            title = "Preview unavailable for this file"
            lines = [win._preview_error, "Export still works — ffmpeg decodes the file directly."]
        else:
            title = "Drop a video here"
            lines = ["or click Open video (Ctrl+O)",
                     "MP4 · MOV · WebM · MKV · AVI and more — trim, crop, filter and fit under a size limit."]
        # soft placeholder badge: rounded rect with a play triangle
        card = QColor(t["card"])
        p.setPen(Qt.NoPen)
        p.setBrush(card)
        p.drawEllipse(QPointF(cx, cy - 64), 30, 30)
        p.setBrush(QColor(t["accent"]))
        tri = QPainterPath()
        tri.moveTo(cx - 7, cy - 77)
        tri.lineTo(cx + 12, cy - 64)
        tri.lineTo(cx - 7, cy - 51)
        tri.closeSubpath()
        p.drawPath(tri)
        f = QFont("Segoe UI")
        f.setPointSize(16)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(t["text"]))
        p.drawText(QRectF(20, cy - 22, w - 40, 34), Qt.AlignHCenter | Qt.AlignVCenter, title)
        f2 = QFont("Segoe UI")
        f2.setPointSize(10)
        p.setFont(f2)
        p.setPen(QColor(t["muted"]))
        p.drawText(QRectF(40, cy + 16, w - 80, 28), Qt.AlignHCenter | Qt.AlignVCenter, lines[0])
        p.drawText(QRectF(40, cy + 44, w - 80, 48), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, lines[1])

    # ---- crop interaction -------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self._can_interact():
            return
        info = self._layout_info()
        if not info or info["kind"] != "view":
            return
        pos = event.position()
        win = self._win
        geom = win.geom
        crop_scr = info["crop"]
        origin = core.normalize_crop(win.settings.crop, geom.view_w, geom.view_h)
        handle = self._handle_at(pos, crop_scr)
        if handle:
            self._drag = {"mode": "resize", "handle": handle, "origin": origin,
                          "sx": info["sx"], "sy": info["sy"], "frame": QRectF(info["frame"])}
            self.setCursor(Qt.SizeFDiagCursor if handle in ("nw", "se") else Qt.SizeBDiagCursor)
        elif crop_scr.contains(pos):
            self._drag = {"mode": "move", "origin": origin, "press": QPointF(pos),
                          "sx": info["sx"], "sy": info["sy"], "frame": QRectF(info["frame"])}
            self.setCursor(Qt.SizeAllCursor)
        if self._drag:
            event.accept()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._drag is not None:
            d = self._drag
            win = self._win
            geom = win.geom
            if geom is None:
                return
            frame = d["frame"]
            sx = max(d["sx"], 1e-6)
            sy = max(d["sy"], 1e-6)
            vw, vh = geom.view_w, geom.view_h
            if d["mode"] == "move":
                dx = (pos.x() - d["press"].x()) / sx
                dy = (pos.y() - d["press"].y()) / sy
                rect = core.move_crop(d["origin"], dx, dy, vw, vh)
            else:
                px = (pos.x() - frame.x()) / sx
                py = (pos.y() - frame.y()) / sy
                ratio = win.settings.ratio if win.settings.crop_mode == "crop" else None
                rect = core.resize_crop(d["origin"], d["handle"], px, py, ratio, vw, vh)
            norm = core.normalize_crop(rect, vw, vh)
            win.on_canvas_crop(norm, dragging=True)
            event.accept()
            return
        # hover cursor
        if not self._can_interact():
            self.unsetCursor()
            return
        info = self._layout_info()
        if not info or info["kind"] != "view":
            self.unsetCursor()
            return
        handle = self._handle_at(pos, info["crop"])
        key = handle or ("move" if info["crop"].contains(pos) else None)
        if key == self._hover_key:
            return
        self._hover_key = key
        if handle in ("nw", "se"):
            self.setCursor(Qt.SizeFDiagCursor)
        elif handle in ("ne", "sw"):
            self.setCursor(Qt.SizeBDiagCursor)
        elif key == "move":
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.unsetCursor()

    def mouseReleaseEvent(self, event):
        if self._drag is not None and event.button() == Qt.LeftButton:
            self._drag = None
            self._hover_key = None
            self.unsetCursor()
            self._win.on_canvas_crop(None, dragging=False)
            event.accept()

    def leaveEvent(self, event):
        if self._drag is None:
            self._hover_key = None
            self.unsetCursor()


# ---------------------------------------------------------------------------
# Timeline / trim bar with in & out handles and a playhead
# ---------------------------------------------------------------------------
class TimelineBar(QWidget):
    seek = Signal(float)
    trimChanged = Signal(float, float, bool, str)   # start, end, final, which ("in"|"out")

    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self.setFixedHeight(40)
        self.setMinimumWidth(240)
        self.setMouseTracking(True)
        self.duration = 0.0
        self.start = 0.0
        self.end = 0.0
        self.position = 0.0
        self._drag = None

    def set_state(self, duration: float, start: float, end: float, position: float) -> None:
        self.duration = max(0.0, float(duration or 0.0))
        self.start = core.clamp(float(start), 0.0, self.duration) if self.duration else 0.0
        self.end = core.clamp(float(end), 0.0, self.duration) if self.duration else 0.0
        self.position = core.clamp(float(position), 0.0, self.duration) if self.duration else 0.0
        self.update()

    def set_position(self, position: float) -> None:
        if self.duration > 0:
            self.position = core.clamp(float(position), 0.0, self.duration)
        else:
            self.position = 0.0
        self.update()

    # x <-> time mapping
    def _x0(self) -> float:
        return 14.0

    def _x1(self) -> float:
        return self.width() - 14.0

    def _x(self, t: float) -> float:
        if self.duration <= 0:
            return self._x0()
        return self._x0() + (self._x1() - self._x0()) * core.clamp(t / self.duration, 0.0, 1.0)

    def _t(self, x: float) -> float:
        span = max(1.0, self._x1() - self._x0())
        return core.clamp((x - self._x0()) / span, 0.0, 1.0) * self.duration

    def _hit(self, x: float) -> str | None:
        if self.duration <= 0:
            return None
        if abs(x - self._x(self.start)) <= 9:
            return "in"
        if abs(x - self._x(self.end)) <= 9:
            return "out"
        return None

    def paintEvent(self, event):
        t = THEMES[self._win.theme_name]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cy = self.height() / 2.0
        x0, x1 = self._x0(), self._x1()
        enabled = self.duration > 0
        # track
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["trough"]))
        p.drawRoundedRect(QRectF(x0, cy - 3.5, max(4.0, x1 - x0), 7), 3.5, 3.5)
        if not enabled:
            p.end()
            return
        sx, ex = self._x(self.start), self._x(self.end)
        # selected region
        if ex - sx > 1.5:
            p.setBrush(QColor(t["accent"]))
            p.drawRoundedRect(QRectF(sx, cy - 3.5, ex - sx, 7), 3.5, 3.5)
        # playhead
        px = self._x(self.position)
        pen = QPen(QColor(t["text"]), 2)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(px, cy - 14), QPointF(px, cy + 14))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["text"]))
        p.drawEllipse(QPointF(px, cy - 14), 3.6, 3.6)
        # handles
        for hx in (sx, ex):
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            p.setBrush(QColor(t["accent"]))
            p.drawRoundedRect(QRectF(hx - 5, cy - 12, 10, 24), 5, 5)
            p.setPen(QPen(QColor("#ffffff"), 1.8))
            p.drawLine(QPointF(hx, cy - 4.5), QPointF(hx, cy + 4.5))
        p.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or self.duration <= 0 or self._win._exporting:
            return
        x = event.position().x()
        hit = self._hit(x)
        if hit in ("in", "out"):
            self._drag = hit
            self.setCursor(Qt.SizeHorCursor)
            self.seek.emit(self.start if hit == "in" else min(self.end, self.duration - 0.02))
        else:
            self._drag = "scrub"
            tt = self._t(x)
            self.position = tt
            self.update()
            self.seek.emit(tt)
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is None or self.duration <= 0:
            return
        x = event.position().x()
        if self._drag == "scrub":
            tt = self._t(x)
            self.position = tt
            self.update()
            self.seek.emit(tt)
        elif self._drag == "in":
            new_start = core.clamp(round(self._t(x), 2), 0.0, max(0.0, self.end - 0.05))
            if new_start != self.start:
                self.start = new_start
                self.update()
                self.trimChanged.emit(self.start, self.end, False, "in")
                self.seek.emit(new_start)
        else:  # out
            new_end = core.clamp(round(self._t(x), 2), min(self.duration, self.start + 0.05), self.duration)
            if new_end != self.end:
                self.end = new_end
                self.update()
                self.trimChanged.emit(self.start, self.end, False, "out")
                self.seek.emit(min(new_end, self.duration - 0.02))
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._drag in ("in", "out"):
            which = self._drag
            self._drag = None
            self.unsetCursor()
            self.trimChanged.emit(self.start, self.end, True, which)
            event.accept()
        elif self._drag == "scrub":
            self._drag = None
            event.accept()

    def leaveEvent(self, event):
        if self._drag is None:
            self.unsetCursor()


# ---------------------------------------------------------------------------
# Export worker thread
# ---------------------------------------------------------------------------
class ExportThread(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, info, settings, out_path, plan, parent=None):
        super().__init__(parent)
        self.info = info
        self.settings = settings
        self.out_path = out_path
        self.plan = plan
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self):
        try:
            result = core.export_video(
                self.info, self.settings, self.out_path, plan=self.plan,
                progress=lambda f, ph: self.progress.emit(float(f), str(ph)),
                cancel=self._cancel,
            )
            self.done.emit(result)
        except core.ExportCancelled:
            self.cancelled.emit()
        except Exception as exc:  # surfaced in the export bar + a message box
            self.failed.emit(str(exc))


# ---------------------------------------------------------------------------
# Title bar
# ---------------------------------------------------------------------------
class TitleBar(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self._drag = None
        self._file_text = "No video loaded"
        self._icon_pix = None
        self.setFixedHeight(54)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 10, 0)
        lay.setSpacing(8)

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(26, 26)
        icon_path = core.resource_path("assets/snapcut.png")
        if icon_path.is_file():
            pix = QPixmap(str(icon_path))
            if not pix.isNull():
                self._icon_pix = pix.scaled(24, 24, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.icon_lbl.setPixmap(self._icon_pix)
        lay.addWidget(self.icon_lbl)

        self.title_lbl = QLabel("SnapCut")
        self.title_lbl.setStyleSheet("font-size: 12.5pt; font-weight: 700; background: transparent;")
        lay.addWidget(self.title_lbl)

        self.file_lbl = QLabel("No video loaded")
        self.file_lbl.setProperty("muted", True)
        self.file_lbl.setMinimumWidth(40)
        self.file_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.file_lbl, 1)

        self.open_btn = QPushButton("Open video")
        self.open_btn.setProperty("chip", True)
        self.open_btn.setCursor(Qt.PointingHandCursor)
        self.open_btn.setFocusPolicy(Qt.NoFocus)
        self.open_btn.setToolTip("Open a video file (Ctrl+O) — or just drag & drop one onto the window")
        self.open_btn.clicked.connect(self._win.open_dialog)
        lay.addWidget(self.open_btn)

        self.theme_btn = ThemeButton(window)
        self.theme_btn.clicked.connect(self._win.toggle_theme)
        lay.addWidget(self.theme_btn)

        self.min_btn = CaptionButton("min", window)
        self.min_btn.clicked.connect(window.showMinimized)
        self.max_btn = CaptionButton("max", window)
        self.max_btn.clicked.connect(window.toggle_maximize)
        self.close_btn = CaptionButton("close", window)
        self.close_btn.clicked.connect(window.close)
        lay.addSpacing(4)
        lay.addWidget(self.min_btn)
        lay.addWidget(self.max_btn)
        lay.addWidget(self.close_btn)

    def set_file_name(self, text: str) -> None:
        self._file_text = text or "No video loaded"
        self._elide()

    def refresh_theme(self) -> None:
        self.theme_btn.setToolTip("Switch to dark theme" if self._win.theme_name == "light" else "Switch to light theme")
        self.theme_btn.update()
        self.update()

    def _elide(self) -> None:
        w = self.file_lbl.width()
        if w > 10:
            self.file_lbl.setText(self.file_lbl.fontMetrics().elidedText(self._file_text, Qt.ElideMiddle, max(20, w - 4)))
        else:
            self.file_lbl.setText(self._file_text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def paintEvent(self, event):
        t = THEMES[self._win.theme_name]
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(t["panel"]))
        p.setPen(QPen(QColor(t["line"]), 1))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()

    # drag to move, double-click to maximize
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self._win._maximized:
                return
            self._drag = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            self._win.move(event.globalPosition().toPoint() - self._drag)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag = None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._win.toggle_maximize()
            event.accept()


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, initial_path: str | None = None):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setMinimumSize(1140, 720)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        # ---- state --------------------------------------------------------
        data = load_settings_data()
        self.theme_name = data.get("theme") if data.get("theme") in THEMES else "light"
        self._last_export_dir = data.get("export_dir") if isinstance(data.get("export_dir"), str) else ""
        self.settings = EditSettings()
        if data.get("format") in core.FORMATS:
            self.settings.fmt = data["format"]
        self.info: core.MediaInfo | None = None
        self.geom: core.Geometry | None = None
        self.plan: core.ExportPlan | None = None
        self.plan_error: str | None = None
        self._updating = False
        self._exporting = False
        self._export_thread: ExportThread | None = None
        self._last_export_path = ""
        self._pos_ms = 0
        self._export_phase = ""
        self._maximized = False
        self._resize_drag = None
        self._custom_ratio = (2, 1)

        # preview state
        self._raw: np.ndarray | None = None
        self._view_img: QImage | None = None
        self._preview_error: str | None = None
        self._awaiting_first_frame = False

        # ---- icon ---------------------------------------------------------
        ico = core.resource_path("assets/snapcut.ico")
        if ico.is_file():
            self.setWindowIcon(QIcon(str(ico)))

        self._build_ui()
        self._init_player()
        self._init_shortcuts()
        self._apply_theme()
        self._sync_sidebar_from_settings()
        self._refresh_all()

        # ---- window geometry ----------------------------------------------
        self._outer_layout.setContentsMargins(5, 5, 5, 5)  # resize border while normal
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(1420, avail.width() - 40)
            h = min(920, avail.height() - 40)
            self.resize(max(1140, w), max(720, h))
            self.move(avail.x() + (avail.width() - self.width()) // 2,
                      avail.y() + (avail.height() - self.height()) // 2)
        else:
            self.resize(1400, 900)

        self._startup_path = initial_path

    # ------------------------------------------------------------------ utils
    def _tokens(self) -> dict:
        return THEMES[self.theme_name]

    def _combo(self, items: list[tuple[str, object]] | None = None, tip: str = "") -> SoftCombo:
        c = SoftCombo(self._tokens)
        if items:
            for label, value in items:
                c.addItem(label, value)
        if tip:
            c.setToolTip(tip)
        c.setFocusPolicy(Qt.StrongFocus)
        return c

    def _chip(self, text: str, tip: str = "", checkable: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setProperty("chip", True)
        b.setCheckable(checkable)
        b.setFocusPolicy(Qt.NoFocus)
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        return b

    def _slider(self, lo: int, hi: int, value: int, step: int = 1) -> QSlider:
        s = QSlider(Qt.Horizontal)
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setPageStep(max(step, (hi - lo) // 10))
        s.setValue(value)
        s.setFocusPolicy(Qt.NoFocus)
        s.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        return s

    def _row(self, label: str, *widgets, label_w: int = 76, spacing: int = 8) -> QWidget:
        w = QWidget()
        w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(spacing)
        if label is not None:
            lbl = QLabel(label)
            lbl.setFixedWidth(label_w)
            lay.addWidget(lbl)
        for wd in widgets:
            lay.addWidget(wd)
        return w

    def _vlabel(self, text: str, width: int = 46) -> QLabel:
        lbl = QLabel(text)
        lbl.setFixedWidth(width)
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return lbl

    def _section(self, layout: QVBoxLayout, title: str) -> QVBoxLayout:
        lbl = QLabel(title)
        lbl.setProperty("section", True)
        layout.addWidget(lbl)
        card = QFrame()
        card.setProperty("card", True)
        inner = QVBoxLayout(card)
        inner.setContentsMargins(12, 12, 12, 12)
        inner.setSpacing(8)
        layout.addWidget(card)
        return inner

    def _hint(self, text: str = "") -> QLabel:
        lbl = QLabel(text)
        lbl.setProperty("hint", True)
        lbl.setWordWrap(True)
        lbl.setVisible(bool(text))
        return lbl

    # ------------------------------------------------------------- build UI
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        self._outer_layout = QHBoxLayout(central)
        self._outer_layout.setContentsMargins(5, 5, 5, 5)
        self._outer_layout.setSpacing(0)

        frame = QWidget()
        frame.setObjectName("appFrame")
        self._outer_layout.addWidget(frame)
        root = QVBoxLayout(frame)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.titlebar = TitleBar(self)
        root.addWidget(self.titlebar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)

        # ---- sidebar ------------------------------------------------------
        self.sidebar_scroll = QScrollArea()
        self.sidebar_scroll.setObjectName("sidebarScroll")
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sidebar_scroll.setFixedWidth(SIDEBAR_W)
        self.sidebar_scroll.setFrameShape(QFrame.NoFrame)
        self.sidebar_scroll.setFocusPolicy(Qt.NoFocus)
        inner = QWidget()
        inner.setObjectName("sidebarInner")
        self.sidebar_inner = inner
        side = QVBoxLayout(inner)
        side.setContentsMargins(14, 12, 14, 16)
        side.setSpacing(12)
        self.sidebar_scroll.setWidget(inner)
        body.addWidget(self.sidebar_scroll)
        self._build_sidebar(side)
        side.addStretch(1)

        # ---- center pane --------------------------------------------------
        center = QWidget()
        center.setObjectName("centerPane")
        cl = QVBoxLayout(center)
        cl.setContentsMargins(16, 12, 16, 10)
        cl.setSpacing(6)
        body.addWidget(center, 1)

        self.canvas = PreviewCanvas(self)
        self.canvas.setFocusPolicy(Qt.ClickFocus)
        cl.addWidget(self.canvas, 1)

        self.timeline = TimelineBar(self)
        self.timeline.seek.connect(self._on_timeline_seek)
        self.timeline.trimChanged.connect(self._on_timeline_trim)
        cl.addWidget(self.timeline)

        # playback row
        prow = QHBoxLayout()
        prow.setSpacing(10)
        self.play_btn = QPushButton("Play")
        self.play_btn.setProperty("accent", True)
        self.play_btn.setMinimumWidth(96)
        self.play_btn.setFocusPolicy(Qt.NoFocus)
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.clicked.connect(self.toggle_play)
        self.time_lbl = QLabel("0:00.00 / 0:00.00")
        self.time_lbl.setStyleSheet("font-weight: 600;")
        self.loop_check = SoftCheckBox("Loop trimmed clip")
        self.loop_check.setChecked(True)
        self.loop_check.setFocusPolicy(Qt.NoFocus)
        self.loop_check.setToolTip("Loop playback inside the trimmed range while previewing")
        prow.addWidget(self.play_btn)
        prow.addWidget(self.time_lbl)
        prow.addSpacing(6)
        prow.addWidget(self.loop_check)
        prow.addStretch(1)
        self.preview_note = QLabel("Preview audio follows the Audio settings (volume, mute)")
        self.preview_note.setProperty("muted", True)
        prow.addWidget(self.preview_note)
        cl.addLayout(prow)

        # trim row
        trow = QHBoxLayout()
        trow.setSpacing(6)
        self.start_spin = QDoubleSpinBox()
        self.start_spin.setDecimals(2)
        self.start_spin.setSuffix(" s")
        self.start_spin.setStepType(QAbstractSpinBox.AdaptiveDecimalStepType)
        self.start_spin.setSingleStep(0.1)
        self.start_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.start_spin.setKeyboardTracking(False)
        self.start_spin.setRange(0.0, 1e9)
        self.start_spin.setFixedWidth(92)
        self.start_spin.setToolTip("Trim start (seconds) — type or use the mouse wheel")
        self.start_spin.valueChanged.connect(self._on_start_spin)
        self.btn_set_in = self._chip("Set In", "Set the trim start to the current playhead position")
        self.btn_set_in.clicked.connect(self._set_in_from_playhead)
        self.end_spin = QDoubleSpinBox()
        self.end_spin.setDecimals(2)
        self.end_spin.setSuffix(" s")
        self.end_spin.setSingleStep(0.1)
        self.end_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.end_spin.setKeyboardTracking(False)
        self.end_spin.setRange(0.0, 1e9)
        self.end_spin.setFixedWidth(92)
        self.end_spin.setToolTip("Trim end (seconds) — type or use the mouse wheel")
        self.end_spin.valueChanged.connect(self._on_end_spin)
        self.btn_set_out = self._chip("Set Out", "Set the trim end to the current playhead position")
        self.btn_set_out.clicked.connect(self._set_out_from_playhead)
        in_lbl = QLabel("In")
        in_lbl.setProperty("muted", True)
        out_lbl = QLabel("Out")
        out_lbl.setProperty("muted", True)
        arrow_lbl = QLabel("→")
        arrow_lbl.setProperty("muted", True)
        self.out_dur_lbl = QLabel("Output —")
        self.out_dur_lbl.setProperty("muted", True)
        trow.addWidget(in_lbl)
        trow.addWidget(self.start_spin)
        trow.addWidget(self.btn_set_in)
        trow.addSpacing(6)
        trow.addWidget(arrow_lbl)
        trow.addSpacing(6)
        trow.addWidget(out_lbl)
        trow.addWidget(self.end_spin)
        trow.addWidget(self.btn_set_out)
        trow.addStretch(1)
        trow.addWidget(self.out_dur_lbl)
        cl.addLayout(trow)

        # ---- bottom export bar --------------------------------------------
        self.bar = ExportBar(self)
        self.bar.exportClicked.connect(self.export_dialog)
        self.bar.cancelClicked.connect(self._cancel_export)
        self.bar.openFolderClicked.connect(self._open_export_folder)
        root.addWidget(self.bar)

    def _build_sidebar(self, side: QVBoxLayout) -> None:
        # ================= SPEED =================
        c = self._section(side, "SPEED")
        self.speed_slider = self._slider(25, 400, 100, 5)
        self.speed_val = self._vlabel("1.00×", 54)
        self.speed_slider.valueChanged.connect(self._on_speed_slider)
        c.addWidget(self._row("Speed", self.speed_slider, self.speed_val))
        chips = QHBoxLayout()
        chips.setSpacing(6)
        chips.addWidget(QLabel(""))
        for pct in (50, 100, 150, 200, 400):
            label = f"{pct / 100:g}×"
            b = self._chip(label, f"Set playback speed to {label}")
            b.clicked.connect(lambda _c=False, p=pct: self.speed_slider.setValue(p))
            chips.addWidget(b)
        chips.addStretch(1)
        c.addLayout(chips)

        # ================= ROTATE & FLIP =================
        c = self._section(side, "ROTATE & FLIP")
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_rot_l = QPushButton("Rotate L")
        self.btn_rot_r = QPushButton("Rotate R")
        self.btn_flip_h = QPushButton("Flip H")
        self.btn_flip_v = QPushButton("Flip V")
        for b in (self.btn_rot_l, self.btn_rot_r, self.btn_flip_h, self.btn_flip_v):
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            row.addWidget(b)
        self.btn_rot_l.setToolTip("Rotate 90° counter-clockwise")
        self.btn_rot_r.setToolTip("Rotate 90° clockwise")
        self.btn_flip_h.setToolTip("Mirror horizontally")
        self.btn_flip_v.setToolTip("Mirror vertically")
        self.btn_rot_l.clicked.connect(lambda: self.rotate_view(False))
        self.btn_rot_r.clicked.connect(lambda: self.rotate_view(True))
        self.btn_flip_h.clicked.connect(lambda: self.flip_view(True))
        self.btn_flip_v.clicked.connect(lambda: self.flip_view(False))
        c.addLayout(row)

        # ================= ASPECT & CROP =================
        c = self._section(side, "ASPECT & CROP")
        self.ratio_combo = self._combo(
            [(core.RATIO_PRESETS[k][2], k) for k in core.RATIO_PRESETS] + [("Custom…", "custom")],
            "Output aspect ratio. Original = free crop.",
        )
        self.ratio_combo.currentIndexChanged.connect(self._on_ratio_combo)
        c.addWidget(self._row("Aspect", self.ratio_combo))
        self.ratio_custom_row = QWidget()
        rc = QHBoxLayout(self.ratio_custom_row)
        rc.setContentsMargins(0, 0, 0, 0)
        rc.setSpacing(6)
        self.ratio_w_spin = QSpinBox()
        self.ratio_h_spin = QSpinBox()
        for sp in (self.ratio_w_spin, self.ratio_h_spin):
            sp.setRange(1, 100)
            sp.setButtonSymbols(QAbstractSpinBox.NoButtons)
            sp.setFixedWidth(64)
            sp.setAlignment(Qt.AlignCenter)
        self.ratio_w_spin.setValue(2)
        self.ratio_h_spin.setValue(1)
        self.ratio_w_spin.valueChanged.connect(self._on_custom_ratio)
        self.ratio_h_spin.valueChanged.connect(self._on_custom_ratio)
        rc.addWidget(self.ratio_w_spin)
        colon = QLabel(":")
        colon.setAlignment(Qt.AlignCenter)
        rc.addWidget(colon)
        rc.addWidget(self.ratio_h_spin)
        rc.addWidget(QLabel("W : H"))
        rc.addStretch(1)
        self.ratio_custom_row.setVisible(False)
        c.addWidget(self._row("", self.ratio_custom_row))
        self.crop_seg = SegmentedControl([("crop", "Crop (fill)"), ("pad", "Fit (pad)")])
        self.crop_seg.changed.connect(self._on_crop_mode)
        c.addWidget(self._row("Mode", self.crop_seg))
        self.crop_info = QLabel("")
        self.crop_info.setProperty("muted", True)
        self.crop_reset_btn = self._chip("Reset crop", "Reset the crop box")
        self.crop_reset_btn.clicked.connect(self._reset_crop)
        c.addWidget(self._row("Box", self.crop_info, self.crop_reset_btn))
        self.crop_hint = self._hint("")
        c.addWidget(self.crop_hint)

        # ================= LOOK =================
        c = self._section(side, "LOOK")
        self.bw_combo = self._combo([(core.BW_LABELS[k], k) for k in core.BW_MODES],
                                    "Black & white / monochrome look")
        self.bw_combo.currentIndexChanged.connect(self._on_bw_combo)
        c.addWidget(self._row("Black & white", self.bw_combo))
        self.bright_slider = self._slider(core.BRIGHTNESS_MIN, core.BRIGHTNESS_MAX, 0, 1)
        self.bright_val = self._vlabel("0", 46)
        self.bright_slider.valueChanged.connect(self._on_bright_slider)
        c.addWidget(self._row("Brightness", self.bright_slider, self.bright_val))
        self.contrast_slider = self._slider(core.CONTRAST_MIN, core.CONTRAST_MAX, 100, 1)
        self.contrast_val = self._vlabel("100%", 46)
        self.contrast_slider.valueChanged.connect(self._on_contrast_slider)
        c.addWidget(self._row("Contrast", self.contrast_slider, self.contrast_val))
        look_reset_row = QHBoxLayout()
        look_reset_row.addStretch(1)
        self.look_reset_btn = self._chip("Reset look", "Reset black & white, brightness and contrast")
        self.look_reset_btn.clicked.connect(self._reset_look)
        look_reset_row.addWidget(self.look_reset_btn)
        c.addLayout(look_reset_row)

        # ================= TEXT OVERLAY =================
        c = self._section(side, "TEXT OVERLAY")
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText("Caption drawn on the video (optional)")
        self.text_edit.setClearButtonEnabled(True)
        self.text_edit.textChanged.connect(self._on_text_changed)
        c.addWidget(self.text_edit)
        tbox = QHBoxLayout()
        tbox.setSpacing(12)
        self.pos_grid = PositionGrid()
        self.pos_grid.changed.connect(self._on_text_pos)
        tbox.addWidget(self.pos_grid, 0, Qt.AlignTop)
        tv = QVBoxLayout()
        tv.setSpacing(6)
        self.color_btn = QPushButton("")
        self.color_btn.setFixedHeight(26)
        self.color_btn.setMinimumWidth(58)
        self.color_btn.setCursor(Qt.PointingHandCursor)
        self.color_btn.setFocusPolicy(Qt.NoFocus)
        self.color_btn.setToolTip("Text colour")
        self.color_btn.clicked.connect(self._pick_text_color)
        self.text_size_slider = self._slider(2, 20, 6, 1)
        self.text_size_val = self._vlabel("6%", 38)
        self.text_size_slider.valueChanged.connect(self._on_text_size)
        tv.addWidget(self._row("Colour", self.color_btn))
        tv.addWidget(self._row("Size", self.text_size_slider, self.text_size_val))
        tv.addStretch(1)
        tbox.addLayout(tv, 1)
        c.addLayout(tbox)
        thint = self._hint("Position picks the anchor in the 3×3 grid. Bold outlined text scales with the output height.")
        c.addWidget(thint)

        # ================= AUDIO =================
        c = self._section(side, "AUDIO")
        self.audio_seg = SegmentedControl([("keep", "Keep audio"), ("mute", "Remove audio")])
        self.audio_seg.changed.connect(self._on_audio_mode)
        c.addWidget(self.audio_seg)
        self.vol_slider = self._slider(0, core.VOLUME_MAX, 100, 5)
        self.vol_val = self._vlabel("100%", 46)
        self.vol_slider.valueChanged.connect(self._on_volume_slider)
        self.vol_row = self._row("Volume", self.vol_slider, self.vol_val)
        c.addWidget(self.vol_row)
        self.norm_check = SoftCheckBox("Normalize loudness (about −16 LUFS)")
        self.norm_check.setFocusPolicy(Qt.NoFocus)
        self.norm_check.toggled.connect(self._on_normalize)
        c.addWidget(self.norm_check)
        self.no_audio_lbl = self._hint("This file has no audio track — the export will be silent.")
        c.addWidget(self.no_audio_lbl)

        # ================= OUTPUT =================
        c = self._section(side, "OUTPUT")
        self.format_combo = self._combo([(f.label, k) for k, f in core.FORMATS.items()],
                                        "Output format")
        self.format_combo.currentIndexChanged.connect(self._on_format_combo)
        c.addWidget(self._row("Format", self.format_combo))

        self.res_combo = self._combo([(lbl, ("source" if val is None else ("custom" if val == -1 else str(val))))
                                      for lbl, val in core.RESOLUTION_CHOICES],
                                     "Maximum output resolution (caps the short side; never upscales)")
        self.res_combo.currentIndexChanged.connect(self._on_res_combo)
        c.addWidget(self._row("Resolution", self.res_combo))
        self.res_custom_spin = QSpinBox()
        self.res_custom_spin.setRange(144, 4320)
        self.res_custom_spin.setSingleStep(2)
        self.res_custom_spin.setValue(720)
        self.res_custom_spin.setSuffix(" px")
        self.res_custom_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.res_custom_spin.setFixedWidth(104)
        self.res_custom_spin.setToolTip("Custom short-side cap in pixels")
        self.res_custom_spin.valueChanged.connect(self._on_res_custom)
        self.res_custom_row = self._row("", self.res_custom_spin, QLabel("max short side"), spacing=6)
        self.res_custom_row.setVisible(False)
        c.addWidget(self.res_custom_row)

        # quality (no target, video formats)
        self.quality_row = QWidget()
        ql = QHBoxLayout(self.quality_row)
        ql.setContentsMargins(0, 0, 0, 0)
        ql.setSpacing(8)
        qlab = QLabel("Quality")
        qlab.setFixedWidth(76)
        self.quality_slider = self._slider(core.QUALITY_MIN, core.QUALITY_MAX, 20, 1)
        self.quality_slider.setToolTip("Higher quality = larger file. Lower is better.")
        self.quality_slider.valueChanged.connect(self._on_quality_slider)
        self.quality_val = self._vlabel("20", 46)
        ql.addWidget(qlab)
        ql.addWidget(self.quality_slider)
        ql.addWidget(self.quality_val)
        c.addWidget(self.quality_row)

        # GIF frame rate
        self.gif_row = QWidget()
        gl = QHBoxLayout(self.gif_row)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(8)
        glab = QLabel("GIF rate")
        glab.setFixedWidth(76)
        self.gif_fps_combo = self._combo([(f"{n} fps", n) for n in core.GIF_FPS_CHOICES])
        self.gif_fps_combo.currentIndexChanged.connect(self._on_gif_fps)
        gl.addWidget(glab)
        gl.addWidget(self.gif_fps_combo)
        self.gif_row.setVisible(False)
        c.addWidget(self.gif_row)

        hline = QFrame()
        hline.setProperty("hline", True)
        c.addWidget(hline)

        self.target_check = SoftCheckBox("Fit under file size")
        self.target_check.setFocusPolicy(Qt.NoFocus)
        self.target_check.toggled.connect(self._on_target_toggled)
        c.addWidget(self.target_check)

        self.target_spin = QDoubleSpinBox()
        self.target_spin.setDecimals(2)
        self.target_spin.setRange(0.01, 99999.99)
        self.target_spin.setSingleStep(0.5)
        self.target_spin.setValue(8.0)
        self.target_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.target_spin.setKeyboardTracking(False)
        self.target_spin.setFixedWidth(104)
        self.target_spin.valueChanged.connect(self._on_target_value)
        self.unit_combo = SoftCombo(self._tokens)
        self.unit_combo.addItem("MB", "MB")
        self.unit_combo.addItem("KB", "KB")
        self.unit_combo.setFixedWidth(78)
        self.unit_combo.currentIndexChanged.connect(self._on_target_unit)
        self.target_row = QWidget()
        tr = QHBoxLayout(self.target_row)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(8)
        tlab = QLabel("Max size")
        tlab.setFixedWidth(76)
        tr.addWidget(tlab)
        tr.addWidget(self.target_spin)
        tr.addWidget(self.unit_combo)
        tr.addStretch(1)
        c.addWidget(self.target_row)

        self.strategy_combo = self._combo([(core.STRATEGY_LABELS[k], k) for k in core.STRATEGIES])
        self.strategy_combo.currentIndexChanged.connect(self._on_strategy)
        self.strategy_row = self._row("Strategy", self.strategy_combo)
        c.addWidget(self.strategy_row)
        self.target_hint = self._hint("")
        c.addWidget(self.target_hint)

    # ------------------------------------------------------------- player
    def _init_player(self) -> None:
        self.player = QMediaPlayer(self)
        self.audio_out = QAudioOutput(self)
        self.audio_out.setVolume(1.0)
        self.player.setAudioOutput(self.audio_out)
        self.video_sink = QVideoSink(self)
        self.player.setVideoSink(self.video_sink)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame)
        self.player.positionChanged.connect(self._on_player_position)
        self.player.playbackStateChanged.connect(self._on_playback_state)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(self._on_player_error)

    def _init_shortcuts(self) -> None:
        self._shortcuts = []
        for seq, slot in (("Ctrl+O", self.open_dialog), ("Ctrl+E", self.export_dialog)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(slot)
            self._shortcuts.append(sc)

    # ------------------------------------------------------------- theme
    def _apply_theme(self) -> None:
        t = self._tokens()
        # Application-wide so combo popups, tooltips and message boxes follow the theme too.
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(app_qss(t))
        self.bar.apply_theme(t)
        self.titlebar.refresh_theme()
        self._refresh_color_swatch()
        for cb in (self.ratio_combo, self.format_combo, self.res_combo, self.gif_fps_combo,
                   self.strategy_combo, self.bw_combo, self.unit_combo):
            cb.update()
        self.canvas.update()
        self.timeline.update()

    def toggle_theme(self) -> None:
        self.theme_name = "dark" if self.theme_name == "light" else "light"
        self._apply_theme()
        self._save_settings()

    def _refresh_color_swatch(self) -> None:
        t = self._tokens()
        col = self.settings.text_color
        self.color_btn.setStyleSheet(
            f"QPushButton {{ background: {col}; border: 2px solid {t['line']}; border-radius: 10px; min-height: 18px; padding: 0; }}"
            f"QPushButton:hover {{ border-color: {t['accent']}; }}"
        )

    # ------------------------------------------------------------- settings
    def _save_settings(self) -> None:
        save_settings_data({
            "theme": self.theme_name,
            "export_dir": self._last_export_dir,
            "format": self.settings.fmt,
        })

    # ------------------------------------------------------------- preview frames
    def _on_video_frame(self, frame) -> None:
        try:
            if frame is None or not frame.isValid():
                return
            img = frame.toImage()
            if img.isNull():
                return
            deg = 0
            try:
                name = str(frame.rotation())
                if "270" in name:
                    deg = 270
                elif "180" in name:
                    deg = 180
                elif "90" in name:
                    deg = 90
            except Exception:
                deg = 0
            if deg:
                img = img.transformed(QTransform().rotate(deg), Qt.FastTransformation)
            mw, mh = img.width(), img.height()
            if max(mw, mh) > PREVIEW_MAX:
                sc = PREVIEW_MAX / float(max(mw, mh))
                img = img.scaled(max(2, int(round(mw * sc))), max(2, int(round(mh * sc))),
                                 Qt.IgnoreAspectRatio, Qt.FastTransformation)
            if img.format() not in (QImage.Format_RGBA8888, QImage.Format_RGBA8888_Premultiplied):
                img = img.convertToFormat(QImage.Format_RGBA8888)
            w, h, bpl = img.width(), img.height(), img.bytesPerLine()
            ptr = img.constBits()
            arr = np.frombuffer(ptr, dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, : w * 4].reshape(h, w, 4)
            self._raw = np.ascontiguousarray(arr[:, :, :3])
            self._preview_error = None
            self._render_preview()
        except Exception:
            # Never let a preview hiccup break playback; export does not depend on it.
            pass

    @staticmethod
    def _apply_preview_color(rgb: np.ndarray, s: EditSettings) -> np.ndarray:
        """Approximate the ffmpeg colour chain (B&W look + brightness/contrast) in numpy."""
        bw = s.bw
        b, c = core.eq_params(s)
        x = np.arange(256, dtype=np.float32)
        lut = np.clip((x - 128.0) * c + 128.0 + b * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        if bw == "sepia":
            m = np.array(core.SEPIA_MATRIX, dtype=np.float32)
            f = rgb.astype(np.float32) @ m.T
            f = np.clip(f + 0.5, 0.0, 255.0).astype(np.uint8)
            return lut[f]
        if bw in ("classic", "high"):
            wts = np.array([0.299, 0.587, 0.114], dtype=np.float32)
            gray = (rgb.astype(np.float32) @ wts + 0.5).astype(np.uint8)
            g = lut[gray]
            return np.repeat(g[:, :, None], 3, axis=2)
        if abs(b) < 1e-4 and abs(c - 1.0) < 1e-4:
            return rgb
        return lut[rgb]

    def _render_preview(self) -> None:
        if self._raw is None:
            self._view_img = None
            self.canvas.update()
            return
        rgb = self._raw
        s = self.settings
        rot = int(s.rotation) % 360
        if rot:
            rgb = np.rot90(rgb, k=-(rot // 90))
            rgb = np.ascontiguousarray(rgb)
        if s.flip_h:
            rgb = rgb[:, ::-1]
        if s.flip_v:
            rgb = rgb[::-1]
        rgb = np.ascontiguousarray(rgb)
        out = self._apply_preview_color(rgb, s)
        out = np.ascontiguousarray(out, dtype=np.uint8)
        h, w = out.shape[:2]
        qimg = QImage(out.data, w, h, w * 3, QImage.Format_RGB888).copy()
        self._view_img = qimg
        self.canvas.update()

    # ------------------------------------------------------------- player events
    def _trim_seconds(self) -> tuple[float, float]:
        if self.info is None:
            return (0.0, 0.0)
        dur = self.info.duration
        s = self.settings
        start = core.clamp(float(s.trim_start or 0.0), 0.0, dur)
        end = dur if s.trim_end is None else core.clamp(float(s.trim_end), 0.0, dur)
        if end < start + 0.02:
            end = min(dur, start + 0.02)
        return (start, end)

    def _trim_ms(self) -> tuple[int, int]:
        a, b = self._trim_seconds()
        return int(a * 1000), int(b * 1000)

    def _seek_source(self, seconds: float) -> None:
        if self.info is None:
            return
        dur = self.info.duration
        ms = int(round(core.clamp(seconds, 0.0, max(0.0, dur - 0.03)) * 1000))
        if ms <= 0:
            ms = 1  # nudge off zero so a paused player decodes a frame
        try:
            if self.player.playbackState() == QMediaPlayer.PlaybackState.StoppedState:
                self.player.pause()
            self.player.setPosition(ms)
        except Exception:
            pass

    def _apply_player_audio(self) -> None:
        s = self.settings
        muted = s.audio == "mute" or self.info is None
        vol = 0.0 if muted else core.clamp(float(s.volume) / 100.0, 0.0, 1.0)
        try:
            self.audio_out.setVolume(vol)
            self.player.setPlaybackRate(core.clamp(float(s.speed or 1.0), core.SPEED_MIN, core.SPEED_MAX))
        except Exception:
            pass

    def toggle_play(self) -> None:
        if self.info is None or self._exporting:
            return
        P = QMediaPlayer.PlaybackState
        if self.player.playbackState() == P.PlayingState:
            self.player.pause()
            return
        start_ms, end_ms = self._trim_ms()
        pos = self.player.position()
        if pos < start_ms - 20 or pos >= end_ms - 40 or self.player.mediaStatus() in (
                QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
            pos = max(1, start_ms)
            self.player.setPosition(pos)
            self._pos_ms = pos
        self._apply_player_audio()
        self.player.play()

    def _handle_reached_end(self, from_status: bool = False) -> None:
        start_ms, end_ms = self._trim_ms()
        if self.loop_check.isChecked() and end_ms - start_ms > 60:
            pos = max(1, start_ms)
            try:
                self.player.setPosition(pos)
                if from_status:
                    self.player.play()
            except Exception:
                pass
        else:
            try:
                self.player.pause()
            except Exception:
                pass

    def _on_player_position(self, ms: int) -> None:
        self._pos_ms = int(ms)
        self._update_transport_display()
        if self.info is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            start_ms, end_ms = self._trim_ms()
            if end_ms - start_ms > 60 and ms >= end_ms - 12:
                self._handle_reached_end()

    def _on_playback_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("Pause" if playing else "Play")
        self.play_btn.setProperty("accent", True)
        repolish(self.play_btn)

    def _on_media_status(self, status) -> None:
        S = QMediaPlayer.MediaStatus
        if status == S.LoadedMedia:
            if self.info is not None and self._awaiting_first_frame:
                self._awaiting_first_frame = False
                try:
                    self.player.pause()
                except Exception:
                    pass
                self._seek_source(self.settings.trim_start or 0.0)
        elif status == S.EndOfMedia:
            if self.info is not None:
                self._handle_reached_end(from_status=True)
        elif status == S.InvalidMedia:
            self._preview_error = "This file's video stream could not be decoded for preview."
            self.canvas.update()

    def _on_player_error(self, error, error_string: str = "") -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._preview_error = error_string or "The preview decoder could not open this file."
        self.canvas.update()

    # ------------------------------------------------------------- transport UI
    def _update_transport_display(self) -> None:
        if self.info is None:
            self.time_lbl.setText("0:00.00 / 0:00.00")
            if hasattr(self, "timeline"):
                self.timeline.set_state(0, 0, 0, 0)
            return
        dur = self.info.duration
        pos = core.clamp(self._pos_ms / 1000.0, 0.0, dur)
        self.time_lbl.setText(f"{core.format_time(pos)} / {core.format_time(dur)}")
        start, end = self._trim_seconds()
        self.timeline.set_state(dur, start, end, pos)
        # output duration readout
        if self.plan is not None:
            spd = self.plan.speed
            suffix = f" at {spd:.2f}×" if abs(spd - 1.0) > 1e-6 else ""
            self.out_dur_lbl.setText(f"Output {self.plan.duration:.2f} s{suffix}")
        else:
            self.out_dur_lbl.setText("Output —")

    def _sync_trim_spins(self) -> None:
        self._updating = True
        try:
            if self.info is None:
                self.start_spin.setRange(0, 1)
                self.end_spin.setRange(0, 1)
                self.start_spin.setValue(0)
                self.end_spin.setValue(0)
                self.start_spin.setEnabled(False)
                self.end_spin.setEnabled(False)
            else:
                dur = round(self.info.duration, 2)
                start, end = self._trim_seconds()
                self.start_spin.setRange(0.0, max(0.0, end - 0.02))
                self.start_spin.setValue(round(start, 2))
                self.end_spin.setRange(min(dur, start + 0.02), max(dur, start + 0.02))
                self.end_spin.setValue(min(dur, round(end, 2)))
                self.start_spin.setEnabled(True)
                self.end_spin.setEnabled(True)
        finally:
            self._updating = False

    # ------------------------------------------------------------- open / load
    def open_dialog(self) -> None:
        if self._exporting:
            return
        start_dir = os.path.dirname(self.info.path) if self.info else (self._last_export_dir or "")
        path, _ = QFileDialog.getOpenFileName(self, "Open video", start_dir, VIDEO_FILTER)
        if path:
            self.open_video(path)

    def open_video(self, path: str) -> None:
        if self._exporting or not path:
            return
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            QMessageBox.warning(self, "SnapCut", f"File not found:\n{path}")
            return
        try:
            info = core.probe_media(path)
        except core.SnapCutError as exc:
            QMessageBox.warning(self, "SnapCut", str(exc))
            return
        try:
            self.player.stop()
        except Exception:
            pass
        self.info = info
        self._raw = None
        self._view_img = None
        self._pos_ms = 0
        self._preview_error = None
        self._awaiting_first_frame = True

        # per-clip edits reset; look / text / audio / output preferences survive
        s = self.settings
        s.trim_start = 0.0
        s.trim_end = None
        s.speed = 1.0
        s.rotation = 0
        s.flip_h = False
        s.flip_v = False
        vw, vh = core.view_dims(info, 0)
        if s.ratio is not None and s.crop_mode == "crop":
            s.crop = core.max_centered_rect(vw, vh, s.ratio)
        else:
            s.crop = None
        self._sync_sidebar_from_settings()
        self.titlebar.set_file_name(os.path.basename(path))
        self.player.setSource(QUrl.fromLocalFile(path))
        self._apply_player_audio()
        self._refresh_all()
        self.canvas.setFocus()
        self.canvas.update()

    # ------------------------------------------------------------- refresh pipeline
    def _refresh_all(self) -> None:
        if self.info is not None:
            try:
                self.plan = core.plan_export(self.info, self.settings)
                self.plan_error = None
            except Exception as exc:
                self.plan = None
                self.plan_error = str(exc)
            try:
                self.geom = self.plan.geom if (self.plan is not None and self.plan.geom is not None) \
                    else core.compute_geometry(self.info, self.settings)
            except Exception:
                self.geom = None
        else:
            self.plan = None
            self.plan_error = None
            self.geom = None
        self._update_dynamic_states()
        self._sync_trim_spins()
        self._update_transport_display()
        self._update_crop_info()
        self._apply_player_audio()
        if not self._exporting:
            self._update_summary()
        self.canvas.update()

    def _update_crop_info(self) -> None:
        if self.geom is None or self.info is None:
            self.crop_info.setText("No crop")
            return
        g = self.geom
        self.crop_info.setText(f"{g.crop[2]}×{g.crop[3]} → {g.out_w}×{g.out_h}")

    def _update_dynamic_states(self) -> None:
        s = self.settings
        has_info = self.info is not None
        fmt = core.FORMATS.get(s.fmt, core.FORMATS["mp4"])
        # ratio custom row
        key = self.ratio_combo.currentData()
        self.ratio_custom_row.setVisible(key == "custom")
        # crop hint
        if s.crop_mode == "pad" and s.ratio is not None:
            self.crop_hint.setText("Fit (pad): the kept frame is letterboxed into the aspect ratio — what you see is what exports. "
                                   "Switch to Crop (fill) to drag the crop box.")
        else:
            self.crop_hint.setText("Drag inside the highlighted box to move it; drag a corner to resize. "
                                   "Pick an aspect ratio to snap the box.")
        # flip buttons
        set_prop(self.btn_flip_h, "active", bool(s.flip_h))
        set_prop(self.btn_flip_v, "active", bool(s.flip_v))
        # text colour swatch
        self._refresh_color_swatch()
        # audio
        audio_ok = has_info and self.info.has_audio
        audio_fmt = fmt.kind == "audio"
        self.no_audio_lbl.setVisible(has_info and not self.info.has_audio)
        # Audio-only formats always export the audio track, so Remove audio does not apply there.
        self.audio_seg.setEnabled(has_info and not audio_fmt)
        vol_enabled = bool(audio_ok and (audio_fmt or s.audio == "keep"))
        self.vol_slider.setEnabled(vol_enabled)
        self.norm_check.setEnabled(vol_enabled)
        # output rows
        self.res_key_now = self.res_combo.currentData()
        self.res_custom_row.setVisible(self.res_key_now == "custom")
        is_gif = fmt.kind == "gif"
        self.gif_row.setVisible(is_gif)
        self.quality_row.setVisible(fmt.kind == "video" and not s.target_enabled)
        # target controls
        self.target_check.setEnabled(True)
        ctl_enabled = bool(s.target_enabled)
        self.target_spin.setEnabled(ctl_enabled)
        self.unit_combo.setEnabled(ctl_enabled)
        self.strategy_combo.setEnabled(ctl_enabled)
        self.target_row.setEnabled(ctl_enabled)
        self.strategy_row.setEnabled(ctl_enabled)
        if is_gif:
            self.gif_fps_combo.setToolTip(
                "GIF frame rate. With a size target this is the starting rate — SnapCut lowers it if needed.")
            if not s.target_enabled:
                self.target_hint.setText(
                    "Tick to fit the GIF under a maximum file size. GIF has no bitrate knob, so SnapCut uses "
                    "trial encodes to trade resolution, frame rate and palette size until the real file fits.")
            else:
                self.target_hint.setText(core.STRATEGY_HINTS_GIF.get(s.target_strategy, ""))
        else:
            self.gif_fps_combo.setToolTip("GIF frame rate")
            if not s.target_enabled:
                self.target_hint.setText("Tick to fit the export under a maximum file size. SnapCut decides whether to "
                                         "compress harder or drop resolution — and never upscales.")
            else:
                self.target_hint.setText(core.STRATEGY_HINTS.get(s.target_strategy, "") +
                                         (" With no audio track only video spends the budget." if has_info and not self.info.has_audio else ""))
        self.target_hint.setVisible(True)
        # transport buttons
        for w in (self.play_btn, self.start_spin, self.end_spin, self.btn_set_in, self.btn_set_out,
                  self.speed_slider, self.btn_rot_l, self.btn_rot_r, self.btn_flip_h, self.btn_flip_v,
                  self.crop_seg, self.ratio_combo, self.crop_reset_btn):
            w.setEnabled(has_info)

    def _build_summary(self) -> tuple[str, str, bool]:
        if self.info is None:
            return ("Open a video to get started",
                    "Trim, crop, filter and fit it under a size limit — MP4, MOV, WebM, GIF, MP3 or M4A.", False)
        if self.plan is None:
            return ("Can't export with these settings", self.plan_error or "Check the trim range.", False)
        p = self.plan
        s = self.settings
        fmt = p.fmt
        if p.kind == "video":
            title = (f"{fmt.label}  ·  {p.width}×{p.height}  ·  {core.format_time(p.duration)}  ·  "
                     f"{p.summary_value()}")
            if p.mode == "abr":
                if p.resolution_reduced and p.fit_from:
                    res_txt = f"resolution {p.fit_from[0]}×{p.fit_from[1]} → {p.width}×{p.height}"
                else:
                    res_txt = "full resolution kept"
                v_txt = f"video {p.video_kbps / 1000:.2f} Mbps"
                a_txt = f"audio {p.audio_kbps} kbps" if p.audio_kept else "no audio"
                detail = f"{core.STRATEGY_LABELS.get(p.strategy, p.strategy)} · {res_txt} · {v_txt} + {a_txt}"
            else:
                a_txt = f"audio {p.audio_kbps} kbps" if p.audio_kept else "no audio"
                detail = (f"Quality {int(s.quality)} (CRF {p.crf}) · {a_txt} · {p.fps:.0f} fps · "
                          "lower CRF = better quality · size is only an estimate")
        elif p.kind == "gif":
            title = (f"{fmt.label}  ·  {p.width}×{p.height}  ·  {core.format_time(p.duration)}  ·  "
                     f"{p.fps:g} fps  ·  {p.summary_value()}")
            if p.target_requested and p.target_bytes is not None:
                parts = []
                if p.fit_from and (p.width, p.height) != p.fit_from:
                    parts.append(f"resolution {p.fit_from[0]}×{p.fit_from[1]} → {p.width}×{p.height}")
                base_rate = float(core.clamp(int(s.gif_fps or 12), core.GIF_MIN_FPS, 30))
                if abs(p.fps - base_rate) > 1e-6:
                    parts.append(f"frame rate {base_rate:g} → {p.fps:g} fps")
                if not parts:
                    parts.append("full resolution & starting frame rate kept")
                detail = (f"{core.STRATEGY_LABELS.get(p.strategy, p.strategy)} · " + " · ".join(parts) +
                          " · palette may shrink further at export if the real file needs it")
            else:
                detail = "Palette-optimised, no audio · size varies with motion"
                if p.width >= 1280 and s.resolution is None:
                    detail += " · tip: pick 480p or 720p, or tick Fit under file size"
        else:
            title = (f"{fmt.label}  ·  {p.audio_kbps} kbps  ·  {core.format_time(p.duration)}  ·  "
                     f"{p.summary_value()}")
            spd = f" at {p.speed:.2f}×" if abs(p.speed - 1.0) > 1e-6 else ""
            detail = f"Trimmed {p.trim_len:.2f} s{spd} · volume {int(s.volume)}%"
            if s.normalize:
                detail += " · loudness normalised"
        if p.warnings:
            detail += "   ·   Note: " + p.warnings[0]
        return (title, detail, True)

    def _update_summary(self) -> None:
        title, detail, enabled = self._build_summary()
        self.bar.set_idle(title, detail, enabled)

    # ------------------------------------------------------------- sidebar sync
    def _sync_sidebar_from_settings(self) -> None:
        s = self.settings
        self._updating = True
        try:
            # speed
            self.speed_slider.setValue(int(round(core.clamp(s.speed, core.SPEED_MIN, core.SPEED_MAX) * 100)))
            self.speed_val.setText(f"{s.speed:.2f}×")
            # ratio
            ratio_key = "original"
            if s.ratio is not None:
                ratio_key = "custom"
                self._custom_ratio = (int(s.ratio[0]), int(s.ratio[1]))
                for k, (rw, rh, _lbl) in core.RATIO_PRESETS.items():
                    if (rw, rh) == tuple(s.ratio):
                        ratio_key = k
                        break
            idx = self.ratio_combo.findData(ratio_key)
            if idx >= 0:
                self.ratio_combo.setCurrentIndex(idx)
            self.ratio_w_spin.setValue(self._custom_ratio[0])
            self.ratio_h_spin.setValue(self._custom_ratio[1])
            self.crop_seg.set_value(s.crop_mode)
            # look
            idx = self.bw_combo.findData(s.bw)
            if idx >= 0:
                self.bw_combo.setCurrentIndex(idx)
            self.bright_slider.setValue(int(s.brightness))
            self.bright_val.setText(self._bright_text(int(s.brightness)))
            self.contrast_slider.setValue(int(s.contrast))
            self.contrast_val.setText(f"{int(s.contrast)}%")
            # text
            self.text_edit.setText(s.text)
            self.pos_grid.set_value(s.text_pos)
            self.text_size_slider.setValue(int(round(s.text_size)))
            self.text_size_val.setText(f"{int(round(s.text_size))}%")
            self._refresh_color_swatch()
            # audio
            self.audio_seg.set_value(s.audio)
            self.vol_slider.setValue(int(s.volume))
            self.vol_val.setText(f"{int(s.volume)}%")
            self.norm_check.setChecked(bool(s.normalize))
            # output
            idx = self.format_combo.findData(s.fmt)
            if idx >= 0:
                self.format_combo.setCurrentIndex(idx)
            if s.resolution is None:
                rkey = "source"
            elif any(v == s.resolution for _l, v in core.RESOLUTION_CHOICES if isinstance(v, int) and v > 0):
                rkey = str(int(s.resolution))
            else:
                rkey = "custom"
                self.res_custom_spin.setValue(int(s.resolution))
            idx = self.res_combo.findData(rkey)
            if idx >= 0:
                self.res_combo.setCurrentIndex(idx)
            self.quality_slider.setValue(int(s.quality))
            self.quality_val.setText(str(int(s.quality)))
            idx = self.gif_fps_combo.findData(int(s.gif_fps))
            if idx >= 0:
                self.gif_fps_combo.setCurrentIndex(idx)
            self.target_check.setChecked(bool(s.target_enabled))
            self.target_spin.setValue(float(s.target_value))
            idx = self.unit_combo.findData(s.target_unit)
            if idx >= 0:
                self.unit_combo.setCurrentIndex(idx)
            idx = self.strategy_combo.findData(s.target_strategy)
            if idx >= 0:
                self.strategy_combo.setCurrentIndex(idx)
        finally:
            self._updating = False

    @staticmethod
    def _bright_text(v: int) -> str:
        return "0" if v == 0 else f"{v:+d}"

    # ------------------------------------------------------------- control handlers
    def _on_speed_slider(self, value: int) -> None:
        if self._updating:
            return
        self.settings.speed = round(value / 100.0, 2)
        self.speed_val.setText(f"{self.settings.speed:.2f}×")
        self._apply_player_audio()
        self._refresh_all()

    def rotate_view(self, clockwise: bool) -> None:
        if self.info is None or self._exporting:
            return
        self.settings = core.rotate_settings(self.info, self.settings, clockwise)
        self._render_preview()
        self._refresh_all()

    def flip_view(self, horizontal: bool) -> None:
        if self.info is None or self._exporting:
            return
        self.settings = core.flip_settings(self.info, self.settings, horizontal)
        self._render_preview()
        self._refresh_all()

    def _on_ratio_combo(self) -> None:
        if self._updating or self.info is None:
            return
        key = self.ratio_combo.currentData()
        s = self.settings
        if key == "original":
            # Original = full frame, free crop box
            s.ratio = None
            s.crop = None
        elif key == "custom":
            s.ratio = self._custom_ratio
            self.ratio_custom_row.setVisible(True)
            if s.crop_mode == "crop":
                vw, vh = core.view_dims(self.info, int(s.rotation) % 360)
                s.crop = core.max_centered_rect(vw, vh, s.ratio)
        elif key in core.RATIO_PRESETS:
            rw, rh, _lbl = core.RATIO_PRESETS[key]
            s.ratio = (rw, rh)
            if s.crop_mode == "crop":
                vw, vh = core.view_dims(self.info, int(s.rotation) % 360)
                s.crop = core.max_centered_rect(vw, vh, s.ratio)
        self._refresh_all()

    def _on_custom_ratio(self) -> None:
        if self._updating:
            return
        self._custom_ratio = (int(self.ratio_w_spin.value()), int(self.ratio_h_spin.value()))
        if self.ratio_combo.currentData() != "custom":
            return
        self.settings.ratio = self._custom_ratio
        if self.info is not None and self.settings.crop_mode == "crop":
            vw, vh = core.view_dims(self.info, int(self.settings.rotation) % 360)
            self.settings.crop = core.max_centered_rect(vw, vh, self._custom_ratio)
        self._refresh_all()

    def _on_crop_mode(self, key: str) -> None:
        if self._updating:
            return
        s = self.settings
        s.crop_mode = key if key in core.CROP_MODES else "crop"
        if self.info is not None:
            vw, vh = core.view_dims(self.info, int(s.rotation) % 360)
            if s.crop_mode == "pad":
                # Fit (pad) shows the whole frame letterboxed into the chosen ratio by default.
                if s.ratio is not None:
                    s.crop = None
            elif s.ratio is not None:
                # Back to Crop (fill): snap the box to the largest centred rect of the ratio.
                s.crop = core.max_centered_rect(vw, vh, s.ratio)
        self._refresh_all()

    def _reset_crop(self) -> None:
        if self.info is None or self._exporting:
            return
        s = self.settings
        vw, vh = core.view_dims(self.info, int(s.rotation) % 360)
        if s.crop_mode == "crop" and s.ratio is not None:
            s.crop = core.max_centered_rect(vw, vh, s.ratio)
        else:
            s.crop = None
        self._refresh_all()

    def on_canvas_crop(self, rect: tuple[int, int, int, int] | None, dragging: bool) -> None:
        """Called by the preview canvas while dragging (rect) and on release (rect=None, dragging=False)."""
        if rect is None:
            # drag finished: make sure canonical normalisation is committed
            if self.info is not None:
                vw, vh = core.view_dims(self.info, int(self.settings.rotation) % 360)
                self.settings.crop = core.normalize_crop(self.settings.crop, vw, vh)
                self._refresh_all()
            return
        self.settings.crop = rect
        self._update_crop_plan_live()

    def _update_crop_plan_live(self) -> None:
        """Cheap live update while dragging the crop box (plan + canvas + readouts, no control churn)."""
        if self.info is None:
            return
        try:
            self.plan = core.plan_export(self.info, self.settings)
            self.plan_error = None
            self.geom = self.plan.geom if self.plan.geom is not None else core.compute_geometry(self.info, self.settings)
        except Exception:
            self.geom = core.compute_geometry(self.info, self.settings)
        self._update_crop_info()
        if not self._exporting:
            self._update_summary()
        self.canvas.update()

    def _on_bw_combo(self) -> None:
        if self._updating:
            return
        self.settings.bw = self.bw_combo.currentData()
        self._render_preview()
        self._refresh_all()

    def _on_bright_slider(self, value: int) -> None:
        if self._updating:
            return
        self.settings.brightness = int(value)
        self.bright_val.setText(self._bright_text(int(value)))
        self._render_preview()
        self._refresh_all()

    def _on_contrast_slider(self, value: int) -> None:
        if self._updating:
            return
        self.settings.contrast = int(value)
        self.contrast_val.setText(f"{int(value)}%")
        self._render_preview()
        self._refresh_all()

    def _reset_look(self) -> None:
        s = self.settings
        s.bw = "off"
        s.brightness = 0
        s.contrast = 100
        self._updating = True
        try:
            self.bw_combo.setCurrentIndex(max(0, self.bw_combo.findData("off")))
            self.bright_slider.setValue(0)
            self.bright_val.setText("0")
            self.contrast_slider.setValue(100)
            self.contrast_val.setText("100%")
        finally:
            self._updating = False
        self._render_preview()
        self._refresh_all()

    def _on_text_changed(self, text: str) -> None:
        if self._updating:
            return
        self.settings.text = text
        self._refresh_all()

    def _on_text_pos(self, pos: str) -> None:
        if self._updating:
            return
        self.settings.text_pos = pos
        self._refresh_all()

    def _on_text_size(self, value: int) -> None:
        if self._updating:
            return
        self.settings.text_size = float(value)
        self.text_size_val.setText(f"{int(value)}%")
        self._refresh_all()

    def _pick_text_color(self) -> None:
        cur = QColor(self.settings.text_color)
        col = QColorDialog.getColor(cur, self, "Text colour")
        if col.isValid():
            self.settings.text_color = col.name()
            self._refresh_color_swatch()
            self._refresh_all()

    def _on_audio_mode(self, key: str) -> None:
        if self._updating:
            return
        self.settings.audio = key if key in core.AUDIO_MODES else "keep"
        self._apply_player_audio()
        self._refresh_all()

    def _on_volume_slider(self, value: int) -> None:
        if self._updating:
            return
        self.settings.volume = int(value)
        self.vol_val.setText(f"{int(value)}%")
        self._apply_player_audio()
        self._refresh_all()

    def _on_normalize(self, checked: bool) -> None:
        if self._updating:
            return
        self.settings.normalize = bool(checked)
        self._refresh_all()

    def _on_format_combo(self) -> None:
        if self._updating:
            return
        key = self.format_combo.currentData()
        if key in core.FORMATS:
            self.settings.fmt = key
        self._refresh_all()

    def _parse_res_key(self, key) -> int | None:
        if key in (None, "source"):
            return None
        if key == "custom":
            return int(self.res_custom_spin.value())
        try:
            return int(key)
        except (TypeError, ValueError):
            return None

    def _on_res_combo(self) -> None:
        if self._updating:
            return
        key = self.res_combo.currentData()
        self.settings.resolution = self._parse_res_key(key)
        self.res_custom_row.setVisible(key == "custom")
        self._refresh_all()

    def _on_res_custom(self, value: int) -> None:
        if self._updating:
            return
        if self.res_combo.currentData() == "custom":
            self.settings.resolution = int(value)
            self._refresh_all()

    def _on_quality_slider(self, value: int) -> None:
        if self._updating:
            return
        self.settings.quality = int(value)
        self.quality_val.setText(str(int(value)))
        self._refresh_all()

    def _on_gif_fps(self) -> None:
        if self._updating:
            return
        val = self.gif_fps_combo.currentData()
        if val:
            self.settings.gif_fps = int(val)
            self._refresh_all()

    def _on_target_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.settings.target_enabled = bool(checked)
        self._refresh_all()

    def _on_target_value(self, value: float) -> None:
        if self._updating:
            return
        self.settings.target_value = float(value)
        self._refresh_all()

    def _on_target_unit(self) -> None:
        if self._updating:
            return
        self.settings.target_unit = self.unit_combo.currentData() or "MB"
        self._refresh_all()

    def _on_strategy(self) -> None:
        if self._updating:
            return
        self.settings.target_strategy = self.strategy_combo.currentData() or "balanced"
        self._refresh_all()

    # ------------------------------------------------------------- trim handlers
    def _on_start_spin(self, value: float) -> None:
        if self._updating or self.info is None:
            return
        start, end = self._trim_seconds()
        v = core.clamp(round(float(value), 2), 0.0, max(0.0, end - 0.02))
        self.settings.trim_start = v
        self._refresh_all()
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self._seek_source(v)

    def _on_end_spin(self, value: float) -> None:
        if self._updating or self.info is None:
            return
        dur = self.info.duration
        start, _end = self._trim_seconds()
        v = core.clamp(round(float(value), 2), min(dur, start + 0.02), dur)
        self.settings.trim_end = None if v >= dur - 0.005 else v
        self._refresh_all()

    def _set_in_from_playhead(self) -> None:
        if self.info is None or self._exporting:
            return
        _start, end = self._trim_seconds()
        t = round(self._pos_ms / 1000.0, 2)
        self.settings.trim_start = core.clamp(t, 0.0, max(0.0, end - 0.02))
        self._refresh_all()

    def _set_out_from_playhead(self) -> None:
        if self.info is None or self._exporting:
            return
        dur = self.info.duration
        start, _end = self._trim_seconds()
        t = round(self._pos_ms / 1000.0, 2)
        v = core.clamp(t, min(dur, start + 0.02), dur)
        self.settings.trim_end = None if v >= dur - 0.005 else v
        self._refresh_all()

    def _on_timeline_seek(self, seconds: float) -> None:
        if self.info is None:
            return
        self._pos_ms = int(seconds * 1000)
        self.player.setPosition(max(1, int(seconds * 1000)))
        self._update_transport_display()

    def _on_timeline_trim(self, start: float, end: float, final: bool, which: str) -> None:
        if self.info is None or self._updating:
            return
        dur = self.info.duration
        start = round(core.clamp(start, 0.0, dur), 2)
        end = round(core.clamp(end, 0.0, dur), 2)
        if end < start + 0.02:
            end = min(dur, start + 0.02)
        self.settings.trim_start = start
        self.settings.trim_end = None if end >= dur - 0.005 else end
        self._refresh_all()
        if which == "in":
            self._seek_source(start)
        else:
            self._seek_source(min(end, dur - 0.02))

    # ------------------------------------------------------------- export
    def export_dialog(self) -> None:
        if self._exporting:
            return
        if self.info is None:
            return
        try:
            plan = core.plan_export(self.info, self.settings)
        except Exception as exc:
            QMessageBox.warning(self, "SnapCut", str(exc))
            return
        fmt = plan.fmt
        base = os.path.splitext(os.path.basename(self.info.path))[0]
        start_dir = self._last_export_dir or os.path.dirname(self.info.path)
        default = os.path.join(start_dir, f"{base}_snapcut.{fmt.ext}")
        flt = f"{fmt.label} (*.{fmt.ext});;All files (*.*)"
        path, _ = QFileDialog.getSaveFileName(self, "Export", default, flt)
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += "." + fmt.ext
        self._last_export_dir = os.path.dirname(os.path.abspath(path))
        self._save_settings()
        self._start_export(path)

    def _start_export(self, out_path: str) -> None:
        if self.info is None or self._exporting:
            return
        try:
            plan = core.plan_export(self.info, self.settings)
        except Exception as exc:
            QMessageBox.warning(self, "SnapCut", str(exc))
            return
        # pause preview & lock editing controls
        try:
            if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self.player.pause()
        except Exception:
            pass
        self._exporting = True
        self._export_phase = "Preparing"
        self.sidebar_scroll.setEnabled(False)
        self.play_btn.setEnabled(False)
        self.btn_set_in.setEnabled(False)
        self.btn_set_out.setEnabled(False)
        self.start_spin.setEnabled(False)
        self.end_spin.setEnabled(False)
        self.timeline.setEnabled(False)
        self.canvas.setCursor(Qt.BusyCursor)
        self.bar.set_busy("Preparing", 0.0)

        worker = ExportThread(self.info, replace(self.settings), out_path, plan, self)
        worker.progress.connect(self._on_export_progress)
        worker.done.connect(self._on_export_done)
        worker.failed.connect(self._on_export_failed)
        worker.cancelled.connect(self._on_export_cancelled)
        worker.finished.connect(worker.deleteLater)
        self._export_thread = worker
        worker.start()

    def _set_exporting_ui(self, exporting: bool) -> None:
        self._exporting = exporting
        self.sidebar_scroll.setEnabled(not exporting)
        self.play_btn.setEnabled(not exporting)
        self.btn_set_in.setEnabled(not exporting)
        self.btn_set_out.setEnabled(not exporting)
        self.start_spin.setEnabled(not exporting)
        self.end_spin.setEnabled(not exporting)
        self.timeline.setEnabled(not exporting)
        self.canvas.unsetCursor()
        self._update_dynamic_states()
        self._sync_trim_spins()

    def _on_export_progress(self, frac: float, phase: str) -> None:
        if not self._exporting:
            return
        if phase:
            self._export_phase = phase
        self.bar.set_busy(self._export_phase or "Exporting…", frac)

    def _on_export_done(self, result) -> None:
        self._export_thread = None
        self._set_exporting_ui(False)
        self._last_export_path = result.path
        p = result.plan
        name = os.path.basename(result.path)
        title = f"Exported {core.format_size(result.size_bytes)} — {name}"
        parts: list[str] = []
        if p.kind == "audio":
            parts.append(f"{p.audio_kbps} kbps")
        else:
            parts.append(f"{result.width}×{result.height}")
        parts.append(core.format_time(result.duration))
        if result.target_met is True:
            parts.append(f"under the {core.format_size(p.target_bytes)} target")
        elif result.target_met is False:
            parts.append(f"target was {core.format_size(p.target_bytes)} — this is the closest it could get")
        if p.kind == "video" and p.mode == "abr":
            parts.append(f"{p.video_kbps / 1000:.2f} Mbps video" + (f" + {p.audio_kbps} kbps audio" if p.audio_kept else ""))
        if p.kind == "gif" and p.target_requested:
            parts.append(f"{p.fps:g} fps")
            if p.gif_colors != 256 or p.gif_dither != "sierra2_4a":
                parts.append(f"{p.gif_colors}-colour palette")
            if result.attempts > 1:
                parts.append(f"{result.attempts} trial encodes")
        if result.warnings:
            parts.append("Note: " + result.warnings[0])
        self.bar.set_result(title, " · ".join(parts), True)

    def _on_export_failed(self, message: str) -> None:
        self._export_thread = None
        self._set_exporting_ui(False)
        self.bar.set_result("Export failed", message, False)
        QMessageBox.warning(self, "SnapCut — export failed", message)

    def _on_export_cancelled(self) -> None:
        self._export_thread = None
        self._set_exporting_ui(False)
        self.bar.set_result("Export cancelled", "Nothing was written. Adjust the settings and export again.", False)

    def _cancel_export(self) -> None:
        if self._export_thread is not None:
            self._export_thread.cancel()
            self.bar.cancel_btn.setEnabled(False)
            self.bar.set_busy("Cancelling…", 0.0)

    def _open_export_folder(self) -> None:
        path = self._last_export_path
        if not path or not os.path.isfile(path):
            self.bar.open_btn.setVisible(False)
            return
        try:
            if core.IS_WINDOWS:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
        except Exception:
            pass

    # ------------------------------------------------------------- keyboard
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Space:
            fw = QApplication.focusWidget()
            if not isinstance(fw, (QLineEdit, QAbstractSpinBox, QComboBox, QPushButton, QAbstractButton)):
                self.toggle_play()
                event.accept()
                return
        if event.key() in (Qt.Key_Left, Qt.Key_Right) and self.info is not None and not self._exporting:
            fw = QApplication.focusWidget()
            if not isinstance(fw, (QLineEdit, QAbstractSpinBox, QComboBox)):
                delta = -1.0 if event.key() == Qt.Key_Left else 1.0
                dur = self.info.duration
                target = core.clamp(self._pos_ms / 1000.0 + delta, 0.0, dur)
                self._on_timeline_seek(target)
                event.accept()
                return
        super().keyPressEvent(event)

    # ------------------------------------------------------------- drag & drop
    def dragEnterEvent(self, event) -> None:
        if self._exporting:
            return
        md = event.mimeData()
        if md.hasUrls():
            for url in md.urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:
        if self._exporting:
            return
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.open_video(url.toLocalFile())
                event.acceptProposedAction()
                return

    # ------------------------------------------------------------- frameless window: move / resize
    def _edge_at(self, pos: QPoint):
        if self._maximized:
            return None
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        e = 6
        left = x <= e
        right = x >= w - e
        top = y <= e
        bottom = y >= h - e
        if not (left or right or top or bottom):
            return None
        if top and left:
            return "tl"
        if top and right:
            return "tr"
        if bottom and left:
            return "bl"
        if bottom and right:
            return "br"
        if left:
            return "l"
        if right:
            return "r"
        if top:
            return "t"
        return "b"

    @staticmethod
    def _cursor_for_edge(edge: str | None):
        return {
            "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
            "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
            "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
            "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
        }.get(edge)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._maximized:
            edge = self._edge_at(event.position().toPoint())
            if edge:
                self._resize_drag = {"edge": edge, "g0": event.globalPosition().toPoint(), "geo": self.geometry()}
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._resize_drag is not None and event.buttons() & Qt.LeftButton:
            d = self._resize_drag
            g = event.globalPosition().toPoint()
            dx, dy = g.x() - d["g0"].x(), g.y() - d["g0"].y()
            geo = d["geo"]
            left, top, right, bottom = geo.left(), geo.top(), geo.right(), geo.bottom()
            min_w, min_h = self.minimumWidth(), self.minimumHeight()
            edge = d["edge"]
            if "l" in edge:
                left = min(left + dx, right - min_w + 1)
            if "r" in edge:
                right = max(right + dx, left + min_w - 1)
            if "t" in edge:
                top = min(top + dy, bottom - min_h + 1)
            if "b" in edge:
                bottom = max(bottom + dy, top + min_h - 1)
            self.setGeometry(left, top, right - left + 1, bottom - top + 1)
            event.accept()
            return
        if event.buttons() == Qt.NoButton:
            edge = self._edge_at(event.position().toPoint())
            cur = self._cursor_for_edge(edge)
            if cur is not None:
                self.setCursor(cur)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._resize_drag is not None and event.button() == Qt.LeftButton:
            self._resize_drag = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def toggle_maximize(self) -> None:
        if self._maximized:
            self.showNormal()
            self._maximized = False
            self._outer_layout.setContentsMargins(5, 5, 5, 5)
            self.titlebar.max_btn.kind = "max"
        else:
            self.showMaximized()
            self._maximized = True
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            self.titlebar.max_btn.kind = "restore"
        self.titlebar.max_btn.update()

    # ------------------------------------------------------------- close
    def closeEvent(self, event) -> None:
        if self._exporting and self._export_thread is not None:
            ans = QMessageBox.question(
                self, "SnapCut", "An export is still running. Cancel it and quit?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                event.ignore()
                return
            self._export_thread.cancel()
            self._export_thread.wait(4000)
        try:
            self.player.stop()
        except Exception:
            pass
        self._save_settings()
        event.accept()

    def start(self) -> None:
        """Load the requested (or bundled sample) video after the window appears."""
        path = self._startup_path
        if not path:
            sample = core.resource_path("assets/sample.mp4")
            if sample.is_file():
                path = str(sample)
        if path:
            QTimer.singleShot(80, lambda p=path: self.open_video(p))


def _run_selftest(win: MainWindow, report_path: str) -> None:
    """Smoke test for packaged builds: load the bundled sample, check the preview and run a
    real target-size export through the worker thread.  Writes a small JSON report."""
    results: dict = {"ok": False, "message": ""}

    def finish(ok: bool, message: str = "") -> None:
        results["ok"] = bool(ok)
        results["message"] = message
        results["frozen"] = bool(getattr(sys, "frozen", False))
        results["ffmpeg"] = core.find_ffmpeg()
        results["ffprobe"] = core.find_ffprobe()
        results["sample_loaded"] = win.info is not None
        results["preview_frame"] = win._raw is not None
        try:
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(results, fh, indent=2)
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.exit(0 if ok else 1)

    def step1() -> None:
        try:
            sample = core.resource_path("assets/sample.mp4")
            results["sample_path"] = str(sample)
            if not sample.is_file():
                finish(False, f"bundled sample missing: {sample}")
                return
            win.open_video(str(sample))
        except Exception as exc:
            finish(False, f"open failed: {exc}")
            return
        QTimer.singleShot(2600, step2)

    def step2() -> None:
        try:
            if win.info is None:
                finish(False, "sample did not load")
                return
            results["info"] = {"width": win.info.width, "height": win.info.height,
                               "duration": round(win.info.duration, 3), "fps": round(win.info.fps, 2)}
            # small, fast target-size export with text + B&W through the real UI + worker thread
            win._on_start_spin(0.5)
            win._on_end_spin(2.0)
            win.target_check.setChecked(True)
            win.unit_combo.setCurrentIndex(win.unit_combo.findData("KB"))
            win.target_spin.setValue(150.0)
            win.bw_combo.setCurrentIndex(win.bw_combo.findData("classic"))
            win.text_edit.setText("Selftest")
            out = os.path.join(tempfile.gettempdir(), "snapcut_selftest.mp4")
            if os.path.exists(out):
                os.remove(out)
            win._start_export(out)
            QTimer.singleShot(200, poll)
        except Exception as exc:
            finish(False, f"setup failed: {exc}")

    def poll() -> None:
        if win._exporting:
            QTimer.singleShot(150, poll)
            return
        try:
            path = win._last_export_path
            ok = win.bar._state == "result" and win.bar.title_lbl.text().startswith("Exported") and os.path.isfile(path)
            size = os.path.getsize(path) if ok else 0
            results["export"] = {"ok": bool(ok), "size": size,
                                 "bar": win.bar.title_lbl.text(), "detail": win.bar._full_detail}
            if ok:
                try:
                    os.remove(path)
                except OSError:
                    pass
            if not ok or size <= 1000:
                finish(False, "video export failed")
                return
            # second smoke: GIF fitted under a size target through trial encodes
            win.format_combo.setCurrentIndex(win.format_combo.findData("gif"))
            win.gif_fps_combo.setCurrentIndex(win.gif_fps_combo.findData(10))
            win.res_combo.setCurrentIndex(win.res_combo.findData("360"))
            win.target_spin.setValue(120.0)
            gif_out = os.path.join(tempfile.gettempdir(), "snapcut_selftest.gif")
            if os.path.exists(gif_out):
                os.remove(gif_out)
            win._start_export(gif_out)
            QTimer.singleShot(200, poll_gif)
        except Exception as exc:
            finish(False, f"poll failed: {exc}")

    def poll_gif() -> None:
        if win._exporting:
            QTimer.singleShot(150, poll_gif)
            return
        try:
            path = win._last_export_path
            ok = (win.bar._state == "result" and win.bar.title_lbl.text().startswith("Exported")
                  and os.path.isfile(path))
            size = os.path.getsize(path) if ok else 0
            results["gif_export"] = {"ok": bool(ok), "size": size,
                                     "bar": win.bar.title_lbl.text(), "detail": win.bar._full_detail}
            if ok:
                try:
                    os.remove(path)
                except OSError:
                    pass
            finish(bool(ok and 1000 < size <= 120_000), "" if ok else "gif export failed")
        except Exception as exc:
            finish(False, f"gif poll failed: {exc}")

    QTimer.singleShot(300, step1)


def main() -> int:
    QApplication.setStyle("Fusion")
    app = QApplication(sys.argv)
    app.setApplicationName("SnapCut")
    app.setApplicationDisplayName("SnapCut")
    args = sys.argv[1:]
    selftest = "--selftest" in args
    if selftest:
        idx = args.index("--selftest")
        report = args[idx + 1] if idx + 1 < len(args) and not args[idx + 1].startswith("--") else \
            os.path.join(tempfile.gettempdir(), "snapcut_selftest.json")
        win = MainWindow(None)
        win.show()
        _run_selftest(win, report)
        return app.exec()
    initial = next((a for a in args if os.path.isfile(a)), None)
    win = MainWindow(initial)
    win.show()
    win.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
