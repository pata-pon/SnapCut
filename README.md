# SnapCut

<p align="center"><img src="assets/snapcut.png" width="96" alt="SnapCut icon"></p>

A really simple video editor for Windows with one headline feature: **fit a video under a
maximum file size — SnapCut decides whether to compress harder or drop resolution.**
It also trims, crops or letterboxes to any aspect ratio, removes audio, applies
black-and-white looks with brightness/contrast, rotates, flips, changes speed, burns in a
caption and exports to MP4, MOV, WebM (VP9 or AV1), GIF or audio-only MP3/M4A.

Flat, minimal frameless Qt interface in the SnapScale / FormatQR / PastePolish family:
dark & light themes, left control sidebar, live centred preview with a draggable crop box,
timeline with in/out handles, and a bottom export bar with a blue primary button.
No install, no web browser, no Electron — one Python + Qt app driving ffmpeg behind the scenes,
and the portable build bundles `ffmpeg.exe` + `ffprobe.exe` so a copied folder just works.

## Screenshots

<table>
  <tr>
    <td><img src="screenshots/01-light.png" width="560" alt="SnapCut light theme with a 1:1 crop box and a text overlay"></td>
    <td><img src="screenshots/02-dark-target-size.png" width="560" alt="SnapCut dark theme fitting the export under 600 KB"></td>
  </tr>
  <tr>
    <td align="center">Light mode — draggable crop box + live text overlay</td>
    <td align="center">Dark mode — fit under 600 KB, Balanced strategy</td>
  </tr>
</table>

<p align="center"><img src="screenshots/03-fit-pad.png" width="760" alt="Fit (pad) into 9:16 at 480p: the preview shows the exact letterboxed output"></p>

<p align="center"><img src="screenshots/04-export-done.png" width="760" alt="Finished target-size export in the bottom bar"></p>

<p align="center"><img src="screenshots/05-gif-target.png" width="760" alt="Fitting a GIF under 1 MB: Fit under file size works for GIF too"></p>

<p align="center">Fit under file size works for GIF as well — trial encodes trade resolution, frame rate and palette</p>

## Headline feature: fit under a maximum file size

Open the **OUTPUT** section, tick **Fit under file size**, set a limit (KB = 1000 bytes,
MB = 1 000 000 bytes) and pick a strategy:

| Strategy | What it does |
|---|---|
| **Balanced** (default) | Keeps full resolution while the bits-per-pixel stays decent; drops resolution in 0.85× steps once the bitrate would get starved, then spends the budget on quality. |
| **Keep resolution** | Compresses hard at full resolution first; shrinks only if the bitrate hits a floor. |
| **Keep quality** | Never lets quality drop — hits the size purely by shrinking pixel dimensions. |

How it works, briefly:

1. Trim, speed, crop / padding and the resolution cap produce the base output size.
2. The byte budget is converted into a bitrate budget for the clip's *output* duration
   (with a small container-overhead safety margin). Audio gets a slice (128 / 96 / 64 / 32 kbps,
   chosen so video keeps at least half the budget); removing audio gives all of it to video.
3. A bits-per-pixel-per-frame threshold for the chosen encoder and strategy decides whether the
   resolution ladder has to shrink. Never below 144 px on the short side, and **never upscaled**.
4. The export runs **two-pass average-bitrate** encoding (libx264, libvpx-vp9 or libsvtav1).
   After pass 2 SnapCut measures the real file: over target → it retries pass 2 with a reduced
   video bitrate; far under target → one tuning pass upward. At most three pass-2 attempts.
5. If the target is simply too small to reach, SnapCut says so and reports the honest size
   instead of pretending. The cropped/padded dimensions, output duration and bitrates are
   shown live in the bottom bar before you export.

Full spec: [`docs/TARGET_SIZE.md`](docs/TARGET_SIZE.md).

**GIF has no bitrate knob** (it is palette + LZW compressed), so SnapCut fits it with **trial
encodes** instead: the planner's bytes-per-pixel model picks a starting resolution and frame
rate, then the exporter encodes the whole clip, measures the real file and refines — shrinking
resolution (96 px floor), then frame rate (5 fps floor), then palette/dither
(256 → 128 → 64 bayer → 32 → 16 colours), with one tuning trial back up toward the base
resolution if the first encode came out far under budget. At most 7 trials; the result line
reports the final dimensions, frame rate, palette size and trial count. Strategies apply:
**Balanced** / **Keep quality** shrink pixels first, **Keep resolution** lowers frame rate and
palette before touching pixels. Audio-only MP3/M4A pick the highest standard bitrate that fits
the budget.

## Everything else

### Trim in length
- Timeline with **In / Out handles** and a playhead — click/drag anywhere to scrub; drag the
  handles to trim (the paused preview follows the handle).
- Exact fields **In** and **Out** in seconds (type a value or use the mouse wheel), plus
  **Set In** / **Set Out** buttons that take the current playhead position.
