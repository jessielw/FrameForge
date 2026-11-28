"""Download the Windows builds of the plugins in plugins.toml (sha256 checked).

    uv run python scripts/fetch_plugins.py [--dest plugins]

Downloads are cached in build/plugin-cache by hash. .7z archives are unpacked with 7-Zip's 7zr.exe
(downloaded and hash checked too). Point FrameForge at the folder with --plugin-dir or
FRAMEFORGE_PLUGIN_DIR; the portable build puts it at <bundle>/plugins.
"""

from __future__ import annotations

import argparse
import hashlib
import io
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "plugins.toml"
CACHE = ROOT / "build" / "plugin-cache"
SEVENZIP = (
    "https://github.com/ip7z/7zip/releases/download/26.03/7zr.exe",
    "ad4c82fadcbdf93c03b4fc440f300509c7d60c5c2f4d183e35d9d70d6957037d",
)


def safe_relative(name: str) -> str:
    path = PureWindowsPath(name)
    if not name or path.root or path.drive or ".." in path.parts or ":" in name:
        raise ValueError(f"unsafe path in manifest: {name!r}")
    return path.as_posix()


def fetch(url: str, attempts: int = 5) -> bytes:
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - pinned https URLs
                return response.read()
        except OSError as error:
            if attempt == attempts:
                raise
            print(f"  retry {attempt}/{attempts - 1}: {error}", flush=True)
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def download(url: str, sha256: str) -> bytes:
    cached = CACHE / sha256
    data = cached.read_bytes() if cached.is_file() else fetch(url)
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        cached.unlink(missing_ok=True)
        raise ValueError(f"{url}: sha256 {digest}, expected {sha256}")
    if not cached.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
    return data


def unpack(url: str, data: bytes, files: dict[str, str]) -> dict[str, bytes]:
    for dest, member in files.items():
        safe_relative(dest)
        safe_relative(member)
    name = url.rsplit("/", 1)[-1]
    if name.endswith((".zip", ".whl")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return {dest: archive.read(member) for dest, member in files.items()}
    if name.endswith(".7z"):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            exe = folder / "7zr.exe"
            exe.write_bytes(download(*SEVENZIP))
            archive = folder / name
            archive.write_bytes(data)
            out = folder / "out"
            subprocess.run(
                [str(exe), "x", "-y", f"-o{out}", str(archive), "--", *files.values()],
                check=True,
                capture_output=True,
            )
            return {dest: (out / member).read_bytes() for dest, member in files.items()}
    return {safe_relative(next(iter(files), name)): data}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", type=Path, default=ROOT / "plugins", help="where the plugins go")
    args = ap.parse_args()
    if sys.platform != "win32":
        print("plugins.toml has Windows builds only; on Linux/macOS install FFMS2 with your package manager")
        return 0

    dest: Path = args.dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    for plugin in manifest["plugin"]:
        build = plugin["win64"]
        print(plugin["name"], flush=True)
        for name, content in unpack(build["url"], download(build["url"], build["sha256"]), build["files"]).items():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            (dest / name).write_bytes(content)
            print(f"  -> {dest / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
