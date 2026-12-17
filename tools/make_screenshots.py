"""Regenerate SnapCut's README screenshots into screenshots/.

Drives the real Qt window (same controls a user clicks), loads the bundled
sample clip and saves a few key states:

    screenshots/01-light.png              crop box + text overlay (light)
    screenshots/02-dark-target-size.png   fit under 600 KB, Balanced (dark)
    screenshots/03-fit-pad.png            Fit (pad) into 9:16 at 480p (light)
    screenshots/04-export-done.png        finished target-size export (dark)
    screenshots/05-gif-target.png         GIF fitted under 1 MB with the trial-encode planner (light)

Run:  python tools/make_screenshots.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SHOTS = os.path.join(ROOT, "screenshots")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

import snapcut_qt as appmod


def wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main() -> int:
    os.makedirs(SHOTS, exist_ok=True)
    QApplication.setStyle("Fusion")
    app = QApplication(sys.argv)
    win = appmod.MainWindow(None)
    win.resize(1420, 920)
    win.show()
    win.start()
    errors: list[Exception] = []

    def grab(name: str) -> None:
        path = os.path.join(SHOTS, name)
        win.grab().save(path)
        print("wrote", path)

    def scroll_sidebar(where: str) -> None:
        sb = win.sidebar_scroll.verticalScrollBar()
        sb.setValue(sb.maximum() if where == "bottom" else 0)
        wait(120)

    def run() -> None:
        try:
            wait(2600)
            if win.theme_name != "light":
                win.toggle_theme()
                wait(150)

            # ---- 1) light: square crop box + text overlay ------------------
            win.ratio_combo.setCurrentIndex(win.ratio_combo.findData("1:1"))
            wait(80)
            win._on_start_spin(0.5)
            win._on_end_spin(5.0)
            win.text_edit.setText("Hello SnapCut")
            win.text_size_slider.setValue(7)
            wait(200)
            win._on_timeline_seek(2.4)
            wait(500)
            scroll_sidebar("top")
            grab("01-light.png")

            # ---- 2) light: Fit (pad) 9:16 into 480p ------------------------
            win.ratio_combo.setCurrentIndex(win.ratio_combo.findData("9:16"))
            wait(80)
            win.crop_seg.set_value("pad", emit=True)
            wait(80)
            win.res_combo.setCurrentIndex(win.res_combo.findData("480"))
            wait(200)
            win._on_timeline_seek(1.8)
            wait(500)
            scroll_sidebar("top")
            grab("03-fit-pad.png")

            # ---- 3) light: GIF fitted under 1 MB (trial encodes) -----------
            win.ratio_combo.setCurrentIndex(win.ratio_combo.findData("original"))
            wait(80)
            win.crop_seg.set_value("crop", emit=True)
            wait(80)
            win.text_edit.setText("")
            win.format_combo.setCurrentIndex(win.format_combo.findData("gif"))
            wait(80)
            win.res_combo.setCurrentIndex(win.res_combo.findData("360"))
            wait(80)
            win.gif_fps_combo.setCurrentIndex(win.gif_fps_combo.findData(15))
            wait(80)
            win.target_check.setChecked(True)
            wait(80)
            win.unit_combo.setCurrentIndex(win.unit_combo.findData("MB"))
            win.target_spin.setValue(1.0)
            win.strategy_combo.setCurrentIndex(win.strategy_combo.findData("balanced"))
            wait(200)
            win._on_timeline_seek(2.4)
            wait(400)
            scroll_sidebar("bottom")
            grab("05-gif-target.png")

            # ---- 4) dark: fit under 600 KB (Balanced) + B&W look -----------
            win.toggle_theme()
            win.format_combo.setCurrentIndex(win.format_combo.findData("mp4"))
            wait(80)
            win.ratio_combo.setCurrentIndex(win.ratio_combo.findData("original"))
            wait(80)
            win.crop_seg.set_value("crop", emit=True)
            wait(80)
            win.res_combo.setCurrentIndex(win.res_combo.findData("source"))
            wait(80)
            win.text_edit.setText("")
            win.bw_combo.setCurrentIndex(win.bw_combo.findData("classic"))
            win.bright_slider.setValue(8)
            win.contrast_slider.setValue(115)
            win.target_check.setChecked(True)
            wait(80)
            win.unit_combo.setCurrentIndex(win.unit_combo.findData("KB"))
            win.target_spin.setValue(600.0)
            win.strategy_combo.setCurrentIndex(win.strategy_combo.findData("balanced"))
            wait(200)
            win._on_timeline_seek(2.5)
            wait(500)
            scroll_sidebar("bottom")
            grab("02-dark-target-size.png")

            # ---- 5) dark: run the real export and capture the result bar ----
            out = os.path.join(tempfile.gettempdir(), "snapcut_screenshot_export.mp4")
            if os.path.exists(out):
                os.remove(out)
            win._start_export(out)
            waited = 0
            while win._exporting and waited < 60000:
                wait(150)
                waited += 150
            wait(250)
            grab("04-export-done.png")
            try:
                os.remove(out)
            except OSError:
                pass
        except Exception as exc:  # pragma: no cover
            traceback.print_exc()
            errors.append(exc)
        app.quit()

    QTimer.singleShot(250, run)
    app.exec()
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
