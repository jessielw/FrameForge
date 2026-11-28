"""Build the portable FrameForge folder and its zip (Windows x64).

    uv run python scripts/build_portable.py [--out build/portable]

The folder holds a standalone Python (the python-build-standalone build uv installs) with FrameForge
and its locked dependencies installed in it (VapourSynth and the lsmas/vivtc/subtext plugin wheels),
FFMS2 in plugins/, and FrameForge.exe: a console launcher running `python -I -m frameforge` with the
arguments it gets. Unpacked anywhere, it runs from there; nothing is installed system-wide. The
bundle must pass scripts/smoke.py (run through FrameForge.exe) before the zip is made.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.12"
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")

README = """FrameForge {version} (portable, Windows x64)

  FrameForge.exe --source SOURCE --encode ENCODE [options]
  FrameForge.exe --help
  FrameForge.exe doctor        (VapourSynth, plugins and paths this bundle finds)

Everything runs from this folder: runtime\\ is a private Python with VapourSynth, plugins\\ holds FFMS2.
Extra VapourSynth plugins can go in plugins\\ too. Keep the whole folder together.
"""


def run(*cmd: str | Path, cwd: Path = ROOT) -> None:
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True)


def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def standalone_python(cache: Path, dest: Path) -> Path:
    """uv's standalone CPython, copied to dest; returns its python.exe."""
    run("uv", "python", "install", PYTHON, "--install-dir", cache, "--no-bin", "--no-registry")
    found = sorted(p for p in cache.glob(f"cpython-{PYTHON}.*-windows-x86_64-none") if p.is_dir())
    if not found:
        sys.exit(f"no CPython {PYTHON} in {cache}")
    shutil.copytree(found[-1], dest)
    # uv marks its Pythons as externally managed; this one is ours to install into.
    (dest / "Lib" / "EXTERNALLY-MANAGED").unlink(missing_ok=True)
    return dest / "python.exe"


def install(python: Path, work: Path) -> None:
    """The locked dependencies, then FrameForge itself."""
    reqs = work / "requirements.txt"
    run("uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project", "--no-header", "--quiet",
        "--output-file", reqs)  # fmt: skip
    run("uv", "pip", "install", "--python", python, "--link-mode", "copy", "--requirement", reqs)
    run("uv", "pip", "install", "--python", python, "--link-mode", "copy", "--no-deps", "--reinstall-package",
        "frameforge", ROOT)  # fmt: skip
    # Console-script launchers hold this build's absolute python.exe path and break once the folder moves;
    # FrameForge.exe runs `python -m frameforge` instead.
    for exe in (python.parent / "Scripts").glob("*.exe"):
        exe.unlink()


def launcher(folder: Path) -> Path:
    if not CSC.is_file():
        sys.exit(f"csc.exe wasn't found at {CSC} (.NET Framework 4, part of Windows)")
    exe = folder / "FrameForge.exe"
    run(CSC, "/nologo", "/optimize", "/target:exe", f"/win32icon:{ROOT / 'images' / 'icon.ico'}", f"/out:{exe}",
        ROOT / "scripts" / "launcher" / "FrameForge.cs")  # fmt: skip
    return exe


def main() -> int:
    if sys.platform != "win32":
        sys.exit("the portable build is Windows only")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "build" / "portable", help="where the folder and zip go")
    args = ap.parse_args()

    out: Path = args.out.resolve()
    folder = out / "FrameForge"
    work = out / "work"
    if folder.exists():
        shutil.rmtree(folder)
    work.mkdir(parents=True, exist_ok=True)

    python = standalone_python(work / "python", folder / "runtime")
    install(python, work)
    run(sys.executable, ROOT / "scripts" / "fetch_plugins.py", "--dest", folder / "plugins")
    for name in ("CHANGELOG.md", "LICENSE"):
        shutil.copy2(ROOT / name, folder / name)
    (folder / "README.txt").write_text(README.format(version=version()).replace("\n", "\r\n"), encoding="utf-8")
    exe = launcher(folder)

    # Through the launcher, as callers run it: proves the runtime, plugins and argument passing.
    run(python, ROOT / "scripts" / "smoke.py", exe, cwd=work)

    zip_base = out / f"FrameForge-{version()}-windows-x64"
    archive = shutil.make_archive(str(zip_base), "zip", out, folder.name)
    size = Path(archive).stat().st_size / 2**20
    print(f"\n{folder}\n{archive} ({size:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
