# rgbd-archive

Lossless compression, verification and extraction for a single RGB-D camera
session. The input can be a directory or a ZIP. Each archive is a directory
containing `verified.json` and numbered file bundles.

## Quick start

Use Python 3.10 or newer. Put FFmpeg with FFV1 support and the Zstandard
command `zstd` on `PATH`. The Python package has no runtime dependencies.

From the checkout, with an existing input directory called `session` and
two new output paths, run

```sh
python -m rgbd_archive compress session session.rgbd
python -m rgbd_archive verify session.rgbd
python -m rgbd_archive extract session.rgbd restored
```

`encode` and `decode` are aliases for `compress` and `extract`. To use the
commands outside this checkout, install with `uv tool install .` or
`python -m pip install .`. Then you can run

```sh
rgbd-archive encode session.zip camera.rgbd
rgbd-archive verify camera.rgbd
rgbd-archive decode camera.rgbd recovered
```

Use one closed session per command. The output argument names the new
directory itself. Its parent must exist. Inputs are read-only, and an existing
destination is refused. The tool never deletes the original recording.
For an existing archive, point `verify` or `extract` at the directory containing
`verified.json`, even if that directory's name ends in `.zip`.

## What is preserved

| Input | Storage | Extraction |
| --- | --- | --- |
| `depth.raw` | FFV1 in Matroska plus any incomplete frame | Original little-endian 16-bit samples and trailing bytes |
| `color.mjl` | Zstandard | Original JPEG stream, including its frame headers |
| Metadata, timestamps, calibration and all other files | Direct copy | Original bytes and relative paths |

A `depth.raw` file requires adjacent `depth_meta.json` with width 640,
height 360 and dtype `uint16`. Streams shorter than one frame are copied.
Compression preserves the recorded timing files unchanged. No frame count
from a sidecar is needed.

Extraction restores the file tree, including empty directories recorded by
this version. ZIP inputs restore their contents. The ZIP container, filesystem
timestamps, owner and permissions are outside the format.

## Integrity and space

Compression decodes each bundle and checks its byte count and SHA-256
before publishing the archive. Verification repeats those checks without
writing the restored files. Extraction checks the bytes as it writes them.
Both writers stage beside the destination and rename only on success.
Errors return a nonzero status. Keep the input and output on stable storage
and use trusted archives. The manifest is unsigned.

For shared storage, add `--reserve-gib 60` to compression or extraction to
request 60 GiB of free space. The default is zero. Compression samples free
space while streaming. Extraction checks the total decoded size plus the
reserve before writing. Other writers can still consume space during a run.

Symlinks, special files, ambiguous paths and reserved participant paths
are rejected. Use a single approved session as input. Keep recordings and
archives outside this repository.

See [the archive format](FORMAT.md) for compatibility and validation details.

## Development

Run `python -m unittest discover -s tests -v` from the checkout. Tests generate
synthetic sessions. The full codec round trip skips if either executable is
missing. Build a wheel and source distribution with `uv build`.
