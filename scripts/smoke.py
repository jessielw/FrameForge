"""Smoke test of an installed FrameForge: `doctor`, then a comparison of a synthetic telecined
source against its film encode (exercises lsmas, vivtc IVTC, sync check, subtitles and PNGs).

    python scripts/smoke.py [frameforge command ...]     default: `python -m frameforge`

Exits non-zero if anything is missing or the images aren't produced.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile

WIDTH, HEIGHT = 320, 240


def _frames(count: int) -> list[bytes]:
    import random

    rng = random.Random(1)
    texture = bytes(rng.randrange(16, 236) for _ in range(WIDTH * 2 * HEIGHT * 2))
    frames = []
    for n in range(count):
        y, x = (n * 7) % HEIGHT, (n * 11) % WIDTH
        rows = [bytearray(texture[(y + r) * WIDTH * 2 + x : (y + r) * WIDTH * 2 + x + WIDTH]) for r in range(HEIGHT)]
        bar = (n * 13) % (WIDTH - 24)
        for row in rows:
            row[bar : bar + 24] = b"\xeb" * 24
        frames.append(b"".join(rows))
    return frames


def _weave(top: bytes, bottom: bytes) -> bytes:
    rows = [(top if r % 2 == 0 else bottom)[r * WIDTH : (r + 1) * WIDTH] for r in range(HEIGHT)]
    return b"".join(rows)


def _y4m(path: Path, frames: list[bytes], fps: str, interlace: str) -> None:
    chroma = b"\x80" * (WIDTH // 2 * HEIGHT // 2)
    with path.open("wb") as stream:
        stream.write(f"YUV4MPEG2 W{WIDTH} H{HEIGHT} F{fps} I{interlace} A1:1 C420jpeg\n".encode())
        for frame in frames:
            stream.write(b"FRAME\n" + frame + chroma + chroma)


def main() -> int:
    command = sys.argv[1:] or [sys.executable, "-m", "frameforge"]
    subprocess.run([*command, "doctor"], check=True)

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        film = _frames(200)
        video = []
        for i in range(0, 200, 4):
            a, b, c, d = film[i : i + 4]
            video += [a, b, _weave(b, c), _weave(c, d), d]
        _y4m(folder / "encode.y4m", film, "24000:1001", "p")
        _y4m(folder / "source.y4m", video, "30000:1001", "t")
        out = folder / "out"
        args = ["--source", str(folder / "source.y4m"), "--encode", str(folder / "encode.y4m"),
                "--image-dir", str(out), "--index-dir", str(folder / "idx"), "--comparison-count", "4"]  # fmt: skip
        result = subprocess.run([*command, *args], capture_output=True, text=True)
        print(result.stdout)
        if result.returncode != 0:
            print(result.stderr, file=sys.stderr)
            return result.returncode
        images = sorted((out / "img_comparison").glob("*.png"))
        if len(images) != 8 or "Field filter (auto): " not in result.stdout:
            print(f"unexpected result: {len(images)} comparison images", file=sys.stderr)
            return 1
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
