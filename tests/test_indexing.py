from __future__ import annotations

from pathlib import Path

from frameforge.indexing import (
    cache_index_path,
    encode_index_candidates,
    prune_cache,
    source_index_candidates,
)
from frameforge.options import Indexer
from frameforge.videoforge import find_job


def test_source_candidates_start_with_videoforge(videoforge_tree: dict[str, Path]) -> None:
    source = videoforge_tree["source"]
    candidates = source_index_candidates(source, Indexer.FFMS2, use_videoforge=True)
    assert candidates[0] == videoforge_tree["work"] / f"{source.name}.ffindex"
    assert source.parent / f"{source.stem}_temp" / "temp.ffindex" in candidates  # StaxRip
    assert source.with_suffix(".ffindex") in candidates  # FrameForge 1.x


def test_source_candidates_without_videoforge(videoforge_tree: dict[str, Path]) -> None:
    source = videoforge_tree["source"]
    candidates = source_index_candidates(source, Indexer.LSMASH, use_videoforge=False)
    assert all(videoforge_tree["work"] not in c.parents for c in candidates)
    assert all(c.suffix == ".lwi" for c in candidates)


def test_encode_candidates_use_the_job_index(videoforge_tree: dict[str, Path]) -> None:
    job = find_job(videoforge_tree["source"], videoforge_tree["encode"])
    candidates = encode_index_candidates(videoforge_tree["encode"], Indexer.FFMS2, job)
    assert candidates[0] == videoforge_tree["job_dir"] / "Show S01E01 1080p x264.mkv.ffindex"
    assert candidates[0].is_file()


def test_cache_name_changes_with_the_file(tmp_path: Path) -> None:
    media = tmp_path / "Movie (2020) [x264].mkv"
    media.write_bytes(b"a")
    first = cache_index_path(media, Indexer.LSMASH, tmp_path / "cache")
    assert first.suffix == ".lwi"
    assert " " not in first.name and "[" not in first.name
    media.write_bytes(b"ab")
    assert cache_index_path(media, Indexer.LSMASH, tmp_path / "cache") != first
    assert cache_index_path(media, Indexer.FFMS2, tmp_path / "cache").suffix == ".ffindex"


def test_prune_keeps_the_newest(tmp_path: Path) -> None:
    import os

    for i in range(6):
        entry = tmp_path / f"{i}.lwi"
        entry.write_bytes(b"x")
        os.utime(entry, ns=(i * 10**9, i * 10**9))
    (tmp_path / "keep.txt").write_text("not an index")
    prune_cache(tmp_path, keep=tmp_path / "0.lwi", max_entries=3)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["0.lwi", "3.lwi", "4.lwi", "5.lwi", "keep.txt"]
