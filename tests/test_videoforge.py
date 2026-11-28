from __future__ import annotations

import json
from pathlib import Path

from conftest import FIELD_SCRIPT, videoforge_record
import pytest

from frameforge.options import Crop, Indexer
from frameforge.videoforge import find_job, parse_record


def test_parse_record_takes_the_enabled_field_filter(videoforge_tree: dict[str, Path]) -> None:
    job = parse_record(videoforge_tree["record"])
    assert job.output_name == "Show S01E01 1080p x264.mkv"
    assert job.output_size == 1234
    assert job.source_filter is Indexer.FFMS2
    assert job.field_filter_name == "IVTC (VIVTC)"
    assert job.field_filter_script == FIELD_SCRIPT
    assert job.crop == Crop(left=0, right=0, top=2, bottom=2)
    assert job.encode_index(Indexer.FFMS2) == videoforge_tree["job_dir"] / "Show S01E01 1080p x264.mkv.ffindex"


def test_parse_record_without_field_filter(tmp_path: Path) -> None:
    record = tmp_path / "x.videoforge.json"
    record.write_text(json.dumps(videoforge_record("x.mkv", 1, field_enabled=False)), encoding="utf-8")
    assert parse_record(record).field_filter_script is None


@pytest.mark.parametrize("content", ["{}", "not json", json.dumps({"videoforge": "0.1", "output": {}})])
def test_parse_record_rejects_other_files(tmp_path: Path, content: str) -> None:
    record = tmp_path / "x.videoforge.json"
    record.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        parse_record(record)


def test_find_job_matches_a_renamed_encode_by_size(videoforge_tree: dict[str, Path]) -> None:
    job = find_job(videoforge_tree["source"], videoforge_tree["encode"])
    assert job is not None
    assert job.record == videoforge_tree["record"]


def test_find_job_matches_by_name(videoforge_tree: dict[str, Path], tmp_path: Path) -> None:
    encode = tmp_path / "Show S01E01 1080p x264.mkv"
    encode.write_bytes(b"different size")
    job = find_job(videoforge_tree["source"], encode)
    assert job is not None


def test_find_job_ignores_unrelated_encodes(videoforge_tree: dict[str, Path], tmp_path: Path) -> None:
    other = tmp_path / "other.mkv"
    other.write_bytes(b"12345")
    assert find_job(videoforge_tree["source"], other) is None


def test_find_job_without_work_dir(tmp_path: Path) -> None:
    source = tmp_path / "a.mkv"
    source.write_bytes(b"")
    assert find_job(source, source) is None
