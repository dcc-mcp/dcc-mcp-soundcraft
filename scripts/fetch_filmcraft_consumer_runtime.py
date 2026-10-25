"""Opt-in Linux CI: gh-only fetch of the already audited FilmCraft v0.12 CLI.

Only the bounded regular CLI member is extracted. Original source license and
NOTICE bytes are checked at the exact official tag's commit; nothing is run here.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import subprocess
import tarfile
import tempfile
from pathlib import Path

from filmcraft_consumer import FILM_CLI_SHA, FILM_SOURCE, FILM_TAG

REPOSITORY = "storytold/filmcraft"
ARCHIVE = "filmcraft-0.12.0-linux-x86_64.tar.gz"
ARCHIVE_BYTES = 69_907_641
ARCHIVE_SHA = "ddff0a2ec0d89e5e9e65644ed724b5b79959600b1602fd4ea6653b5a54bf88fd"
SUMS_BYTES = 2806
SUMS_SHA = "efa0ab714dd055d720f931bb0462747f4f1e80c3cfd94b523c64ae2031b698e5"
MEMBER = "filmcraft-0.12.0-linux-x86_64/bin/filmcraft-cli"
LICENSES = {
    "LICENSE-MIT": "d2d8416f0883694c23b473e26372506e9e11f5f41b55a92b7388dab921d9a207",
    "LICENSE-APACHE": "0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594",
    "NOTICE": "5761787313b9d6c13dd5f03da2e04209ad7bd08eff8920edfd184141d791195c",
}


def gh_json(path):
    raw = subprocess.check_output(["gh", "api", path], timeout=60)
    if len(raw) > 128 * 1024:
        raise ValueError("source provenance response exceeds this case")
    return json.loads(raw)


def source_provenance():
    tag = gh_json(f"repos/{REPOSITORY}/git/ref/tags/{FILM_TAG}")
    if tag.get("object", {}).get("type") != "commit" or tag["object"]["sha"] != FILM_SOURCE:
        raise ValueError("official FilmCraft tag differs from the audited source")
    for name, expected in LICENSES.items():
        document = gh_json(f"repos/{REPOSITORY}/contents/{name}?ref={FILM_SOURCE}")
        if document.get("type") != "file" or document.get("encoding") != "base64":
            raise ValueError("original source license/NOTICE is not a regular file")
        raw = base64.b64decode(document["content"].replace("\n", ""), validate=True)
        if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("audited source license/NOTICE hash differs")


def extract_cli(archive, output):
    with tarfile.open(archive, "r:gz") as bundle:
        matches = [member for member in bundle.getmembers() if member.name == MEMBER]
        if len(matches) != 1 or not matches[0].isfile() or not 0 < matches[0].size <= 64 * 1024 * 1024:
            raise ValueError("one bounded regular pinned FilmCraft CLI member is required")
        with bundle.extractfile(matches[0]) as stream:
            binary = stream.read(matches[0].size + 1)
        if len(binary) != matches[0].size or hashlib.sha256(binary).hexdigest() != FILM_CLI_SHA:
            raise ValueError("official FilmCraft CLI bytes differ; nothing is executed")
    target = output / "filmcraft-cli"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(target, flags, 0o700), "wb") as destination:
        destination.write(binary)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if platform.system() != "Linux" or platform.machine().lower() not in {"x86_64", "amd64"}:
        parser.error("the existing FilmCraft qualification runtime is Linux x86_64 only")
    source_provenance()
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="download-", dir=output) as download:
        subprocess.run(
            [
                "gh",
                "release",
                "download",
                FILM_TAG,
                "--repo",
                REPOSITORY,
                "--pattern",
                ARCHIVE,
                "--pattern",
                "SHA256SUMS.txt",
                "--dir",
                download,
            ],
            check=True,
            timeout=180,
        )
        archive, sums = Path(download) / ARCHIVE, Path(download) / "SHA256SUMS.txt"
        if archive.stat().st_size != ARCHIVE_BYTES or hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA:
            raise ValueError("official FilmCraft archive size/hash differs")
        if sums.stat().st_size != SUMS_BYTES or hashlib.sha256(sums.read_bytes()).hexdigest() != SUMS_SHA:
            raise ValueError("official FilmCraft checksum file differs")
        rows = [line.split(maxsplit=1) for line in sums.read_text().splitlines() if line.strip()]
        matches = [row[0] for row in rows if len(row) == 2 and row[1].lstrip(" *") == ARCHIVE]
        if matches != [ARCHIVE_SHA]:
            raise ValueError("official checksums do not identify the pinned archive unambiguously")
        target = extract_cli(archive, output)
    receipt = {
        "repository": REPOSITORY,
        "tag": FILM_TAG,
        "source_commit": FILM_SOURCE,
        "archive_bytes": ARCHIVE_BYTES,
        "archive_sha256": ARCHIVE_SHA,
        "checksum_file_sha256": SUMS_SHA,
        "cli_member": MEMBER,
        "cli_bytes": target.stat().st_size,
        "cli_sha256": FILM_CLI_SHA,
        "source_license_receipts": LICENSES,
        "license_scope": "MIT OR Apache-2.0 root source; components/fonts/marks/NOTICE retain separate terms",
        "vendor_executed_by_fetcher": False,
    }
    (output / "provenance.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
