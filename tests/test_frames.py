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
