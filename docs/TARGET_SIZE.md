# Fit under a maximum file size — algorithm spec

SnapCut's headline feature answers one question: *"this clip must be at most N KB/MB —
what should I change?"*  The same planner in `snapcut.py` (`plan_export`) drives the live
summary in the bottom bar and the exporter itself, so what the bar promises is what ffmpeg
runs.

All units are decimal: **KB = 1000 bytes**, **MB = 1 000 000 bytes** (same as SnapScale).

## 1. Inputs

| Input | Where it comes from |
|---|---|
| Output duration `D` | `(trim_end − trim_start) / speed` — so speed changes what the budget can buy. |
| Base output canvas `W × H` | `compute_geometry()`: crop box (even pixels), Crop/Fit-pad canvas, rotation, and the optional resolution cap (short side ≤ chosen "p" value, never upscaled). |
| Frame rate `fps` | Source average frame rate (1–240). |
| Audio kept? | Audio mode is Keep **and** the source has an audio stream. |
| Target bytes `B` | `value × 1000` or `value × 1 000 000`. |
| Format | MP4 / MOV → `libx264` + AAC; WebM → `libvpx-vp9` or `libsvtav1` + Opus; MP3 / M4A audio-only; GIF → palette + trial encodes (section 4). |
| Strategy | `balanced` (default), `resolution`, `quality`. |

## 2. Budget conversion

```
total_kbps = B × 8 / D / 1000 × safety
```

`safety` leaves room for container/muxing overhead and encoder rate-control drift:

