# FrameForge

Frame-accurate source vs encode comparison screenshots, powered by FFmpeg.

FrameForge picks comparison frames across an encode (preferring B frames), finds the matching source
frames by comparing pictures, and writes titled PNG pairs plus a set of sync-check images. It handles
encodes that were **IVTC'd, deinterlaced, retimed or trimmed**, tone maps HDR for viewing, and reuses
the crop [VideoForge](https://github.com/jessielw/VideoForge) recorded for the encode.

FrameForge 3 is a single program. It needs only `ffmpeg` and `ffprobe`: no VapourSynth, no plugins, and
nothing is indexed.

## Install

1. Download the archive for your system from the [releases](https://github.com/jessielw/FrameForge/releases)
   (`windows-x64`, `linux-x64`, `macos-arm64`, `macos-x64`) and unpack it anywhere.
2. Get FFmpeg with **libzimg** and **libass** (most builds have both):
   - Windows: the [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) or [BtbN](https://github.com/BtbN/FFmpeg-Builds/releases) builds
   - Linux: your package manager's `ffmpeg`
   - macOS: `brew tap homebrew-ffmpeg/ffmpeg && brew install homebrew-ffmpeg/ffmpeg/ffmpeg --with-zimg`
     (Homebrew's own `ffmpeg` has neither)
3. Put `ffmpeg` and `ffprobe` on PATH or next to `frameforge`, or pass `--ffmpeg`/`--ffprobe`.

Check the setup with:

```
frameforge doctor
```

From source: `cargo install --git https://github.com/jessielw/FrameForge`.

## Usage

```
frameforge --source SOURCE.mkv --encode ENCODE.mkv [options]
```

Images go to `<encode name>_images/` next to the encode (or `--image-dir`):

```
img_comparison/  01a_source__5457.png  01b_encode__5457.png  02a_source__...   (pairs, sorted)
img_selected/    (empty, for your picks)
img_sync/        01b_encode__9818.png  02b_encode__18537.png                   (reference frames)
img_sync/sync1/  01a_source__9813.png ... 11a_source__9823.png                  (source ±5 around ref 1)
img_sync/sync2/  ...
```

Source frame numbers are always the source file's own, so any player shows the same frame.

### How source frames are found

1. **Estimate.** Each encode frame's source frame is estimated from the timestamps, or from the frame
   counts when the encode was retimed (`--field-filter assume-fps`).
2. **Field filter.** A telecined source (5 frames for the encode's 4) is field matched around each frame
   with FFmpeg's `fieldmatch`, which recreates film frames that never appear whole in the source. The
   kind of filter comes from the encode's VideoForge job record when there is one
   (`<source>_tmp/*/*.videoforge.json`), else from the frame counts and field order. Override it with
   `--field-filter {auto,none,ivtc,select-even,assume-fps,deinterlace}`.
3. **Sync check.** Sampled encode frames are compared with source frames up to 2 seconds either side. An
   offset most samples agree on is applied and reported (a trimmed or padded encode is found on its
   own). Each pair is then matched on its own picture, so a local shift doesn't break it.
   `--no-verify-sync` skips this; `--re-sync=-N` adds a manual offset.

The `img_sync` images are there for a manual look.

### HDR and Dolby Vision

PQ video (HDR10, HDR10+, Dolby Vision profiles 7 and 8) is tone mapped to SDR for viewing with a static
Hable curve (`--tone-map`). Dolby Vision **profile 5** has no HDR10 base layer, so FrameForge applies each
frame's Dolby Vision reshaping itself, on the CPU, before tone mapping: no GPU or Vulkan is needed, so it
works on headless servers too.

### Frame timestamps

Frame N's timestamp is computed for constant frame rate video, from the first frame's timestamp as the
decoder reports it (which also covers decoder delay, as with VC-1 in MKV). Variable frame rate video
reads every packet's timestamp instead (one pass over the file). `--exact-timestamps` forces that for
files whose timestamps can't be trusted.

### Options

Run `frameforge --help` for the full list. The main groups:

| Group | Options |
| --- | --- |
| Frames | `--comparison-count` (20), `--smart-picks`, `--start-trim`/`--end-trim` (12%), `--frames s1:e1:s2:e2`, `--seed` |
| Image | `--left/right/top/bottom-crop`, `--adv-resize-*` (whole pixels), `--tone-map {auto,on,off}` (default auto: on for PQ video; `--no-tone-map` skips), `--png-compression {0,1,2}` |
| Titles | `--source-sub-title`, `--encode-sub-title`, `--sub-*` (font, size, colors, alignment, margins...) |
| Sync | `--field-filter`, `--no-videoforge`, `--no-verify-sync`, `--sync-images {always,auto,never}`, `--re-sync`, `--exact-timestamps` |
| Output | `--image-dir`, `--progress {text,json}`, `--ffmpeg`, `--ffprobe`, `--workers` |

FrameForge 2's indexing flags (`--indexer`, `--source-indexer`, `--*-index-path`, `--index-dir`,
`--plugin-dir`) are still accepted and ignored.

### For programs: `--progress json`

One JSON object per line on stdout, for example:

```json
{"event": "step", "step": "index_source", "message": "Source ready", "progress": 15}
{"event": "sync", "message": "Sync verified (8 of 8 samples agree)", "offset": 0, "measured": 0}
{"event": "image", "kind": "img_comparison", "path": "...", "frame": 5457, "progress": 52}
{"event": "done", "output": "...", "progress": 100}
```

Errors are `{"event": "error", "message": ...}`. Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Failure |
| 2 | Bad arguments |

**Using the images without review** (a program that accepts them automatically): pass `--smart-picks --sync-images auto`.
With `auto`, the `img_sync` folder gets images only when the sync check can't confirm the sync, so an
`img_sync` with no PNGs after a successful run means the sync was confirmed. Send anything else to a
person.

## Development

```
cargo build --release
cargo test          # the end-to-end tests make their own videos with ffmpeg (skipped without it)
cargo fmt --check && cargo clippy --all-targets -- -D warnings
```

CI (GitHub Actions) runs the tests on Windows, Linux and macOS with a real FFmpeg. Pushing a version tag
(`3.0.0`, as in `Cargo.toml`) builds the archives for each system and adds them to the release for that tag.