- Playback loops inside the trimmed range while you tweak, so the preview shows exactly what
  will be exported. A small `Output 4.50 s` readout shows the duration after speed changes.

### Crop by aspect ratio — Crop (fill) or Fit (pad)
- Aspect presets: **Original, 16:9, 9:16, 1:1, 4:5, 4:3, 21:9** or **Custom W:H**.
- **Crop (fill)**: pick a ratio and the crop box snaps to the largest centred rectangle of
  that ratio. Drag inside the highlighted box to move it; drag any corner handle to resize
  (the opposite corner stays anchored, the ratio stays locked). `Original` gives a free-form
  crop over the full frame.
- **Fit (pad)**: the kept frame is scaled to fit the chosen ratio and centred on black bars —
  the preview canvas becomes the exact output frame, caption included. Switching to Fit (pad)
  starts from the whole frame; switch back to Crop (fill) to drag the box again.
- `Reset crop` restores the default box. Rotating or flipping carries the crop selection
  along with the picture.

### Look: black & white, brightness, contrast
- Black & white looks: **Classic Grayscale**, **High-Contrast Mono**, **Sepia** (plus Off).
- **Brightness** −100…+100 and **Contrast** 50…200 %, with a one-click `Reset look`.
- The preview updates live while you drag the sliders.

### Rotate, flip & speed
- **Rotate L / Rotate R** in 90° steps and **Flip H / Flip V** mirrors — applied on top of any
  portrait rotation metadata already in the file. The crop selection rotates/flips with the
  content.
- **Speed** 0.25×–4× (slider or 0.5× / 1× / 1.5× / 2× / 4× chips). Audio is time-stretched to
  match with `atempo` (pitch kept); the output duration, trim and size budget all follow the
  new duration.

### Text overlay
- A single caption (multi-line works — press Enter isn't needed, newlines in the field render
  as lines), placed with the 3×3 **position grid**, any **colour**, and a **size** of
  2–20 % of the output height. Bold Arial with a black outline, scaled crisply at export
  resolution and positioned relative to the real output frame (so it stays put in Fit (pad)
  mode and with any crop).

### Audio
- **Keep audio / Remove audio** — removing audio exports no audio stream at all.
- **Volume** 0–200 % and **Normalize loudness** (single-pass `loudnorm`, about −16 LUFS,
  resampled to 48 kHz). The preview follows mute and volume; normalisation is applied at
  export. Files without an audio track are detected and noted.

### Output formats & resolution
| Format | Codec | Target-size fit | Notes |
|---|---|---|---|
| **MP4** (default) | H.264 + AAC | ✅ 2-pass | `+faststart`, plays everywhere |
| **MOV** | H.264 + AAC | ✅ 2-pass | QuickTime container |
| **WebM** | VP9 + Opus | ✅ 2-pass | smaller bitrates needed than H.264 |
| **WebM** | AV1 (SVT-AV1) + Opus | ✅ 2-pass | slow to encode but tiny |
| **GIF** | palette-optimised | ✅ trial encodes | looped, no audio, 8–30 fps starting rate (lowered if a target needs it) |
| **MP3** / **M4A** | LAME / AAC | ✅ bitrate ladder | audio only, trim/speed/volume apply |

- **Resolution** caps the short side ("p" number): Source, 2160p, 1440p, 1080p, 720p, 480p,
  360p or a custom pixel cap — 1080p means ≤ 1920×1080 landscape or ≤ 1080×1920 portrait.
  It only ever downscales.
- Without a size target, **Quality** (CRF) controls the encode; with a target, the planner
  takes over. Every choice updates the summary in the bottom bar instantly — format,
  resulting dimensions, duration, estimated/target size, and what the strategy decided.

### Interface & quality-of-life
- Frameless window with a custom title bar (drag to move, double-click to maximise, edge-drag
  to resize), **light/dark theme** toggle, drag & drop a video anywhere onto the window,
  `snapcut_settings.json` remembers theme, last export folder and format next to the app.
- Export runs in a background thread with live progress and **Cancel**; a finished export
  shows its size and an **Open folder** button. Partial files are removed on cancel/failure.
- On launch with no argument SnapCut opens the bundled `assets/sample.mp4` clip so you can
  play immediately; pass a file path on the command line (or drop one onto `SnapCut.exe`) to
  open your own video.

## Shortcuts

| Key | Action |
|---|---|
| `Ctrl+O` | Open a video |
| `Ctrl+E` | Export (save-as dialog) |
| `Space` | Play / pause the preview |
| `←` / `→` | Seek 1 second |

Mouse wheel over In / Out / Max size / Custom ratio fields changes the value; the smooth
preview is rendered at up to 1024 px and all filters are previewed live on top of Qt's
FFmpeg-backed video playback.

## Quick start (from source)

```bat
python -m pip install -r requirements.txt
python snapcut_qt.py                  :: opens assets\sample.mp4 so you can play immediately
python snapcut_qt.py myvideo.mov      :: or open your own file
```

