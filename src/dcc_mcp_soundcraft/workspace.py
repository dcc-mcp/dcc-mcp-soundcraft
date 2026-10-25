"""Private native files and no-overwrite POSIX publication, not an OS sandbox."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

MAX_FILE_BYTES = 64 * 1024 * 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def require_publication_support() -> None:
    if (
        os.name != "posix"
        or not hasattr(os, "O_NOFOLLOW")
        or not hasattr(os, "O_DIRECTORY")
        or os.open not in os.supports_dir_fd
        or os.unlink not in os.supports_dir_fd
    ):
        raise RuntimeError("native mutations require POSIX dir_fd/O_NOFOLLOW publication support")


def logical_name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value in (".", ".."):
        raise ValueError("path must be a simple artifact basename, without traversal or directories")
    return value


class Workspace:
    def __init__(self, root: Path):
        supplied = Path(root).expanduser()
        if supplied.is_symlink():
            raise ValueError("workspace root must not be a symlink")
        self.root = supplied.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("workspace must be an existing dedicated directory")
        # mkdtemp creates a unique task-private directory, mode 0700 on POSIX.
        self.private = Path(tempfile.mkdtemp(prefix=".soundcraft-native-", dir=self.root))

    def path(self, name: str) -> Path:
        return self.private / logical_name(name)

    def stage(self, source: Path, name: str | None = None) -> dict:
        require_publication_support()
        source = Path(source).absolute()
        name = logical_name(name if name is not None else source.name)
        # The caller explicitly selects a source. Never follow its final symlink.
        source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            return self._copy_new(source_fd, self.private, name)
        finally:
            os.close(source_fd)

    def publish(self, name: str) -> dict:
        require_publication_support()
        name = logical_name(name)
        private_fd = os.open(self.private, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            source_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=private_fd)
            try:
                return self._copy_new(source_fd, self.root, name)
            finally:
                os.close(source_fd)
        finally:
            os.close(private_fd)

    @staticmethod
    def _copy_new(source_fd: int, destination: Path, name: str) -> dict:
        metadata = os.fstat(source_fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_FILE_BYTES:
            raise ValueError("artifact must be a regular file of at most 64 MiB")
        root_fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        output_fd = None
        created = False
        try:
            output_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root_fd)
            created = True
            digest = hashlib.sha256()
            count = 0
            while chunk := os.read(source_fd, 1024 * 1024):
                count += len(chunk)
                if count > MAX_FILE_BYTES:
                    raise ValueError("artifact grew beyond 64 MiB")
                digest.update(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(output_fd, view)
                    if written <= 0:
                        raise OSError("artifact write did not progress")
                    view = view[written:]
            os.fsync(output_fd)
            return {"path": str(destination / name), "bytes": count, "sha256": digest.hexdigest()}
        except BaseException:
            if created:
                os.unlink(name, dir_fd=root_fd)
            raise
        finally:
            if output_fd is not None:
                os.close(output_fd)
            os.close(root_fd)
