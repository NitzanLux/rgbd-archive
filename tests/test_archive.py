"""Check legacy reads, path safety and failure cleanup with synthetic sessions."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile

from rgbd_archive import compress, extract, verify
from rgbd_archive.paths import check_allowed


class ArchiveTests(unittest.TestCase):
    """Exercise the standalone API without requiring external codecs."""

    def setUp(self) -> None:
        """Place all inputs and outputs under a fresh private directory."""
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.archive = self.root / "archive"
        self.target = self.root / "restored"

    def test_legacy_manifest(self) -> None:
        """Read a legacy ZIP archive whose original_bytes counts the ZIP container."""
        bundle = self.archive / "0000"
        bundle.mkdir(parents=True)
        (bundle / "original").write_bytes(b"abc")
        row = dict(name="./camera/file", codec="copy", bundle="0000", stored=3,
                   bytes=3, sha256=hashlib.sha256(b"abc").hexdigest())
        data = dict(source="/old/session.zip", files=[row], zip_sha256="a" * 64,
                    stored_bytes=3, original_bytes=300)
        (self.archive / "verified.json").write_text(json.dumps(data))
        self.assertEqual(verify(self.archive), data)
        extract(self.archive, self.target)
        self.assertEqual((self.target / "camera/file").read_bytes(), b"abc")

    def test_member_validation(self) -> None:
        """Validate the complete manifest before restoring files."""
        (self.source / "value").write_bytes(b"payload")
        data = compress(self.source, self.archive)
        row = data["files"][0]
        for change in ({"name": "../escape"}, {"name": "C:/escape"}, {"name": "/escape"},
                       {"bundle": "../archive/0000"}, {"codec": "unknown"}, {"bytes": -1}):
            with self.subTest(change=change):
                data["files"] = [row | change]
                (self.archive / "verified.json").write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    extract(self.archive, self.target)
                self.assertFalse(self.target.exists())
        data["files"] = []
        (self.archive / "verified.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Bundle list"):
            verify(self.archive)

    def test_symlinks(self) -> None:
        """Do not follow input links or links to a substituted payload."""
        original = self.source / "file"
        original.write_bytes(b"abc")
        link = self.source / "link"
        link.symlink_to(original)
        with self.assertRaises(ValueError):
            compress(self.source, self.archive)
        link.unlink()
        compress(self.source, self.archive)
        payload = self.archive / "0000/original"
        payload.unlink()
        payload.symlink_to(original)
        with self.assertRaises(ValueError):
            extract(self.archive, self.target)
        self.assertFalse(self.target.exists())

    def test_existing_and_overlapping_destinations(self) -> None:
        """Refuse overwrites and prevent recursion into the new archive."""
        with self.assertRaises(ValueError):
            compress(self.source, self.source / "inside")
        compress(self.source, self.archive)
        with self.assertRaises(FileExistsError):
            compress(self.source, self.archive)
        self.target.mkdir()
        (self.target / "old").write_text("unchanged")
        with self.assertRaises(FileExistsError):
            extract(self.archive, self.target)
        self.assertEqual((self.target / "old").read_text(), "unchanged")

    def test_zip_paths_and_empty_directories(self) -> None:
        """Normalize ZIP paths and preserve explicitly stored empty directories."""
        source = self.root / "camera.zip"
        with ZipFile(source, "w") as z:
            z.writestr("./", b"")
            z.writestr("./cam/empty/", b"")
            z.writestr("./cam/info", b"hello")
        compress(source, self.archive)
        extract(self.archive, self.target)
        self.assertTrue((self.target / "cam/empty").is_dir())
        self.assertEqual((self.target / "cam/info").read_bytes(), b"hello")

    def test_bad_zip(self) -> None:
        """Refuse traversal, duplicate aliases and CRC errors without publication."""
        source = self.root / "bad.zip"
        for name in ("../outside", "./file", "file/child"):
            with self.subTest(name=name):
                with ZipFile(source, "w") as z:
                    z.writestr("file", b"abc")
                    z.writestr(name, b"test")
                with self.assertRaises(ValueError):
                    compress(source, self.archive)
                self.assertFalse(self.archive.exists())
        with ZipFile(source, "w") as z:
            z.writestr("file", b"abc")
        source.write_bytes(source.read_bytes().replace(b"abc", b"xyz"))
        with self.assertRaises(BadZipFile):
            compress(source, self.archive)
        self.assertFalse(self.archive.exists())

    def test_depth_preflight(self) -> None:
        """Reject unknown frame geometry and retain streams shorter than one frame."""
        (self.source / "depth.raw").write_bytes(b"short")
        meta = self.source / "depth_meta.json"
        meta.write_text('{"width":320, "height":180, "dtype":"uint16"}')
        with self.assertRaisesRegex(ValueError, "depth format"):
            compress(self.source, self.archive)
        self.assertFalse(self.archive.exists())
        meta.write_text('{"width":640, "height":360, "dtype":"uint16"}')
        compress(self.source, self.archive)
        extract(self.archive, self.target)
        self.assertEqual((self.target / "depth.raw").read_bytes(), b"short")

    def test_reserved_paths(self) -> None:
        """Reject reserved participant names before any stat, allowing recording numbers."""
        check_allowed("session/recording_004")
        with patch.object(Path, "stat", side_effect=AssertionError("unexpected stat")):
            for name in ("P004", "s004_session.zip", "participant-004/camera"):
                with self.subTest(name=name), self.assertRaises(PermissionError):
                    verify(self.root / name)

    def test_space_reserve(self) -> None:
        """Stop before publishing on a volume below the requested reserve."""
        (self.source / "file").write_text("abc")
        with self.assertRaises(OSError):
            compress(self.source, self.archive, reserve_bytes=1 << 80)
        self.assertFalse(self.archive.exists())
        compress(self.source, self.archive)
        with self.assertRaises(OSError):
            extract(self.archive, self.target, reserve_bytes=1 << 80)
        self.assertFalse(self.target.exists())
