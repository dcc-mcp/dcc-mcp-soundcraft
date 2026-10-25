"""Snapshot explicit audio sessions with their relative media, without link traversal."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from .audio import inspect_wave
from .project import MAX_BUNDLE_BYTES, MAX_PROJECT_BYTES, parse_project
from .workspace import logical_name, require_publication_support


def read_fd(fd: int, limit: int) -> bytes:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("only bounded regular files can be snapshotted")
    chunks, count = [], 0
    while chunk := os.read(fd, min(1024 * 1024, limit + 1 - count)):
        count += len(chunk)
        if count > limit:
            raise ValueError("file grew beyond its admission bound")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_at(parent_fd: int, name: str, limit: int) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    try:
        return read_fd(fd, limit)
    finally:
        os.close(fd)


def read_bundle(project_path: Path) -> tuple[dict[str, bytes], dict]:
    require_publication_support()
    project_path = Path(project_path).absolute()
    logical_name(project_path.name)
    directory = os.open(project_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        raw = _read_at(directory, project_path.name, MAX_PROJECT_BYTES)
        project, refs = parse_project(raw)
        files, total = {project_path.name: raw}, len(raw)
        if refs:
            media_dir = os.open("Audio Files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                for name in refs:
                    data = _read_at(media_dir, name.split("/", 1)[1], MAX_BUNDLE_BYTES - total)
                    actual = inspect_wave(data)
                    for source in (row for row in project["sources"] if row["path"] == name):
                        if any(actual[key] != source[key] for key in ("frames", "sample_rate", "channels")):
                            raise ValueError("media header differs from the session's declared source")
                    files[name] = data
                    total += len(data)
            finally:
                os.close(media_dir)
        return files, project
    finally:
        os.close(directory)


def _write_at(directory_fd: int, name: str, data: bytes) -> dict:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
    try:
        view = memoryview(data)
        while view:
            count = os.write(fd, view)
            if count <= 0:
                raise OSError("snapshot write did not progress")
            view = view[count:]
        os.fsync(fd)
    finally:
        os.close(fd)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def write_bundle(files: dict[str, bytes], destination: Path) -> list[dict]:
    """Write only a validated in-memory snapshot into a fresh owned directory."""
    require_publication_support()
    for relative in files:
        if relative.startswith("Audio Files/"):
            from .project import _MEDIA

            if not _MEDIA.fullmatch(relative):
                raise ValueError("media snapshot path is outside the reviewed profile")
        else:
            logical_name(relative)
    if sum(map(len, files.values())) > MAX_BUNDLE_BYTES:
        raise ValueError("session snapshot exceeds64MiB")
    directory = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    receipts, media_dir = [], None
    try:
        for relative, data in files.items():
            if relative.startswith("Audio Files/"):
                if media_dir is None:
                    os.mkdir("Audio Files", 0o700, dir_fd=directory)
                    media_dir = os.open("Audio Files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                receipt = _write_at(media_dir, relative.split("/", 1)[1], data)
            else:
                receipt = _write_at(directory, logical_name(relative), data)
            receipts.append({"path": str(destination / relative), **receipt})
        return receipts
    finally:
        if media_dir is not None:
            os.close(media_dir)
        os.close(directory)


def publish_bundle(source: Path, output_root: Path, name: str) -> dict:
    files, _ = read_bundle(source)
    name = logical_name(name)
    root_fd = os.open(output_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # mkdir is create-new. A failed publication is left for inspection and
        # never overwritten, removed recursively or automatically replayed.
        os.mkdir(name, 0o700, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    destination = output_root / name
    receipts = write_bundle(files, destination)
    return {"bundle_dir": str(destination), "artifacts": receipts}
