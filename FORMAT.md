# RGB-D archive format

The directory layout is compatible with the original `archive_rgbd.py`
session archives. No batch plan, network path or training package is needed.

```text
session.rgbd/
  verified.json
  0000/
    color.zst
  0001/
    depth.mkv
    tail
  0002/
    original
```

## Manifest

`verified.json` is a UTF-8 JSON object. The tables below describe the
fields emitted by the compressor.

| Field | Meaning |
| --- | --- |
| `source` | Input basename. Older manifests may contain a full path. The reader never opens that path. |
| `original_bytes` | Sum of source file lengths for a directory, or the ZIP container length for a ZIP |
| `zip_sha256` | SHA-256 of the original ZIP, present only for ZIP input |
| `stored_bytes` | Sum of encoded payload sizes, excluding the manifest |
| `directories` | Optional list of relative directories, including empty ones |
| `files` | One entry per file, including empty files |

| File field | Meaning |
| --- | --- |
| `name` | Relative POSIX path within the session |
| `bundle` | Unique decimal directory name padded to at least four digits |
| `codec` | One of `copy`, `zstd`, `ffv1` |
| `bytes` | File length after decoding |
| `sha256` | Lowercase hex SHA-256 of the complete decoded file |
| `stored` | Total payload length in this bundle, in bytes |

Sum `files[].bytes` to estimate restoration space for either source type.
Existing readers that ignore `directories` still restore all file contents.

## Decoding

* `copy` reads `original` verbatim.
* `zstd` decompresses `color.zst` into the original `color.mjl` bytes.
* `ffv1` decodes `depth.mkv` to consecutive `gray16le` frames with no
  resampling, then appends `tail` verbatim. The tail file exists even when
  empty. Each complete frame occupies 640 × 360 × 2 bytes. The encoder's
  nominal 15 fps time base is only for storage. Use the original timing
  files for capture times.

The reader validates paths, bundle membership, declared sizes and each
decoded SHA-256. It cannot authenticate a replaced manifest or recover
an original ZIP from its digest. Keep a trusted copy of the manifest for
long-term storage.
