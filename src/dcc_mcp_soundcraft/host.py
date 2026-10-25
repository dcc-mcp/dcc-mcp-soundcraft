"""Read-only CLI discovery; hints are locations, never executable provenance."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path


def _executable(path: Path) -> Path:
    path = path.expanduser().resolve(strict=True)
    if not path.is_file() or (os.name != "nt" and not os.access(path, os.X_OK)):
        raise ValueError("configured SoundCraft CLI is not an executable file")
    return path


def resolve_cli(configured: str | Path | None = None) -> tuple[Path | None, str]:
    """An invalid explicit setting fails closed rather than choosing another CLI."""
    selected = configured if configured is not None else os.environ.get("SOUNDCRAFT_CLI")
    if selected is not None:
        if not str(selected).strip():
            raise ValueError("SOUNDCRAFT_CLI must not be empty")
        return _executable(Path(selected)), "constructor" if configured is not None else "environment"
    found = shutil.which("soundcraft-cli")
    if found:
        return _executable(Path(found)), "PATH"
    # Official Launcher hints are deliberately bounded and do not install/update.
    for directory in _launcher_directories():
        path = directory / "installed.json"
        try:
            # POSIX hints use one nonblocking no-follow descriptor. On a
            # platform without that contract, skip the optional manifest;
            # explicit executable/environment/PATH configuration still works.
            if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                metadata = os.fstat(fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1024 * 1024:
                    continue
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    data = stream.read(1024 * 1024 + 1)
            finally:
                os.close(fd)
            if len(data) > 1024 * 1024:
                continue
            location = json.loads(data)["apps"]["soundcraft"]["path"]
            if not isinstance(location, str) or not Path(location).is_absolute():
                continue
            recorded = Path(location)
            if recorded.name.lower() in {"soundcraft", "soundcraft.exe"}:
                roots = [recorded.parent]
            elif recorded.is_dir():
                roots = [recorded / "bin", recorded]
            else:
                roots = []
            for root in roots:
                for name in ("soundcraft-cli.exe", "soundcraft-cli"):
                    try:
                        return _executable(root / name), "Launcher hint"
                    except (OSError, ValueError):
                        continue
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            continue
    candidates = []
    if os.name == "nt":
        candidates.append(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "SoundCraft/soundcraft-cli.exe")
    elif sys.platform != "darwin":
        candidates.extend((Path("/usr/bin/soundcraft-cli"), Path("/usr/local/bin/soundcraft-cli")))
    for candidate in candidates:
        try:
            return _executable(candidate), "platform hint"
        except (OSError, ValueError):
            continue
    return None, "not found"


def _launcher_directories() -> list[Path]:
    home = Path.home()
    configured = os.environ.get("ARTCRAFT_LAUNCHER_DATA_DIR")
    roots = [Path(configured)] if configured and Path(configured).is_absolute() else []
    if sys.platform == "win32":
        roots.append(Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")) / "ArtCraft Launcher")
    elif sys.platform == "darwin":
        roots.append(home / "Library/Application Support/ArtCraft Launcher")
    else:
        roots.extend(
            [
                Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")) / "artcraft-launcher",
                home / ".var/app/ai.storyteller.artcraft-launcher/data/artcraft-launcher",
            ]
        )
    return list(dict.fromkeys(roots))
