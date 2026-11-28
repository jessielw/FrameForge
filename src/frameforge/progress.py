"""Progress output.

Text mode keeps the exact lines NfoForge (and other callers) have always matched on, such as
"Source index completed", "Encode index completed", "No de-interlacing detected",
"Finished generating N 'B' frames", "Folder creation completed", "Generating a few sync frames"
and "Output: <path>". Change them only together with those callers.

JSON mode prints one object per line on stdout:
    {"event": "step", "step": "index_source", "message": "...", "progress": 10}
    {"event": "log", "level": "info" | "warning", "message": "..."}
    {"event": "sync", "plan": "ivtc", "origin": "videoforge", "offset": 0, ...}
    {"event": "image", "kind": "comparison", "path": "...", "progress": 52}
    {"event": "done", "output": "...", "progress": 100}
    {"event": "error", "message": "..."}
"""

from __future__ import annotations

from enum import StrEnum
import json
from pathlib import PurePath
import sys
from typing import Any, TextIO


class ProgressFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


class Reporter:
    def __init__(
        self,
        fmt: ProgressFormat = ProgressFormat.TEXT,
        out: TextIO | None = None,
        err: TextIO | None = None,
    ) -> None:
        self.fmt = fmt
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.progress = 0

    def _json(self, **data: Any) -> None:
        print(json.dumps(data, default=str), file=self.out, flush=True)

    def _text(self, message: str, *, error: bool = False) -> None:
        print(message, file=self.err if error else self.out, flush=True)

    def step(self, step: str, message: str, progress: int | None = None) -> None:
        """A pipeline milestone; `message` is printed as is in text mode."""
        if progress is not None:
            self.progress = max(self.progress, progress)
        if self.fmt is ProgressFormat.JSON:
            self._json(event="step", step=step, message=message.strip(), progress=self.progress)
        else:
            self._text(message)

    def info(self, message: str) -> None:
        if self.fmt is ProgressFormat.JSON:
            self._json(event="log", level="info", message=message.strip())
        else:
            self._text(message)

    def warning(self, message: str) -> None:
        if self.fmt is ProgressFormat.JSON:
            self._json(event="log", level="warning", message=message.strip())
        else:
            self._text(f"WARNING: {message}", error=True)

    def sync(self, message: str, **data: Any) -> None:
        if self.fmt is ProgressFormat.JSON:
            self._json(event="sync", message=message, **data)
        else:
            self._text(message)

    def image(self, kind: str, path: str, frame: int, progress: int) -> None:
        self.progress = max(self.progress, progress)
        if self.fmt is ProgressFormat.JSON:
            self._json(event="image", kind=kind, path=path, frame=frame, progress=self.progress)
        else:
            self._text(f"Writing file: {PurePath(path).name}, frame: {frame}")

    def done(self, output: str) -> None:
        self.progress = 100
        if self.fmt is ProgressFormat.JSON:
            self._json(event="done", output=output, progress=100)
        else:
            self._text(f"\nOutput: {output}")

    def error(self, message: str) -> None:
        if self.fmt is ProgressFormat.JSON:
            self._json(event="error", message=message)
        else:
            self._text(message, error=True)
