#!/usr/bin/env python3
"""Build release zip for TaskManager modules/ folder."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "okdesk_source"


def build_zip(dest: Path) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(ROOT / "plugin.json", "plugin.json")
        pkg = ROOT / PACKAGE
        for path in sorted(pkg.rglob("*")):
            if path.is_file() and path.suffix != ".pyc" and "__pycache__" not in path.parts:
                arc = path.relative_to(ROOT).as_posix()
                zf.write(path, arc)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=ROOT / "dist" / "taskmanager-source-okdesk.zip",
    )
    args = parser.parse_args()
    path = build_zip(args.output)
    print(path)


if __name__ == "__main__":
    main()
