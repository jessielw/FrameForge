from __future__ import annotations

from fractions import Fraction

import pytest
import vapoursynth as vs

from frameforge._core import vs_core
from frameforge.options import FieldFilter
from frameforge.sync import Side, agree, best_offset, classify, measure_offset, narrow, ruled_out

NTSC = Fraction(30000, 1001)
FILM = Fraction(24000, 1001)


@pytest.mark.parametrize(
    ("src", "src_fps", "enc", "enc_fps", "expected"),
    [
        (34431, FILM, 34431, FILM, (FieldFilter.NONE, Side.SOURCE)),
        (34431, Fraction(25), 34431, FILM, (FieldFilter.ASSUME_FPS, Side.SOURCE)),  # PAL speedup
        (34431, Fraction(24), 34431, FILM, (FieldFilter.NONE, Side.SOURCE)),
        (2177, FILM, 2177, Fraction(500, 21), (FieldFilter.NONE, Side.SOURCE)),  # MKV ms timestamps
        (43039, NTSC, 34431, FILM, (FieldFilter.IVTC, Side.SOURCE)),  # Korra S02E01: 5 -> 4
        (86078, Fraction(60000, 1001), 43039, NTSC, (FieldFilter.SELECT_EVEN, Side.SOURCE)),
        (43039, NTSC, 86078, Fraction(60000, 1001), (FieldFilter.SELECT_EVEN, Side.ENCODE)),
        (40000, NTSC, 34431, FILM, (FieldFilter.NONE, Side.SOURCE)),  # unknown ratio: leave alone
    ],
)
def test_classify(src: int, src_fps: Fraction, enc: int, enc_fps: Fraction, expected: tuple) -> None:
    assert classify(src, src_fps, enc, enc_fps) == expected


def test_best_offset_needs_a_clear_winner() -> None:
    assert best_offset([(-1, 0.30), (0, 0.01), (1, 0.29)]) == 0
    assert best_offset([(-1, 0.10), (0, 0.099), (1, 0.10)]) is None  # static scene
    assert best_offset([(0, 0.0), (1, 0.0)]) is None


def test_agree() -> None:
    assert agree([1, 1, 1, None, 1]) == (1, 4, 4)
    assert agree([0, 1, -1, 2]) == (None, 4, 1)
    assert agree([None, None, None, None, None, 2]) == (None, 1, 1)
    assert agree([]) == (None, 0, 0)


def _numbered_clip(length: int) -> vs.VideoNode:
    """Every frame a different flat gray (37 and 200 are coprime: 200 distinct levels)."""
    core = vs_core()
    base = core.std.BlankClip(width=320, height=180, format=vs.YUV420P8, length=length)

    def draw(n: int) -> vs.VideoNode:
        return core.std.BlankClip(base, color=[16 + (n * 37) % 200, 128, 128])

    return core.std.FrameEval(base, draw)


def test_measure_offset_finds_a_shift() -> None:
    clip = _numbered_clip(200)
    source = clip
    encode = clip[3:]  # the encode starts 3 frames later: source = encode + 3
    measured = measure_offset(source, encode, [20, 50, 80, 110, 140, 170])
    assert measured.offset == 3


def test_measure_offset_zero() -> None:
    clip = _numbered_clip(120)
    assert measure_offset(clip, clip, [10, 40, 70, 100]).offset == 0


# Diffs measured on a mostly held-frame clip (scherzo): offset 0 lowest everywhere, never by a clear margin.
HELD = [(-3, 0.0011), (-2, 0.0011), (-1, 0.0010), (0, 0.0009), (1, 0.0010), (2, 0.0012), (3, 0.0012)]
CUT_AFTER = [(-3, 0.0447), (-2, 0.0447), (-1, 0.0447), (0, 0.0013), (1, 0.0013), (2, 0.0014), (3, 0.0312)]
CUT_BEFORE = [(-3, 0.0177), (-2, 0.0011), (-1, 0.0011), (0, 0.0009), (1, 0.0185), (2, 0.0186), (3, 0.0186)]


def test_ruled_out() -> None:
    assert ruled_out(HELD) == set()  # compression noise rules nothing out
    assert ruled_out(CUT_AFTER) == {-3, -2, -1, 3}
    assert ruled_out(CUT_BEFORE) == {-3, 1, 2, 3}


def test_narrow() -> None:
    assert narrow([HELD, CUT_AFTER, CUT_BEFORE, HELD], [None] * 4, 3) == (0, 2)
    assert narrow([HELD, CUT_AFTER, HELD], [None] * 3, 3) == (None, 1)  # 0, 1 and 2 still left
    assert narrow([HELD, HELD], [None, None], 3) == (None, 0)
    assert narrow([CUT_AFTER, CUT_BEFORE], [None, 2], 3) == (None, 2)  # a clear winner says otherwise


def _held_clip(length: int, hold: int = 5) -> vs.VideoNode:
    """Each picture held for `hold` frames, like limited animation: a single sample can never tell."""
    core = vs_core()
    base = core.std.BlankClip(width=320, height=180, format=vs.YUV420P8, length=length)

    def draw(n: int) -> vs.VideoNode:
        return core.std.BlankClip(base, color=[16 + ((n // hold) * 37) % 200, 128, 128])

    return core.std.FrameEval(base, draw)


@pytest.mark.parametrize("shift", [0, 2])
def test_measure_offset_combines_held_frames(shift: int) -> None:
    clip = _held_clip(200)
    measured = measure_offset(clip, clip[shift:], [20, 46, 72, 98, 124, 150, 176])
    assert measured.confident == 0  # no sample has a winner of its own
    assert measured.offset == shift and measured.narrowing >= 2
