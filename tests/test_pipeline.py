"""End to end on synthetic Y4M files (needs the lsmas, vivtc and sub plugins: the pip wheels)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import re

from media import film_frames, telecine, write_y4m
import pytest

from frameforge import plugins
from frameforge.options import CompareOptions, FieldFilter
from frameforge.pipeline import run
from frameforge.progress import ProgressFormat, Reporter

pytestmark = pytest.mark.skipif(
    not all(plugins.has(ns) for ns in ("lsmas", "vivtc", "sub")), reason="needs lsmas, vivtc and sub plugins"
)

FILM = (24000, 1001)
NTSC = (30000, 1001)


def _run(tmp_path: Path, source: Path, encode: Path, **kwargs) -> tuple[Path, list[dict]]:
    out = io.StringIO()
    opts = CompareOptions(
        source=source,
        encode=encode,
        image_dir=tmp_path / "out",
        index_dir=tmp_path / "indexes",
        comparison_count=4,
        seed=5,
        **kwargs,
    )
    output = run(opts, Reporter(ProgressFormat.JSON, out=out, err=out))
    return output, [json.loads(line) for line in out.getvalue().splitlines()]


def _pairs(folder: Path) -> list[tuple[int, str, int]]:
    found = []
    for png in sorted(folder.glob("*.png")):
        match = re.fullmatch(r"(\d\d)([ab])_(?:source|encode)__(\d+)\.png", png.name)
        assert match, png.name
        found.append((int(match[1]), match[2], int(match[3])))
    return found


def test_progressive_pair(tmp_path: Path) -> None:
    film = write_y4m(tmp_path / "film.y4m", film_frames(240), FILM)
    output, events = _run(tmp_path, film, film)

    names = _pairs(output / "img_comparison")
    assert len(names) == 8
    by_index: dict[int, dict[str, int]] = {}
    for index, side, frame in names:
        by_index.setdefault(index, {})[side] = frame
    assert all(v["a"] == v["b"] for v in by_index.values())
    assert (output / "img_selected").is_dir()
    assert len(list((output / "img_sync").glob("*.png"))) == 2
    assert len(list((output / "img_sync" / "sync1").glob("*.png"))) == 11
    assert not list(output.glob(".frameforge-*"))  # staging folder removed
    assert events[-1]["message"] == "Image move completed"
    assert any(e.get("message") == "No de-interlacing detected" for e in events)


def test_ivtc_source_lines_up_with_the_film_encode(tmp_path: Path) -> None:
    film = film_frames(400)
    encode = write_y4m(tmp_path / "encode.y4m", film, FILM)
    source = write_y4m(tmp_path / "source.y4m", telecine(film), NTSC, interlaced=True)

    output, events = _run(tmp_path, source, encode)

    sync_events = [e for e in events if e["event"] == "sync"]
    assert sync_events[0]["plan"] == FieldFilter.IVTC.value
    assert sync_events[0]["origin"] == "auto"
    assert sync_events[0]["source_frames"] == sync_events[0]["encode_frames"] == 400
    assert sync_events[-1].get("measured") == 0
    names = _pairs(output / "img_comparison")
    assert len(names) == 8


def test_explicit_frames_skip_sync_images(tmp_path: Path) -> None:
    film = write_y4m(tmp_path / "film.y4m", film_frames(100), FILM)
    output, _ = _run(tmp_path, film, film, frames=(10, 10, 50, 51))
    assert _pairs(output / "img_comparison") == [(1, "a", 10), (1, "b", 10), (2, "a", 50), (2, "b", 51)]
    assert not (output / "img_sync").exists()


def test_verify_frames_tops_up_a_low_comparison_count() -> None:
    from frameforge.pipeline import VERIFY_SAMPLES, _verify_frames

    frames = _verify_frames([500], total=1000, start_trim=10, end_trim=10)
    assert 500 in frames
    assert len(frames) >= VERIFY_SAMPLES
    assert all(100 <= n < 900 for n in frames)
    assert frames == sorted(set(frames))


def test_verify_frames_spreads_enough_picks() -> None:
    from frameforge.pipeline import VERIFY_SAMPLES, _verify_frames

    picked = list(range(0, 1200, 100))
    frames = _verify_frames(picked, total=1200, start_trim=0, end_trim=0)
    assert len(frames) == VERIFY_SAMPLES
    assert set(frames) <= set(picked)


@pytest.mark.parametrize(("mode", "expect_sync"), [("always", True), ("auto", False), ("never", False)])
def test_sync_images_option(tmp_path: Path, mode: str, expect_sync: bool) -> None:
    from frameforge.options import SyncImages

    film = write_y4m(tmp_path / "film.y4m", film_frames(240), FILM)
    output, events = _run(tmp_path, film, film, sync_images=SyncImages(mode))

    assert len(_pairs(output / "img_comparison")) == 8
    assert any(e.get("event") == "sync" and "verified" in e["message"] for e in events)
    assert bool(list(output.glob("img_sync/**/*.png"))) is expect_sync


def test_sync_images_auto_keeps_them_without_the_check(tmp_path: Path) -> None:
    from frameforge.options import SyncImages

    film = write_y4m(tmp_path / "film.y4m", film_frames(240), FILM)
    output, _ = _run(tmp_path, film, film, sync_images=SyncImages.AUTO, verify_sync=False)

    assert len(list((output / "img_sync").glob("*.png"))) == 2
