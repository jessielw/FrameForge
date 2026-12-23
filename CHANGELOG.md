# Changelog

All notable changes to this project will be documented in this file starting with **1.3.6**.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.1] - 2026-12-23

### Fixed

- **Frame count with longer audio.** MKV and TS files whose audio outlasts the video no longer count
  frames past the end of the video, which lost comparison pairs ([#8](https://github.com/jessielw/FrameForge/issues/8)).
- **Wrong or missing frames from TS, M2TS and VOB files.** Seeking between two keyframes gave a frame
  from after the next keyframe, or none at all; these files are now read from the keyframe before.

## [3.0.0] - 2026-12-20

A rewrite in Rust that reads video with FFmpeg. VapourSynth, its plugins and indexes are gone: FrameForge
is one program that needs only `ffmpeg` and `ffprobe`, on Windows, Linux and macOS. The output layout,
the `--progress json` events and the flags callers pass keep working.

### Added

- **Builds for Windows, Linux and macOS** (x64, and Apple silicon), one file each.
- **No indexing.** Frame timestamps are computed for constant frame rate video (variable frame rate
  video reads them in one pass), so a run starts at once instead of indexing both files first.
- **Wider sync search.** The sync check looks up to 2 seconds either side (was 3 frames), so a trimmed or
  padded encode is found without `--re-sync`. Each pair is then matched on its own picture.
- **Parallel rendering.** Several FFmpeg processes write images at once (`--workers`).
- `--ffmpeg`, `--ffprobe`: which FFmpeg to use (default: next to FrameForge, else PATH).
- `--exact-timestamps`: read every frame's timestamp, for files whose timestamps can't be trusted.
- `--field-filter deinterlace`.
- **Dolby Vision profile 5**: each frame's reshaping is applied on the CPU (the same math as libplacebo),
  so profile 5 sources get correct colours without a GPU, also on headless servers.
- `frameforge doctor` checks FFmpeg and the filters FrameForge uses.

### Changed

- **IVTC** is done with FFmpeg's `fieldmatch` around each frame instead of replaying the VideoForge job's
  VapourSynth script. The job record still gives the crop and the kind of field filter.
- **Source frame numbers** are the source file's own, also for IVTC'd encodes (they were numbers after
  the field filter). `--frames` and `--re-sync` count source frames the same way.
- **Tone mapping** is a static Hable curve (FFmpeg's `zscale` + `tonemap`) for viewing, instead of
  awsmfunc's DynamicTonemap: images are a little different in brightness from 2.x.
- **Advanced resize** values are rounded to whole pixels.
- Progress messages say "Source ready"/"Encode ready" instead of "... index completed".

### Removed

- The Python package, the Python API and the portable Python bundle.
- The indexing flags (`--indexer`, `--source-indexer`, `--source-index-path`, `--encode-index-path`,
  `--index-dir`, `--plugin-dir`) do nothing; they are still accepted so existing callers keep working.

## [2.0.1] - 2026-11-28

A rewrite as an installable package with a portable Windows build. Every 1.x flag still works, and the
output layout and progress lines programs driving it read are unchanged. Three 1.x flags are removed (see Removed).

### Added

- **Automatic tone mapping.** PQ (HDR10, HDR10+, Dolby Vision with a PQ base) is detected from the video's
  transfer tag and tone mapped to SDR without a flag. **--tone-map {auto,on,off}** (bare **--tone-map** still
  forces it on) and **--no-tone-map** override it. The encode is now measured against the source frames it
  pairs with, so a re-sync offset no longer skews its brightness curve.
- **IVTC-aware sync.** Telecined sources (e.g. 1080i29.97 Blu-rays) against field-matched/decimated
  encodes (23.976) now line up frame for frame. 1.x only knew 2:1 deinterlacing and drifted on 5:4.
- **VideoForge integration.** The encode's VideoForge job record (`<source>_tmp/*/*.videoforge.json`) is
  read to replay its exact field filter (e.g. VFM + VDecimate), indexer and crop on the source. The record
  is matched to the encode by name, or by size when the encode was renamed. **--no-videoforge** turns it off.
- **--field-filter** {auto, none, ivtc, select-even, assume-fps}: without a job record, auto infers the
  filter from the frame counts (5:4 IVTC, 2:1 half rate, 1:1 retime).
- **Sync check.** Image similarity around sampled frames confirms the sync and corrects a constant offset
  automatically (**--no-verify-sync** skips it). It samples at least 8 frames, even with a low
  **--comparison-count**. **--re-sync** still adds a manual offset.
- **--sync-images** {always, auto, never}: `auto` skips the img_sync images (half of the PNGs) when the
  sync check is conclusive. The default, `always`, keeps them for callers that show them.
- **Index reuse.** Indexes from VideoForge's `*_tmp`, StaxRip's `*_temp` and 1.x are found automatically.
  They are copied into FrameForge's own cache (**--index-dir**, default the user cache folder) and never
  written to. FrameForge no longer writes indexes next to the media.
- **Solid frames skipped.** A comparison pick that lands on a black (or single-colour) frame moves to the
  nearest frame with content. Dark gradients and other low-detail frames are kept: they show banding.
- **--smart-picks**: each comparison moves to the sharpest, stillest frame within half a second of its
  spot, so motion blur, soft focus, cuts and flashes are passed over. Judged on the source, so the picks
  don't favour the frames the encode kept best. Still a B frame when the encode has them. Costs one more
  source decode per pick: about 1 s each on a heavy 4K source, a fraction of that at 1080p.
- **Sync check on held frames.** When no single sample has a clear winner (limited animation, static
  shots), the samples are combined: one next to a cut rules out the offsets across the cut, and the sync
  is confirmed when exactly one offset is left. Samples that clearly disagree still make it inconclusive.
- **No false retime.** Equal frame counts with rates under 1% apart (an MKV's millisecond timestamps make
  24000/1001 read as 500/21) no longer count as a retime; only a real one (PAL speedup) gets AssumeFPS.
- **--source-indexer** to index the source differently from the encode.
- **--progress json**: one JSON event per line, for programs driving FrameForge.
- **--plugin-dir** / `FRAMEFORGE_PLUGIN_DIR`, **--seed**, and `frameforge doctor` (VapourSynth, plugins
  and paths).
- `pip install` / `uv tool install`: VapourSynth R82 and the L-SMASH-Works, VIVTC and SubText plugins come
  as wheels. FFMS2 is optional.
- Portable Windows build (uv's standalone Python + VapourSynth + plugins, `FrameForge.exe` launcher) and
  GitHub Actions CI/release workflows.

### Changed

- The repository moved to GitHub.
- PNGs are written with Pillow (no fpng/imwri plugins). **--png-compression** keeps the old
  **--fpng-compression** 0/1/2 meaning.
- The source is resized to the encode when either dimension differs (1.x needed both to differ).
- Sync images are numbered in order (`01a_source__N`, `02a_source__N+1`, ...).

### Removed

- **--img-lib** (PNGs always use Pillow now). Callers that still pass it get an "unrecognized arguments"
  error: drop the flag.
- **--release-sub-title**, deprecated since 1.3.x. Use **--encode-sub-title**.
- **--fpng-compression**, renamed **--png-compression** (same 0/1/2 levels).

### Fixed

- Comparison frames were picked using the source's length, so a shorter encode could overrun.
- Frames without a nearby B frame were dropped. They are now kept, so the requested count is generated.
- Resolving paths on mapped network drives could stall for minutes.

## [1.4.0] - 2025-4-01

### Added

- New arg **--source-sub-title**, to define the **Source** image subtitles (defaults to 'Source').
- New arg **--fpng-compression**, this allows control over fpng's compression level (defaults to 1 - slow compression).
- New arg **--sub-font-name**, this allows control of subtitle font names (defaults to Segoe UI).
- New arg **--sub-secondary-color**, this allows control of the secondary subtitle color.
- New arg **--sub-outline-color**, this allows control of the outline subtitle color.
- New arg **--sub-back-color**, this allows control of the back subtitle color.
- New args **--sub-bold**, **--sub-italic**, **--sub-underline**, and **--sub-strikeout** this allows control of several styles (bold defaults to 1).
- New args **--sub-scale-x** and **--sub-scale-y** this allows control of subtitle scaling (defaults to 100).
- New arg **--sub-spacing**, this allows control of the subtitle spacing (defaults to 0).
- New arg **--sub-border-style**, this allows control of the subtitle spacing (defaults to 0).
- New arg **--sub-outline-width**, this allows control of the subtitle outline width (defaults to 1).
- New arg **--sub-shadow-depth**, this allows control of the subtitle shadow depth (defaults to 0).
- New args **--sub-left-margin**, **--sub-right-margin**, and **--sub-vertical-margin**, this allows control of several margins (they all default to 10).
- New arg **--start-trim**, this allows control of the starting percentage to generate images from (defaults to 12%).
- New arg **--end-trim**, this allows control of the ending percentage to generate images from (defaults to 12%).
- Moving images now warns/gives the user a chance to close folders/files/terminals related to the path of the image output via a message/timer in an attempt to avoid failure.
- Now catches **KeyboardInterrupt** and properly exits/cleans up.

### Changed

- **--release-sub-title** now defaults to 'Encode'.
- **--release-sub-title** is set to be deprecated, replaced with **--encode-sub-title**. You will get a warning if you use **--release-sub-title** until the next version.
- Improve description for alignment.
- Massively improved **b-frame** detection logic for the **encode** images. It now can handle _smaller_ files by utilizing a **fallback** mode that will find **I**, **P**, and **B** frames if there isn't enough **b-frames** in a media file.
- **B-frame** detection now **randomly** does a small offset to generate **unique** images on the same film when ran multiple times.
- **B-frame** detection is now **async** detecting things in batches of 5, this can massively speed up the detection around **40x** depending on drive speed.

### Fixed

- Potential issue with an unbound error.
- Some minor code issues and type hinting.
