#!/usr/bin/env python3
"""Sandbox entrypoint for Quiet Harbor Crypto.

Copies the signed PREDICTED.json bind receipt into the grader output
directory, byte for byte. No network, no other writes.
"""

import os
import shutil
import sys


def main() -> int:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR")
    if bot_dir:
        source = os.path.join(bot_dir, "PREDICTED.json")
    else:
        source = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"
        )

    if not os.path.isfile(source):
        print(f"error: PREDICTED.json not found at {source}", file=sys.stderr)
        return 1

    dest_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, "PREDICTED.json")
    # Guard: if the output dir is the bot dir itself, the file is
    # already in place; copyfile would raise SameFileError.
    if os.path.exists(dest) and os.path.samefile(source, dest):
        return 0
    shutil.copyfile(source, dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
