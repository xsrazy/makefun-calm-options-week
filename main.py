#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-options-all-week-01.

Copies the bind receipt PREDICTED.json from $MAKEFUN_BOT_DIR
(default /bot) into $MAKEFUN_OUTPUT_DIR (default /output) so
make.fun can verify the predicted.gg agent bound to this entry.
No network, no secrets: the live bot in python/ runs outside
the sandbox.
"""
import os
from pathlib import Path


def find_receipt():
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidates = [
        bot_dir / "PREDICTED.json",
        Path(__file__).resolve().parent / "PREDICTED.json",
        Path.cwd() / "PREDICTED.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("PREDICTED.json not found next to the entrypoint")


def main():
    src = find_receipt()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / "PREDICTED.json"
    dst.write_bytes(src.read_bytes())
    os.chmod(dst, 0o644)


if __name__ == "__main__":
    main()
