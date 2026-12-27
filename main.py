"""Sandbox entrypoint for predicted-forex-week-01.

Copies PREDICTED.json from the repository root to the output directory,
byte for byte. The live bot is bot.py and runs outside the sandbox;
this program needs no network and reads no secrets.
"""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    if not src.exists():
        src = Path(__file__).resolve().parent / "PREDICTED.json"
    try:
        shutil.copyfile(src, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"could not copy PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