Requirements: Python 3.10+, **PySide6-Addons** (it pulls in PySide6-Essentials and adds
QtMultimedia for playback preview), **numpy**, and `ffmpeg` + `ffprobe` on `PATH` (or next to
the app). `Pillow` is only needed for the icon/screenshot helper scripts.
The dev machine here used Python 3.15, PySide6 6.12.1 and FFmpeg 9.0.2 (gyan.dev full build).

## Portable build (ffmpeg bundled)

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Produces:

- `dist\SnapCut\SnapCut.exe` — one-folder PyInstaller build (`_internal\` holds Qt/Python),
  with **`ffmpeg.exe` and `ffprobe.exe` copied next to it** from your `PATH`, plus the README,
  licence and credits. SnapCut looks for ffmpeg/ffprobe next to the exe first, then on `PATH`.
- `dist\SnapCut-portable.zip` — the same folder zipped: unzip anywhere (USB stick included)
  and run `SnapCut.exe`.

The build script regenerates the icon with `tools\make_icon.py` first. Settings are stored in
`snapcut_settings.json` next to the exe in portable builds.

With the gyan.dev *full* FFmpeg build on `PATH` (217 MB each for `ffmpeg.exe` and
`ffprobe.exe`) the folder is about 600 MB and the zip about 236 MB; the app's own runtime
(Python + Qt + numpy) is roughly 165 MB of that. Copying a leaner FFmpeg build into
`dist\SnapCut\` shrinks it considerably — SnapCut only needs x264, VP9, SVT-AV1, Opus, AAC,
LAME, GIF, `drawtext`, `loudnorm` and the palette filters.

To verify a packaged build end-to-end (loads the bundled sample, decodes a preview frame, runs
a real 150 KB target-size MP4 export and a 120 KB target-size GIF export through the worker
thread):

```bat
dist\SnapCut\SnapCut.exe --selftest report.json
```

It writes a small JSON report and exits with code 0 on success.

## Tests

```bat
python -m unittest -v test_snapcut
```

79 tests: pure-logic tests for crop geometry, rotation/flip mapping, filter graphs, audio
chains, aspect/pad maths and the target-size planner (video and GIF thresholds, frame-rate /
palette ladders and the 96 px floor), plus ffmpeg integration tests that generate a test clip
on the fly and verify real exports — trim/crop/B&W/text (including apostrophes, quotes, colons
and percent signs), Fit (pad) dims, rotation metadata, speed + loudnorm, size-target budgets
for Balanced / Keep resolution / Keep quality (asserting ≤ target bytes and the planned
dimensions), WebM VP9, WebM AV1, MOV, GIF without and with a target (gradient clip needing a
shrink pass, tiny target falling back to a smaller palette, cancellation), audio-only MP3/M4A
and cancellation. Integration tests are skipped automatically if ffmpeg/ffprobe are missing
(they take about 11 seconds here).

## Performance notes

- Preview frames are capped at 1024 px on the long side; B&W/brightness/contrast preview uses
  a 256-entry numpy LUT per frame, so playback stays smooth while the full-resolution image is
  only ever touched once, by ffmpeg, at export.
- Filter graphs and the caption text are written to small script files in a temp folder and
  loaded with `-/filter_complex` — no Windows command-line quoting traps, and caption text
  can contain any character (`expansion=none` + `textfile=`).
- H.264 uses `-preset medium`; VP9 uses `-row-mt 1 -deadline good -cpu-used 2`; AV1 uses
  SVT-AV1 preset 8. Target-size exports run pass 1 with `-an -f null -` (no file written).
- `-progress pipe:1` gives the exact encoded time for the progress bar; cancel terminates
  ffmpeg and deletes the partial output.

## Project layout

```
snapcut_qt.py              PySide6 GUI (frameless Qt interface, playback preview, worker thread export)
snapcut.py                 Shared core: probe, edit geometry, filter graphs, target-size planner, ffmpeg export
test_snapcut.py            Unit + ffmpeg integration tests (79)
docs/TARGET_SIZE.md        Fit-under-file-size algorithm spec
tools/make_icon.py         Generates assets/snapcut.png + assets/snapcut.ico
tools/make_screenshots.py  Regenerates screenshots/ by driving the real window
assets/                    Icon + bundled sample clip (assets/sample.mp4)
screenshots/               README screenshots
build.ps1                  Portable one-folder build with ffmpeg/ffprobe bundled + zip
requirements.txt           Runtime & helper dependencies
CREDITS.md, LICENSE        Attribution and MIT licence
```

## Credits & licenses

MIT for SnapCut's own code (`LICENSE`). SnapCut bundles no third-party code in the repository;
the portable build copies **FFmpeg** (`ffmpeg.exe`, `ffprobe.exe` — the gyan.dev build is
GPLv3) next to the exe as a separate program, and PyInstaller packages **PySide6 / Qt** (LGPLv3)
and **numpy** (BSD). Full details and links in [`CREDITS.md`](CREDITS.md).
