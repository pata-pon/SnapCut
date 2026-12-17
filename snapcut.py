"""SnapCut core — probing, edit geometry, filter graphs, target-size planning and export.

Pure Python (no Qt) so the GUI, unit tests and any scripting share one engine.
All heavy lifting is delegated to ffmpeg / ffprobe, which SnapCut bundles in
its portable build and otherwise finds on PATH.

Headline feature: *fit under a maximum file size* — SnapCut decides whether to
spend the budget on compression quality or drop output resolution, and never
upscales.  The algorithm is documented in docs/TARGET_SIZE.md.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

APP_NAME = "SnapCut"

# SnapScale-family palette so the sibling apps look like one family.
THEMES = {
    "light": {
        "bg": "#eceff3", "panel": "#ffffff", "panel2": "#ffffff", "hover": "#f0f2f6",
        "line": "#d5dbe3", "text": "#1e2430", "muted": "#68707d",
        "accent": "#2563eb", "accent_dark": "#1d4ed8", "green": "#16a34a", "red": "#dc2626",
        "preview_bg": "#e3e7ee", "inset": "#ffffff", "trough": "#dfe4ec",
        "card": "#eaf0fe", "scroll_thumb": "#c3cad4", "scroll_trough": "#eef0f3",
        "bar": "#1c2230", "bar_text": "#f4f6fb", "bar_muted": "#aab3c5", "bar_line": "#343c50",
    },
    "dark": {
        "bg": "#101216", "panel": "#191c21", "panel2": "#22262e", "hover": "#2b313c",
        "line": "#2c313a", "text": "#e9ebef", "muted": "#9aa3af",
        "accent": "#4c8dff", "accent_dark": "#2f6fe4", "green": "#4ade80", "red": "#f87171",
        "preview_bg": "#0a0c0f", "inset": "#191c21", "trough": "#262b33",
        "card": "#1b2740", "scroll_thumb": "#454e5c", "scroll_trough": "#14171c",
        "bar": "#0d1016", "bar_text": "#eef1f6", "bar_muted": "#8f99aa", "bar_line": "#242a36",
    },
}

# Aspect ratio presets: key -> (width, height, label). "original" means free/original.
RATIO_PRESETS: dict[str, tuple[int, int, str]] = {
    "original": (0, 0, "Original"),
    "16:9": (16, 9, "16:9"),
    "9:16": (9, 16, "9:16"),
    "1:1": (1, 1, "1:1"),
    "4:5": (4, 5, "4:5"),
    "4:3": (4, 3, "4:3"),
    "21:9": (21, 9, "21:9"),
}

CROP_MODES = ("crop", "pad")  # Crop (fill)  |  Fit (pad)
CROP_MODE_LABELS = {"crop": "Crop (fill)", "pad": "Fit (pad)"}

BW_MODES = ("off", "classic", "high", "sepia")
BW_LABELS = {
    "off": "Off",
    "classic": "Classic Grayscale",
    "high": "High-Contrast Mono",
    "sepia": "Sepia",
}

TEXT_POSITIONS = (
    "top-left", "top-center", "top-right",
    "middle-left", "center", "middle-right",
    "bottom-left", "bottom-center", "bottom-right",
)
TEXT_POSITION_LABELS = {
    "top-left": "Top left", "top-center": "Top center", "top-right": "Top right",
    "middle-left": "Middle left", "center": "Center", "middle-right": "Middle right",
    "bottom-left": "Bottom left", "bottom-center": "Bottom center", "bottom-right": "Bottom right",
}

AUDIO_MODES = ("keep", "mute")  # keep | remove
SPEED_MIN, SPEED_MAX = 0.25, 4.0
BRIGHTNESS_MIN, BRIGHTNESS_MAX = -100, 100
CONTRAST_MIN, CONTRAST_MAX = 50, 200
VOLUME_MAX = 200
QUALITY_MIN, QUALITY_MAX = 14, 34
GIF_FPS_CHOICES = (8, 10, 12, 15, 20, 25, 30)

# Resolution presets cap the *short side* (the "p" number): 1080p ⇒ ≤1920×1080
# landscape or ≤1080×1920 portrait. None = source (no cap). Never upscales.
RESOLUTION_CHOICES: list[tuple[str, int | None]] = [
    ("Source", None), ("2160p", 2160), ("1440p", 1440), ("1080p", 1080),
    ("720p", 720), ("480p", 480), ("360p", 360), ("Custom…", -1),
]

STRATEGIES = ("balanced", "resolution", "quality")
STRATEGY_LABELS = {
    "balanced": "Balanced",
    "resolution": "Keep resolution",
    "quality": "Keep quality",
}
STRATEGY_HINTS = {
    "balanced": "Keep full resolution while quality stays decent; shrink when the bitrate would get starved.",
    "resolution": "Spend the budget on compression first; only shrink resolution as a last resort.",
    "quality": "Never let quality drop — hit the size purely by shrinking pixel dimensions.",
}

# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FormatInfo:
    key: str
    label: str
    ext: str
    kind: str                 # "video" | "gif" | "audio"
    vcodec: str = ""
    acodec: str = ""
    target_safe: float = 0.965   # share of the byte budget handed to the encoders
    audio_ladder: tuple = ()     # audio-only target bitrates (kbps), high -> low


FORMATS: dict[str, FormatInfo] = {
    "mp4": FormatInfo("mp4", "MP4 (H.264 + AAC)", "mp4", "video", "libx264", "aac", 0.965),
    "mov": FormatInfo("mov", "MOV (H.264 + AAC)", "mov", "video", "libx264", "aac", 0.965),
    "webm": FormatInfo("webm", "WebM (VP9 + Opus)", "webm", "video", "libvpx-vp9", "libopus", 0.965),
    "webm_av1": FormatInfo("webm_av1", "WebM (AV1 + Opus)", "webm", "video", "libsvtav1", "libopus", 0.90),
    "gif": FormatInfo("gif", "GIF (animated)", "gif", "gif"),
    "mp3": FormatInfo("mp3", "MP3 (audio only)", "mp3", "audio", acodec="libmp3lame", target_safe=0.97,
                      audio_ladder=(320, 256, 224, 192, 160, 128, 112, 96, 80, 64, 56, 48, 40, 32)),
    "m4a": FormatInfo("m4a", "M4A (audio only)", "m4a", "audio", acodec="aac", target_safe=0.97,
                      audio_ladder=(256, 192, 160, 128, 96, 80, 64, 48, 32)),
}

# Video audio bitrate ladder (kbps) for the three video containers.
VIDEO_AUDIO_LADDER = (128, 96, 64, 32)

# Minimum bits-per-pixel-per-frame SnapCut tolerates before it drops resolution.
# (strategy -> bpp threshold).  Lower thresholds = more willing to compress hard.
BPP_THRESHOLDS: dict[str, dict[str, float]] = {
    "libx264":    {"balanced": 0.040, "quality": 0.075, "resolution": 0.010},
    "libvpx-vp9": {"balanced": 0.028, "quality": 0.052, "resolution": 0.007},
    "libsvtav1":  {"balanced": 0.022, "quality": 0.042, "resolution": 0.005},
}

# Rough bits-per-pixel at CRF 20 (quality slider 20) for the size estimator.
_CRF20_BPP = {"libx264": 0.070, "libvpx-vp9": 0.050, "libsvtav1": 0.038}

# ---- GIF size fitting ------------------------------------------------------
# GIF has no bitrate knob: it is palette + LZW compressed, so SnapCut fits the
# budget by trading resolution, frame rate and palette/dither, verified with
# trial encodes.  The planner's bytes-per-pixel-per-frame thresholds only pick
# the starting point; the exporter measures the real file and refines.
GIF_MIN_SHORT_SIDE = 96
GIF_MIN_FPS = 5
GIF_MAX_TRIALS = 7
GIF_SAFETY = 0.95
GIF_BPP_THRESHOLDS: dict[str, float] = {"balanced": 0.16, "quality": 0.30, "resolution": 0.055}
# Palette / dither fallback ladder used when resolution and frame rate are at the floor.
GIF_COLOR_FALLBACK: tuple[tuple[int, str], ...] = (
    (128, "sierra2_4a"),
    (64, "bayer:bayer_scale=5"),
    (32, "bayer:bayer_scale=5"),
    (16, "none"),
)
STRATEGY_HINTS_GIF = {
    "balanced": "Shrink resolution first, then frame rate, then palette size — trial encodes verify the real file size.",
    "resolution": "Keep the starting resolution as long as possible: lower the frame rate and palette first, shrink pixels last.",
    "quality": "Keep the starting frame rate and a 256-colour dithered palette; fit the size purely by shrinking pixel dimensions.",
}

MIN_SHORT_SIDE = 144       # planner never shrinks the short side below this
MIN_VIDEO_KBPS = 8.0       # sanity floor for the video budget
MIN_TRIM = 0.02            # seconds

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".mpg", ".mpeg",
    ".ts", ".m2ts", ".mts", ".3gp", ".ogv", ".vob", ".asf", ".divx",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def even(n: float) -> int:
    """Nearest positive even integer, halves rounded up (min 2)."""
    return max(2, int(math.floor(n / 2.0 + 0.5)) * 2)


def even_floor(n: float) -> int:
    """Largest even integer <= n (min 2)."""
    return max(2, (int(math.floor(n + 1e-9)) // 2) * 2)


def hex_to_rgb(value: str) -> tuple[int, int, int] | None:
    """'#rrggbb' -> (r, g, b); None when invalid."""
    if not isinstance(value, str):
        return None
    s = value.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return None


def rgb_to_hex(rgb: Iterable[int]) -> str:
    r, g, b = (int(clamp(c, 0, 255)) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def format_time(seconds: float) -> str:
    """Seconds -> 'm:ss.cc' (or 'h:mm:ss.cc' for long videos)."""
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    if h:
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"
    return f"{m}:{s:02d}.{cs:02d}"


def format_size(num_bytes: float) -> str:
    """Human friendly size using decimal units (KB = 1000 bytes, like SnapScale)."""
    if num_bytes is None:
        return "—"
    n = float(num_bytes)
    if n < 1000:
        return f"{int(round(n))} B"
    if n < 1_000_000:
        return f"{n / 1000:.1f} KB"
    if n < 1_000_000_000:
        return f"{n / 1_000_000:.2f} MB"
    return f"{n / 1_000_000_000:.2f} GB"


def target_bytes_from_settings(settings: "EditSettings") -> int:
    unit = "KB" if str(getattr(settings, "target_unit", "MB")).upper() == "KB" else "MB"
    mult = 1000 if unit == "KB" else 1_000_000
    value = float(getattr(settings, "target_value", 0) or 0)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Target size must be greater than zero.")
    return int(round(value * mult))


# ---------------------------------------------------------------------------
# Locating ffmpeg / ffprobe and bundled assets
# ---------------------------------------------------------------------------
def app_dir() -> Path:
    """Folder of the exe (frozen) or of snapcut.py (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(relative: str) -> Path:
    """Resolve a bundled asset both in source runs and PyInstaller builds."""
    rel = Path(relative)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel)
    candidates.append(app_dir() / rel)
    candidates.append(app_dir() / "_internal" / rel)
    candidates.append(Path(__file__).resolve().parent / rel)
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _find_tool(name: str) -> str | None:
    exe = name + (".exe" if IS_WINDOWS else "")
    seen: set[Path] = set()
    candidates: list[Path] = [
        app_dir() / exe,
        app_dir() / "bin" / exe,
        app_dir() / "ffmpeg" / exe,
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, Path(meipass) / exe)
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        if c.is_file():
            return str(c)
    return shutil.which(name)


