from __future__ import annotations

import json
from pathlib import Path

import pytest

FIELD_SCRIPT = "clip = core.vivtc.VFM(clip, order=1)  # order=0: bottom field first\nclip = core.vivtc.VDecimate(clip)"


def videoforge_record(output_name: str, output_size: int, *, field_enabled: bool = True) -> dict:
    """The parts of a real VideoForge 0.1.18 `.videoforge.json` FrameForge reads."""
    return {
        "v": 1,
        "videoforge": "0.1.18",
        "run": {"status": "done"},
        "source": {"path": "/encoding/downloads/show/Show.S01E01.1080i.mkv", "name": "Show.S01E01.1080i.mkv"},
        "output": {"path": f"/encoding/encodes/{output_name}", "name": output_name, "size": output_size},
        "video": {
            "source_filter": "ffms2",
            "crop": {"left": 0, "top": 2, "right": 0, "bottom": 2},
            "filters": [
                {"category": "field", "name": "QTGMC Slower", "script": "import havsfunc", "enabled": False},
                {"category": "field", "name": "IVTC (VIVTC)", "script": FIELD_SCRIPT, "enabled": field_enabled},
                {"category": "crop", "name": "Crop", "script": "", "enabled": True},
                {
                    "category": "restoration",
                    "name": "FillBorders",
                    "script": "clip = core.fb.FillBorders(clip)",
                    "enabled": True,
                },
            ],
        },
    }


@pytest.fixture
def videoforge_tree(tmp_path: Path) -> dict[str, Path]:
    """source.mkv + its VideoForge work dir with a source index, a job record and the encode index."""
    downloads = tmp_path / "downloads"
    encodes = tmp_path / "encodes"
    downloads.mkdir()
    encodes.mkdir()
    source = downloads / "Show.S01E01.1080i.mkv"
    source.write_bytes(b"source")
    # Renamed after VideoForge finished: matched by size.
    encode = encodes / "Show.S01E01.1080p.x264-group.mkv"
    encode.write_bytes(b"x" * 1234)

    work = downloads / f"{source.name}_tmp"
    job_dir = work / "main"
    job_dir.mkdir(parents=True)
    (work / f"{source.name}.ffindex").write_bytes(b"src-index")
    output_name = "Show S01E01 1080p x264.mkv"
    (job_dir / f"{output_name}.ffindex").write_bytes(b"enc-index")
    record = job_dir / f"{output_name}.videoforge.json"
    record.write_text(json.dumps(videoforge_record(output_name, 1234)), encoding="utf-8")
    return {"source": source, "encode": encode, "work": work, "job_dir": job_dir, "record": record}
