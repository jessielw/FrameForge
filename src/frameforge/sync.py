"""Bringing the source to the encode's frames, and checking that it worked.

The encode may have been field matched/decimated (IVTC: 5 frames -> 4), deinterlaced to half rate
(2 -> 1) or only retimed. Picking "the same frame number" in both only lines up once the source
went through the same field filter, so FrameForge either replays the filter VideoForge recorded
for the encode, or infers one from the frame counts, and then measures the remaining offset.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
import re

import vapoursynth as vs

from frameforge import plugins
from frameforge._core import vs_core
from frameforge.errors import FrameForgeError
from frameforge.options import FieldFilter
from frameforge.videoforge import VideoForgeJob


class Side(StrEnum):
    SOURCE = "source"
    ENCODE = "encode"


@dataclass(frozen=True, slots=True)
class SyncPlan:
    kind: FieldFilter
    origin: str
    """"videoforge" (replayed from the job record), "auto" (inferred) or "user" (--field-filter)."""
    side: Side = Side.SOURCE
    description: str = ""
    script: str | None = None


def classify(
    source_frames: int, source_fps: Fraction, encode_frames: int, encode_fps: Fraction
) -> tuple[FieldFilter, Side]:
    """Infer the field filter from frame counts (and rates)."""
    if source_frames <= 0 or encode_frames <= 0:
        return FieldFilter.NONE, Side.SOURCE
    ratio = source_frames / encode_frames
    if abs(ratio - 1.0) <= 0.01:
        # Rates within 1% are the same rate read from rounded timestamps (an MKV's millisecond ones make
        # L-SMASH Works report 24000/1001 as 500/21); a real retime, such as PAL speedup, is ~4%.
        if source_fps and encode_fps and abs(source_fps / encode_fps - 1) > Fraction(1, 100):
            return FieldFilter.ASSUME_FPS, Side.SOURCE
        return FieldFilter.NONE, Side.SOURCE
    if abs(ratio - 1.25) <= 0.02:
        return FieldFilter.IVTC, Side.SOURCE
    if abs(ratio - 2.0) <= 0.03:
        return FieldFilter.SELECT_EVEN, Side.SOURCE
    if abs(ratio - 0.5) <= 0.01:
        return FieldFilter.SELECT_EVEN, Side.ENCODE
    return FieldFilter.NONE, Side.SOURCE


def plan(
    requested: FieldFilter,
    job: VideoForgeJob | None,
    source: vs.VideoNode,
    encode: vs.VideoNode,
) -> SyncPlan:
    if requested is not FieldFilter.AUTO:
        side = Side.SOURCE
        if requested is FieldFilter.SELECT_EVEN and len(source) < len(encode):
            side = Side.ENCODE
        return SyncPlan(requested, "user", side, f"--field-filter {requested.value}")

    if job is not None and job.field_filter_script:
        return SyncPlan(
            FieldFilter.IVTC if "vivtc" in job.field_filter_script else FieldFilter.AUTO,
            "videoforge",
            Side.SOURCE,
            f"VideoForge job: {job.field_filter_name}",
            job.field_filter_script,
        )

    kind, side = classify(len(source), source.fps, len(encode), encode.fps)
    return SyncPlan(
        kind,
        "auto",
        side,
        f"source {len(source)} frames @ {_fps(source)}, encode {len(encode)} frames @ {_fps(encode)}",
    )


def _fps(clip: vs.VideoNode) -> str:
    fps = clip.fps
    return f"{fps.numerator}/{fps.denominator}" if fps.denominator else "variable"


def field_order(clip: vs.VideoNode) -> int:
    """VFM's `order` (1 top field first, 0 bottom) from the first frame's _FieldBased prop."""
    try:
        field_based = clip.get_frame(0).props.get("_FieldBased", 2)
    except vs.Error:
        return 1
    return 0 if field_based == 1 else 1


def ivtc(clip: vs.VideoNode) -> vs.VideoNode:
    plugins.require("vivtc", "IVTC (field matching and decimation)")
    core = vs_core()
    return core.vivtc.VDecimate(core.vivtc.VFM(clip, order=field_order(clip)))


def run_script(script: str, clip: vs.VideoNode) -> vs.VideoNode:
    """Run a VideoForge field-filter snippet (`clip = core.vivtc.VFM(clip, ...)` ...) on `clip`."""
    for namespace in sorted(set(re.findall(r"core\.(\w+)\.", script))):
        if namespace != "std":
            plugins.require(namespace, "the encode's field filter")
    scope: dict[str, object] = {"vs": vs, "core": vs_core(), "clip": clip}
    try:
        exec(compile(script, "<videoforge field filter>", "exec"), scope)
    except ImportError as error:
        raise FrameForgeError(
            f"The encode's field filter needs a Python module that isn't installed ({error}). "
            "Install it, or pass --field-filter to choose a filter yourself."
        ) from error
    result = scope.get("clip")
    if not isinstance(result, vs.VideoNode):
        raise FrameForgeError("The encode's field filter didn't leave a clip in `clip`.")
    return result


def apply(plan_: SyncPlan, source: vs.VideoNode, encode: vs.VideoNode) -> tuple[vs.VideoNode, vs.VideoNode]:
    core = vs_core()
    if plan_.script:
        return run_script(plan_.script, source), encode
    match plan_.kind:
        case FieldFilter.IVTC:
            return ivtc(source), encode
        case FieldFilter.SELECT_EVEN:
            if plan_.side is Side.ENCODE:
                return source, core.std.SelectEvery(encode, cycle=2, offsets=0)
            return core.std.SelectEvery(source, cycle=2, offsets=0), encode
        case FieldFilter.ASSUME_FPS:
            return core.std.AssumeFPS(source, src=encode), encode
        case _:
            return source, encode


# --- verification -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OffsetMeasurement:
    offset: int | None
    """The source offset most confident samples agree on, or None if inconclusive."""
    samples: int
    confident: int
    agreeing: int
    per_frame: tuple[tuple[int, int | None], ...]
    """(encode frame, best source offset or None when the scene is too static to tell)."""
    narrowing: int = 0
    """When no sample had a clear winner, the samples that ruled offsets out, together leaving `offset`."""


def _small_luma(clip: vs.VideoNode, width: int = 640) -> vs.VideoNode:
    core = vs_core()
    height = max(2, round(clip.height * width / clip.width / 2) * 2)
    if clip.format.color_family == vs.RGB:
        clip = core.resize.Bilinear(clip, format=vs.YUV444PS, matrix_s="709")
    luma = core.std.ShufflePlanes(clip, 0, vs.GRAY)
    return core.resize.Bilinear(luma, width, height, format=vs.GRAYS)


def best_offset(diffs: Sequence[tuple[int, float]], margin: float = 0.85) -> int | None:
    """The offset with the lowest difference, if it clearly beats the runner-up."""
    if len(diffs) < 2:
        return diffs[0][0] if diffs else None
    ranked = sorted(diffs, key=lambda item: item[1])
    (best, best_diff), (_, second_diff) = ranked[0], ranked[1]
    if second_diff <= 0:
        return None
    return best if best_diff <= second_diff * margin else None


def agree(per_frame: Sequence[int | None]) -> tuple[int | None, int, int]:
    """(offset, confident, agreeing): the mode of the confident offsets if most agree."""
    confident = [o for o in per_frame if o is not None]
    if not confident:
        return None, 0, 0
    offset, count = Counter(confident).most_common(1)[0]
    enough = len(confident) >= 2 and len(confident) * 3 >= len(per_frame)
    if enough and count * 4 >= len(confident) * 3:
        return offset, len(confident), count
    return None, len(confident), count


RULE_OUT_RATIO = 2.0
"""An offset a sample rules out differs more than this many times as much as the sample's best..."""
NOISE_FLOOR = 0.0005
"""...and by more than this (PlaneStatsDiff of 0-1 luma): compression noise between held frames is ~0.001."""


