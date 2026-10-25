import json
import os
import sys
from pathlib import Path

import pytest
from test_soundcraft_policy import session_dict, wave_bytes

from dcc_mcp_soundcraft import NativeSession, SessionConfig, host, native
from dcc_mcp_soundcraft.bundle import publish_bundle, read_bundle

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires actual POSIX no-follow descriptor operations")


def make_bundle(root):
    root.mkdir()
    (root / "Audio Files").mkdir()
    (root / "Audio Files/tone.wav").write_bytes(wave_bytes())
    project = root / "song.scraft"
    project.write_text(json.dumps(session_dict()))
    return project


def test_bundle_roundtrip_snapshots_media_and_never_overwrites(tmp_path):
    source = make_bundle(tmp_path / "source")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    session = NativeSession(SessionConfig(cli=sys.executable, workspace=workspace))
    try:
        session.stage_input(source, "staged.scraft")
        files, _ = read_bundle(session.staged["staged.scraft"])
        assert set(files) == {"staged.scraft", "Audio Files/tone.wav"}
        published = publish_bundle(session.staged["staged.scraft"], workspace, "copy.session")
        copied = Path(published["bundle_dir"]) / "staged.scraft"
        assert read_bundle(copied)[0] == files
        with pytest.raises(FileExistsError):
            publish_bundle(session.staged["staged.scraft"], workspace, "copy.session")
    finally:
        session.close()


@pytest.mark.parametrize("link", ["directory", "file", "fifo"])
def test_bundle_refuses_media_directory_file_links_and_fifo(tmp_path, link):
    project = make_bundle(tmp_path / "source")
    audio = project.parent / "Audio Files/tone.wav"
    if link == "directory":
        audio.unlink()
        audio.parent.rmdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "tone.wav").write_bytes(wave_bytes())
        audio.parent.symlink_to(outside, target_is_directory=True)
    else:
        audio.unlink()
        if link == "file":
            outside = tmp_path / "outside.wav"
            outside.write_bytes(wave_bytes())
            audio.symlink_to(outside)
        else:
            os.mkfifo(audio)
    with pytest.raises((OSError, ValueError)):
        read_bundle(project)


def test_bundle_rejects_source_metadata_drift(tmp_path):
    project = make_bundle(tmp_path / "source")
    data = session_dict()
    data["sources"][0]["frames"] = 128
    project.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="header"):
        read_bundle(project)


def test_launcher_fifo_and_final_symlink_are_nonblocking_ignored_hints(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_launcher_directories", lambda: [tmp_path])
    monkeypatch.setattr(host.shutil, "which", lambda _: None)
    monkeypatch.delenv("SOUNDCRAFT_CLI", raising=False)
    path = tmp_path / "installed.json"
    os.mkfifo(path)
    assert host.resolve_cli() == (None, "not found")
    path.unlink()
    outside = tmp_path / "elsewhere.json"
    outside.write_text('{"apps":{}}')
    path.symlink_to(outside)
    assert host.resolve_cli() == (None, "not found")


def test_publication_failure_revokes_session_without_replay(tmp_path, monkeypatch):
    instance = NativeSession(SessionConfig(cli=sys.executable, workspace=tmp_path))
    calls = []
    try:
        monkeypatch.setattr(instance.client, "call", lambda *args: calls.append(args) or {"isError": False})

        def fail(*_):
            raise ValueError("broken native project")

        monkeypatch.setattr(native, "publish_bundle", fail)
        with pytest.raises(native.NativeOutcomeUnknown, match="publication"):
            instance.call("save_session", {"path": "failed.scraft"})
        assert instance.state == "indeterminate" and len(calls) == 1
    finally:
        instance.close()
