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
SHARP_RADIUS_SECONDS = 0.5
"""How far either side of each target --smart-picks looks for a sharper frame."""
MOTION_WEIGHT = 2.0
"""How much a frame's change from the previous one (motion blur, cuts, flashes) costs its score."""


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


def _small_luma(clip: vs.VideoNode) -> vs.VideoNode:
    """`clip`'s luma, 8-bit and at most 640 wide (its props kept, e.g. _PictType)."""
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
    return core.resize.Bilinear(luma, width, height, format=vs.GRAY8)


def with_luma_range(clip: vs.VideoNode) -> vs.VideoNode:
    """`clip` shrunk to 8-bit luma, with LumaMin/LumaMax props (and its own props, e.g. _PictType)."""
    return vs_core().std.PlaneStats(_small_luma(clip), prop="Luma")


def with_detail(clip: vs.VideoNode) -> vs.VideoNode:
    """`with_luma_range`, plus the EdgeAverage and LumaDiff props `sharpness` reads.

    EdgeAverage is the squared Sobel gradient: detail and focus. Squared, a soft (blurred) edge
    scores lower than a crisp one of the same height, and fine grain counts for less than real
    edges; the plain average doesn't tell a ramp from a step. LumaDiff is the change from the
    previous frame (motion, cuts, flashes).
    """
    core = vs_core()
    small = _small_luma(clip)
    # Frame 0 has no previous frame: its change is measured against frame 1 instead.
    previous = small[1] + small[:-1] if len(small) > 1 else small
    stats = core.std.PlaneStats(small, previous, prop="Luma")
    energy = core.std.Expr(core.std.Sobel(stats), "x x * 64 /")
    return core.std.PlaneStats(energy, prop="Edge")


def sharpness(frame: vs.VideoFrame) -> float:
    """How clean a `with_detail` frame is to compare on: detailed, in focus and still.

    Only comparable between nearby frames: grain and the film's look shift the scale a lot.
    """
    props = frame.props
    edge, motion = props.get("EdgeAverage"), props.get("LumaDiff")
    if not isinstance(edge, (int, float)) or not isinstance(motion, (int, float)):
        return 0.0
    return float(edge) - MOTION_WEIGHT * float(motion)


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
    judge: vs.VideoNode | None = None,
    judge_offset: int = 0,
) -> list[int]:
    """Comparison frames of the encode, moved to the next B frame when one is close.

    B frames are the most compressed, so they show an encode's weaknesses best. When the encode
    has none (intra-only, or B frames not flagged), the evenly spaced frames are used as they are.
    `valid(n)` rejects frames whose source counterpart is out of range.

    With `judge` (--smart-picks), each pick is instead the sharpest, stillest B frame within
    SHARP_RADIUS_SECONDS of its target, judged on `judge` frame `n + judge_offset`. Pass the
    source: judged on the encode, the picks would favour the frames the encode kept best.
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
    detail = with_detail(judge) if judge is not None else None
    radius = 0
    if detail is not None:
        fps = encode.fps.numerator / encode.fps.denominator if encode.fps.denominator else 24.0
        spacing = max(1, (hi - lo) // count)
        radius = max(1, min(round(fps * SHARP_RADIUS_SECONDS), spacing // 2))
        log(f"Picking the sharpest frame within {radius} frame(s) of each target (judged on the source)")

    def usable(n: int) -> bool:
        return valid(n) and n not in picked

    def move_off_blank(start: int, ahead: int) -> int | None:
        """A fade or black stretch: the first frame past it with content (or before it, at the end)."""
        found = _first_with_content(scored, range(start + ahead, min(start + BLANK_SEARCH, hi)))
        if found is None:  # black to the end of the range: look back instead
            found = _first_with_content(scored, range(start - 1, max(start - BLANK_SEARCH, lo) - 1, -1))
        return found

    for target in targets:
        if detail is not None:
            # One in-order pass over the window decodes each frame once; a forward check first
            # and then a step back would seek to the keyframe again.
            choice, content = _sharpest_near(scored, detail, judge_offset, target, radius, lo, hi, want_b, usable)
            if not content and (found := move_off_blank(target, radius + 1)) is not None:
                skipped_blank += 1
                # Centre the window on the content side of `found` (past it, or before it).
                center = found + radius if found > target else found - radius
                choice, _ = _sharpest_near(scored, detail, judge_offset, center, radius, lo, hi, want_b, usable)
            if choice is not None:
                picked.append(choice)
            continue
        start = target
        window = list(range(start, min(start + SEARCH_AHEAD, hi)))
        frames = _fetch(scored, window)
        if window and all(is_blank(f) for f in frames):
            found = move_off_blank(start, SEARCH_AHEAD)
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


def _sharpest_near(
    scored: vs.VideoNode,
    detail: vs.VideoNode,
    offset: int,
    center: int,
    radius: int,
    lo: int,
    hi: int,
    want_b: bool,
    usable: Callable[[int], bool],
) -> tuple[int | None, bool]:
    """The best frame within `radius` of `center`: not solid, a B frame if any, then the sharpest.

    `scored` is the encode (`with_luma_range`), `detail` the judged clip (`with_detail`), whose
    frame `n + offset` matches encode frame `n`. Ties go to the frame nearest `center`. Returns
    (frame, whether the window had any frame that isn't solid).
    """
    window = [n for n in range(max(lo, center - radius), min(hi, center + radius + 1)) if usable(n)]
    window = [n for n in window if 0 <= n + offset < len(detail)]
    if not window:
        return None, True
    encoded = [scored.get_frame_async(n) for n in window]
    judged = [detail.get_frame_async(n + offset) for n in window]
    candidates = [(n, e.result(), j.result()) for n, e, j in zip(window, encoded, judged, strict=True)]
    with_content = [c for c in candidates if not is_blank(c[1]) and not is_blank(c[2])]
    candidates = with_content or candidates
    if want_b:
        candidates = [c for c in candidates if _pict_type(c[1]) in B_TYPES] or candidates
    best = max(candidates, key=lambda c: (sharpness(c[2]), -abs(c[0] - center)))
    return best[0], bool(with_content)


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
