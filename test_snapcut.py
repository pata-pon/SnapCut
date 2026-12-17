"""SnapCut unit + ffmpeg integration tests.

Run:  python -m unittest -v test_snapcut
Pure-logic tests always run; integration tests are skipped when ffmpeg/ffprobe
are not available on PATH.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

import snapcut as core
from snapcut import EditSettings


FFMPEG = core.find_ffmpeg()
FFPROBE = core.find_ffprobe()
HAVE_FFMPEG = bool(FFMPEG and FFPROBE)


def make_info(**kw) -> core.MediaInfo:
    base = dict(path="in.mp4", duration=10.0, width=1280, height=720, rotation=0, fps=30.0,
                has_audio=True, audio_channels=2, audio_sample_rate=48000,
                video_codec="h264", audio_codec="aac", bit_rate=2_000_000,
                size_bytes=2_500_000, container="mov,mp4")
    base.update(kw)
    return core.MediaInfo(**base)


def ffprobe_json(path: str) -> dict:
    proc = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=core.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise AssertionError(f"ffprobe failed for {path}: {proc.stderr}")
    return json.loads(proc.stdout or "{}")


def streams_of(path: str) -> tuple[dict | None, dict | None, dict]:
    data = ffprobe_json(path)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return video, audio, data.get("format") or {}


# ---------------------------------------------------------------------------
# Pure logic: helpers & geometry
# ---------------------------------------------------------------------------
class HelperTests(unittest.TestCase):
    def test_even_helpers(self):
        self.assertEqual(core.even(101), 102)
        self.assertEqual(core.even(100), 100)
        self.assertEqual(core.even(0), 2)
        self.assertEqual(core.even_floor(101), 100)
        self.assertEqual(core.even_floor(99.9), 98)
        self.assertEqual(core.even_floor(1), 2)

    def test_format_time_and_size(self):
        self.assertEqual(core.format_time(0), "0:00.00")
        self.assertEqual(core.format_time(65.5), "1:05.50")
        self.assertEqual(core.format_time(3661.25), "1:01:01.25")
        self.assertEqual(core.format_size(950), "950 B")
        self.assertEqual(core.format_size(8000), "8.0 KB")
        self.assertEqual(core.format_size(8_000_000), "8.00 MB")

    def test_hex_rgb(self):
        self.assertEqual(core.hex_to_rgb("#ff8000"), (255, 128, 0))
        self.assertEqual(core.hex_to_rgb("fff"), (255, 255, 255))
        self.assertIsNone(core.hex_to_rgb("nope"))
        self.assertEqual(core.rgb_to_hex((255, 0, 16)), "#ff0010")

    def test_target_bytes(self):
        s = EditSettings(target_value=2.5, target_unit="MB")
        self.assertEqual(core.target_bytes_from_settings(s), 2_500_000)
        s = EditSettings(target_value=250, target_unit="KB")
        self.assertEqual(core.target_bytes_from_settings(s), 250_000)
        with self.assertRaises(ValueError):
            core.target_bytes_from_settings(EditSettings(target_value=0))

    def test_view_dims(self):
        info = make_info()
        self.assertEqual(core.view_dims(info, 0), (1280, 720))
        self.assertEqual(core.view_dims(info, 90), (720, 1280))
        info = make_info(width=1920, height=1080, rotation=270)  # phone portrait clip
        self.assertEqual(info.display_size, (1080, 1920))
        self.assertEqual(core.view_dims(info, 0), (1080, 1920))
        self.assertEqual(core.view_dims(info, 90), (1920, 1080))


class CropGeometryTests(unittest.TestCase):
    def test_normalize_crop_clamps_and_even(self):
        self.assertEqual(core.normalize_crop(None, 1919, 1079), (0, 0, 1918, 1078))
        self.assertEqual(core.normalize_crop((-50, -20, 5000, 5000), 1280, 720), (0, 0, 1280, 720))
        x, y, w, h = core.normalize_crop((101, 51, 401, 201), 1280, 720)
        self.assertEqual((x % 2, y % 2, w % 2, h % 2), (0, 0, 0, 0))
        self.assertLessEqual(x + w, 1280)
        self.assertLessEqual(y + h, 720)

    def test_max_centered_rect(self):
        self.assertEqual(core.max_centered_rect(1920, 1080, (16, 9)), (0, 0, 1920, 1080))
        # a 9:16 box inside a 16:9 frame is height-limited (never upscales)
        x, y, w, h = core.max_centered_rect(1920, 1080, (9, 16))
        self.assertEqual((x, y, w, h), (656, 0, 606, 1080))
        self.assertAlmostEqual(w / h, 9 / 16, delta=0.005)
        self.assertEqual(core.max_centered_rect(1280, 720, (1, 1)), (280, 0, 720, 720))
        self.assertEqual(core.max_centered_rect(1920, 1080, (4, 5)), (528, 0, 864, 1080))
        x, y, w, h = core.max_centered_rect(1920, 1080, (21, 9))
        self.assertEqual((w, h), (1920, 822))
        self.assertAlmostEqual(w / h, 21 / 9, delta=0.02)

    def test_fit_rect_to_ratio(self):
        rect = core.fit_rect_to_ratio((0, 0, 720, 1280), (16, 9), 1280, 720)
        x, y, w, h = rect
        self.assertAlmostEqual(w / h, 16 / 9, delta=0.02)
        self.assertEqual((x, y, w, h), (0, 0, 1280, 720))
        # ratio None just normalises
        self.assertEqual(core.fit_rect_to_ratio((10, 10, 101, 51), None, 1280, 720), (10, 10, 100, 50))

    def test_move_crop_clamps(self):
        self.assertEqual(core.move_crop((100, 100, 400, 200), 5000, -5000, 1280, 720), (880.0, 0.0, 400.0, 200.0))

    def test_resize_crop_ratio_locked(self):
        origin = (280, 0, 720, 720)  # 1:1 box on 1280x720
        x, y, w, h = core.resize_crop(origin, "se", 900, 700, (1, 1), 1280, 720)
        self.assertAlmostEqual(w, h, delta=2)
        self.assertAlmostEqual(x, 280, delta=1)
        self.assertAlmostEqual(y, 0, delta=1)
        self.assertLessEqual(x + w, 1280)
        # Dragging far outside never leaves the frame
        x, y, w, h = core.resize_crop(origin, "se", 5000, 5000, (1, 1), 1280, 720)
        self.assertLessEqual(x + w, 1280 + 1e-6)
        self.assertLessEqual(y + h, 720 + 1e-6)
        self.assertAlmostEqual(w / h, 1.0, delta=0.02)

    def test_resize_crop_nw_anchors_opposite_corner(self):
        origin = (100, 100, 400, 200)
        x, y, w, h = core.resize_crop(origin, "nw", 200, 150, None, 1280, 720)
        self.assertAlmostEqual(x + w, 500, delta=1)
        self.assertAlmostEqual(y + h, 300, delta=1)
        self.assertAlmostEqual(w, 300, delta=1)
        self.assertAlmostEqual(h, 150, delta=1)

    def test_resize_crop_free(self):
        origin = (0, 0, 1280, 720)
        x, y, w, h = core.resize_crop(origin, "se", 640, 360, None, 1280, 720)
        self.assertEqual((x, y, round(w), round(h)), (0, 0, 640, 360))
        # minimum size respected
        x, y, w, h = core.resize_crop(origin, "se", 2, 2, None, 1280, 720, min_size=24)
        self.assertGreaterEqual(w, 24)
        self.assertGreaterEqual(h, 24)

    def test_rotate_and_flip_mapping(self):
        rect = (100, 50, 400, 200)
        self.assertEqual(core.rotate_crop_cw(rect, 1280, 720), (470, 100, 200, 400))
        self.assertEqual(core.rotate_crop_ccw(rect, 1280, 720), (50, 780, 200, 400))
        self.assertEqual(core.flip_crop(rect, 1280, 720, True), (780, 50, 400, 200))
        self.assertEqual(core.flip_crop(rect, 1280, 720, False), (100, 470, 400, 200))
        # four rotations return to the start
        r = core.normalize_crop(rect, 1280, 720)
        w, h = 1280, 720
        for _ in range(4):
            r = core.rotate_crop_cw(r, w, h)
            w, h = h, w
        self.assertEqual(r, core.normalize_crop(rect, 1280, 720))

    def test_rotate_and_flip_settings(self):
        info = make_info()
        s = EditSettings()
        s = core.rotate_settings(info, s, clockwise=True)
        self.assertEqual(s.rotation, 90)
        vw, vh = core.view_dims(info, s.rotation)
        self.assertEqual(core.normalize_crop(s.crop, vw, vh), (0, 0, 720, 1280))
        s = core.rotate_settings(info, s, clockwise=False)
        self.assertEqual(s.rotation, 0)
        s = core.flip_settings(info, s, horizontal=True)
        self.assertTrue(s.flip_h)
        self.assertFalse(s.flip_v)
        # selection follows the content: a left-half crop ends up on the right after a flip
        s2 = EditSettings(crop=(0, 0, 640, 720))
        s2 = core.flip_settings(info, s2, horizontal=True)
        self.assertEqual(s2.crop, (640, 0, 640, 720))

    def test_apply_ratio(self):
        info = make_info()
        s = core.apply_ratio(EditSettings(), info, (1, 1))
        self.assertEqual(s.ratio, (1, 1))
        self.assertEqual(s.crop, (280, 0, 720, 720))
        s = core.apply_ratio(EditSettings(crop_mode="pad", crop=(100, 100, 400, 200)), info, (16, 9))
        self.assertEqual(s.crop, (100, 100, 400, 200))  # pad mode keeps the box
        s = core.apply_ratio(s, info, None)
        self.assertIsNone(s.ratio)


class GeometryTests(unittest.TestCase):
    def test_full_frame_crop_mode(self):
        g = core.compute_geometry(make_info(), EditSettings())
        self.assertEqual((g.out_w, g.out_h), (1280, 720))
        self.assertEqual(g.content_out, (0, 0, 1280, 720))
        self.assertEqual(g.crop, (0, 0, 1280, 720))

    def test_crop_mode_selection(self):
        g = core.compute_geometry(make_info(), EditSettings(crop=(280, 0, 720, 720), ratio=(1, 1)))
        self.assertEqual((g.out_w, g.out_h), (720, 720))
        self.assertEqual(g.content_out, (0, 0, 720, 720))

    def test_pad_mode_square_from_widescreen(self):
        g = core.compute_geometry(make_info(), EditSettings(ratio=(1, 1), crop_mode="pad"))
        self.assertEqual((g.out_w, g.out_h), (1280, 1280))
        self.assertEqual(g.content_out, (0, 280, 1280, 720))
        self.assertEqual(g.base_content, (0, 280, 1280, 720))

    def test_pad_mode_vertical_with_resolution_cap(self):
        g = core.compute_geometry(make_info(), EditSettings(ratio=(9, 16), crop_mode="pad", resolution=480))
        self.assertEqual((g.out_w, g.out_h), (480, 854))
        ox, oy, cw, ch = g.content_out
        self.assertEqual((ox, cw, ch), (0, 480, 270))
        self.assertLessEqual(oy + ch, g.out_h)
        self.assertGreater(oy, 200)

    def test_pad_mode_crop_selection_then_fit(self):
        # Crop to a 16:9-ish window of a widescreen source, then fit it into a square.
        g = core.compute_geometry(make_info(), EditSettings(crop=(0, 0, 960, 540), ratio=(1, 1), crop_mode="pad"))
        self.assertEqual((g.out_w, g.out_h), (960, 960))
        self.assertEqual(g.content_out[2:], (960, 540))
        self.assertEqual(g.content_out[:2], (0, 210))

    def test_resolution_caps_short_side_and_never_upscales(self):
        g = core.compute_geometry(make_info(), EditSettings(resolution=720))
        self.assertEqual((g.out_w, g.out_h), (1280, 720))  # no upscale
        g = core.compute_geometry(make_info(), EditSettings(resolution=480))
        self.assertEqual((g.out_w, g.out_h), (854, 480))
        g = core.compute_geometry(make_info(), EditSettings(resolution=2160))
        self.assertEqual((g.out_w, g.out_h), (1280, 720))
        g = core.compute_geometry(make_info(width=720, height=1280, rotation=0), EditSettings(resolution=480))
        self.assertEqual((g.out_w, g.out_h), (480, 854))

    def test_crop_mode_ignores_ratio_for_canvas(self):
        # Crop mode canvas is the crop box itself (even if ratio was never enforced by hand).
        g = core.compute_geometry(make_info(), EditSettings(crop=(0, 0, 1000, 720), ratio=(1, 1)))
        self.assertEqual((g.out_w, g.out_h), (1000, 720))

    def test_resized_keeps_layout(self):
        g = core.compute_geometry(make_info(), EditSettings(resolution=1080))  # 1280x720
        r = g.resized(640, 360)
        self.assertEqual((r.out_w, r.out_h), (640, 360))
        self.assertEqual(r.content_out, (0, 0, 640, 360))
        g = core.compute_geometry(make_info(), EditSettings(ratio=(1, 1), crop_mode="pad"))  # 1280x1280
        r = g.resized(640, 640)
        self.assertEqual((r.out_w, r.out_h), (640, 640))
        self.assertEqual(r.content_out, (0, 140, 640, 360))
        # never larger than the current output
        self.assertEqual((g.resized(4000, 4000).out_w, g.resized(4000, 4000).out_h), (1280, 1280))


# ---------------------------------------------------------------------------
# Pure logic: filters
# ---------------------------------------------------------------------------
class FilterTests(unittest.TestCase):
    def test_rotation_filters(self):
        self.assertEqual(core.rotation_filters(EditSettings()), [])
        self.assertEqual(core.rotation_filters(EditSettings(rotation=90)), ["transpose=1"])
        self.assertEqual(core.rotation_filters(EditSettings(rotation=180)), ["hflip", "vflip"])
        self.assertEqual(core.rotation_filters(EditSettings(rotation=270)), ["transpose=2"])
        self.assertEqual(core.rotation_filters(EditSettings(rotation=90, flip_h=True, flip_v=True)),
                         ["transpose=1", "hflip", "vflip"])

    def test_color_filters(self):
        self.assertEqual(core.color_filters(EditSettings()), [])
        self.assertEqual(core.color_filters(EditSettings(bw="classic")), ["hue=s=0"])
        self.assertEqual(core.color_filters(EditSettings(bw="classic", brightness=20, contrast=120)),
                         ["hue=s=0", "eq=brightness=0.100:contrast=1.200"])
        high = core.color_filters(EditSettings(bw="high"))
        self.assertEqual(high[0], "hue=s=0")
        self.assertEqual(high[1], "eq=brightness=0.040:contrast=1.400")
        sepia = core.color_filters(EditSettings(bw="sepia"))
        self.assertEqual(len(sepia), 1)
        self.assertTrue(sepia[0].startswith("colorchannelmixer="))
        self.assertEqual(core.eq_params(EditSettings(brightness=100, contrast=200)), (0.5, 2.0))
        self.assertEqual(core.eq_params(EditSettings(brightness=-500, contrast=1)), (-0.5, 0.5))

    def test_atempo_parts(self):
        self.assertEqual(core.atempo_parts(1.0), [])
        self.assertEqual(core.atempo_parts(2.0), [2.0])
        self.assertEqual(core.atempo_parts(0.5), [0.5])
        self.assertEqual(core.atempo_parts(4.0), [2.0, 2.0])
        self.assertEqual(core.atempo_parts(0.25), [0.5, 0.5])
        self.assertEqual(core.atempo_parts(1.5), [1.5])
        self.assertEqual(core.atempo_parts(3.0), [2.0, 1.5])
        self.assertEqual(core.atempo_parts(0.3), [0.5, 0.6])
        for s in (0.25, 0.33, 0.5, 0.8, 1.0, 1.25, 2.0, 3.0, 4.0):
            parts = core.atempo_parts(s)
            prod = 1.0
            for p in parts:
                prod *= p
                self.assertTrue(0.5 - 1e-9 <= p <= 2.0 + 1e-9)
            self.assertAlmostEqual(prod, s, places=5)

    def test_audio_filters(self):
        self.assertEqual(core.audio_filters(EditSettings()), [])
        self.assertEqual(core.audio_filters(EditSettings(volume=50)), ["volume=0.5000"])
        f = core.audio_filters(EditSettings(speed=2.0, volume=150, normalize=True))
        self.assertEqual(f, ["atempo=2", "volume=1.5000", "loudnorm=I=-16:TP=-1.5:LRA=11", "aresample=48000"])
        self.assertEqual(core.audio_filters(EditSettings(normalize=True))[-2:],
                         ["loudnorm=I=-16:TP=-1.5:LRA=11", "aresample=48000"])

    def test_text_metrics_and_positions(self):
        self.assertEqual(core.text_metrics(1080, EditSettings(text_size=6.0)), (65, 4, 54, 14))
        self.assertEqual(core.text_metrics(720, EditSettings(text_size=6.0)), (43, 3, 36, 9))
        self.assertEqual(core.drawtext_position("bottom-center", 36), ("(w-text_w)/2", "h-text_h-36"))
        self.assertEqual(core.drawtext_position("top-left", 36), ("36", "36"))
        self.assertEqual(core.drawtext_position("middle-right", 36), ("w-text_w-36", "(h-text_h)/2"))
        self.assertEqual(core.drawtext_position("center", 36), ("(w-text_w)/2", "(h-text_h)/2"))

    def test_drawtext_filter(self):
        s = EditSettings(text="Hi", text_color="#ff0000")
        f = core.drawtext_filter(1280, 720, s, r"C:\tmp\text.txt", r"C:\Windows\Fonts\arialbd.ttf")
        self.assertIn("fontfile='C\\:/Windows/Fonts/arialbd.ttf'", f)
        self.assertIn("textfile='C\\:/tmp/text.txt'", f)
        self.assertIn("expansion=none", f)
        self.assertIn("fontcolor=0xff0000", f)
        self.assertIn("fontsize=43", f)
        self.assertIn("borderw=3", f)
        self.assertIn("x=(w-text_w)/2:y=h-text_h-36", f)

    def test_build_video_chain(self):
        info = make_info()
        # full frame, no edits
        g = core.compute_geometry(info, EditSettings())
        self.assertEqual(core.build_video_chain(g, EditSettings()), ["setsar=1", "format=yuv420p"])
        # rotate + crop + bw + pad + text
        s = EditSettings(rotation=90, crop=(0, 0, 360, 640), ratio=(9, 16), crop_mode="pad",
                         bw="classic", brightness=10, contrast=110, text="Hello")
        g = core.compute_geometry(info, s)
        self.assertEqual((g.out_w, g.out_h), (360, 640))
        chain = core.build_video_chain(g, s, textfile="t.txt", fontfile="f.ttf")
        self.assertEqual(chain[0], "transpose=1")
        self.assertEqual(chain[1], "crop=360:640:0:0")
        self.assertIn("hue=s=0", chain)
        self.assertTrue(any(c.startswith("eq=") for c in chain))
        self.assertTrue(any(c.startswith("drawtext=") for c in chain))
        self.assertEqual(chain[-1], "format=yuv420p")
        # chain order: rotate/flip -> crop -> scale -> color -> pad -> setsar -> text -> format
        g2 = core.compute_geometry(info, EditSettings(ratio=(1, 1), crop_mode="pad", resolution=480))
        chain2 = core.build_video_chain(g2, EditSettings(ratio=(1, 1), crop_mode="pad", resolution=480))
        self.assertIn("scale=480:270:flags=lanczos", chain2)
        self.assertIn("pad=480:480:0:104:black", chain2)  # offsets snap even for 4:2:0 chroma
        self.assertLess(chain2.index("scale=480:270:flags=lanczos"), chain2.index("pad=480:480:0:104:black"))

    def test_build_video_chain_no_text_without_textfile(self):
        g = core.compute_geometry(make_info(), EditSettings(text="Hello"))
        chain = core.build_video_chain(g, EditSettings(text="Hello"))
        self.assertFalse(any(c.startswith("drawtext=") for c in chain))


# ---------------------------------------------------------------------------
# Pure logic: export planning
# ---------------------------------------------------------------------------
class PlannerTests(unittest.TestCase):
    def test_trim_and_speed_duration(self):
        info = make_info(duration=20.0)
        p = core.plan_export(info, EditSettings(trim_start=2.0, trim_end=12.0, speed=2.0, target_enabled=False))
        self.assertEqual(p.start, 2.0)
        self.assertEqual(p.trim_len, 10.0)
        self.assertAlmostEqual(p.duration, 5.0)
        self.assertEqual(p.mode, "crf")
        # trim_end None uses the end of the source
        p = core.plan_export(info, EditSettings(trim_start=15.0))
        self.assertEqual(p.trim_len, 5.0)
        # clamped
        p = core.plan_export(info, EditSettings(trim_start=-5, trim_end=99))
        self.assertEqual((p.start, p.trim_len), (0.0, 20.0))

    def test_bad_trim_and_formats(self):
        info = make_info()
        with self.assertRaises(ValueError):
            core.plan_export(info, EditSettings(trim_start=5, trim_end=5))
        with self.assertRaises(ValueError):
            core.plan_export(info, EditSettings(fmt="nope"))
        with self.assertRaises(ValueError):
            core.plan_export(make_info(has_audio=False), EditSettings(fmt="mp3"))

    def test_crf_mapping_and_estimate(self):
        info = make_info()
        p = core.plan_export(info, EditSettings())
        self.assertEqual((p.mode, p.crf, p.audio_kbps), ("crf", 20, 128))
        self.assertTrue(p.audio_kept)
        self.assertGreater(p.estimated_bytes, 0)
        p_mp4_high = core.plan_export(info, EditSettings(quality=14))
        p_mp4_low = core.plan_export(info, EditSettings(quality=32))
        self.assertGreater(p_mp4_high.estimated_bytes, p_mp4_low.estimated_bytes)
        p_vp9 = core.plan_export(info, EditSettings(fmt="webm"))
        self.assertEqual((p_vp9.mode, p_vp9.crf), ("crf", 31))
        p_av1 = core.plan_export(info, EditSettings(fmt="webm_av1"))
        self.assertEqual((p_av1.mode, p_av1.crf), ("crf", 30))
        p_mov = core.plan_export(info, EditSettings(fmt="mov"))
        self.assertEqual(p_mov.fmt.ext, "mov")

    def test_audio_removed(self):
        info = make_info()
        p = core.plan_export(info, EditSettings(audio="mute"))
        self.assertFalse(p.audio_kept)
        self.assertIsNone(p.audio_kbps)
        p_no_audio_src = core.plan_export(make_info(has_audio=False), EditSettings(audio="keep"))
        self.assertFalse(p_no_audio_src.audio_kept)
        self.assertTrue(any("no audio" in w.lower() for w in p_no_audio_src.warnings))

    def test_target_balanced_shrinks_when_starved(self):
        # 60 s clip, 10 MB target -> 1.33 Mbps total; 1080p30 needs ~2.5 Mbps at balanced bpp 0.04.
        info = make_info(duration=60.0, width=1920, height=1080)
        s = EditSettings(target_enabled=True, target_value=10, target_unit="MB", target_strategy="balanced")
        p = core.plan_export(info, s)
        self.assertEqual((p.mode, p.two_pass), ("abr", True))
        self.assertEqual(p.target_bytes, 10_000_000)
        self.assertTrue(p.resolution_reduced)
        self.assertLess(p.height, 1080)
        self.assertGreaterEqual(min(p.width, p.height), core.MIN_SHORT_SIDE)
        self.assertEqual(p.audio_kbps, 128)
        total = p.target_bytes * 8 / 60.0 / 1000.0
        self.assertAlmostEqual(p.video_kbps + p.audio_kbps, total * 0.965, places=1)
        self.assertGreaterEqual(p.bpp, core.BPP_THRESHOLDS["libx264"]["balanced"] - 1e-6)
        self.assertTrue(p.achievable)

    def test_strategies_differ(self):
        info = make_info(duration=30.0, width=1920, height=1080)
        base = dict(target_enabled=True, target_value=10, target_unit="MB")
        p_res = core.plan_export(info, EditSettings(target_strategy="resolution", **base))
        p_bal = core.plan_export(info, EditSettings(target_strategy="balanced", **base))
        p_qual = core.plan_export(info, EditSettings(target_strategy="quality", **base))
        # keep-resolution barely shrinks (or not at all), keep-quality shrinks the most
        self.assertGreaterEqual(p_res.width, p_bal.width)
        self.assertGreater(p_bal.width, p_qual.width)
        self.assertEqual((p_res.width, p_res.height), (1920, 1080))
        self.assertGreaterEqual(p_qual.bpp, core.BPP_THRESHOLDS["libx264"]["quality"] - 1e-6)

    def test_balanced_keeps_resolution_when_budget_allows(self):
        info = make_info(duration=10.0, width=1280, height=720)
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=8, target_unit="MB"))
        self.assertFalse(p.resolution_reduced)
        self.assertEqual((p.width, p.height), (1280, 720))
        total_kbps = 8_000_000 * 8 / 10.0 / 1000.0 * 0.965
        self.assertAlmostEqual(p.video_kbps + p.audio_kbps, total_kbps, places=1)

    def test_audio_bitrate_drops_when_budget_tight(self):
        info = make_info(duration=60.0, width=1280, height=720)
        # 0.5 MB over 60 s -> ~64 kbps usable -> audio ladder cannot leave half for video, falls back to 32k
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=0.5, target_unit="MB"))
        self.assertEqual(p.audio_kbps, 32)
        self.assertAlmostEqual(p.video_kbps, 0.5e6 * 8 / 60 / 1000 * 0.965 - 32, places=1)
        self.assertFalse(p.achievable)  # at the floor the bitrate is still soft
        # an absurdly small target clamps the video budget and warns
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=0.3, target_unit="MB"))
        self.assertEqual(p.audio_kbps, 32)
        self.assertGreaterEqual(p.video_kbps, core.MIN_VIDEO_KBPS)
        self.assertFalse(p.achievable)
        # 10 s, 1.2 MB -> 964 kbps usable -> 128k audio
        p = core.plan_export(make_info(duration=10.0), EditSettings(target_enabled=True, target_value=1.2))
        self.assertEqual(p.audio_kbps, 128)
        # 60 s, 1.2 MB -> 160 kbps usable -> 64k audio (leaves 96 >= 80)
        p = core.plan_export(make_info(duration=60.0), EditSettings(target_enabled=True, target_value=1.2))
        self.assertEqual(p.audio_kbps, 64)

    def test_choose_audio_kbps(self):
        self.assertEqual(core.choose_video_audio_kbps(1300), 128)
        self.assertEqual(core.choose_video_audio_kbps(200), 96)   # 200-96=104 >= 100
        self.assertEqual(core.choose_video_audio_kbps(160), 64)   # 160-64=96 >= 80
        self.assertEqual(core.choose_video_audio_kbps(40), 32)
        self.assertEqual(core.choose_audio_only_kbps(300, (320, 256, 192, 128, 64)), 256)
        self.assertEqual(core.choose_audio_only_kbps(30, (320, 256, 192, 128, 64)), 64)

    def test_target_tiny_hits_resolution_floor(self):
        info = make_info(duration=30.0, width=1920, height=1080)
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=0.1, target_unit="MB"))
        self.assertGreaterEqual(min(p.width, p.height), core.MIN_SHORT_SIDE)
        self.assertEqual(min(p.width, p.height), core.MIN_SHORT_SIDE)
        self.assertEqual((p.width, p.height), (256, 144))
        self.assertFalse(p.achievable)
        self.assertTrue(p.warnings)

    def test_target_without_audio(self):
        info = make_info(duration=10.0, width=1280, height=720, has_audio=False)
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=2))
        self.assertIsNone(p.audio_kbps)
        self.assertFalse(p.audio_kept)
        self.assertAlmostEqual(p.video_kbps, 2_000_000 * 8 / 10.0 / 1000.0 * 0.965, places=1)

    def test_target_with_muted_audio(self):
        info = make_info(duration=10.0)
        p = core.plan_export(info, EditSettings(target_enabled=True, target_value=2, audio="mute"))
        self.assertIsNone(p.audio_kbps)
        self.assertAlmostEqual(p.video_kbps, 2_000_000 * 8 / 10.0 / 1000.0 * 0.965, places=1)

    def test_audio_only_target_bitrates(self):
        info = make_info(duration=100.0)
        p = core.plan_export(info, EditSettings(fmt="mp3", target_enabled=True, target_value=2, target_unit="MB"))
        # 2 MB / 100 s = 160 kbps * 0.97 = 155.2 -> 128 kbps
        self.assertEqual((p.kind, p.mode, p.audio_kbps), ("audio", "audio", 128))
        self.assertTrue(p.achievable)
        p = core.plan_export(info, EditSettings(fmt="m4a", target_enabled=True, target_value=1, target_unit="MB"))
        # 80 kbps * 0.97 = 77.6 -> 64 kbps
        self.assertEqual(p.audio_kbps, 64)
        p = core.plan_export(info, EditSettings(fmt="mp3", target_enabled=True, target_value=0.05, target_unit="MB"))
        self.assertEqual(p.audio_kbps, 32)
        self.assertFalse(p.achievable)  # 0.4 kbps budget can never be met
        p = core.plan_export(info, EditSettings(fmt="mp3"))
        self.assertEqual((p.mode, p.audio_kbps), ("audio", 192))
        self.assertIsNone(p.geom)

    def test_gif_without_target_is_unchanged(self):
        info = make_info()
        p = core.plan_export(info, EditSettings(fmt="gif", gif_fps=10, resolution=360))
        self.assertEqual((p.kind, p.mode, p.fps), ("gif", "gif", 10.0))
        self.assertFalse(p.audio_kept)
        self.assertIsNone(p.target_bytes)
        self.assertEqual((p.width, p.height), (640, 360))
        self.assertEqual((p.gif_colors, p.gif_dither), (256, "sierra2_4a"))
        self.assertEqual(p.summary_value(), "size varies")

    def test_gif_dims_helper(self):
        self.assertEqual(core._gif_dims_at(1280, 720, 1.0), (1280, 720))
        self.assertEqual(core._gif_dims_at(1280, 720, 0.85), (1088, 612))
        self.assertEqual(core._gif_dims_at(1280, 720, 0.01), (170, 96))  # 96 px short-side floor
        self.assertEqual(core._gif_dims_at(1280, 720, 5.0), (1280, 720))  # never upscales
        w, h = core._gif_dims_at(640, 640, 0.5)
        self.assertEqual((w, h), (320, 320))

    def test_gif_target_balanced_plan(self):
        info = make_info(duration=6.0, width=1280, height=720)
        s = EditSettings(fmt="gif", gif_fps=15, target_enabled=True, target_value=2.0,
                         target_unit="MB", target_strategy="balanced")
        p = core.plan_export(info, s)
        # 2 MB over 6 s at 15 fps -> 21.1 KB/frame; bytes/px >= 0.16 needs <= ~132k px -> 482x272.
        self.assertEqual((p.width, p.height), (482, 272))
        self.assertEqual(p.fps, 15.0)
        self.assertTrue(p.resolution_reduced)
        self.assertEqual(p.fit_from, (1280, 720))
        self.assertEqual(p.target_bytes, 2_000_000)
        self.assertFalse(p.target_ignored)
        self.assertTrue(p.achievable)
        self.assertEqual(p.warnings, [])
        self.assertEqual(p.summary_value(), "≤ 2.00 MB")
        self.assertEqual((p.gif_colors, p.gif_dither), (256, "sierra2_4a"))

    def test_gif_target_keep_resolution_lowers_frame_rate_first(self):
        info = make_info(duration=6.0, width=1280, height=720)
        s = EditSettings(fmt="gif", gif_fps=12, target_enabled=True, target_value=2.5,
                         target_unit="MB", target_strategy="resolution")
        p = core.plan_export(info, s)
        # Frame rate drops 12 -> 7 fps to reach 0.055 bytes/px/frame; resolution stays 1280x720.
        self.assertEqual((p.width, p.height), (1280, 720))
        self.assertEqual(p.fps, 7.0)
        self.assertFalse(p.resolution_reduced)

    def test_gif_target_keep_quality_shrinks_more(self):
        info = make_info(duration=6.0, width=1280, height=720)
        base = dict(fmt="gif", gif_fps=15, target_enabled=True, target_value=2.0, target_unit="MB")
        p_bal = core.plan_export(info, EditSettings(target_strategy="balanced", **base))
        p_qual = core.plan_export(info, EditSettings(target_strategy="quality", **base))
        self.assertEqual((p_bal.width, p_bal.height), (482, 272))
        self.assertEqual((p_qual.width, p_qual.height), (348, 196))
        self.assertLess(p_qual.width * p_qual.height, p_bal.width * p_bal.height)
        self.assertEqual(p_qual.fps, 15.0)

    def test_gif_target_tiny_hits_floor_and_lowers_fps(self):
        info = make_info(duration=6.0, width=1280, height=720)
        s = EditSettings(fmt="gif", gif_fps=15, target_enabled=True, target_value=20,
                         target_unit="KB", target_strategy="balanced")
        p = core.plan_export(info, s)
        self.assertEqual((p.width, p.height), (170, 96))
        self.assertEqual(min(p.width, p.height), core.GIF_MIN_SHORT_SIDE)
        self.assertEqual(p.fps, 5.0)
        self.assertTrue(p.warnings and "tight" in p.warnings[0].lower())
        self.assertEqual(p.summary_value(), "≤ 20.0 KB")

    def test_gif_chain_uses_palette_params(self):
        chain = core.build_video_chain(core.compute_geometry(make_info(), EditSettings()), EditSettings())
        g = core._gif_chain(chain, 10, 64, "bayer:bayer_scale=5")
        self.assertIn("fps=10", g)
        self.assertIn("palettegen=stats_mode=diff:max_colors=64", g)
        self.assertIn("paletteuse=dither=bayer:bayer_scale=5[out]", g)
        self.assertIn("setsar=1", g)
        g2 = core._gif_chain(chain, 12.5)
        self.assertIn("fps=12.5", g2)
        self.assertIn("max_colors=256", g2)
        self.assertIn("dither=sierra2_4a", g2)

    def test_vp9_and_av1_thresholds_are_more_efficient(self):
        info = make_info(duration=30.0, width=1920, height=1080)
        s = dict(target_enabled=True, target_value=10, target_unit="MB")
        p_h264 = core.plan_export(info, EditSettings(target_strategy="balanced", **s))
        p_vp9 = core.plan_export(info, EditSettings(fmt="webm", target_strategy="balanced", **s))
        p_av1 = core.plan_export(info, EditSettings(fmt="webm_av1", target_strategy="balanced", **s))
        self.assertGreaterEqual(p_vp9.width, p_h264.width)
        self.assertGreaterEqual(p_av1.width, p_vp9.width)
        self.assertAlmostEqual(p_av1.video_kbps + p_av1.audio_kbps, 10_000_000 * 8 / 30.0 / 1000.0 * 0.90, places=1)

    def test_plan_exposes_geometry_and_summary(self):
        info = make_info(duration=10.0)
        p = core.plan_export(info, EditSettings(trim_end=4.0, speed=2.0))
        self.assertIsNotNone(p.geom)
        self.assertEqual(p.summary_value().startswith("≈ "), True)
        p2 = core.plan_export(info, EditSettings(target_enabled=True, target_value=3))
        self.assertEqual(p2.summary_value(), "≤ 3.00 MB")

    def test_speed_reduces_duration_but_not_trim_len(self):
        info = make_info(duration=20.0)
        p = core.plan_export(info, EditSettings(trim_start=0, trim_end=12, speed=4.0))
        self.assertEqual(p.trim_len, 12.0)
        self.assertEqual(p.duration, 3.0)

    def test_speed_adds_setpts_filter(self):
        g = core.compute_geometry(make_info(), EditSettings())
        chain = core.build_video_chain(g, EditSettings(speed=2.0))
        self.assertEqual(chain[0], "setpts=(PTS-STARTPTS)/2.000000")
        self.assertNotIn("setpts", " ".join(core.build_video_chain(g, EditSettings(speed=1.0))))
        gif_graph = core._gif_chain(chain, 10)
        self.assertIn("setpts=(PTS-STARTPTS)/2.000000", gif_graph)
        self.assertIn("fps=10", gif_graph)
        self.assertNotIn("format=yuv420p", gif_graph)


# ---------------------------------------------------------------------------
# ffmpeg integration tests
# ---------------------------------------------------------------------------
@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not available")
class IntegrationTests(unittest.TestCase):
    tmpdir = ""
    src = ""
    src_v = ""  # 3 s, no audio

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="snapcut_test_")
        cls.src = os.path.join(cls.tmpdir, "src.mp4")
        cls.src_v = os.path.join(cls.tmpdir, "src_silent.mp4")
        base = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
        subprocess.run(base + ["-t", "3", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", cls.src],
                       check=True, creationflags=core.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                        "-t", "3", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-an", cls.src_v],
                       check=True, creationflags=core.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def out(self, name: str) -> str:
        return os.path.join(self.tmpdir, name)

    def run_export(self, settings: EditSettings, name: str, info=None, cancel=None) -> core.ExportResult:
        info = info or core.probe_media(self.src)
        out = self.out(name)
        if os.path.exists(out):
            os.remove(out)
        return core.export_video(info, settings, out, cancel=cancel)

    def test_probe_source(self):
        info = core.probe_media(self.src)
        self.assertEqual((info.width, info.height), (1280, 720))
        self.assertAlmostEqual(info.duration, 3.0, delta=0.15)
        self.assertAlmostEqual(info.fps, 30.0, delta=0.1)
        self.assertTrue(info.has_audio)
        self.assertEqual(info.video_codec, "h264")
        self.assertEqual(info.audio_codec, "aac")
        silent = core.probe_media(self.src_v)
        self.assertFalse(silent.has_audio)
        with self.assertRaises(core.SnapCutError):
            core.probe_media(self.out("missing.mp4"))
        bogus = self.out("bogus.mp4")
        with open(bogus, "wb") as fh:
            fh.write(b"not a video at all")
        with self.assertRaises(core.SnapCutError):
            core.probe_media(bogus)

    def test_export_trim_crop_bw_text_mute(self):
        s = EditSettings(trim_start=0.5, trim_end=2.0, crop=(280, 0, 720, 720), ratio=(1, 1),
                         bw="classic", brightness=15, contrast=120, audio="mute",
                         text="SnapCut\ntest 100%", text_pos="top-left", text_color="#ffee00")
        res = self.run_export(s, "edit.mp4")
        self.assertTrue(os.path.isfile(res.path))
        self.assertGreater(res.size_bytes, 1000)
        self.assertEqual((res.width, res.height), (720, 720))
        self.assertIsNone(res.target_met)
        video, audio, fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (720, 720))
        self.assertEqual(video["codec_name"], "h264")
        self.assertIsNone(audio)  # audio removed
        self.assertAlmostEqual(float(fmt["duration"]), 1.5, delta=0.12)

    def test_export_pad_fit(self):
        s = EditSettings(trim_end=1.0, ratio=(9, 16), crop_mode="pad", resolution=480, bw="off")
        plan = core.plan_export(core.probe_media(self.src), s)
        res = self.run_export(s, "pad.mp4")
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (plan.width, plan.height))
        self.assertEqual((res.width, res.height), (480, 854))
        self.assertIsNotNone(audio)
        self.assertEqual(audio["codec_name"], "aac")

    def test_export_rotate_and_speed_with_audio(self):
        s = EditSettings(trim_start=0.0, trim_end=2.0, rotation=90, speed=2.0, volume=150, normalize=True)
        res = self.run_export(s, "rot_speed.mp4")
        video, audio, fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (720, 1280))
        self.assertIsNotNone(audio)
        self.assertAlmostEqual(float(fmt["duration"]), 1.0, delta=0.15)
        self.assertEqual(res.attempts, 1)

    def test_export_fit_vertical_plan_dims(self):
        # make a 16:9 source fit inside 9:16 canvas at a low cap and verify real output dims
        s = EditSettings(trim_end=0.6, ratio=(1, 1), crop_mode="pad", resolution=360)
        res = self.run_export(s, "square_pad.mp4")
        video, _a, _f = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (360, 360))
        self.assertEqual((res.width, res.height), (360, 360))

    def test_target_size_balanced_hits_budget_and_drops_resolution(self):
        info = core.probe_media(self.src)  # 3 s, 1280x720
        s = EditSettings(target_enabled=True, target_value=350, target_unit="KB",
                         target_strategy="balanced")
        plan = core.plan_export(info, s)
        self.assertTrue(plan.resolution_reduced)
        self.assertLess(plan.width, 1280)
        res = self.run_export(s, "target_balanced.mp4")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 350_000)
        self.assertGreater(res.size_bytes, 350_000 * 0.80)  # uses most of the budget
        video, audio, fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (plan.width, plan.height))
        self.assertEqual((res.width, res.height), (plan.width, plan.height))
        self.assertIsNotNone(audio)
        self.assertAlmostEqual(float(fmt["duration"]), 3.0, delta=0.15)
        self.assertLessEqual(res.attempts, 3)

    def test_target_size_keep_resolution_keeps_dims(self):
        info = core.probe_media(self.src)
        s = EditSettings(target_enabled=True, target_value=350, target_unit="KB",
                         target_strategy="resolution")
        plan = core.plan_export(info, s)
        self.assertFalse(plan.resolution_reduced)
        self.assertEqual((plan.width, plan.height), (1280, 720))
        res = self.run_export(s, "target_resolution.mp4")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 350_000)
        video, _a, _f = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (1280, 720))

    def test_target_size_keep_quality_shrinks_more(self):
        info = core.probe_media(self.src)
        base = dict(target_enabled=True, target_value=350, target_unit="KB", trim_end=2.0)
        p_bal = core.plan_export(info, EditSettings(target_strategy="balanced", **base))
        p_qual = core.plan_export(info, EditSettings(target_strategy="quality", **base))
        self.assertLess(p_qual.width, p_bal.width)
        res = self.run_export(EditSettings(target_strategy="quality", **base), "target_quality.mp4")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 350_000)
        self.assertEqual((res.width, res.height), (p_qual.width, p_qual.height))

    def test_target_size_tiny_goes_to_floor(self):
        # 20 KB for the full 3 s silent clip -> ~51 kbps, which starves every rung down to the floor.
        s = EditSettings(trim_end=3.0, target_enabled=True, target_value=20, target_unit="KB", audio="mute")
        plan = core.plan_export(core.probe_media(self.src), s)
        self.assertEqual((plan.width, plan.height), (256, 144))
        self.assertEqual(min(plan.width, plan.height), core.MIN_SHORT_SIDE)
        self.assertTrue(plan.achievable)  # at 256x144 the bitrate is workable again
        res = self.run_export(s, "target_tiny.mp4")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 20_000)
        self.assertEqual((res.width, res.height), (plan.width, plan.height))

    def test_export_webm_vp9_target(self):
        s = EditSettings(trim_end=1.0, fmt="webm", target_enabled=True, target_value=150, target_unit="KB")
        plan = core.plan_export(core.probe_media(self.src), s)
        res = self.run_export(s, "target_vp9.webm")
        self.assertTrue(res.target_met, f"size {res.size_bytes} plan {plan.video_kbps}")
        self.assertLessEqual(res.size_bytes, 150_000)
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "vp9")
        self.assertEqual(audio["codec_name"], "opus")
        self.assertEqual((video["width"], video["height"]), (plan.width, plan.height))

    def test_export_webm_av1_crf(self):
        s = EditSettings(trim_end=1.0, fmt="webm_av1", quality=26, audio="keep")
        res = self.run_export(s, "crf_av1.webm")
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "av1")
        self.assertEqual(audio["codec_name"], "opus")
        self.assertGreater(res.size_bytes, 1000)

    def test_export_webm_av1_target(self):
        s = EditSettings(trim_end=1.5, fmt="webm_av1", target_enabled=True, target_value=150, target_unit="KB")
        plan = core.plan_export(core.probe_media(self.src), s)
        res = self.run_export(s, "target_av1.webm")
        self.assertTrue(res.target_met, f"size {res.size_bytes}")
        self.assertLessEqual(res.size_bytes, 150_000)
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "av1")
        self.assertEqual(audio["codec_name"], "opus")
        self.assertEqual((video["width"], video["height"]), (plan.width, plan.height))

    def test_export_text_with_special_characters(self):
        # Apostrophes, quotes, colons, commas, brackets, dollars and percent must pass through
        # the drawtext textfile untouched (expansion=none).
        text = "It's \"100%\" ok: a,b [c] $HOME\n'quoted' \\ path"
        s = EditSettings(trim_end=0.8, text=text, text_pos="top-right", speed=1.5,
                         normalize=True, volume=130, bw="sepia", brightness=-10, contrast=130)
        res = self.run_export(s, "tricky_text.mp4")
        video, audio, fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (1280, 720))
        self.assertIsNotNone(audio)
        self.assertAlmostEqual(float(fmt["duration"]), 0.8 / 1.5, delta=0.2)

    def test_export_mov(self):
        s = EditSettings(trim_end=0.8, fmt="mov")
        res = self.run_export(s, "clip.mov")
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(audio["codec_name"], "aac")

    def test_export_gif(self):
        s = EditSettings(trim_start=0.0, trim_end=1.0, fmt="gif", gif_fps=10, resolution=360, speed=2.0)
        info = core.probe_media(self.src)
        plan = core.plan_export(info, s)
        self.assertEqual((plan.width, plan.height), (640, 360))
        res = self.run_export(s, "anim.gif", info=info)
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "gif")
        self.assertIsNone(audio)
        self.assertEqual((video["width"], video["height"]), (640, 360))
        self.assertGreater(res.size_bytes, 2000)
        self.assertIsNone(res.target_met)  # no target requested
        self.assertEqual(res.attempts, 1)

    def test_export_gif_target_testsrc(self):
        # Complex synthetic clip: planner picks a starting resolution, trial encodes verify the size.
        info = core.probe_media(self.src)
        s = EditSettings(trim_end=3.0, fmt="gif", gif_fps=15, target_enabled=True,
                         target_value=350, target_unit="KB", target_strategy="balanced")
        plan = core.plan_export(info, s)
        self.assertEqual((plan.kind, plan.mode), ("gif", "gif"))
        self.assertIsNone(plan.audio_kbps)
        self.assertIsNotNone(plan.target_bytes)
        self.assertLessEqual(plan.width, 1280)
        res = self.run_export(s, "target.gif", info=info)
        self.assertTrue(res.target_met, f"size {res.size_bytes} plan {plan.width}x{plan.height}@{plan.fps}")
        self.assertLessEqual(res.size_bytes, 350_000)
        self.assertGreater(res.size_bytes, 350_000 * 0.55)  # uses the budget, not needlessly tiny
        self.assertGreaterEqual(res.attempts, 1)
        self.assertLessEqual(res.attempts, core.GIF_MAX_TRIALS)
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "gif")
        self.assertIsNone(audio)
        self.assertEqual((video["width"], video["height"]), (res.plan.width, res.plan.height))
        self.assertEqual((video["width"], video["height"]), (res.width, res.height))
        self.assertIsInstance(res.plan.fps, float)  # integer-valued float, printed with %g
        self.assertGreaterEqual(res.plan.fps, core.GIF_MIN_FPS)
        self.assertLessEqual(res.plan.fps, 15.0)

    def test_export_gif_target_gradients_needs_shrink_pass(self):
        # The bundled gradient clip is expensive to GIF-encode (dithered gradients), so the
        # planner's starting size overshoots and the exporter must shrink in a second trial.
        sample = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "sample.mp4")
        info = core.probe_media(sample)
        s = EditSettings(trim_start=0.0, trim_end=2.0, fmt="gif", gif_fps=15, target_enabled=True,
                         target_value=500, target_unit="KB", target_strategy="balanced")
        plan = core.plan_export(info, s)
        res = self.run_export(s, "target_grad.gif", info=info)
        self.assertTrue(res.target_met, f"size {res.size_bytes} dims {res.width}x{res.height}@{res.plan.fps}")
        self.assertLessEqual(res.size_bytes, 500_000)
        self.assertGreaterEqual(res.size_bytes, 500_000 * 0.60)
        self.assertGreaterEqual(res.attempts, 2, "gradient start should overshoot and be shrunk")
        self.assertLess(res.width * res.height, plan.width * plan.height)
        video, audio, _fmt = streams_of(res.path)
        self.assertEqual(video["codec_name"], "gif")
        self.assertIsNone(audio)
        self.assertEqual((video["width"], video["height"]), (res.width, res.height))

    def test_export_gif_target_tiny_falls_back_to_palette(self):
        sample = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "sample.mp4")
        info = core.probe_media(sample)
        s = EditSettings(trim_start=0.0, trim_end=1.0, fmt="gif", gif_fps=10, target_enabled=True,
                         target_value=20, target_unit="KB", target_strategy="balanced")
        plan = core.plan_export(info, s)
        self.assertEqual(min(plan.width, plan.height), core.GIF_MIN_SHORT_SIDE)
        res = self.run_export(s, "target_tiny.gif", info=info)
        self.assertTrue(res.target_met, f"size {res.size_bytes} colors {res.plan.gif_colors} fps {res.plan.fps}")
        self.assertLessEqual(res.size_bytes, 20_000)
        self.assertLessEqual(res.plan.gif_colors, 128)  # had to give up palette colours
        self.assertGreaterEqual(res.attempts, 3)
        self.assertEqual(res.plan.fps, float(core.GIF_MIN_FPS))
        video, _audio, _fmt = streams_of(res.path)
        self.assertEqual((video["width"], video["height"]), (res.width, res.height))

    def test_export_gif_target_cancel(self):
        info = core.probe_media(self.src)
        out = self.out("gif_cancel.gif")
        if os.path.exists(out):
            os.remove(out)
        ev = threading.Event()
        ev.set()
        s = EditSettings(trim_end=1.0, fmt="gif", target_enabled=True, target_value=100, target_unit="KB")
        with self.assertRaises(core.ExportCancelled):
            core.export_video(info, s, out, cancel=ev)
        self.assertFalse(os.path.exists(out))

    def test_export_audio_only_mp3_m4a(self):
        info = core.probe_media(self.src)
        s = EditSettings(trim_start=0.0, trim_end=2.0, fmt="mp3", speed=2.0, volume=80)
        res = self.run_export(s, "audio.mp3", info=info)
        video, audio, fmt = streams_of(res.path)
        self.assertIsNone(video)
        self.assertEqual(audio["codec_name"], "mp3")
        self.assertAlmostEqual(float(fmt["duration"]), 1.0, delta=0.15)
        # targeted m4a: 1.5 s, 40 KB -> usable 206 kbps -> 192 kbps
        s = EditSettings(trim_start=0.0, trim_end=1.5, fmt="m4a", target_enabled=True,
                         target_value=36, target_unit="KB")
        plan = core.plan_export(info, s)
        self.assertEqual(plan.audio_kbps, 160)  # 36 KB * 8 / 1.5 s * 0.97 = 186.2 -> 160
        res = self.run_export(s, "audio.m4a", info=info)
        video, audio, fmt = streams_of(res.path)
        self.assertIsNone(video)
        self.assertEqual(audio["codec_name"], "aac")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 36_000)

    def test_export_audio_only_requires_audio(self):
        info = core.probe_media(self.src_v)
        with self.assertRaises(ValueError):
            core.plan_export(info, EditSettings(fmt="mp3"))

    def test_export_silent_source_and_mute(self):
        info = core.probe_media(self.src_v)
        s = EditSettings(trim_end=0.8, audio="keep", target_enabled=True, target_value=120,
                         target_unit="KB", target_strategy="resolution")
        res = self.run_export(s, "silent.mp4", info=info)
        video, audio, _fmt = streams_of(res.path)
        self.assertIsNone(audio)
        self.assertTrue(res.target_met)
        self.assertTrue(any("no audio" in w.lower() for w in res.warnings))

    def test_export_target_met_reports_size(self):
        s = EditSettings(trim_end=1.0, target_enabled=True, target_value=200, target_unit="KB",
                         target_strategy="balanced")
        res = self.run_export(s, "under.mp4")
        self.assertTrue(res.target_met)
        self.assertLessEqual(res.size_bytes, 200_000)
        self.assertEqual(res.plan.target_bytes, 200_000)

    def test_cancel_before_start_leaves_no_file(self):
        info = core.probe_media(self.src)
        out = self.out("cancelled.mp4")
        if os.path.exists(out):
            os.remove(out)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(core.ExportCancelled):
            core.export_video(info, EditSettings(trim_end=1.0), out, cancel=ev)
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
