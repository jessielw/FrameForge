"""FrameForge: frame-accurate source vs encode comparison screenshots with VapourSynth.

from frameforge import CompareOptions, compare
output = compare(CompareOptions(source=Path("src.mkv"), encode=Path("enc.mkv")))
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING

from frameforge.errors import FrameForgeError
from frameforge.options import (
    AdvancedResize,
    CompareOptions,
    Crop,
    FieldFilter,
    Indexer,
    SubtitleStyle,
)

if TYPE_CHECKING:
    from frameforge.progress import Reporter

try:
    __version__ = version("frameforge")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0"

__all__ = [
    "AdvancedResize",
    "CompareOptions",
    "Crop",
    "FieldFilter",
    "FrameForgeError",
    "Indexer",
    "SubtitleStyle",
    "__version__",
    "compare",
]


def compare(options: CompareOptions, reporter: Reporter | None = None) -> Path:
    """Generate a comparison set; returns the output folder. Imports VapourSynth on first use."""
    from frameforge.pipeline import run
    from frameforge.progress import Reporter

    return run(options, reporter or Reporter())
