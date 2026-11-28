"""Reading the job records VideoForge leaves next to a source.

VideoForge works in `<source file name>_tmp/`, which holds the source index
(`<source name>.ffindex` or `.lwi`) and one folder per job (`main/`, ...). Each job folder has
`<output name>.videoforge.json`: the record of the finished run, with the exact VapourSynth filters
and the encode's own index (`<output name>.ffindex`).

Paths inside the record are the ones VideoForge saw (often a Docker container's `/encoding/...`),
so files are matched by name and size, never by the stored absolute paths.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from frameforge.options import Crop, Indexer

RECORD_SUFFIX = ".videoforge.json"


@dataclass(frozen=True, slots=True)
class VideoForgeJob:
    record: Path
    output_name: str
    output_size: int | None
    source_filter: Indexer | None
    field_filter_name: str | None
    field_filter_script: str | None
    crop: Crop

    @property
    def job_dir(self) -> Path:
        return self.record.parent

    def encode_index(self, indexer: Indexer) -> Path:
        return self.job_dir / f"{self.output_name}{indexer.suffix}"


def work_dir(source: Path) -> Path:
    return source.parent / f"{source.name}_tmp"


def parse_record(path: Path) -> VideoForgeJob:
    """Parse a `*.videoforge.json`; raises ValueError when it isn't one."""
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"unreadable VideoForge record {path}: {error}") from error
    if not isinstance(data, dict) or "videoforge" not in data:
        raise ValueError(f"not a VideoForge record: {path}")

    output = data.get("output") or {}
    video = data.get("video") or {}
    name = output.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"VideoForge record without an output name: {path}")
    size = output.get("size")

    source_filter: Indexer | None = None
    raw_filter = video.get("source_filter")
    if raw_filter in ("ffms2", "lsmash", "lsmas", "lwlibav"):
        source_filter = Indexer.FFMS2 if raw_filter == "ffms2" else Indexer.LSMASH

    field_name: str | None = None
    field_script: str | None = None
    for entry in video.get("filters") or []:
        if not isinstance(entry, dict) or entry.get("category") != "field":
            continue
        if not entry.get("enabled", True):
            continue
        script = entry.get("script")
        if isinstance(script, str) and script.strip():
            field_name = str(entry.get("name") or "field filter")
            field_script = script
            break

    raw_crop = video.get("crop") or {}
    crop = Crop(
        left=int(raw_crop.get("left") or 0),
        right=int(raw_crop.get("right") or 0),
        top=int(raw_crop.get("top") or 0),
        bottom=int(raw_crop.get("bottom") or 0),
    )

    return VideoForgeJob(
        record=path,
        output_name=name,
        output_size=size if isinstance(size, int) else None,
        source_filter=source_filter,
        field_filter_name=field_name,
        field_filter_script=field_script,
        crop=crop,
    )


def find_job(source: Path, encode: Path) -> VideoForgeJob | None:
    """The record of the job that produced `encode` from `source`, if VideoForge left one.

    Matches the record's output by file name first, then by size (the encode is often renamed
    after VideoForge finishes).
    """
    folder = work_dir(source)
    if not folder.is_dir():
        return None
    try:
        encode_size = encode.stat().st_size
    except OSError:
        encode_size = None

    jobs: list[VideoForgeJob] = []
    for record in sorted(folder.glob(f"*/*{RECORD_SUFFIX}")):
        try:
            jobs.append(parse_record(record))
        except ValueError:
            continue

    for job in jobs:
        if job.output_name.casefold() == encode.name.casefold():
            return job
    if encode_size is not None:
        for job in jobs:
            if job.output_size == encode_size:
                return job
    return None