def ruled_out(diffs: Sequence[tuple[int, float]]) -> set[int]:
    """The offsets a sample shows are wrong. A held or static frame rules out none; one next to a cut
    rules out those on the cut's far side, even when it can't pick between those on the near side."""
    if not diffs:
        return set()
    best = min(value for _, value in diffs)
    return {d for d, value in diffs if value > best * RULE_OUT_RATIO and value - best > NOISE_FLOOR}


def narrow(
    windows: Sequence[Sequence[tuple[int, float]]], confident: Sequence[int | None], radius: int
) -> tuple[int | None, int]:
    """(offset, samples that ruled offsets out): the one offset no sample rules out, when samples
    without a clear winner of their own still leave only one between them. Needs two samples that
    rule something out, and no clear winner elsewhere that says otherwise."""
    excluded = [ruled_out(diffs) for diffs in windows]
    informative = sum(1 for e in excluded if e)
    left = set(range(-radius, radius + 1)).difference(*excluded)
    if informative < 2 or len(left) != 1:
        return None, informative
    (offset,) = left
    if any(c is not None and c != offset for c in confident):
        return None, informative
    return offset, informative


def measure_offset(
    source: vs.VideoNode,
    encode: vs.VideoNode,
    encode_frames: Sequence[int],
    base_offset: int = 0,
    radius: int = 3,
) -> OffsetMeasurement:
    """Compare each encode frame with source frames base_offset±radius around it."""
    core = vs_core()
    src_small = _small_luma(source)
    enc_small = _small_luma(encode)
    if (src_small.width, src_small.height) != (enc_small.width, enc_small.height):
        src_small = core.resize.Bilinear(src_small, enc_small.width, enc_small.height)

    per_frame: list[tuple[int, int | None]] = []
    windows: list[list[tuple[int, float]]] = []
    for e in encode_frames:
        enc_one = enc_small[e]
        diffs: list[tuple[int, float]] = []
        for d in range(-radius, radius + 1):
            s = e + base_offset + d
            if not 0 <= s < len(src_small):
                continue
            stats = core.std.PlaneStats(src_small[s], enc_one)
            value = stats.get_frame(0).props["PlaneStatsDiff"]
            diffs.append((d, float(value)))  # pyright: ignore[reportArgumentType]
        per_frame.append((e, best_offset(diffs)))
        windows.append(diffs)

    bests = [o for _, o in per_frame]
    offset, confident, agreeing = agree(bests)
    narrowing = 0
    if offset is None:
        offset, narrowing = narrow(windows, bests, radius)
        if offset is None:
            narrowing = 0
    return OffsetMeasurement(offset, len(per_frame), confident, agreeing, tuple(per_frame), narrowing)