def find_ffmpeg() -> str | None:
    return _find_tool("ffmpeg")


def find_ffprobe() -> str | None:
    return _find_tool("ffprobe")


class SnapCutError(Exception):
    """Base error with a user-presentable message."""


class ExportCancelled(SnapCutError):
    """Raised when a running export is cancelled."""


# ---------------------------------------------------------------------------
# Media probing
# ---------------------------------------------------------------------------
@dataclass
class MediaInfo:
    path: str
    duration: float
    width: int
    height: int
    rotation: int = 0            # container/display-matrix rotation in degrees
    fps: float = 30.0
    has_audio: bool = False
    audio_channels: int = 0
    audio_sample_rate: int = 0
    video_codec: str = ""
    audio_codec: str = ""
    bit_rate: int = 0
    size_bytes: int = 0
    container: str = ""
    title: str = ""

    @property
    def display_size(self) -> tuple[int, int]:
        """Size after the container's rotation metadata is applied."""
        if self.rotation % 180 == 90:
            return self.height, self.width
        return self.width, self.height

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


def _parse_fraction(text: str, default: float) -> float:
    if not text:
        return default
    try:
        if "/" in str(text):
            num, den = str(text).split("/", 1)
            num_f, den_f = float(num), float(den)
            if den_f == 0:
                return default
            val = num_f / den_f
        else:
            val = float(text)
    except (ValueError, TypeError):
        return default
    if not math.isfinite(val) or val <= 0:
        return default
    return val


def probe_media(path: str, ffprobe: str | None = None) -> MediaInfo:
    """Read stream metadata via ffprobe.  Raises SnapCutError on failure."""
    if not path or not os.path.isfile(path):
        raise SnapCutError(f"File not found: {path}")
    exe = ffprobe or find_ffprobe()
    if not exe:
        raise SnapCutError("ffprobe was not found. Install FFmpeg or keep ffprobe.exe next to SnapCut.")
    cmd = [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, timeout=60)
    except OSError as exc:
        raise SnapCutError(f"Could not run ffprobe: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SnapCutError("ffprobe timed out while reading this file.") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        msg = detail[-1] if detail else "unrecognised media"
        raise SnapCutError(f"Could not read this file as video: {msg}")
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise SnapCutError("ffprobe returned unreadable metadata.") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video = None
    for s in streams:
        if s.get("codec_type") != "video":
            continue
        if (s.get("disposition") or {}).get("attached_pic"):
            continue  # cover art
        if not s.get("width") or not s.get("height"):
            continue
        video = s
        break
    if video is None:
        raise SnapCutError("No video stream found in this file.")

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    rotation = 0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            try:
                rotation = int(round(float(side["rotation"])))
            except (TypeError, ValueError):
                rotation = 0
            break
    else:
        tags = video.get("tags") or {}
        if "rotate" in tags:
            try:
                rotation = int(round(float(tags["rotate"])))
            except (TypeError, ValueError):
                rotation = 0
    rotation %= 360

    fps = _parse_fraction(video.get("avg_frame_rate"), 0.0)
    if fps <= 0 or fps > 240:
        fps = _parse_fraction(video.get("r_frame_rate"), 30.0)
    fps = clamp(fps, 1.0, 240.0)

    duration = 0.0
    for src in (fmt.get("duration"), video.get("duration")):
        try:
            val = float(src)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val) and val > 0:
            duration = val
            break
    if duration <= 0:
        raise SnapCutError("Could not determine the video's duration.")

    try:
        size_bytes = int(fmt.get("size") or os.path.getsize(path))
    except (TypeError, ValueError, OSError):
        size_bytes = 0
    try:
        bit_rate = int(fmt.get("bit_rate") or video.get("bit_rate") or 0)
    except (TypeError, ValueError):
        bit_rate = 0
    tags = fmt.get("tags") or {}
    title = str(tags.get("title") or "")

    return MediaInfo(
        path=path,
        duration=duration,
        width=int(video.get("width")),
        height=int(video.get("height")),
        rotation=rotation,
        fps=fps,
        has_audio=audio is not None,
        audio_channels=int(audio.get("channels") or 0) if audio else 0,
        audio_sample_rate=int(audio.get("sample_rate") or 0) if audio else 0,
        video_codec=str(video.get("codec_name") or ""),
        audio_codec=str(audio.get("codec_name") or "") if audio else "",
        bit_rate=bit_rate,
        size_bytes=size_bytes,
        container=str(fmt.get("format_name") or ""),
        title=title,
    )


# ---------------------------------------------------------------------------
# Edit settings (the whole UI state that affects the output)
# ---------------------------------------------------------------------------
@dataclass
class EditSettings:
    # Trim (source-time seconds)
    trim_start: float = 0.0
    trim_end: float | None = None      # None = until the end of the source
    # Speed
    speed: float = 1.0
    # Orientation (applied on top of container rotation metadata)
    rotation: int = 0                  # 0 / 90 / 180 / 270 clockwise
    flip_h: bool = False
    flip_v: bool = False
    # Crop rect (x, y, w, h) in the rotated view's pixel space; None = full frame
    crop: tuple[int, int, int, int] | None = None
    ratio: tuple[int, int] | None = None      # None = Original / free
    crop_mode: str = "crop"                   # "crop" (fill) | "pad" (fit)
    # Look
    bw: str = "off"                           # off | classic | high | sepia
    brightness: int = 0                       # -100..100
    contrast: int = 100                       # 50..200
    # Text overlay
    text: str = ""
    text_pos: str = "bottom-center"
    text_size: float = 6.0                    # % of output height
    text_color: str = "#ffffff"
    # Audio
    audio: str = "keep"                       # keep | mute
    volume: int = 100                         # 0..200 (%)
    normalize: bool = False
    # Output
    fmt: str = "mp4"
    resolution: int | None = None             # cap on short side in px; None = source
    quality: int = 20                         # CRF-equivalent (x264 scale) when not targeting size
    gif_fps: int = 12
    target_enabled: bool = False
    target_value: float = 8.0
    target_unit: str = "MB"                   # KB (1000 bytes) | MB (1_000_000 bytes)
    target_strategy: str = "balanced"         # balanced | resolution | quality


