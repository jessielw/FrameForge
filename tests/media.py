"""Synthetic test videos written as Y4M (lsmas/ffms2 read them through libavformat)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

WIDTH, HEIGHT = 320, 240


def film_frames(count: int, seed: int = 1) -> list[np.ndarray]:
    """Distinct progressive luma frames: a noise texture that scrolls, plus a moving bar."""
    rng = np.random.default_rng(seed)
    texture = rng.integers(16, 236, size=(HEIGHT * 2, WIDTH * 2), dtype=np.uint8)
    frames = []
    for n in range(count):
        y, x = (n * 7) % HEIGHT, (n * 11) % WIDTH
        frame = texture[y : y + HEIGHT, x : x + WIDTH].copy()
        bar = (n * 13) % (WIDTH - 24)
        frame[:, bar : bar + 24] = 235
        frames.append(frame)
    return frames


def telecine(frames: list[np.ndarray]) -> list[np.ndarray]:
    """3:2 pulldown, top field first: film A B C D -> video AA BB BC CD DD (4 -> 5)."""
    out: list[np.ndarray] = []
    for i in range(0, len(frames) - len(frames) % 4, 4):
        a, b, c, d = frames[i : i + 4]
        for top, bottom in ((a, a), (b, b), (b, c), (c, d), (d, d)):
            woven = top.copy()
            woven[1::2] = bottom[1::2]
            out.append(woven)
    return out


def write_y4m(path: Path, frames: list[np.ndarray], fps: tuple[int, int], interlaced: bool = False) -> Path:
    height, width = frames[0].shape
    chroma = np.full((height // 2, width // 2), 128, dtype=np.uint8).tobytes()
    header = f"YUV4MPEG2 W{width} H{height} F{fps[0]}:{fps[1]} I{'t' if interlaced else 'p'} A1:1 C420jpeg\n"
    with path.open("wb") as stream:
        stream.write(header.encode("ascii"))
        for frame in frames:
            stream.write(b"FRAME\n")
            stream.write(np.ascontiguousarray(frame).tobytes())
            stream.write(chroma)
            stream.write(chroma)
    return path
