"""Fetch one checksum/license-pinned CLI for opt-in Linux CI; never launch it.

The bounded archive-reader pattern is adapted from the MIT VectorCraft adapter
qualification fetcher. This is a local product script, not a runtime manager.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

REPO = "storytold/soundcraft"
TAG = "v0.13.1"
COMMIT = "01b39850ad16e84b45904ba07bd5cec7cf96c4b7"
ARCHIVE = "soundcraft-0.13.1-linux-x86_64.tar.gz"
ARCHIVE_SHA = "09ee6c8845934feef4bbf4c5c0e2f0ffca3fc91126fd7a6a4061b1f83907456d"
ARCHIVE_BYTES = 17_786_593
SUMS_SHA = "e8d4971c491ee147de7a071577a366dc68c0f4d004617222182ddee33b72a117"
CLI_SHA = "fb6d520fba71ea1030d3e6f3c1100db6a0cd54ef52c90118b365a0fb72db8f68"
CLI_BYTES = 8_435_568
LICENSES = {
    "LICENSE-MIT": "6aff3a3f0d8eb4c2d4fca151a00cdf26d8ff3020889402a453381a12dba3381e",
    "LICENSE-APACHE": "0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594",
    "NOTICE": "977949446409bf907b265d765f024d3194c09251c2a65a4ca418cf5cb2dc84c0",
}
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_CLI = 16 * 1024 * 1024


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def extract_cli(archive, output):
    """Only one regular CLI and the audited notices are read from the archive."""
    with tarfile.open(archive, "r:gz") as source:
        members = source.getmembers()
        if not 0 < len(members) <= 256:
            raise ValueError("unexpected archive member count")
        seen, matches, notices = set(), [], {}
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or "\\" in member.name or member.name in seen:
                raise ValueError("unsafe or duplicate archive member")
            seen.add(member.name)
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                raise ValueError("links/special members are outside the pinned release profile")
            if path.name == "soundcraft-cli":
                matches.append(member)
            if path.name in LICENSES:
                if path.name in notices or not member.isfile() or member.size > 65536:
                    raise ValueError("unexpected license member")
                stream = source.extractfile(member)
                if stream is None:
                    raise ValueError("license member cannot be read")
                with stream:
                    raw = stream.read(65537)
                if hashlib.sha256(raw).hexdigest() != LICENSES[path.name]:
                    raise ValueError("release license/NOTICE differs from the audited source")
                notices[path.name] = LICENSES[path.name]
        if notices != LICENSES:
            raise ValueError("all audited root licenses and NOTICE must accompany this release")
        if len(matches) != 1 or not matches[0].isfile() or not 0 < matches[0].size <= MAX_CLI:
            raise ValueError("one bounded regular CLI member is required")
        member = matches[0]
        if member.size != CLI_BYTES:
            raise ValueError("pinned CLI length differs")
        stream = source.extractfile(member)
        if stream is None:
            raise ValueError("CLI member could not be read")
        target = output / "soundcraft-cli"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with stream, os.fdopen(os.open(target, flags, 0o700), "wb") as destination:
            shutil.copyfileobj(stream, destination, length=1024 * 1024)
        if target.stat().st_size != CLI_BYTES or digest(target) != CLI_SHA:
            raise ValueError("CLI hash/size mismatch; nothing will execute")
        return target, member.name


def verify_tag():
    response = subprocess.run(
        ["gh", "api", f"repos/{REPO}/git/ref/tags/{TAG}"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    ref = json.loads(response.stdout)
    if ref.get("object", {}).get("type") != "commit" or ref["object"]["sha"] != COMMIT:
        raise ValueError("official qualification tag no longer identifies the audited source")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("runtime/soundcraft-qualification"))
    args = parser.parse_args(argv)
    if platform.system() != "Linux" or platform.machine().lower() not in {"x86_64", "amd64"}:
        parser.error("this qualification runtime is Linux x86_64 only")
    verify_tag()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="official-download-", dir=output) as download:
        subprocess.run(
            [
                "gh",
                "release",
                "download",
                TAG,
                "--repo",
                REPO,
                "--pattern",
                ARCHIVE,
                "--pattern",
                "SHA256SUMS.txt",
                "--dir",
                download,
            ],
            check=True,
            timeout=120,
        )
        archive, sums = Path(download) / ARCHIVE, Path(download) / "SHA256SUMS.txt"
        if archive.stat().st_size != ARCHIVE_BYTES or archive.stat().st_size > MAX_ARCHIVE:
            raise ValueError("official archive length differs")
        if not 0 < sums.stat().st_size <= 65536 or digest(archive) != ARCHIVE_SHA or digest(sums) != SUMS_SHA:
            raise ValueError("official archive/checksum file hashes differ; nothing will execute")
        rows = [line.split(maxsplit=1) for line in sums.read_text(encoding="utf-8").splitlines() if line.strip()]
        matches = [row[0] for row in rows if len(row) == 2 and row[1].lstrip(" *") == ARCHIVE]
        if matches != [ARCHIVE_SHA]:
            raise ValueError("pinned archive checksum is missing or ambiguous in official sums")
        cli, member = extract_cli(archive, output)
        receipt = {
            "repository": REPO,
            "tag": TAG,
            "source_commit": COMMIT,
            "archive": ARCHIVE,
            "archive_bytes": ARCHIVE_BYTES,
            "archive_sha256": ARCHIVE_SHA,
            "checksum_file_sha256": SUMS_SHA,
            "cli_member": member,
            "cli_bytes": cli.stat().st_size,
            "cli_sha256": digest(cli),
            "license_receipts": LICENSES,
            "license": "MIT OR Apache-2.0 root code only; NOTICE/fonts/marks retain separate terms",
            "editor_installed_or_launched": False,
        }
        (output / "provenance.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
