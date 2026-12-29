"""Validate session and member paths before reading or publishing any files."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

# Check names before stat, including nested inputs and archived member names.
_RESERVED = re.compile(r"(?:^|[^a-z0-9])(?:[sp][ _-]?004|(?:subject|participant)[ _-]?0*4)(?!\d)", re.I)


def check_allowed(name: str) -> None:
    """Refuse reserved participant paths without accessing the filesystem."""
    if _RESERVED.search(name):
        raise PermissionError("This participant is on hold")


def local_path(path: Path) -> Path:
    """Return an absolute local path without traversing symbolic links."""
    path = Path(path).absolute()
    check_allowed(str(path))
    for item in (*reversed(path.parents), path):
        if item.is_symlink():
            raise ValueError(f"Symbolic links are unsupported: {item}")
    return Path(os.path.abspath(path))


def member_path(name: str) -> str:
    """Normalize POSIX member paths and reject traversal and drive prefixes."""
    if (not isinstance(name, str) or name.startswith("/") or "\\" in name or "\x00" in name
            or (os.name == "nt" and ":" in name)
            or any(p == ".." or re.match("[a-zA-Z]:", p) for p in name.split("/"))):
        raise ValueError(f"Invalid relative path: {name!r}")
    check_allowed(name)
    return Path(name).as_posix()


def validate_tree(files: list[str], directories: list[str]) -> None:
    """Check all relative paths for duplicates and file/directory collisions."""
    names = [member_path(name) for name in files + directories]
    if "." in names or len(names) != len(set(names)):
        raise ValueError("Empty or duplicate member path")
    file_names = set(names[:len(files)])
    for name in names:
        if any(parent.as_posix() in file_names for parent in Path(name).parents):
            raise ValueError(f"File blocks directory: {name}")


@contextmanager
def staging(source: Path, destination: Path) -> Iterator[Path]:
    """Publish a new directory only after the operation succeeds beside its target."""
    target = local_path(destination)
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("Input and output paths overlap")
    if target.exists():
        raise FileExistsError(f"Destination already exists: {target}")
    with TemporaryDirectory(dir=target.parent, prefix=".rgbd-") as tmp:
        work = Path(tmp) / "content"
        work.mkdir(mode=0o700)
        yield work
        if os.path.lexists(target):
            raise FileExistsError(f"Destination already exists: {target}")
        work.rename(target)
