"""Exercise the RGB-D command line with synthetic directory and ZIP inputs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile


class ArchiveCliTests(unittest.TestCase):
    """Check file contents, codec selection and publication through the public CLI."""

    def _cli(self, *args: str | Path, success: bool = True) -> None:
        """Run the module from the repository root and show diagnostics on failure."""
        result = subprocess.run(
            [sys.executable, "-m", "rgbd_archive", *args],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=60,
        )
        details = f"{args} exited with {result.returncode}\n{result.stdout}\n{result.stderr}"
        if success:
            self.assertEqual(result.returncode, 0, details)
        else:
            self.assertGreater(result.returncode, 0, details)

    def _check_tree(self, directory: Path, files: dict[str, bytes]) -> None:
        """Compare every relative file name and byte against the expected inputs."""
        names = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
        self.assertEqual(names, set(files))
        for name, payload in files.items():
            self.assertEqual((directory / name).read_bytes(), payload, name)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("zstd"),
        "ffmpeg and zstd are required for the RGB-D round trip",
    )
    def test_directory_and_zip_round_trip(self) -> None:
        """Preserve full depth frames, an odd trailing byte count and all sidecars."""
        frame = bytes(range(256)) * (640 * 360 * 2 // 256)
        tail = b"partial"
        files = {
            "cam A/depth.raw": frame + frame[::-1] + tail,
            "cam A/depth_meta.json": b'{"width":640,"height":360,"dtype":"uint16"}',
            "cam A/color.mjl": bytes(range(256)) * 100,
            "cam A/index/empty.bin": b"",
            "cam A/timestamps.csv": b"frame,time_ms\r\n0,0\r\n1,67\r\n",
        }
        codecs = {"cam A/depth.raw": "ffv1", "cam A/color.mjl": "zstd"}
        for zipped in (False, True):
            with self.subTest(zipped=zipped), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = root / ("input.zip" if zipped else "input")
                if zipped:
                    with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
                        for name, payload in files.items():
                            archive.writestr(name, payload)
                    original_zip = source.read_bytes()
                else:
                    for name, payload in files.items():
                        path = source / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(payload)

                output = root / "archive"
                restored = root / "restored"
                self._cli("compress", source, output)
                self._cli("verify", output)
                self._cli("extract", output, restored)

                manifest = json.loads((output / "verified.json").read_text())
                rows = manifest["files"]
                self.assertCountEqual([row["name"] for row in rows], files)
                for row in rows:
                    name = row["name"]
                    self.assertEqual(row["codec"], codecs.get(name, "copy"), name)
                    self.assertEqual(row["bytes"], len(files[name]), name)
                    self.assertEqual(row["sha256"], hashlib.sha256(files[name]).hexdigest(), name)
                    if row["codec"] == "ffv1":
                        self.assertEqual((output / row["bundle"] / "tail").read_bytes(), tail)
                self._check_tree(restored, files)
                if zipped:
                    self.assertEqual(source.read_bytes(), original_zip)
                    expected_digest = hashlib.sha256(original_zip).hexdigest()
                    self.assertEqual(manifest["zip_sha256"], expected_digest)
                else:
                    self._check_tree(source, files)

    def test_copy_aliases_and_corruption(self) -> None:
        """Reject same-size damage in the last file without publishing a partial tree."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            files = {"a.txt": b"first", "b.txt": b"second"}
            for name, payload in files.items():
                (source / name).write_bytes(payload)
            output = root / "archive"
            self._cli("encode", source, output)
            self._cli("verify", output)
            self._cli("decode", output, root / "restored")
            self._check_tree(root / "restored", files)

            last = json.loads((output / "verified.json").read_text())["files"][-1]
            (output / last["bundle"] / "original").write_bytes(b"x" * last["bytes"])
            self._cli("verify", output, success=False)
            self._cli("extract", output, root / "failed", success=False)
            self.assertFalse((root / "failed").exists())
            self._check_tree(source, files)
