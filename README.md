# FrameForge

Frame-accurate source vs encode comparison screenshots, powered by VapourSynth.

FrameForge picks comparison frames across an encode (preferring B frames), finds the matching source
frames, and writes titled PNG pairs plus a set of sync-check images. It handles encodes that were
**IVTC'd, deinterlaced or retimed**. It also reuses what [VideoForge](https://github.com/jessielw/VideoForge)
left behind: the encode's exact field filter and the indexes it already built.

## Install

**Windows, portable:** download `FrameForge-<version>-windows-x64.zip` from the
[releases](https://github.com/jessielw/FrameForge/releases), unzip it anywhere and run `FrameForge.exe`.
It contains its own Python, VapourSynth R82 and all plugins.

**pip / uv (Windows, Linux, macOS):**

```
uv tool install git+https://github.com/jessielw/FrameForge
# or: pip install git+https://github.com/jessielw/FrameForge
```

VapourSynth and the L-SMASH-Works, VIVTC and SubText plugins install as wheels. FFMS2 is only needed for
`--indexer ffms2` and for sources VideoForge indexed with FFMS2. On Windows, `python scripts/fetch_plugins.py`
downloads it into `plugins/`. Elsewhere, use your package manager. Point FrameForge at a plugin folder
with `--plugin-dir` or `FRAMEFORGE_PLUGIN_DIR`.

Check the setup with:

```
frameforge doctor
```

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

### Sync: how source frames are matched

1. **VideoForge job record.** FrameForge looks in `<source file name>_tmp/` for the job that produced the
   encode. It matches the encode by file name, or by size if it was renamed. If found, it replays the
   job's field filter (e.g. `VFM` + `VDecimate`) on the source with the same indexer, and uses the job's
   crop.
2. **Otherwise, inferred from frame counts:**
   - 5:4 → IVTC (VFM + VDecimate, field order from the source)
   - 2:1 → half rate
   - 1:1 with different rates → AssumeFPS
3. **Sync check.** Sampled frames are compared with source frames ±3 around them. A consistent offset is
   corrected automatically and reported. The `img_sync` images are still there for a manual look.

Override with `--field-filter {auto,none,ivtc,select-even,assume-fps}`, `--no-videoforge`,
`--no-verify-sync` and `--re-sync=-N`.

### Indexes

- **Reuse:** existing indexes are found next to the media, in this order:
  1. VideoForge's `*_tmp`
  2. StaxRip's `*_temp`
  3. FrameForge 1.x's
- **Read-only:** found indexes are copied into FrameForge's cache (`--index-dir`, default
  `%LOCALAPPDATA%\frameforge\indexes` or `~/.cache/frameforge/indexes`) and never modified in place.
- **Explicit paths:** `--source-index-path` / `--encode-index-path` are used and written as given. A
  0-byte file there means "build it here".
- **Indexes from VideoForge:** VideoForge's built-in `frameforge` plugin (Settings → Plugins → Configure
  FrameForge indexes, or `[plugins.frameforge] index = "first"` in videoforge.toml) writes L-SMASH Works indexes for the first episode of each season when a job
  is done. L-SMASH Works only checks an index's file size and format version, so those load on Windows
  as they are and FrameForge skips indexing (about 7 s instead of about 90 s per comparison over a share).
- **Cross-platform FFMS2 indexes:** an FFMS2 index only opens with the exact FFMS2 and FFmpeg
  versions that wrote it. Indexes from VideoForge's Linux build (FFMS2 5.1.x) are rebuilt by the
  Windows FFMS2 5.0 the first time, then cached.

### Options

Run `frameforge --help` for the full list. The main groups:

| Group | Options |
| --- | --- |
| Frames | `--comparison-count` (20), `--smart-picks`, `--start-trim`/`--end-trim` (12%), `--frames s1:e1:s2:e2`, `--seed` |
| Image | `--left/right/top/bottom-crop`, `--adv-resize-*`, `--tone-map {auto,on,off}` (default auto: on for PQ video; `--no-tone-map` skips), `--png-compression {0,1,2}` |
| Titles | `--source-sub-title`, `--encode-sub-title`, `--sub-*` (font, size, colors, alignment, margins...) |
| Indexing | `--indexer {lsmash,ffms2}`, `--source-indexer`, `--index-dir`, `--plugin-dir` |
| Output | `--image-dir`, `--progress {text,json}` |

### For programs: `--progress json`

One JSON object per line on stdout, for example:

```json
{"event": "step", "step": "index_source", "message": "Source index completed", "progress": 15}
{"event": "sync", "message": "Sync verified (5 of 8 samples agree)", "offset": 0, "measured": 0}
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

### Python API

```python
from pathlib import Path
from frameforge import CompareOptions, compare

output = compare(CompareOptions(source=Path("source.mkv"), encode=Path("encode.mkv"), comparison_count=12))
```

## Development

```
uv sync
uv run python scripts/fetch_plugins.py        # Windows: FFMS2 into plugins/
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run basedpyright
uv run python scripts/build_portable.py       # Windows: build/portable/FrameForge-<version>-windows-x64.zip
```

CI (GitHub Actions) runs the tests on Windows and Linux and builds the portable zip. Pushing a version tag
(`2.0.0`) adds the zip to the release for that tag (or creates it), after checking that the wheel builds and installs.
