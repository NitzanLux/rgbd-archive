"""Stream RGB-D files through lossless codecs and check decoded bytes."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess
from typing import BinaryIO, Callable

FRAME_BYTES = 640 * 360 * 2
PAYLOADS = {"copy": ("original",), "zstd": ("color.zst",), "ffv1": ("depth.mkv", "tail")}
_FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "3"]


def _transfer(src: BinaryIO, dst: BinaryIO | None, update: Callable[[bytes], None],
              *, limit: int | None = None, reserve: int = 0, volume: Path | None = None) -> int:
    """Hash and optionally write a stream, reading exactly limit bytes if given."""
    count = 0
    block = 4 << 20
    while limit is None or count < limit:
        if reserve and volume and count % (256 << 20) == 0:
            if shutil.disk_usage(volume).free < reserve:
                raise OSError(f"Less than {reserve} bytes of free space left on {volume}")
        chunk = src.read(block if limit is None else min(block, limit - count))
        if not chunk:
            if limit is not None:
                raise ValueError("Truncated input stream")
            break
        update(chunk)
        if dst is not None:
            dst.write(chunk)
        count += len(chunk)
    return count


def file_digest(path: Path) -> str:
    """Compute a SHA-256 digest without buffering an entire ZIP file."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        _transfer(stream, None, digest.update)
    return digest.hexdigest()


def decode(bundle: Path, row: dict, dst: BinaryIO | None = None) -> None:
    """Verify decoded bytes and SHA-256, optionally streaming to an unpublished file."""
    codec = row["codec"]
    digest = hashlib.sha256()
    count = 0

    def receive(chunk: bytes) -> None:
        nonlocal count
        count += len(chunk)
        if count > row["bytes"]:
            raise ValueError(f"Decoded size exceeds manifest for {row['name']}")
        digest.update(chunk)

    for filename in PAYLOADS[codec]:
        path = bundle / filename
        if filename in ("original", "tail"):
            with path.open("rb") as stream:
                _transfer(stream, dst, receive)
            continue
        if codec == "ffv1":
            command = _FFMPEG + [
                "-f", "matroska", "-i", str(path), "-pix_fmt", "gray16le",
                "-threads", "1", "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
            ]
        else:
            command = ["zstd", "-qdc", str(path)]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
            assert proc.stdout is not None
            with proc.stdout:
                _transfer(proc.stdout, dst, receive)
            if proc.wait():
                raise ValueError(f"{codec} decoder failed for {row['name']}")
    if count != row["bytes"] or digest.hexdigest() != row["sha256"]:
        raise ValueError(f"Size or SHA-256 mismatch for {row['name']}")


def encode(src: BinaryIO, name: str, size: int, bundle: Path, reserve: int) -> dict:
    """Write one bundle, verify its round trip and return its legacy manifest row."""
    bundle.mkdir()
    digest = hashlib.sha256()
    filename = Path(name).name
    codec = "copy"
    if filename == "depth.raw" and size >= FRAME_BYTES:
        codec = "ffv1"
        command = _FFMPEG + [
            "-f", "rawvideo", "-pix_fmt", "gray16le", "-video_size", "640x360",
            "-framerate", "15", "-i", "pipe:0", "-c:v", "ffv1", "-threads", "3",
            "-level", "3", "-g", "12", "-coder", "1", "-context", "1",
            "-slicecrc", "1", "-n", str(bundle / "depth.mkv"),
        ]
    elif filename == "color.mjl":
        codec = "zstd"
        command = ["zstd", "-q", "-9", "-T2", "--check", "-o", str(bundle / "color.zst"), "-"]

    def write_part(out: BinaryIO, length: int) -> None:
        _transfer(src, out, digest.update, limit=length, reserve=reserve, volume=bundle)

    if codec == "copy":
        with (bundle / "original").open("xb") as out:
            write_part(out, size)
    else:
        # A recording may end in a fraction of a frame. FFmpeg drops it.
        tail = size % FRAME_BYTES if codec == "ffv1" else 0
        with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
            assert proc.stdin is not None
            with proc.stdin:
                write_part(proc.stdin, size - tail)
            if proc.wait():
                raise ValueError(f"{codec} encoder failed for {name}")
        if codec == "ffv1":
            with (bundle / "tail").open("xb") as out:
                write_part(out, tail)
    if src.read(1):
        raise ValueError(f"Input grew while encoding {name}")
    row = dict(name=name, codec=codec, bytes=size, sha256=digest.hexdigest(),
               bundle=bundle.name, stored=sum(p.stat().st_size for p in bundle.iterdir()))
    decode(bundle, row)
    return row
