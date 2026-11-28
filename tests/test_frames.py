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


def _focus_runs(length: int) -> vs.VideoNode:
    """One still image, blurred for 10 frames, then sharp for 10, and so on (sharp: n % 20 >= 10)."""
    core = vs_core()
    still = _content(1) * length
    blurred = core.std.BoxBlur(still, hradius=12, vradius=12)
    return core.std.Splice([still[n] if n % 20 >= 10 else blurred[n] for n in range(length)])


def _motion_runs(length: int) -> vs.VideoNode:
    """Changing for 10 frames, then held for 10, and so on (held: n % 20 >= 10)."""
    content = _content(length)
    return vs_core().std.Splice([content[n] if n % 20 < 10 else content[n - n % 20 + 10] for n in range(length)])


def test_smart_picks_take_the_sharp_frames() -> None:
    clip = _focus_runs(300)
    for seed in range(5):
        picked = pick_comparison_frames(clip, 6, 0, 0, random.Random(seed), log=lambda _m: None, judge=clip)
        assert len(picked) == 6, (seed, picked)
        assert all(n % 20 >= 10 for n in picked), (seed, picked)


def test_smart_picks_take_the_still_frames() -> None:
    clip = _motion_runs(300)
    for seed in range(5):
        picked = pick_comparison_frames(clip, 6, 0, 0, random.Random(seed), log=lambda _m: None, judge=clip)
        # A held run's first frame is a change from the run before it.
        assert all(n % 20 > 10 for n in picked), (seed, picked)


def test_smart_picks_judge_at_the_offset() -> None:
    # The judged clip runs 7 frames ahead: encode frame n is judged on its frame n + 7.
    clip = _focus_runs(300)
    judge = _content(7) + clip
    picked = pick_comparison_frames(clip, 6, 0, 0, random.Random(1), log=lambda _m: None, judge=judge, judge_offset=7)
    assert all(n % 20 >= 10 for n in picked), picked


def test_smart_picks_move_off_a_black_stretch() -> None:
    content = _content(200)
    clip = content[0:50] + _solid(60) + content[110:200] + _solid(40)
    for seed in range(5):
        picked = pick_comparison_frames(clip, 4, 0, 0, random.Random(seed), log=lambda _m: None, judge=clip)
        assert not [n for n in picked if 50 <= n < 110 or n >= 200], (seed, picked)
        assert len(picked) >= 3


def test_smart_picks_respect_validity() -> None:
    clip = _focus_runs(300)
    picked = pick_comparison_frames(
        clip, 10, 0, 0, random.Random(2), valid=lambda n: n < 250, log=lambda _m: None, judge=clip
    )
    assert picked and all(n < 250 for n in picked)
    assert len(picked) == len(set(picked))


def test_smart_picks_look_back_from_black_to_the_end() -> None:
    clip = _content(100) + _solid(200)  # the last target lands in black that runs to the end
    picked = pick_comparison_frames(clip, 3, 0, 0, random.Random(0), log=lambda _m: None, judge=clip)
    assert picked and all(n < 100 for n in picked), picked
    assert len(picked) == 3, picked