# ---------------------------------------------------------------------------
# Geometry: view space, crop rect, canvas and output dimensions
# ---------------------------------------------------------------------------
def view_dims(info: MediaInfo, rotation: int) -> tuple[int, int]:
    """Display-oriented size (container rotation applied) plus user rotation."""
    w, h = info.display_size
    if int(rotation) % 180 == 90:
        return h, w
    return w, h


def normalize_crop(crop, view_w: int, view_h: int) -> tuple[int, int, int, int]:
    """Clamp a crop rect into bounds and snap it to even pixels (x, y, w, h)."""
    max_w = even_floor(view_w)
    max_h = even_floor(view_h)
    if crop is None:
        return (0, 0, max_w, max_h)
    try:
        x, y, w, h = (float(v) for v in crop)
    except (TypeError, ValueError):
        return (0, 0, max_w, max_h)
    w = even_floor(clamp(w, 2, max_w))
    h = even_floor(clamp(h, 2, max_h))
    x = int(clamp(int(round(x)), 0, max(0, view_w - w)))
    y = int(clamp(int(round(y)), 0, max(0, view_h - h)))
    x -= x % 2
    y -= y % 2
    if x + w > view_w:
        x = max(0, (view_w - w) & ~1)
    if y + h > view_h:
        y = max(0, (view_h - h) & ~1)
    return (int(x), int(y), int(w), int(h))


def crop_is_full(crop, view_w: int, view_h: int) -> bool:
    return normalize_crop(crop, view_w, view_h) == (0, 0, even_floor(view_w), even_floor(view_h))


