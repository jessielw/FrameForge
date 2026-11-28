"""Choosing which frames to compare."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import random

import vapoursynth as vs

from frameforge.errors import FrameForgeError

B_TYPES = {"B", b"B"}
SEARCH_AHEAD = 5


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

    picked: list[int] = []
    for target in targets:
        choice = target
        if want_b:
            window = [n for n in range(target, min(target + SEARCH_AHEAD, hi))]
            for n, frame in zip(window, _fetch(encode, window), strict=True):
                if _pict_type(frame) in B_TYPES:
                    choice = n
                    break
        if valid(choice) and choice not in picked:
            picked.append(choice)

    if not picked:
        raise FrameForgeError("No usable comparison frames (is the encode incomplete or corrupt?).")
    log(f"Finished generating {len(picked)} 'B' frames")
    return picked


def pick_sync_references(frames: Sequence[int], rng: random.Random) -> list[int]:
    """Two of the comparison frames, for the manual sync check images."""
    if len(frames) < 2:
        return list(frames)
    return sorted(rng.sample(list(frames), 2))
