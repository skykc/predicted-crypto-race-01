#!/usr/bin/env python3
"""Sandbox entrypoint for Senja Momentum II (predicted-crypto-race-01).

The grading sandbox is offline and secret-free. All it needs from this
repository is the bind-by-receipt file, so this program does exactly one
thing: copy PREDICTED.json, byte for byte, to the output location.

Source preference: /bot/PREDICTED.json when the sandbox mounts the repo
there, otherwise the PREDICTED.json sitting next to this script (resolved
from the script's own path, never from the caller's working directory).
Destination: /output/PREDICTED.json when /output exists, otherwise an
output/ folder next to this script. The destination directory is created
if needed and is never deleted or emptied.
"""

import shutil
import sys
from pathlib import Path


def pick_source(script_dir: Path) -> Path:
    mounted = Path("/bot/PREDICTED.json")
    if mounted.is_file():
        return mounted
    return script_dir / "PREDICTED.json"


def pick_destination(script_dir: Path) -> Path:
    sandbox_out = Path("/output")
    if sandbox_out.is_dir():
        return sandbox_out / "PREDICTED.json"
    return script_dir / "output" / "PREDICTED.json"


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    source = pick_source(script_dir)
    if not source.is_file():
        print(f"PREDICTED.json not found (looked at {source})", file=sys.stderr)
        return 1
    destination = pick_destination(script_dir)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # copyfile keeps the bytes identical; no newline or encoding games.
    shutil.copyfile(source, destination)
    copied = destination.stat().st_size
    if copied != source.stat().st_size or copied == 0:
        print(f"copy size mismatch: {source} vs {destination}", file=sys.stderr)
        return 1
    print(f"copied {source} -> {destination} ({copied} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
