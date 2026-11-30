#!/usr/bin/env python3
"""Install the pinned boto3 SDK into the Lambda asset without requiring Docker."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "lambda_src" / "vendor"
REQUIREMENTS = ROOT / "lambda_src" / "requirements.txt"


def main() -> int:
    if VENDOR.exists():
        shutil.rmtree(VENDOR)
    VENDOR.mkdir(parents=True)
    uv = shutil.which("uv")
    if uv:
        command = [
            uv,
            "pip",
            "install",
            "--python",
            sys.executable,
            "--no-compile",
            "--only-binary=:all:",
            "--target",
            str(VENDOR),
            "-r",
            str(REQUIREMENTS),
        ]
    else:
        command = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-compile",
            "--only-binary=:all:",
            "--target",
            str(VENDOR),
            "-r",
            str(REQUIREMENTS),
        ]
    print("Installing Lambda dependencies:", " ".join(command))
    subprocess.run(command, check=True)
    print(f"Lambda dependency bundle is ready: {VENDOR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
