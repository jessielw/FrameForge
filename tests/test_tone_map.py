"""Tone map auto-detection and the brightness reference alignment."""

from __future__ import annotations

import io

import pytest
import vapoursynth as vs

from frameforge._core import vs_core
from frameforge.options import ToneMap
from frameforge.pipeline import _align_reference, _should_tone_map
from frameforge.progress import ProgressFormat, Reporter


def _clip(transfer: int | None, length: int = 10) -> vs.VideoNode:
    clip = vs_core().std.BlankClip(width=16, height=16, format=vs.YUV420P10, length=length)
    return clip if transfer is None else vs_core().std.SetFrameProps(clip, _Transfer=transfer)


def _decide(mode: ToneMap, source: int | None, encode: int | None) -> tuple[bool, str]:
    err = io.StringIO()
    report = Reporter(ProgressFormat.TEXT, out=err, err=err)
    return _should_tone_map(mode, _clip(source), _clip(encode), report), err.getvalue()


@pytest.mark.parametrize(
    ("mode", "source", "encode", "expected"),
    [
        (ToneMap.AUTO, 16, 16, True),
        (ToneMap.AUTO, 16, 1, True),
        (ToneMap.AUTO, 1, 16, True),
        (ToneMap.AUTO, 1, 1, False),
        (ToneMap.AUTO, None, None, False),
        (ToneMap.AUTO, 18, 18, False),
        (ToneMap.OFF, 16, 16, False),
        (ToneMap.ON, 1, 1, True),
    ],
)
def test_should_tone_map(mode: ToneMap, source: int | None, encode: int | None, expected: bool) -> None:
    assert _decide(mode, source, encode)[0] is expected


def test_hlg_and_untagged_forced_runs_are_flagged() -> None:
    assert "HLG" in _decide(ToneMap.AUTO, 18, 18)[1]
    assert "PQ" in _decide(ToneMap.ON, 1, 1)[1]


def test_reference_lines_up_with_encode_frames() -> None:
    core = vs_core()
    # Frame n of the source is a flat gray at level n, so the frame a reference shows identifies itself.
    frames = [core.std.BlankClip(width=16, height=16, format=vs.GRAY8, length=1, color=[n]) for n in range(10)]
    source = core.std.Splice(frames)

    def level(clip: vs.VideoNode, n: int) -> int:
        return clip.std.PlaneStats().get_frame(n).props["PlaneStatsMax"]  # type: ignore[reportAttributeAccessIssue]

    assert level(_align_reference(source, 0), 4) == 4
    assert level(_align_reference(source, 3), 4) == 7  # encode frame 4 pairs with source frame 7
    assert level(_align_reference(source, -3), 4) == 1  # ... and with source frame 1
    assert level(_align_reference(source, -3), 1) == 0  # before the source starts, frame 0 stands in