def max_centered_rect(view_w: int, view_h: int, ratio: tuple[int, int]) -> tuple[int, int, int, int]:
    """Largest centered even-pixel rect with the given aspect ratio inside the view."""
    rw, rh = ratio
    r = float(rw) / float(rh)
    max_w, max_h = even_floor(view_w), even_floor(view_h)
    w = max_w
    h = even_floor(w / r)
    if h > max_h:
        h = max_h
        w = even_floor(h * r)
    w = even_floor(min(w, max_w))
    h = even_floor(min(h, max_h))
    x = ((view_w - w) // 2) & ~1
    y = ((view_h - h) // 2) & ~1
    return normalize_crop((x, y, w, h), view_w, view_h)


def fit_rect_to_ratio(rect, ratio: tuple[int, int] | None, view_w: int, view_h: int,
                      min_size: float = 16.0) -> tuple[int, int, int, int]:
    """Reshape rect around its centre so it matches ratio, keeping it inside the view."""
    if ratio is None:
        return normalize_crop(rect, view_w, view_h)
    r = float(ratio[0]) / float(ratio[1])
    x, y, w, h = (float(v) for v in rect)
    cx, cy = x + w / 2.0, y + h / 2.0
    if w / max(h, 1e-6) > r:
        h = w / r
    else:
        w = h * r
    # Shrink to fit bounds if needed
    if w > view_w:
        w = float(view_w)
        h = w / r
    if h > view_h:
        h = float(view_h)
        w = h * r
    if w < min_size:
        w = min_size
        h = w / r
    if h < min_size:
        h = min_size
        w = h * r
    if w > view_w or h > view_h:
        # min_size cannot fit; fall back to the largest centered rect
        return max_centered_rect(view_w, view_h, ratio)
    x = clamp(cx - w / 2.0, 0, view_w - w)
    y = clamp(cy - h / 2.0, 0, view_h - h)
    return normalize_crop((x, y, w, h), view_w, view_h)


def move_crop(rect, dx: float, dy: float, view_w: int, view_h: int) -> tuple[float, float, float, float]:
    """Translate a crop rect, keeping it inside the view.  Returns floats (x, y, w, h)."""
    x, y, w, h = (float(v) for v in rect)
    x = clamp(x + dx, 0.0, max(0.0, view_w - w))
    y = clamp(y + dy, 0.0, max(0.0, view_h - h))
    return (x, y, w, h)


CORNER_HANDLES = ("nw", "ne", "se", "sw")


def resize_crop(origin, handle: str, px: float, py: float, ratio: tuple[int, int] | None,
                view_w: int, view_h: int, min_size: float = 24.0) -> tuple[float, float, float, float]:
    """Resize a crop rect by dragging one corner handle to pointer (px, py) in view coords.

    The opposite corner stays put.  With a ratio lock the rect scales uniformly so the
    aspect ratio is preserved; without one the width and height follow the pointer.
    Returns floats (x, y, w, h) clamped inside the view (normalise before committing).
    """
    x0, y0, w0, h0 = (float(v) for v in origin)
    max_w = float(even_floor(view_w))
    max_h = float(even_floor(view_h))
    w0 = clamp(w0, 2.0, max_w)
    h0 = clamp(h0, 2.0, max_h)

    if handle == "se":
        anchor_x, anchor_y, sx, sy = x0, y0, 1.0, 1.0
        raw_w, raw_h, avail_w, avail_h = px - anchor_x, py - anchor_y, max_w - anchor_x, max_h - anchor_y
    elif handle == "nw":
        anchor_x, anchor_y, sx, sy = x0 + w0, y0 + h0, -1.0, -1.0
        raw_w, raw_h, avail_w, avail_h = anchor_x - px, anchor_y - py, anchor_x, anchor_y
    elif handle == "ne":
        anchor_x, anchor_y, sx, sy = x0, y0 + h0, 1.0, -1.0
        raw_w, raw_h, avail_w, avail_h = px - anchor_x, anchor_y - py, max_w - anchor_x, anchor_y
    else:  # "sw"
        anchor_x, anchor_y, sx, sy = x0 + w0, y0, -1.0, 1.0
        raw_w, raw_h, avail_w, avail_h = anchor_x - px, py - anchor_y, anchor_x, max_h - anchor_y

    avail_w = max(avail_w, 2.0)
    avail_h = max(avail_h, 2.0)

    if ratio is not None:
        r = float(ratio[0]) / float(ratio[1])
        # Uniform scale relative to the origin rect: grow if either raw dimension grows,
        # shrink only once both raw dimensions shrink below the current size.
        s_raw = max(raw_w / w0, raw_h / h0)
        s_max = min(avail_w / w0, avail_h / h0)
        s_min = max(2.0 / w0, 2.0 / h0)
        if min_size > 0:
            # keep the smaller side at least min_size where possible
            s_min = max(s_min, min_size / min(w0, h0))
        s = clamp(s_raw, min(s_min, s_max), s_max)
        w, h = w0 * s, h0 * s
        # Snap the driven dimension so the committed rect keeps the exact ratio closely
        if w / h > r:
            h = w / r
        else:
            w = h * r
    else:
        w = clamp(raw_w, min(min_size, avail_w), avail_w)
        h = clamp(raw_h, min(min_size, avail_h), avail_h)

    x = anchor_x if sx > 0 else anchor_x - w
    y = anchor_y if sy > 0 else anchor_y - h
    return (clamp(x, 0.0, max(0.0, max_w - w)), clamp(y, 0.0, max(0.0, max_h - h)), w, h)


def rotate_crop_cw(rect, view_w: int, view_h: int) -> tuple[int, int, int, int]:
    """Map a crop rect into the frame after rotating the view 90° clockwise."""
    x, y, w, h = normalize_crop(rect, view_w, view_h)
    # New frame: view_h x view_w
    return normalize_crop((view_h - (y + h), x, h, w), view_h, view_w)


def rotate_crop_ccw(rect, view_w: int, view_h: int) -> tuple[int, int, int, int]:
    """Map a crop rect into the frame after rotating the view 90° counter-clockwise."""
    x, y, w, h = normalize_crop(rect, view_w, view_h)
    return normalize_crop((y, view_w - (x + w), h, w), view_h, view_w)


def flip_crop(rect, view_w: int, view_h: int, horizontal: bool = True) -> tuple[int, int, int, int]:
    """Mirror a crop rect horizontally or vertically inside the view."""
    x, y, w, h = normalize_crop(rect, view_w, view_h)
    if horizontal:
        return normalize_crop((view_w - (x + w), y, w, h), view_w, view_h)
    return normalize_crop((x, view_h - (y + h), w, h), view_w, view_h)


def rotate_settings(info: MediaInfo, settings: EditSettings, clockwise: bool = True) -> EditSettings:
    """Return settings with the view rotated 90°; the crop selection follows the content."""
    rot = int(settings.rotation) % 360
    vw, vh = view_dims(info, rot)
    rect = normalize_crop(settings.crop, vw, vh)
    if clockwise:
        new_rot = (rot + 90) % 360
        rect = rotate_crop_cw(rect, vw, vh)
    else:
        new_rot = (rot - 90) % 360
        rect = rotate_crop_ccw(rect, vw, vh)
    if settings.ratio is not None:
        rect = fit_rect_to_ratio(rect, settings.ratio, vh, vw)
    return replace(settings, rotation=new_rot, crop=rect)


def flip_settings(info: MediaInfo, settings: EditSettings, horizontal: bool = True) -> EditSettings:
    """Return settings with the view mirrored; the crop selection follows the content."""
    vw, vh = view_dims(info, int(settings.rotation) % 360)
    rect = flip_crop(settings.crop, vw, vh, horizontal)
    if horizontal:
        return replace(settings, flip_h=not settings.flip_h, crop=rect)
    return replace(settings, flip_v=not settings.flip_v, crop=rect)


def apply_ratio(settings: EditSettings, info: MediaInfo, ratio: tuple[int, int] | None,
                reset_rect: bool = True) -> EditSettings:
    """Set the output aspect ratio.  In Crop mode the box snaps to the largest centred rect."""
    new = replace(settings, ratio=ratio)
    if ratio is None or not reset_rect:
        return new
    vw, vh = view_dims(info, int(settings.rotation) % 360)
    if settings.crop_mode == "pad":
        # Box stays wherever it is unless it leaves the frame; the canvas changes instead.
        return replace(new, crop=normalize_crop(settings.crop, vw, vh))
    return replace(new, crop=max_centered_rect(vw, vh, ratio))


@dataclass(frozen=True)
class Geometry:
    view_w: int
    view_h: int
    crop: tuple[int, int, int, int]           # even pixels in view space
    mode: str                                 # "crop" | "pad"
    ratio: tuple[int, int] | None
    base_w: int                                # canvas before resolution cap (even)
    base_h: int
    base_content: tuple[int, int, int, int]    # content placement inside base canvas
    out_w: int                                 # final canvas after resolution cap
    out_h: int
    content_out: tuple[int, int, int, int]     # content placement inside the output canvas

    @property
    def output_aspect(self) -> float:
        return self.out_w / self.out_h

    def resized(self, ow: int, oh: int) -> "Geometry":
        """Same edit, canvas further downscaled to ow x oh (even) by the size planner."""
        ow, oh = max(2, even_floor(ow)), max(2, even_floor(oh))
        ow, oh = min(ow, self.out_w), min(oh, self.out_h)
        s = min(ow / self.out_w, oh / self.out_h)
        cw = max(2, min(ow, even_floor(self.content_out[2] * s)))
        ch = max(2, min(oh, even_floor(self.content_out[3] * s)))
        ox = ((ow - cw) // 2) & ~1
        oy = ((oh - ch) // 2) & ~1
        return replace(self, out_w=ow, out_h=oh, content_out=(ox, oy, cw, ch))


def compute_geometry(info: MediaInfo, settings: EditSettings) -> Geometry:
    """Work out crop, canvas, padding and final output dimensions (before size fitting)."""
    rot = int(settings.rotation) % 360
    vw, vh = view_dims(info, rot)
    crop = normalize_crop(settings.crop, vw, vh)
    mode = settings.crop_mode if settings.crop_mode in CROP_MODES else "crop"
    ratio = settings.ratio
    cw, ch = crop[2], crop[3]

    if mode == "pad" and ratio is not None:
        r = float(ratio[0]) / float(ratio[1])
        if cw / ch > r:
            base_w = even(cw)
            base_h = even(base_w / r)
        else:
            base_h = even(ch)
            base_w = even(base_h * r)
        base_w = max(base_w, cw)
        base_h = max(base_h, ch)
        base_w, base_h = even_floor(base_w), even_floor(base_h)
        s = min(base_w / cw, base_h / ch)
        bw = max(2, min(base_w, even(cw * s)))
        bh = max(2, min(base_h, even(ch * s)))
        bx = ((base_w - bw) // 2) & ~1
        by = ((base_h - bh) // 2) & ~1
        base_content = (bx, by, bw, bh)
    else:
        base_w, base_h = cw, ch
        base_content = (0, 0, cw, ch)

    cap = settings.resolution
    if cap is not None and cap > 0:
        s = min(1.0, float(cap) / float(min(base_w, base_h)))
    else:
        s = 1.0
    out_w = max(2, min(base_w, even(base_w * s)))
    out_h = max(2, min(base_h, even(base_h * s)))
    sx, sy = out_w / base_w, out_h / base_h
    bx, by, bw, bh = base_content
    cw1 = max(2, min(out_w, even_floor(bw * sx)))
    ch1 = max(2, min(out_h, even_floor(bh * sy)))
    ox = ((out_w - cw1) // 2) & ~1
    oy = ((out_h - ch1) // 2) & ~1
    return Geometry(
        view_w=vw, view_h=vh, crop=crop, mode=mode, ratio=ratio,
        base_w=base_w, base_h=base_h, base_content=base_content,
        out_w=out_w, out_h=out_h, content_out=(ox, oy, cw1, ch1),
    )


# ---------------------------------------------------------------------------
# Filter graph construction
# ---------------------------------------------------------------------------
def escape_filter_path(path: str) -> str:
    """Escape a filesystem path for use inside a single-quoted filter option value."""
    p = str(path).replace("\\", "/")
    p = p.replace(":", "\\:").replace("'", "\\'")
    return p


def rotation_filters(settings: EditSettings) -> list[str]:
    rot = int(settings.rotation) % 360
    out: list[str] = []
    if rot == 90:
        out.append("transpose=1")
    elif rot == 180:
        out += ["hflip", "vflip"]
    elif rot == 270:
        out.append("transpose=2")
    if settings.flip_h:
        out.append("hflip")
    if settings.flip_v:
        out.append("vflip")
    return out


def eq_params(settings: EditSettings) -> tuple[float, float]:
    """(brightness offset, contrast factor) on the ffmpeg eq() scale."""
    b = clamp(float(settings.brightness), BRIGHTNESS_MIN, BRIGHTNESS_MAX) / 100.0 * 0.5
    c = clamp(float(settings.contrast), CONTRAST_MIN, CONTRAST_MAX) / 100.0
    if settings.bw == "high":
        c = min(3.0, c * 1.4)
        b = min(1.0, b + 0.04)
    return b, c


SEPIA_MATRIX = (
    (0.393, 0.769, 0.189),
    (0.349, 0.686, 0.168),
    (0.272, 0.534, 0.131),
)


def color_filters(settings: EditSettings) -> list[str]:
    out: list[str] = []
    bw = settings.bw if settings.bw in BW_MODES else "off"
    if bw in ("classic", "high"):
        out.append("hue=s=0")
    elif bw == "sepia":
        out.append(
            "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"
        )
    b, c = eq_params(settings)
    if abs(b) > 1e-4 or abs(c - 1.0) > 1e-4:
        out.append(f"eq=brightness={b:.3f}:contrast={c:.3f}")
    return out


def atempo_parts(speed: float) -> list[float]:
    """Split a speed factor into atempo stages that each stay within 0.5..2.0."""
    speed = clamp(float(speed), SPEED_MIN, SPEED_MAX)
    parts: list[float] = []
    s = speed
    while s < 0.5 - 1e-9:
        parts.append(0.5)
        s /= 0.5
    while s > 2.0 + 1e-9:
        parts.append(2.0)
        s /= 2.0
    if abs(s - 1.0) > 1e-6:
        parts.append(s)
    return parts


def audio_filters(settings: EditSettings) -> list[str]:
    out: list[str] = []
    for p in atempo_parts(settings.speed):
        out.append("atempo=" + f"{p:.6f}".rstrip("0").rstrip("."))
    vol = clamp(float(settings.volume), 0, VOLUME_MAX) / 100.0
    if abs(vol - 1.0) > 1e-4:
        out.append(f"volume={vol:.4f}")
    if settings.normalize:
        out.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        out.append("aresample=48000")
    return out


def text_metrics(out_h: int, settings: EditSettings) -> tuple[int, int, int, int]:
    """(fontsize, border width, margin, line spacing) in pixels for an output of height out_h."""
    frac = clamp(float(settings.text_size), 1.0, 30.0)
    fontsize = max(8, int(round(out_h * frac / 100.0)))
    margin = max(4, int(round(out_h * 0.05)))
    borderw = max(1, int(round(out_h * 0.0035)))
    spacing = max(0, int(round(fontsize * 0.22)))
    return fontsize, borderw, margin, spacing


def drawtext_position(spec: str, margin: int) -> tuple[str, str]:
    """ffmpeg drawtext x/y expressions for a 9-grid position."""
    spec = spec if spec in TEXT_POSITIONS else "bottom-center"
    if spec == "center":
        hpos, vpos = "center", "middle"
    else:
        vpos, hpos = spec.split("-", 1)  # e.g. "bottom-center" -> vertical-horizontal
    x = {"left": f"{margin}", "center": "(w-text_w)/2", "right": f"w-text_w-{margin}"}[hpos]
    y = {"top": f"{margin}", "middle": "(h-text_h)/2", "bottom": f"h-text_h-{margin}"}[vpos]
    return x, y


def drawtext_filter(out_w: int, out_h: int, settings: EditSettings, textfile: str, fontfile: str) -> str:
    fontsize, borderw, margin, spacing = text_metrics(out_h, settings)
    x, y = drawtext_position(settings.text_pos, margin)
    r, g, b = hex_to_rgb(settings.text_color) or (255, 255, 255)
    color = f"0x{r:02x}{g:02x}{b:02x}"
    return (
        f"drawtext=fontfile='{escape_filter_path(fontfile)}'"
        f":textfile='{escape_filter_path(textfile)}'"
        f":expansion=none:fontcolor={color}:fontsize={fontsize}"
        f":borderw={borderw}:bordercolor=black@0.85:line_spacing={spacing}"
        f":x={x}:y={y}"
    )


def default_font_file() -> str | None:
    """A bold sans-serif font for the text overlay (Windows first)."""
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    candidates = [
        os.path.join(windir, "Fonts", "arialbd.ttf"),
        os.path.join(windir, "Fonts", "segoeuib.ttf"),
        os.path.join(windir, "Fonts", "arial.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def build_video_chain(geom: Geometry, settings: EditSettings,
                      textfile: str | None = None, fontfile: str | None = None) -> list[str]:
    """Ordered video filter chain (without input/output labels) for a non-GIF video."""
    f: list[str] = []
    speed = clamp(float(settings.speed or 1.0), SPEED_MIN, SPEED_MAX)
    if abs(speed - 1.0) > 1e-6:
        f.append(f"setpts=(PTS-STARTPTS)/{speed:.6f}")
    f += rotation_filters(settings)
    cx, cy, cw, ch = geom.crop
    full_w, full_h = even_floor(geom.view_w), even_floor(geom.view_h)
    if (cx, cy, cw, ch) != (0, 0, full_w, full_h):
        f.append(f"crop={cw}:{ch}:{cx}:{cy}")
    ox, oy, ow_c, oh_c = geom.content_out
    if (ow_c, oh_c) != (cw, ch):
        f.append(f"scale={ow_c}:{oh_c}:flags=lanczos")
    f += color_filters(settings)
    if (geom.out_w, geom.out_h) != (ow_c, oh_c) or (ox, oy) != (0, 0):
        f.append(f"pad={geom.out_w}:{geom.out_h}:{ox}:{oy}:black")
    f.append("setsar=1")
    if textfile and fontfile and settings.text.strip():
        f.append(drawtext_filter(geom.out_w, geom.out_h, settings, textfile, fontfile))
    f.append("format=yuv420p")
    return f


# ---------------------------------------------------------------------------
# Target-size planning
# ---------------------------------------------------------------------------
def plan_crf(fmt: FormatInfo, quality: int) -> int:
    """Map the shared quality slider (x264 CRF scale) to each encoder's CRF."""
    q = int(clamp(int(quality), QUALITY_MIN, QUALITY_MAX))
    if fmt.vcodec == "libx264":
        return q
    if fmt.vcodec == "libvpx-vp9":
        return int(clamp(round(q * 1.55), 4, 63))
    if fmt.vcodec == "libsvtav1":
        return int(clamp(round(q * 1.5), 4, 60))
    return q


def choose_video_audio_kbps(total_kbps: float, ladder: Iterable[int] = VIDEO_AUDIO_LADDER) -> int:
    """Pick the highest audio bitrate that leaves the video at least half the budget."""
    ladder = sorted(ladder, reverse=True)
    for a in ladder:
        if total_kbps - a >= max(total_kbps * 0.5, 24.0):
            return int(a)
    return int(min(ladder))


def choose_audio_only_kbps(total_kbps: float, ladder: Iterable[int]) -> int:
    """Highest ladder bitrate that fits the budget, else the lowest rung."""
    ladder = sorted(ladder, reverse=True)
    for a in ladder:
        if a <= total_kbps + 1e-9:
            return int(a)
    return int(min(ladder))


def _scaled_dims(ow: int, oh: int, factor: float) -> tuple[int, int]:
    """Scale even canvas dims by factor (<= 1), snapping to even pixels.

    The short side never drops below MIN_SHORT_SIDE unless the source itself is smaller.
    """
    ow, oh = max(2, int(ow)), max(2, int(oh))
    factor = clamp(factor, 0.01, 1.0)
    w = min(ow, even(ow * factor))
    h = min(oh, even(oh * factor))
    if min(w, h) < MIN_SHORT_SIDE and min(ow, oh) >= MIN_SHORT_SIDE:
        # Snap to the resolution floor instead of going below it.
        floor_factor = MIN_SHORT_SIDE / float(min(ow, oh))
        w = min(ow, even(ow * floor_factor))
        h = min(oh, even(oh * floor_factor))
    w -= w % 2
    h -= h % 2
    return max(2, w), max(2, h)


def _fit_resolution(ow: int, oh: int, video_kbps: float, fps: float,
                    threshold: float) -> tuple[int, int, float, bool]:
    """Pick the largest ladder resolution whose bits-per-pixel reaches threshold."""
    factor = 1.0
    best_w, best_h = ow, oh
    while True:
        w, h = _scaled_dims(ow, oh, factor)
        best_w, best_h = w, h
        bpp = video_kbps * 1000.0 / (w * h * fps)
        if bpp >= threshold or min(w, h) <= MIN_SHORT_SIDE:
            break
        nf = factor * 0.85
        nw, nh = _scaled_dims(ow, oh, nf)
        if (nw, nh) == (w, h) or nw > w or nh > h:
            break  # cannot shrink any further
        factor = nf
    bpp = video_kbps * 1000.0 / (best_w * best_h * fps)
    return best_w, best_h, bpp, (best_w, best_h) != (ow, oh)


def _gif_dims_at(base_w: int, base_h: int, factor: float) -> tuple[int, int]:
    """Even GIF canvas dims at `factor` of the base canvas (<= base, short side >= GIF_MIN_SHORT_SIDE)."""
    base_w, base_h = max(2, even_floor(base_w)), max(2, even_floor(base_h))
    factor = clamp(factor, 0.01, 1.0)
    w = min(base_w, even(base_w * factor))
    h = min(base_h, even(base_h * factor))
    if min(w, h) < GIF_MIN_SHORT_SIDE and min(base_w, base_h) >= GIF_MIN_SHORT_SIDE:
        ff = GIF_MIN_SHORT_SIDE / float(min(base_w, base_h))
        w = min(base_w, even(base_w * ff))
        h = min(base_h, even(base_h * ff))
    w -= w % 2
    h -= h % 2
    return max(2, min(base_w, w)), max(2, min(base_h, h))


@dataclass
class ExportPlan:
    fmt: FormatInfo
    kind: str                          # video | gif | audio
    geom: Geometry | None
    duration: float                    # output duration after speed
    trim_len: float                    # source-time length of the trim
    start: float
    speed: float
    fps: float = 0.0
    mode: str = "crf"                  # crf | abr | gif | audio
    crf: int | None = None
    video_kbps: float | None = None
    audio_kbps: int | None = None
    audio_kept: bool = False
    two_pass: bool = False
    target_bytes: int | None = None
    target_requested: bool = False
    target_ignored: bool = False
    achievable: bool = True
    estimated_bytes: int | None = None
    resolution_reduced: bool = False
    fit_from: tuple[int, int] | None = None   # output dims before the size planner shrank them
    bpp: float | None = None
    strategy: str = "balanced"
    gif_colors: int = 256                     # palette size (GIF only; may shrink during fitting)
    gif_dither: str = "sierra2_4a"            # paletteuse dither mode (GIF only)
    warnings: list[str] = field(default_factory=list)

    # convenience for the UI ------------------------------------------------
    @property
    def width(self) -> int:
        return self.geom.out_w if self.geom else 0

    @property
    def height(self) -> int:
        return self.geom.out_h if self.geom else 0

    def summary_value(self) -> str:
        """e.g. '≤ 8.00 MB' (or '≈ 14.2 MB' for CRF estimates)."""
        if self.kind == "gif" and not (self.target_bytes is not None and self.target_requested):
            return "size varies"
        if self.target_bytes is not None and self.target_requested:
            return "≤ " + format_size(self.target_bytes)
        if self.estimated_bytes is not None:
            return "≈ " + format_size(self.estimated_bytes)
        return "—"


def _video_estimate_bytes(fmt: FormatInfo, quality: int, ow: int, oh: int, fps: float,
                          duration: float, audio_kbps: int | None) -> int:
    base_bpp = _CRF20_BPP.get(fmt.vcodec, 0.07)
    bpp = base_bpp * (2.0 ** ((20.0 - float(quality)) / 6.0))
    video_bits = bpp * ow * oh * fps * duration
    audio_bits = (audio_kbps or 0) * 1000.0 * duration
    return int((video_bits + audio_bits) / 8.0)


def plan_export(info: MediaInfo, settings: EditSettings) -> ExportPlan:
    """Turn info + settings into a concrete, validated export plan (no encoding)."""
    fmt = FORMATS.get(settings.fmt)
    if fmt is None:
        raise ValueError(f"Unknown output format: {settings.fmt!r}")

    # ---- Trim & speed ------------------------------------------------------
    D = float(info.duration)
    start = clamp(float(settings.trim_start or 0.0), 0.0, D)
    end = D if settings.trim_end is None else clamp(float(settings.trim_end), 0.0, D)
    if end - start < MIN_TRIM:
        raise ValueError("Trim range is too short — the end must come after the start.")
    start = round(start, 3)
    trim_len = round(end - start, 3)
    speed = clamp(float(settings.speed or 1.0), SPEED_MIN, SPEED_MAX)
    dur = trim_len / speed
    if dur <= 0:
        raise ValueError("Nothing to export — the clip is empty.")

    strategy = settings.target_strategy if settings.target_strategy in STRATEGIES else "balanced"
    target_requested = bool(settings.target_enabled)
    target_bytes: int | None = None
    if target_requested:
        target_bytes = target_bytes_from_settings(settings)

    # ---- Audio-only --------------------------------------------------------
    if fmt.kind == "audio":
        if not info.has_audio:
            raise ValueError("This file has no audio track to export.")
        plan = ExportPlan(fmt=fmt, kind="audio", geom=None, duration=dur, trim_len=trim_len,
                          start=start, speed=speed, mode="audio", audio_kept=True,
                          target_bytes=target_bytes, target_requested=target_requested,
                          strategy=strategy)
        ladder = fmt.audio_ladder
        if target_bytes is not None:
            total_kbps = target_bytes * 8.0 / dur / 1000.0 * fmt.target_safe
            kbps = choose_audio_only_kbps(total_kbps, ladder)
            plan.audio_kbps = kbps
            plan.estimated_bytes = int(kbps * 1000.0 * dur / 8.0 / fmt.target_safe)
            if kbps > total_kbps + 1e-6:
                plan.achievable = False
                plan.warnings.append(
                    f"Target {format_size(target_bytes)} is below the smallest {fmt.label} bitrate "
                    f"({kbps} kbps for {dur:.1f} s) — the export will be larger than requested."
                )
                plan.target_bytes = target_bytes
        else:
            plan.audio_kbps = 192
            plan.estimated_bytes = int(192 * 1000.0 * dur / 8.0)
        return plan

    geom = compute_geometry(info, settings)

    # ---- GIF ---------------------------------------------------------------
    if fmt.kind == "gif":
        fps0 = float(clamp(int(settings.gif_fps or 12), GIF_MIN_FPS, 30))
        base_w, base_h = geom.out_w, geom.out_h
        plan = ExportPlan(fmt=fmt, kind="gif", geom=geom, duration=dur, trim_len=trim_len,
                          start=start, speed=speed, fps=fps0, mode="gif", audio_kept=False,
                          target_bytes=target_bytes, target_requested=target_requested,
                          target_ignored=False, strategy=strategy,
                          gif_colors=256, gif_dither="sierra2_4a", fit_from=(base_w, base_h))
        if target_bytes is None:
            return plan

        # Pick a starting resolution / frame rate for the budget from bytes-per-pixel-per-frame.
        threshold = GIF_BPP_THRESHOLDS.get(strategy, GIF_BPP_THRESHOLDS["balanced"])
        factor = 1.0
        fps = fps0

        def avail_bpp() -> tuple[float, int, int]:
            w_, h_ = _gif_dims_at(base_w, base_h, factor)
            per_frame = target_bytes * GIF_SAFETY / max(1e-9, dur * fps)
            return per_frame / float(w_ * h_), w_, h_

        def shrink_dims() -> bool:
            nonlocal factor
            cur = _gif_dims_at(base_w, base_h, factor)
            nf = factor * 0.85
            nxt = _gif_dims_at(base_w, base_h, nf)
            if nxt == cur:
                return False
            factor = nf
            return True

        def shrink_fps() -> bool:
            nonlocal fps
            if fps <= GIF_MIN_FPS + 1e-6:
                return False
            nf = max(float(GIF_MIN_FPS), float(max(GIF_MIN_FPS, round(fps * 0.85))))
            if nf >= fps - 1e-6:
                nf = max(float(GIF_MIN_FPS), fps - 1.0)
            if nf >= fps - 1e-6:
                return False
            fps = nf
            return True

        # Balanced / Keep quality: resolution first, then frame rate.
        # Keep resolution: frame rate first, resolution only as a last resort.
        order = (shrink_fps, shrink_dims) if strategy == "resolution" else (shrink_dims, shrink_fps)
        while True:
            bpp_now, w, h = avail_bpp()
            if bpp_now >= threshold:
                break
            if not any(step() for step in order):
                break

        bpp_now, w, h = avail_bpp()
        if (w, h) != (base_w, base_h):
            plan.geom = geom.resized(w, h)
            plan.resolution_reduced = True
        plan.fps = fps
        plan.bpp = bpp_now
        plan.estimated_bytes = target_bytes
        if bpp_now < threshold:
            plan.warnings.append(
                "Target is tight for GIF: SnapCut will try lower frame rates and smaller palettes "
                "at export and report the smallest size it reaches."
            )
        return plan

    # ---- Video -------------------------------------------------------------
    fps = float(info.fps or 30.0)
    keep_audio = settings.audio == "keep" and info.has_audio
    plan = ExportPlan(fmt=fmt, kind="video", geom=geom, duration=dur, trim_len=trim_len,
                      start=start, speed=speed, fps=fps, audio_kept=keep_audio,
                      target_bytes=target_bytes, target_requested=target_requested,
                      target_ignored=False, strategy=strategy)
    if settings.audio == "keep" and not info.has_audio:
        plan.warnings.append("The source has no audio track — exporting video only.")

    if target_bytes is None:
        quality = int(clamp(int(settings.quality), QUALITY_MIN, QUALITY_MAX))
        plan.mode = "crf"
        plan.crf = plan_crf(fmt, quality)
        plan.audio_kbps = 128 if keep_audio else None
        plan.estimated_bytes = _video_estimate_bytes(
            fmt, quality, geom.out_w, geom.out_h, fps, dur, plan.audio_kbps)
        return plan

    # ABR (two-pass) fit under the target
    safety = fmt.target_safe
    total_kbps = target_bytes * 8.0 / dur / 1000.0 * safety
    audio_kbps = choose_video_audio_kbps(total_kbps) if keep_audio else 0
    video_kbps = total_kbps - audio_kbps
    if video_kbps < MIN_VIDEO_KBPS:
        plan.achievable = False
        plan.warnings.append(
            f"Target {format_size(target_bytes)} is extremely small for {dur:.1f} s — "
            "the export may exceed it."
        )
        video_kbps = max(video_kbps, MIN_VIDEO_KBPS)

    thresholds = BPP_THRESHOLDS.get(fmt.vcodec, BPP_THRESHOLDS["libx264"])
    threshold = thresholds[strategy]
    plan.fit_from = (geom.out_w, geom.out_h)
    ow, oh, bpp, reduced = _fit_resolution(geom.out_w, geom.out_h, video_kbps, fps, threshold)
    if reduced:
        geom = geom.resized(ow, oh)
        plan.resolution_reduced = True
    plan.mode = "abr"
    plan.geom = geom
    plan.two_pass = True
    plan.video_kbps = round(video_kbps, 2)
    plan.audio_kbps = int(audio_kbps) if keep_audio else None
    plan.bpp = bpp
    plan.estimated_bytes = target_bytes
    if bpp < threshold:
        plan.achievable = False
        plan.warnings.append(
            "Target is tight: even at the smallest allowed resolution the bitrate is low — "
            "quality may look soft."
        )
    return plan


# ---------------------------------------------------------------------------
# ffmpeg command construction
# ---------------------------------------------------------------------------
def video_encoder_args(fmt: FormatInfo, plan: ExportPlan, pass_no: int | None = None,
                       passlog: str | None = None, video_kbps: float | None = None) -> list[str]:
    """Codec arguments for the video stream of a video/GIF? (not for GIF/audio)."""
    args: list[str] = []
    vcodec = fmt.vcodec
    if vcodec == "libx264":
        args += ["-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p"]
        if pass_no is None:
            args += ["-crf", str(plan.crf)]
        else:
            args += ["-b:v", f"{int(round(video_kbps))}k", "-pass", str(pass_no),
                     "-passlogfile", str(passlog)]
    elif vcodec == "libvpx-vp9":
        args += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", "-row-mt", "1",
                 "-deadline", "good", "-cpu-used", "2"]
        if pass_no is None:
            args += ["-crf", str(plan.crf), "-b:v", "0"]
        else:
            args += ["-b:v", f"{int(round(video_kbps))}k", "-pass", str(pass_no),
                     "-passlogfile", str(passlog)]
    elif vcodec == "libsvtav1":
        args += ["-c:v", "libsvtav1", "-preset", "8", "-pix_fmt", "yuv420p"]
        if pass_no is None:
            args += ["-crf", str(plan.crf)]
        else:
            args += ["-b:v", f"{int(round(video_kbps))}k", "-pass", str(pass_no),
                     "-passlogfile", str(passlog)]
    else:
        raise SnapCutError(f"Unsupported video encoder: {vcodec}")
    return args


def audio_encoder_args(fmt: FormatInfo, audio_kbps: int | None) -> list[str]:
    args: list[str] = []
    kb = int(audio_kbps or 128)
    if fmt.acodec == "aac":
        args += ["-c:a", "aac", "-b:a", f"{kb}k"]
    elif fmt.acodec == "libopus":
        args += ["-c:a", "libopus", "-b:a", f"{kb}k", "-ar", "48000"]
    elif fmt.acodec == "libmp3lame":
        args += ["-c:a", "libmp3lame", "-b:a", f"{kb}k"]
    return args


def container_args(fmt: FormatInfo) -> list[str]:
    if fmt.ext in ("mp4", "mov", "m4a"):
        return ["-movflags", "+faststart"]
    return []


def _write_filter_script(tmpdir: str, text: str) -> str:
    path = os.path.join(tmpdir, "graph.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def _gif_chain(base_chain: list[str], fps: float, colors: int = 256,
               dither: str = "sierra2_4a") -> str:
    """Full filter_complex graph for a palette-optimised GIF."""
    # base_chain ends with format=yuv420p; drop it so the palette sees the real frames.
    chain = [f for f in base_chain if f != "format=yuv420p"]
    chain.append(f"fps={fps:g}")
    joiner = ",".join(chain)
    colors = int(clamp(int(colors), 2, 256))
    return (
        f"[0:v:0]{joiner},split[s0][s1];"
        f"[s0]palettegen=stats_mode=diff:max_colors={colors}[p];"
        f"[s1][p]paletteuse=dither={dither}[out]"
    )


def _input_trim_args(plan: ExportPlan) -> list[str]:
    args: list[str] = []
    if plan.start > 0.0005:
        args += ["-ss", f"{plan.start:.3f}"]
    args += ["-t", f"{plan.trim_len:.3f}"]
    return args


def _base_ffmpeg(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
            "-progress", "pipe:1", "-nostats"]


def build_ffmpeg_command(info: MediaInfo, settings: EditSettings, plan: ExportPlan,
                         out_path: str, tmpdir: str, pass_no: int | None = None,
                         passlog: str | None = None, video_kbps: float | None = None,
                         ffmpeg: str | None = None) -> list[str]:
    """Full argv for one ffmpeg run (final encode, a pass, or the GIF/audio encode)."""
    exe = ffmpeg or find_ffmpeg()
    if not exe:
        raise SnapCutError("ffmpeg was not found. Install FFmpeg or keep ffmpeg.exe next to SnapCut.")
    cmd = _base_ffmpeg(exe) + _input_trim_args(plan) + ["-i", info.path]
    fmt = plan.fmt
    af = audio_filters(settings) if plan.audio_kept and fmt.kind != "gif" else []

    if fmt.kind == "audio":
        cmd += ["-map", "0:a:0", "-vn"]
        if af:
            cmd += ["-af", ",".join(af)]
        cmd += audio_encoder_args(fmt, plan.audio_kbps)
        cmd += container_args(fmt)
        cmd.append(out_path)
        return cmd

    assert plan.geom is not None
    geom = plan.geom
    textfile = os.path.join(tmpdir, "text.txt") if settings.text.strip() else None
    fontfile = default_font_file() if textfile else None
    if textfile and not fontfile:
        textfile = None
    base_chain = build_video_chain(geom, settings, textfile=textfile, fontfile=fontfile)

    if fmt.kind == "gif":
        graph = _gif_chain(base_chain, plan.fps, plan.gif_colors, plan.gif_dither)
        script = _write_filter_script(tmpdir, graph)
        cmd += ["-/filter_complex", script, "-map", "[out]", "-an", "-loop", "0", out_path]
        return cmd

    # Regular video (CRF single pass or ABR pass 1/2)
    graph = "[0:v:0]" + ",".join(base_chain) + "[v]"
    script = _write_filter_script(tmpdir, graph)
    cmd += ["-/filter_complex", script, "-map", "[v]"]
    cmd += video_encoder_args(fmt, plan, pass_no=pass_no, passlog=passlog, video_kbps=video_kbps)

    if pass_no == 1:
        cmd += ["-an", "-f", "null", "-"]
        return cmd

    if plan.audio_kept:
        cmd += ["-map", "0:a:0"]
        if af:
            cmd += ["-af", ",".join(af)]
        cmd += audio_encoder_args(fmt, plan.audio_kbps)
    else:
        cmd += ["-an"]
    cmd += container_args(fmt)
    cmd.append(out_path)
    return cmd


# ---------------------------------------------------------------------------
# Running ffmpeg with progress + cancellation
# ---------------------------------------------------------------------------
ProgressCB = Callable[[float, str], None]


def _read_progress(seconds: float, duration: float) -> float:
    if duration <= 0:
        return 0.0
    return clamp(seconds / duration, 0.0, 1.0)


def _run_ffmpeg(cmd: list[str], duration: float, tmpdir: str, tag: str,
                progress: ProgressCB | None, cancel: threading.Event | None,
                window: tuple[float, float], phase: str = "") -> None:
    """Run one ffmpeg command, mapping its progress into [window[0], window[1]]."""
    err_path = os.path.join(tmpdir, f"stderr_{tag}.txt")
    lo, hi = window
    with open(err_path, "w", encoding="utf-8", errors="replace") as err_fh:
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=err_fh, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            raise SnapCutError(f"Could not start ffmpeg: {exc}") from exc

        cancelled = False
        last_frac = 0.0
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                line = line.strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        us = float(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    if us >= 0:
                        frac = _read_progress(us / 1_000_000.0, duration)
                        if frac >= last_frac:
                            last_frac = frac
                            if progress:
                                progress(lo + (hi - lo) * frac, phase)
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
            if cancelled:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                raise ExportCancelled("Export cancelled.")
        rc = proc.wait()
        if cancel is not None and cancel.is_set() and rc != 0:
            raise ExportCancelled("Export cancelled.")
        if rc != 0:
            detail = ""
            try:
                with open(err_path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
                detail = " | ".join(lines[-3:])
            except OSError:
                pass
            raise SnapCutError(f"ffmpeg failed (exit {rc}){': ' + detail if detail else ''}.")


@dataclass
class ExportResult:
    path: str
    size_bytes: int
    plan: ExportPlan
    width: int
    height: int
    duration: float
    target_met: bool | None
    attempts: int
    warnings: list[str] = field(default_factory=list)


def _export_gif_target(info: MediaInfo, settings: EditSettings, plan: ExportPlan, out_path: str,
                       tmpdir: str, exe: str, report: ProgressCB,
                       cancel: threading.Event | None) -> tuple[int, int, ExportPlan]:
    """Fit a GIF under plan.target_bytes with trial encodes.

    Each trial encodes the whole clip (GIF encoding is cheap) and measures the real file.
    An oversize trial shrinks resolution (quadratic effect on pixels), then frame rate, then
    palette / dither; a far-undersize first trial may grow back toward the base resolution or
    frame rate.  Returns (size_bytes, trials, final_plan) describing the last encode.
    """
    target = int(plan.target_bytes or 0)
    base_geom = compute_geometry(info, settings)
    base_w, base_h = base_geom.out_w, base_geom.out_h
    base_fps = float(clamp(int(settings.gif_fps or 12), GIF_MIN_FPS, 30))
    cur_w, cur_h = plan.width, plan.height
    fps = float(plan.fps)
    colors, dither = int(plan.gif_colors), plan.gif_dither
    color_idx = 0
    trials = 0
    up_tried = False
    actual = 0
    done_w, remain = 0.0, 1.0
    final_plan = plan
    dur = max(plan.duration, 1e-6)

    while True:
        trials += 1
        last = trials >= GIF_MAX_TRIALS
        weight = remain if last else remain * 0.5
        if trials == 1:
            phase = "Encoding GIF"
        elif actual > target:
            phase = "Shrinking GIF to fit target"
        else:
            phase = "Tuning GIF up to target"
        trial_plan = replace(plan, geom=base_geom.resized(cur_w, cur_h), fps=fps,
                             gif_colors=colors, gif_dither=dither)
        final_plan = trial_plan
        cmd = build_ffmpeg_command(info, settings, trial_plan, out_path, tmpdir, ffmpeg=exe)
        _run_ffmpeg(cmd, dur, tmpdir, f"gif_{trials}", report, cancel,
                    (done_w, done_w + weight), phase=phase)
        done_w += weight
        remain -= weight
        actual = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
        if actual <= 0:
            raise SnapCutError("ffmpeg finished but produced no output.")
        if last:
            break

        cur_area = float(cur_w * cur_h)
        # Measured bytes per pixel per frame for this content at the current settings.
        scale = actual / (cur_area * fps * dur) if cur_area > 0 and fps > 0 else 1.0

        if actual <= target:
            if up_tried or trials > 1 or actual >= target * 0.68:
                break
            up_tried = True
            # Use more of the budget: grow resolution back toward the base canvas first.
            wanted_area = target * 0.92 / max(1e-9, dur * fps * scale)
            cur_f = cur_w / float(base_w) if base_w else 1.0
            nw, nh = _gif_dims_at(base_w, base_h, cur_f * math.sqrt(wanted_area / cur_area))
            if nw * nh > cur_area * 1.06:
                cur_w, cur_h = nw, nh
                continue
            # Otherwise the planner lowered the frame rate needlessly: raise it toward the start rate.
            if fps < base_fps - 1e-6:
                nf = int(round(fps * target * 0.92 / actual))
                nf = int(clamp(nf, math.floor(fps) + 1, int(base_fps)))
                if nf > fps + 1e-6:
                    fps = float(nf)
                    continue
            break

        # Oversize: apply the cheapest loss for the chosen strategy, using the measured
        # bytes-per-pixel-per-frame to predict the next trial.
        def shrink_dims() -> bool:
            nonlocal cur_w, cur_h
            wanted = target * 0.95 / max(1e-9, dur * fps * scale)
            if wanted >= cur_area * 0.97:
                return False
            cur_f = cur_w / float(base_w) if base_w else 1.0
            nw, nh = _gif_dims_at(base_w, base_h, cur_f * math.sqrt(wanted / cur_area))
            if nw * nh < cur_area:
                cur_w, cur_h = nw, nh
                return True
            return False

        def shrink_fps() -> bool:
            nonlocal fps
            if fps <= GIF_MIN_FPS + 1e-6:
                return False
            nf = int(round(fps * clamp(target / actual * 0.95, 0.4, 0.85)))
            nf = int(clamp(nf, GIF_MIN_FPS, max(GIF_MIN_FPS, math.floor(fps * 0.85))))
            if nf < fps - 1e-6:
                fps = float(nf)
                return True
            return False

        def shrink_palette() -> bool:
            nonlocal colors, dither, color_idx
            if color_idx < len(GIF_COLOR_FALLBACK):
                colors, dither = GIF_COLOR_FALLBACK[color_idx]
                color_idx += 1
                return True
            return False

        if plan.strategy == "resolution":
            # Keep resolution as long as possible: frame rate, then palette, pixels last.
            order = (shrink_fps, shrink_palette, shrink_dims)
        else:
            # Balanced / Keep quality: pixels first, then frame rate, then palette.
            order = (shrink_dims, shrink_fps, shrink_palette)
        if not any(step() for step in order):
            break

    return actual, trials, final_plan


def export_video(info: MediaInfo, settings: EditSettings, out_path: str,
                 plan: ExportPlan | None = None,
                 progress: ProgressCB | None = None,
                 cancel: threading.Event | None = None,
                 ffmpeg: str | None = None) -> ExportResult:
    """Export the edit described by settings to out_path.  Blocking; run in a worker thread."""
    plan = plan or plan_export(info, settings)
    exe = ffmpeg or find_ffmpeg()
    if not exe:
        raise SnapCutError("ffmpeg was not found. Install FFmpeg or keep ffmpeg.exe next to SnapCut.")
    out_path = os.path.abspath(out_path)
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="snapcut_")
    warnings = list(plan.warnings)
    attempts = 1

    def report(frac: float, phase: str = ""):
        if progress:
            try:
                progress(clamp(frac, 0.0, 1.0), phase)
            except Exception:
                pass

    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise ExportCancelled("Export cancelled.")

    try:
        # Text overlay file (drawtext reads this; avoids all text-escaping pitfalls)
        if settings.text.strip() and plan.kind in ("video", "gif"):
            with open(os.path.join(tmpdir, "text.txt"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(settings.text.replace("\r\n", "\n").replace("\r", "\n"))

        report(0.0, "Preparing")
        check_cancel()

        if plan.kind == "gif" and plan.target_bytes is not None:
            # GIF size fitting: trial encodes, verified against the real file size.
            _size, trials, final_plan = _export_gif_target(
                info, settings, plan, out_path, tmpdir, exe, report, cancel)
            plan = final_plan
            attempts = trials
        elif plan.kind == "audio" or plan.kind == "gif" or plan.mode == "crf":
            cmd = build_ffmpeg_command(info, settings, plan, out_path, tmpdir, ffmpeg=exe)
            label = "Encoding audio" if plan.kind == "audio" else ("Encoding GIF" if plan.kind == "gif" else "Encoding video")
            _run_ffmpeg(cmd, plan.duration, tmpdir, "single", report, cancel, (0.0, 0.985), phase=label)
        else:
            # Two-pass ABR with verification / refinement passes
            if plan.video_kbps is None:
                raise SnapCutError("Internal error: missing video bitrate for target-size export.")
            passlog = os.path.join(tmpdir, "pass")
            cmd1 = build_ffmpeg_command(info, settings, plan, out_path, tmpdir, pass_no=1,
                                        passlog=passlog, video_kbps=plan.video_kbps, ffmpeg=exe)
            _run_ffmpeg(cmd1, plan.duration, tmpdir, "pass1", report, cancel, (0.0, 0.25),
                        phase="Analysing video (pass 1 of 2)")
            check_cancel()

            target = plan.target_bytes
            max_attempts = 3
            remaining_weight = 0.75
            done_weight = 0.25
            vk = float(plan.video_kbps)
            actual = 0

            for attempt in range(max_attempts):
                attempts = attempt + 1
                if attempt == max_attempts - 1:
                    weight = remaining_weight  # last allowed attempt consumes what is left
                else:
                    weight = remaining_weight * 0.5
                if attempt == 0:
                    phase = "Encoding video (pass 2 of 2)"
                elif target is not None and actual > target:
                    phase = "Refining to fit target"
                else:
                    phase = "Tuning up to target"
                cmd2 = build_ffmpeg_command(info, settings, plan, out_path, tmpdir, pass_no=2,
                                            passlog=passlog, video_kbps=vk, ffmpeg=exe)
                _run_ffmpeg(cmd2, plan.duration, tmpdir, f"pass2_{attempt}", report, cancel,
                            (done_weight, done_weight + weight), phase=phase)
                done_weight += weight
                remaining_weight -= weight
                actual = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
                if actual <= 0:
                    raise SnapCutError("ffmpeg finished but produced no output.")
                if target is None or attempt == max_attempts - 1:
                    break
                if actual > target:
                    new_vk = vk * min(0.97, target / actual * 0.985)
                    if new_vk < 6.0:
                        break
                    vk = new_vk
                    continue
                if actual < target * 0.90 and attempt == 0:
                    new_vk = vk * min(1.35, target / actual * 0.985)
                    if new_vk > vk * 1.02:
                        vk = new_vk
                        continue
                break

        if not os.path.isfile(out_path):
            raise SnapCutError("ffmpeg finished but produced no output file.")
        size = os.path.getsize(out_path)
        target_met: bool | None = None
        if plan.target_requested and plan.target_bytes is not None:
            target_met = size <= plan.target_bytes
            if target_met and plan.kind == "gif":
                # The planner's "tight" note is moot once the trial encodes actually fit.
                warnings = [w for w in warnings if not w.startswith("Target is tight for GIF")]
            if not target_met:
                warnings.append(
                    f"Output is {format_size(size)}, over the {format_size(plan.target_bytes)} target "
                    "(the closest this clip could get)."
                )
        report(1.0, "Done")
        return ExportResult(
            path=out_path, size_bytes=size, plan=plan,
            width=plan.width, height=plan.height, duration=plan.duration,
            target_met=target_met, attempts=attempts, warnings=warnings,
        )
    except BaseException:
        # Remove a partial/aborted output file so a failed export leaves no junk behind.
        try:
            if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                # only delete when this export created it (we always encode fresh)
                os.remove(out_path)
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