| Encoder | safety |
|---|---|
| libx264 | 0.965 |
| libvpx-vp9 | 0.965 |
| libsvtav1 | 0.90 (SVT-AV1's VBR mode overshoots more) |
| audio-only (MP3 / M4A) | 0.97 |

### Audio slice (video formats)

If audio is kept, pick the highest rung of **128, 96, 64, 32 kbps** such that

```
total_kbps − audio_kbps ≥ max(total_kbps × 0.5, 24 kbps)
```

If no rung qualifies, audio takes 32 kbps. Then

```
video_kbps = total_kbps − audio_kbps
```

If fewer than 8 kbps remain, the video budget is clamped to 8 kbps and the plan is flagged
as not achievable (it will warn that the export may exceed the target). With audio removed
(or no source audio) `video_kbps = total_kbps`.

### Audio-only formats

The bitrate is the highest rung of the format's ladder that fits `total_kbps`:

- MP3: 320, 256, 224, 192, 160, 128, 112, 96, 80, 64, 56, 48, 40, 32
- M4A (AAC): 256, 192, 160, 128, 96, 80, 64, 48, 32

If even the lowest rung is above the budget the lowest rung is used, the plan is flagged not
achievable, and the result is reported honestly. Without a target, audio-only uses 192 kbps.

## 3. Resolution ladder

Quality pressure is measured in **bits per pixel per frame**:

```
bpp = video_kbps × 1000 / (W_out × H_out × fps)
```

Each encoder + strategy has a minimum acceptable `bpp`:

| Encoder | Balanced | Keep resolution | Keep quality |
|---|---|---|---|
| libx264 | 0.040 | 0.010 | 0.075 |
| libvpx-vp9 | 0.028 | 0.007 | 0.052 |
| libsvtav1 | 0.022 | 0.005 | 0.042 |

VP9/AV1 thresholds are lower because those codecs need fewer bits for the same look.
`Keep quality` uses the highest threshold (shrinks the most), `Keep resolution` the lowest
(almost never shrinks).

Starting at factor `f = 1.0`:

1. `w, h = even(W × f), even(H × f)`.
2. If `bpp ≥ threshold` → stop; this is the output resolution.
3. Stop if the short side is already at the floor **144 px** (if the source itself is smaller
   than 144 px, it is never upscaled).
4. Try `f × 0.85`; if the dimensions cannot shrink further (hit the floor), snap to the floor
   and stop. Otherwise continue from step 1.

The chosen canvas `w × h` keeps the base aspect ratio (Fit-pad bars included). The content
rect and padding offsets are rescaled proportionally (`Geometry.resized`), rounded to even
pixels so 4:2:0 chroma stays aligned.

All thresholds are sanity floors, not aesthetic promises: **Keep resolution** happily
encodes 1080p at 0.6–1 Mbps, **Keep quality** will shrink 1080p to ~720p before letting the
bitrate drop below 0.075 bpp.

## 4. GIF: fitting without a bitrate knob

GIF is palette + LZW compressed and has no bitrate control, so SnapCut fits it with **trial
encodes**: it picks a starting point from a bytes-per-pixel model, encodes the whole clip,
measures the real file and refines. GIF encoding is cheap (the 6 s sample takes well under a
second per trial) and at most **7 trials** are run.

### Starting point (planner — instant, shown in the bar)

With budget `B`, output duration `D`, starting GIF rate `fps0` (the GIF rate dropdown, 8–30)
and base canvas `W0 × H0` (after crop/pad/rotation and the resolution cap):

```
available_bpp = B × 0.95 / (D × fps) / (W × H)      (bytes per pixel per frame)
```

Until `available_bpp` reaches the strategy threshold, step the factor by 0.85 (even pixels,
short side never below **96 px**, fps never below **5**):

| Strategy | Threshold | Steps, in order |
|---|---|---|
| Balanced | 0.16 | resolution → frame rate |
| Keep quality | 0.30 | resolution → frame rate |
| Keep resolution | 0.055 | frame rate → resolution (last resort) |

These thresholds sit in the middle of measured real-world GIF costs (crisp synthetic clips
~0.10–0.14 B/px/frame, smooth dithered gradients ~0.34–0.42), so the first trial is often
already close; the exporter corrects from the measurement either way.

### Trial loop (exporter — exact)

Each trial encodes the clip with the current `(W, H, fps, palette colours, dither)` and
measures the actual size `A`:

1. **`A ≤ B`** → usually done. If it was the first trial and `A < 0.68 × B`, one tuning trial
   grows resolution back toward the base canvas (or restores frame rate if resolution is
   already at the base) using the measured bytes-per-pixel. It never exceeds the base canvas
   or the starting frame rate, so the result is never upscaled.
2. **`A > B`** → predict the pixel area / frame rate that fits at the measured complexity and
   apply the strategy's cheapest-loss order:
   - **Balanced / Keep quality:** shrink resolution (`pixels × target/A × 0.95`), then lower
     frame rate (down to 5), then palette fallback.
   - **Keep resolution:** lower frame rate (down to 5), then palette fallback, then shrink
     resolution as a last resort.
3. **Palette fallback ladder** (once resolution and frame rate are at their floor):
   `256 sierra2_4a → 128 sierra2_4a → 64 bayer:bayer_scale=5 → 32 bayer → 16 none`.
   Dropping colours and dithering coarser takes gradient-heavy GIFs down to roughly a
   quarter/tenth of their size; flat cartoon content barely needs it.
4. Stop when the size fits, no move remains (absolute floor: 96 px short side, 5 fps,
   16 colours) or 7 trials have run. If the file is still over target, the result reports the
   actual size with a warning and `target_met = False` — never a false claim.

The bottom bar and result line report the final dimensions, frame rate, palette size (if it
was reduced) and the number of trial encodes. Audio is never part of a GIF.

## 5. Encoding

### Target mode → two-pass ABR

1. **Pass 1:** same input trim, filter graph and encoder settings with
   `-b:v <video_kbps>k -pass 1 -passlogfile <temp>` and `-an -f null -` (no file written).
2. **Pass 2:** `-b:v <video_kbps>k -pass 2`, audio mapped with the chosen bitrate, container
   flags (`+faststart` for MP4/MOV/M4A).
3. Measure the real output size `A`:

| Situation | Action (max 3 pass-2 attempts total) |
|---|---|
| `A > B` | Retry pass 2 with `video_kbps × min(0.97, B / A × 0.985)` unless the result would drop under 6 kbps. |
| `A < 0.90 × B` and this was the first attempt | One tuning pass upward: `video_kbps × min(1.35, B / A × 0.985)`. |
| otherwise | Accept. `target_met = (A ≤ B)`. |

An upward retry is skipped when the content is so simple that even more bits cannot fill the
budget; the export then finishes under target (which still satisfies "at most N").

If the final file is still over target (extremely tight budgets, encoder hard limits) the
result reports the actual size and adds a warning — SnapCut never claims a target was met
when it was not.

### No target → CRF single pass

The shared **Quality** slider is on the x264 CRF scale (14–34, default 20):

| Encoder | CRF mapping |
|---|---|
| libx264 | slider value |
| libvpx-vp9 | `round(value × 1.55)`, `-b:v 0` |
| libsvtav1 | `round(value × 1.5)` |

The bar's "≈" size is only a content-agnostic estimate using typical bits-per-pixel at CRF 20
scaled by `2^((20 − quality)/6)`; real CRF output varies with motion and detail.

## 6. Worked examples

| Source | Trim / speed | Format + strategy | Target | Result |
|---|---|---|---|---|
| 1280×720 gradients, 6 s, GIF start 15 fps | full | GIF Balanced | 1 MB | planner starts at 334×188 @ 15 fps; real dithered gradient is costlier, so trial 2 shrinks to 202×114 → 968 KB in 3 trials. |
| 1280×720 gradients, 6 s, GIF start 12 fps, 360p cap | full | GIF Keep resolution | 1 MB | planner keeps 640×360 and lowers fps to 11; exporter ends at 640×360 @ 5 fps with a 64-colour bayer palette → 921 KB in 4 trials. |
| 1280×720 gradients, 1 s, GIF start 10 fps | full | GIF Balanced | 20 KB | planner hits the 170×96 floor @ 7 fps; exporter ends at 170×96 @ 5 fps, 32 colours bayer → 15 KB in 5 trials. |
| 1920×1080, 30 fps, 60 s | full | MP4 Balanced | 10 MB | total ≈ 1.29 Mbps, audio 128 kbps, video ≈ 1.16 Mbps → 1080p bpp 0.019 < 0.040 → shrinks in 0.85× steps until bpp ≥ 0.040 (1180×664, bpp 0.049). |
| 1920×1080, 30 fps, 30 s | full | MP4 Keep resolution | 10 MB | video ≈ 2.45 Mbps → 1080p bpp 0.039 ≥ 0.010 → stays 1920×1080. |
| 1920×1080, 30 fps, 30 s | full | MP4 Keep quality | 10 MB | needs bpp ≥ 0.075 → shrinks until 1388×780 (bpp 0.075). |
| 1920×1080, 30 fps, 30 s | full | WebM AV1 Balanced | 10 MB | safety 0.90 → total 2.40 Mbps, video ≈ 2.27 Mbps; AV1 threshold 0.022 → 1080p bpp 0.037 ≥ 0.022 → stays 1920×1080. |
| 1280×720, 30 fps, 3 s | full | MP4 Balanced, audio removed | 20 KB | video ≈ 51.5 kbps → shrinks every rung down to the 256×144 floor (bpp 0.047 ≥ 0.040) → exported at 256×144. |
| 1280×720, 30 fps, 3 s | full | MP4 Balanced, audio removed | 350 KB | audio 0, video ≈ 901 kbps; 1280×720 bpp 0.033 < 0.040 → 1088×612 (bpp 0.045) → real file ≤ 350 KB. |
| 44.1 kHz stereo, 100 s | full | MP3 target | 2 MB | usable 155 kbps → 128 kbps CBR → ≈ 1.6 MB. |

## 7. Limits & honesty

- GIF changes come in discrete steps (resolution, frame rate, palette/dither), so the final
  file lands a few percent under the target rather than filled to the byte. The absolute GIF
  floor is 96 px short side, 5 fps and 16 colours; a target below that is reported honestly
  with the actual size.
- The video resolution floor is 144 px on the short side, so a target can be mathematically
  impossible for a given duration; SnapCut flags it (`achievable = False`) and reports the
  actual size instead of failing the export.
- Audio is never silently dropped to make room: it stays at the ladder's minimum of 32 kbps
  unless you choose *Remove audio*, in which case the video gets the whole budget.
- The planner is deterministic and pure — `test_snapcut.py` asserts the exact budgets,
  thresholds, floor behaviour and real output sizes of two-pass video exports and GIF trial
  encodes (including the shrink pass and palette fallback).
