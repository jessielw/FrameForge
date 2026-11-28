from __future__ import annotations

import random

import pytest
import vapoursynth as vs

from frameforge._core import vs_core
from frameforge.errors import FrameForgeError
from frameforge.frames import parse_frame_pairs, pick_comparison_frames, trimmed_targets


def test_parse_frame_pairs() -> None:
    assert parse_frame_pairs("100:101:2000:2002") == (100, 101, 2000, 2002)
    with pytest.raises(ValueError):
        parse_frame_pairs("100:101:5")
    with pytest.raises(ValueError):
        parse_frame_pairs("a:b")


def test_trimmed_targets_stay_in_range() -> None:
    rng = random.Random(1)
    frames, lo, hi = trimmed_targets(1000, 20, 12, 12, rng)
    assert (lo, hi) == (120, 880)
    assert len(frames) == 20
    assert all(lo <= f < hi for f in frames)
    assert frames == sorted(frames)


def test_trimmed_targets_reject_empty_range() -> None:
    with pytest.raises(FrameForgeError):
        trimmed_targets(100, 5, 50, 50, random.Random())


def test_pick_uses_encode_length_and_validity() -> None:
    # Bounds come from the encode (1.x used the source length, overrunning shorter encodes).
    encode = vs_core().std.BlankClip(length=500, width=64, height=64, format=vs.YUV420P8)
    picked = pick_comparison_frames(
        encode, 10, 0, 0, random.Random(3), valid=lambda n: n + 30 < 500, log=lambda _m: None
    )
    assert picked and all(0 <= n < 470 for n in picked)
    assert len(picked) == len(set(picked))


def _strips(lumas: list[int], length: int = 1) -> vs.VideoNode:
    """Vertical strips of solid luma."""
    core = vs_core()
    width = 320 // len(lumas)
    return core.std.StackHorizontal(
        [
            core.std.BlankClip(format=vs.YUV420P8, width=width, height=240, length=length, color=[y, 128, 128])
            for y in lumas
        ]
    )


def _content(length: int) -> vs.VideoNode:
    """Frames whose strips change every frame (each frame has a wide luma range)."""
    return vs_core().std.Splice([_strips([16 + (n * 7 + i * 37) % 200 for i in range(8)]) for n in range(length)])


def _solid(length: int) -> vs.VideoNode:
    return _strips([16] * 8, length)


def test_picks_move_off_a_black_stretch() -> None:
    content = _content(200)
    clip = content[0:50] + _solid(60) + content[110:200] + _solid(40)  # black middle and tail
    for seed in range(5):
        picked = pick_comparison_frames(clip, 4, 0, 0, random.Random(seed), log=lambda _m: None)
        assert not [n for n in picked if 50 <= n < 110 or n >= 200], (seed, picked)
        assert len(picked) >= 3


def test_dark_gradient_is_not_blank() -> None:
    from frameforge.frames import is_blank, with_luma_range

    gradient = _strips([16 + 2 * i for i in range(10)])  # luma 16..34 in steps
    assert not is_blank(with_luma_range(gradient).get_frame(0))
    assert is_blank(with_luma_range(_solid(1)).get_frame(0))
