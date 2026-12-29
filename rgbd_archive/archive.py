"""Create and restore single-session archives compatible with verified.json."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import re
import shutil
import stat
from typing import BinaryIO
from zipfile import ZipFile

from .codecs import PAYLOADS, decode, encode, file_digest
from .paths import check_allowed, local_path, member_path, staging, validate_tree


def _snapshot(source: Path) -> dict[str, tuple[int, int]]:
    """Record sizes and mtimes in ns. Directory names end in a slash."""
    entries = {}

    def visit(path: Path) -> None:
        check_allowed(path.name)
        info = path.lstat()
        name = path.relative_to(source).as_posix()
        if stat.S_ISREG(info.st_mode):
            entries[name] = (info.st_size, info.st_mtime_ns)
        elif stat.S_ISDIR(info.st_mode):
            if path != source:
                entries[name + "/"] = (0, info.st_mtime_ns)
            for child in sorted(path.iterdir()):
                visit(child)
        else:
            raise ValueError(f"Not a regular file or directory: {path}")

    visit(source)
    return entries


def _zip_members(zipped: ZipFile) -> dict[str, str]:
    """Validate member names and reject links, special files and duplicates."""
    members = {}
    for info in zipped.infolist():
        name = member_path(info.filename)
        if info.is_dir():
            name += "/"
        if name in members or info.orig_filename != info.filename:
            raise ValueError(f"Duplicate or ambiguous ZIP member: {name}")
        kind = stat.S_IFMT(info.external_attr >> 16)
        expected = stat.S_IFDIR if info.is_dir() else stat.S_IFREG
        if kind not in (0, expected) or (info.is_dir() and info.file_size):
            raise ValueError(f"Unsupported ZIP member: {name}")
        if name != "./":
            members[name] = info.filename
    return members


def compress(source: Path, destination: Path, *, reserve_bytes: int = 0) -> dict:
    """Compress a folder or ZIP to a new directory and return its verified manifest.

    Check source sizes and mtimes for changes and decode every file before
    publication. The optional free space reserve is sampled during compression.
    """
    source = local_path(source)
    if reserve_bytes < 0:
        raise ValueError("Free space reserve must be nonnegative")
    with staging(source, destination) as work:
        snapshot = _snapshot(source)
        manifest = dict(source=source.name, original_bytes=sum(v[0] for v in snapshot.values()),
                        files=[])
        with ZipFile(source) if source.is_file() else nullcontext() as zipped:
            if zipped:
                members = _zip_members(zipped)
                sizes = {k: zipped.getinfo(v).file_size for k, v in members.items()}
            else:
                sizes = {k: v[0] for k, v in snapshot.items()}
            directories = [name[:-1] for name in sizes if name.endswith("/")]
            names = [name for name in sizes if not name.endswith("/")]
            validate_tree(names, directories)
            if directories:
                manifest["directories"] = directories
            if zipped:
                manifest["zip_sha256"] = file_digest(source)

            def reader(name: str) -> BinaryIO:
                return zipped.open(members[name]) if zipped else (source / name).open("rb")

            for name in names:
                if Path(name).name == "depth.raw":
                    meta_name = Path(name).with_name("depth_meta.json").as_posix()
                    if meta_name not in sizes:
                        raise ValueError(f"Missing {meta_name}")
                    with reader(meta_name) as stream:
                        meta = json.load(stream)
                    if (not isinstance(meta, dict) or meta.get("width") != 640
                            or meta.get("height") != 360 or meta.get("dtype") != "uint16"):
                        raise ValueError(f"Unsupported depth format in {name}")

            for index, name in enumerate(names):
                with reader(name) as stream:
                    row = encode(stream, name, sizes[name], work / f"{index:04}", reserve_bytes)
                manifest["files"].append(row)

        if _snapshot(source) != snapshot:
            raise ValueError("Source changed during compression")
        manifest["stored_bytes"] = sum(row["stored"] for row in manifest["files"])
        with (work / "verified.json").open("x", encoding="utf-8") as out:
            json.dump(manifest, out, indent=2)
    return manifest


def _manifest(archive: Path) -> dict:
    """Preflight all paths, codecs and byte counts before reading any payload."""
    path = archive / "verified.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe manifest: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise ValueError("Expected a manifest with a files list")
    check_allowed(str(data.get("source", "")))
    bundles = set()
    for row in data["files"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ValueError("Invalid file entry")
        bundle = row.get("bundle")
        if (not isinstance(bundle, str) or not re.fullmatch(r"[0-9]{4,}", bundle)
                or bundle in bundles):
            raise ValueError(f"Invalid or repeated bundle: {bundle}")
        bundles.add(bundle)
        if (not isinstance(row.get("codec"), str) or row["codec"] not in PAYLOADS
                or type(row.get("bytes")) is not int or row["bytes"] < 0
                or not isinstance(row.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"])):
            raise ValueError(f"Invalid codec, size or digest for {row['name']}")
    directories = data.get("directories", [])
    if not isinstance(directories, list):
        raise ValueError("Expected a list of directories")
    validate_tree([row["name"] for row in data["files"]], directories)
    # A shortened manifest must not silently restore only part of a session.
    on_disk = {p.name for p in archive.iterdir() if re.fullmatch(r"[0-9]{4,}", p.name)}
    if bundles != on_disk:
        raise ValueError("Bundle list does not match archive")
    decoded = sum(row["bytes"] for row in data["files"])
    if "zip_sha256" not in data and data.get("original_bytes", decoded) != decoded:
        raise ValueError("Decoded size does not match manifest")
    total = 0
    for row in data["files"]:
        bundle = archive / row["bundle"]
        if bundle.is_symlink() or not bundle.is_dir():
            raise ValueError(f"Missing or unsafe bundle: {bundle}")
        stored = 0
        for filename in PAYLOADS[row["codec"]]:
            payload = bundle / filename
            if payload.is_symlink() or not payload.is_file():
                raise ValueError(f"Missing or unsafe payload: {payload}")
            stored += payload.stat().st_size
        if row.get("stored", stored) != stored:
            raise ValueError(f"Stored size mismatch for {row['name']}")
        total += stored
    if data.get("stored_bytes", total) != total:
        raise ValueError("Stored size does not match manifest")
    return data


def verify(archive: Path) -> dict:
    """Decode all archived files without writing them and return the checked manifest."""
    archive = local_path(archive)
    data = _manifest(archive)
    for row in data["files"]:
        decode(archive / row["bundle"], row)
    return data


def extract(archive: Path, destination: Path, *, reserve_bytes: int = 0) -> dict:
    """Verify and restore files to a new directory, returning the manifest on success."""
    archive = local_path(archive)
    if reserve_bytes < 0:
        raise ValueError("Free space reserve must be nonnegative")
    with staging(archive, destination) as work:
        data = _manifest(archive)
        required = sum(row["bytes"] for row in data["files"])
        if shutil.disk_usage(work).free < required + reserve_bytes:
            raise OSError(f"Insufficient space for {required} decoded bytes and reserve")
        for name in data.get("directories", []):
            (work / name).mkdir(parents=True, exist_ok=True)
        for row in data["files"]:
            path = work / row["name"]
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                decode(archive / row["bundle"], row, out)
    return data
