"""Choosing which frames to compare."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import random

import vapoursynth as vs

from frameforge._core import vs_core
from frameforge.errors import FrameForgeError

B_TYPES = {"B", b"B"}
SEARCH_AHEAD = 5
BLANK_LUMA_RANGE = 6
"""Max minus min luma (8-bit, downscaled) at or under which a frame is solid."""
BLANK_SEARCH = 240
"""How far past a solid frame to look for one with content (about 10 seconds)."""


def parse_frame_pairs(value: str) -> tuple[int, ...]:
    """`--frames` text `s1:e1:s2:e2...` -> (s1, e1, s2, e2, ...)."""
    parts = value.split(":")
    if not parts or not all(p.strip().isdigit() for p in parts):
        raise ValueError("expected source:encode frame pairs, e.g. 1500:1500:3000:3001")
    if len(parts) % 2:
        raise ValueError("frames come in source:encode pairs (an even count of numbers)")
    return tuple(int(p) for p in parts)


def trimmed_targets(
    total: int, count: int, start_trim: int, end_trim: int, rng: random.Random
) -> tuple[list[int], int, int]:
    """Evenly spaced frames in the trimmed range, with a random phase. Returns (frames, lo, hi)."""
    if not (0 <= start_trim <= 100 and 0 <= end_trim <= 100):
        raise ValueError("trim percentages must be between 0 and 100")
    if count <= 0:
        raise ValueError("the comparison count must be at least 1")
    lo = total * start_trim // 100
    hi = total - total * end_trim // 100
    available = hi - lo
    if available <= 0:
        raise FrameForgeError("The start/end trim leaves no frames to compare.")
    interval = max(1, available // count)
    phase = rng.randrange(interval)
    frames = [lo + phase + i * interval for i in range(count)]
    return [f for f in frames if f < hi], lo, hi


def _fetch(clip: vs.VideoNode, frames: Sequence[int]) -> list[vs.VideoFrame]:
    futures = [clip.get_frame_async(n) for n in frames]
    return [f.result() for f in futures]


def _pict_type(frame: vs.VideoFrame) -> object:
    return frame.props.get("_PictType")


def with_luma_range(clip: vs.VideoNode) -> vs.VideoNode:
    """`clip` shrunk to 8-bit luma, with LumaMin/LumaMax props (and its own props, e.g. _PictType)."""
    core = vs_core()
    width = min(640, clip.width)
    height = max(2, round(clip.height * width / clip.width / 2) * 2)
    family = clip.format.color_family
    if family == vs.RGB:
        luma = core.std.ShufflePlanes(core.resize.Bilinear(clip, format=vs.YUV444P8, matrix_s="709"), 0, vs.GRAY)
    elif family == vs.GRAY:
        luma = clip
    else:
        luma = core.std.ShufflePlanes(clip, 0, vs.GRAY)
    small = core.resize.Bilinear(luma, width, height, format=vs.GRAY8)
    return core.std.PlaneStats(small, prop="Luma")


def is_blank(frame: vs.VideoFrame) -> bool:
    """A solid frame (black, white or one flat colour): nothing to compare.

    Only the brightness spread counts, not detail: smooth gradients are low in detail but are
    where banding shows, so they make good comparisons.
    """
    props = frame.props
    low, high = props.get("LumaMin"), props.get("LumaMax")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return False
    return high - low <= BLANK_LUMA_RANGE


def pick_comparison_frames(
    encode: vs.VideoNode,
    count: int,
    start_trim: int,
    end_trim: int,
    rng: random.Random,
    valid: Callable[[int], bool] = lambda _n: True,
    log: Callable[[str], None] = print,
) -> list[int]:
    """Comparison frames of the encode, moved to the next B frame when one is close.

    B frames are the most compressed, so they show an encode's weaknesses best. When the encode
    has none (intra-only, or B frames not flagged), the evenly spaced frames are used as they are.
    `valid(n)` rejects frames whose source counterpart is out of range.
    """
    total = len(encode)
    targets, lo, hi = trimmed_targets(total, count, start_trim, end_trim, rng)
    log(f"\nGenerating {count} 'B' frames for comparison images (Trimmed Range: {lo} - {hi})")

    sample = sorted({int(i * (total - 1) / 9) for i in range(10)}) if total > 1 else [0]
    want_b = any(_pict_type(f) in B_TYPES for f in _fetch(encode, sample))
    if not want_b:
        log("No 'B' frames detected in sample check, falling back early.")

    scored = with_luma_range(encode)
    picked: list[int] = []
    skipped_blank = 0
    for target in targets:
        start = target
        window = list(range(start, min(start + SEARCH_AHEAD, hi)))
        frames = _fetch(scored, window)
        if window and all(is_blank(f) for f in frames):
            # A fade or black stretch: move to the first frame past it that has content.
            found = _first_with_content(scored, range(start + SEARCH_AHEAD, min(start + BLANK_SEARCH, hi)))
            if found is None:  # black to the end of the range: look back instead
                found = _first_with_content(scored, range(start - 1, max(start - BLANK_SEARCH, lo) - 1, -1))
            if found is not None:
                skipped_blank += 1
                start = found
                window = list(range(start, min(start + SEARCH_AHEAD, hi)))
                frames = _fetch(scored, window)
        candidates = list(zip(window, frames, strict=True))
        # Frames with content first; an all-solid window (nothing better nearby) is used as it is.
        candidates = [(n, f) for n, f in candidates if not is_blank(f)] or candidates
        choice = candidates[0][0] if candidates else start
        if want_b:
            choice = next((n for n, f in candidates if _pict_type(f) in B_TYPES), choice)
        if valid(choice) and choice not in picked:
            picked.append(choice)

    if not picked:
        raise FrameForgeError("No usable comparison frames (is the encode incomplete or corrupt?).")
    if skipped_blank:
        log(f"Moved {skipped_blank} pick(s) off solid black/flat frames")
    log(f"Finished generating {len(picked)} 'B' frames")
    return picked


def _first_with_content(scored: vs.VideoNode, frames: range, chunk: int = 12) -> int | None:
    """The first of `frames` (in its order, forwards or backwards) that isn't solid."""
    for begin in range(0, len(frames), chunk):
        window = list(frames[begin : begin + chunk])
        for n, frame in zip(window, _fetch(scored, window), strict=True):
            if not is_blank(frame):
                return n
    return None


def pick_sync_references(frames: Sequence[int], rng: random.Random) -> list[int]:
    """Two of the comparison frames, for the manual sync check images."""
    if len(frames) < 2:
        return list(frames)
    return sorted(rng.sample(list(frames), 2))
