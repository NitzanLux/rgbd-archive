"""Compress, verify or extract one lossless RGB-D camera archive."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from zipfile import BadZipFile
import zlib

from . import compress, extract, verify


def main() -> None:
    """Run a single operation with private file permissions and nonzero exit on failure."""
    parser = argparse.ArgumentParser(prog="rgbd-archive", description=__doc__)
    commands = parser.add_subparsers(required=True)
    for command, alias, action, description in (
        ("compress", "encode", compress, "Compress a session directory or ZIP and verify it"),
        ("extract", "decode", extract, "Restore the verified files to a new directory"),
    ):
        sub = commands.add_parser(command, aliases=[alias], help=description, description=description)
        sub.set_defaults(action=action)
        sub.add_argument("source", type=Path, help="Session directory or ZIP" if action == compress
                         else "Archive directory containing verified.json")
        sub.add_argument("destination", type=Path, help="New directory under an existing parent")
        sub.add_argument("--reserve-gib", type=int, default=0,
                         help="Free space to keep in GiB (default 0)")
    sub = commands.add_parser("verify", help="Decode and check every file without extracting")
    sub.set_defaults(action=verify)
    sub.add_argument("source", type=Path, help="Archive directory containing verified.json")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == verify:
            data = verify(args.source)
        else:
            data = args.action(args.source, args.destination, reserve_bytes=args.reserve_gib << 30)
    except (OSError, ValueError, BadZipFile, RuntimeError, zlib.error) as exc:
        parser.exit(1, f"rgbd-archive: {exc}\n")
    files = data["files"]
    size = sum(row["bytes"] for row in files)
    print(f"Verified {len(files)} files ({size:,} decoded bytes).")
    if args.action == compress:
        print(f"Stored {data['stored_bytes']:,} payload bytes in {args.destination}")
    elif args.action == extract:
        print(f"Extracted to {args.destination}")


if __name__ == "__main__":
    main()
