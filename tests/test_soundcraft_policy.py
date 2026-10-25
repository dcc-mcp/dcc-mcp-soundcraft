import io
import json
import math
import struct
import sys
import wave
from pathlib import Path

import pytest

from dcc_mcp_soundcraft import NativeSession, SessionConfig, host, native
from dcc_mcp_soundcraft.audio import inspect_wave
from dcc_mcp_soundcraft.project import parse_project


def wave_bytes(*, channels=2, rate=48000, frames=64):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(struct.pack("<h", 8192) * channels * frames)
    return stream.getvalue()


def session_dict():
    return {
        "format_version": 1,
        "sample_rate": 48000,
        "videos": [],
        "busses": [],
        "midi_originals": {},
        "outputs": [{"name": "Out 1-2", "first_channel": 0, "format": "Stereo"}],
        "sources": [
            {
                "id": 1,
                "name": "tone",
                "path": "Audio Files/tone.wav",
                "channels": 2,
                "frames": 64,
                "sample_rate": 48000,
                "format": "Wav",
                "unsaved": False,
            }
        ],
        "tracks": [
            {
                "kind": "Audio",
                "format": "Stereo",
                "playlists": [{"clips": []}],
                "mixer": {"inserts": [None] * 10, "sends": [None] * 10, "input": "None", "output": "Main"},
            }
        ],
    }


def test_pcm_admission_checks_complete_header_and_reviewed_format():
    assert inspect_wave(wave_bytes())["frames"] == 64
    for data in (b"garbage", wave_bytes()[:-1], wave_bytes() + b"extra", wave_bytes(channels=3), wave_bytes(rate=8000)):
        with pytest.raises(ValueError):
            inspect_wave(data)


def extensible_float_wave(*, valid_bits=32, mask=3, cb_size=22, guid=None):
    subtype = bytes.fromhex("0300000000001000800000aa00389b71") if guid is None else guid
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 2, 48000, 384000, 8, 32, cb_size, valid_bits, mask) + subtype
    # The official writer reserves this JUNK/ds64-sized chunk before fmt.
    chunks = b"JUNK" + struct.pack("<I", 28) + bytes(28)
    chunks += b"fmt " + struct.pack("<I", len(fmt)) + fmt
    chunks += b"data" + struct.pack("<I", 8) + struct.pack("<ff", 0.25, -0.125)
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks


def test_native_writer_extensible_float32_header_keeps_the_same_pcm_profile():
    actual = inspect_wave(extensible_float_wave())
    assert actual == {"format": "float32", "channels": 2, "sample_rate": 48000, "frames": 1, "bits": 32}


@pytest.mark.parametrize(
    "change",
    [
        {"valid_bits": 24},
        {"cb_size": 20},
        {"cb_size": 24},
        {"mask": 5},
        {"guid": bytes.fromhex("0100000000001000800000aa00389b71")},
        {"guid": bytes(16)},
    ],
)
def test_extensible_header_cannot_select_other_sample_formats_or_channel_layouts(change):
    with pytest.raises(ValueError, match="extensible"):
        inspect_wave(extensible_float_wave(**change))


@pytest.mark.parametrize("sample", [math.nan, math.inf, 1.01])
def test_float_pcm_rejects_nonfinite_or_outside_unit_range(sample):
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 192000, 4, 32)
    chunks = b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", 4) + struct.pack("<f", sample)
    with pytest.raises(ValueError, match="finite"):
        inspect_wave(b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks)


def test_native_project_keeps_relative_audio_resources_and_rejects_duplicate_json():
    project, refs = parse_project(json.dumps(session_dict()).encode())
    assert project["sample_rate"] == 48000 and refs == ["Audio Files/tone.wav"]
    with pytest.raises(ValueError, match="duplicate"):
        parse_project(b'{"format_version":1,"format_version":1}')


@pytest.mark.parametrize(
    "path",
    [
        "/tmp/tone.wav",
        "../tone.wav",
        "Audio Files/../tone.wav",
        "Audio Files/sub/tone.wav",
        "Audio Files/tone.mp3",
        "Audio Files/tone:1.wav",
        "https://x/tone.wav",
    ],
)
def test_native_project_rejects_outside_or_unreviewed_media_paths(path):
    project = session_dict()
    project["sources"][0]["path"] = path
    with pytest.raises(ValueError):
        parse_project(json.dumps(project).encode())


@pytest.mark.parametrize(
    "resource", ["instrument", "insert", "send", "automation", "elastic", "video", "hardware", "midi", "unknown"]
)
def test_native_project_rejects_implicit_resource_or_device_activation(resource):
    project = session_dict()
    track = project["tracks"][0]
    if resource == "instrument":
        track["instrument"] = {"plugin": "clap:external"}
    elif resource == "insert":
        track["mixer"]["inserts"][0] = {"plugin": "external", "bypass": True}
    elif resource == "send":
        track["mixer"]["sends"][0] = {"bus": 1}
    elif resource == "automation":
        track["automation"] = [{"plugin": 0}]
    elif resource == "elastic":
        track["elastic"] = "render"
    elif resource == "video":
        project["videos"] = [{"path": "/private/movie"}]
    elif resource == "hardware":
        track["mixer"]["input"] = {"Hardware": "microphone"}
    elif resource == "midi":
        project["midi_originals"] = {"1": {"events": []}}
    else:
        project["plugin_loader"] = "future-field"
    with pytest.raises(ValueError):
        parse_project(json.dumps(project).encode())


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    instance = NativeSession(SessionConfig(cli=sys.executable, workspace=tmp_path))
    monkeypatch.setattr(native, "require_publication_support", lambda: None)
    yield instance
    instance.close()


def test_only_soundcraft_environment_is_considered_and_invalid_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("VECTORCRAFT_CLI", sys.executable)
    monkeypatch.setenv("SOUNDCRAFT_CLI", str(tmp_path / "missing"))
    monkeypatch.setattr(host.shutil, "which", lambda _: sys.executable)
    with pytest.raises(FileNotFoundError):
        host.resolve_cli()
    monkeypatch.setenv("SOUNDCRAFT_CLI", "")
    with pytest.raises(ValueError, match="SOUNDCRAFT_CLI"):
        host.resolve_cli()
    assert host.resolve_cli(sys.executable)[1] == "constructor"


def test_product_launch_is_headless_and_uses_own_fresh_roots(adapter):
    assert adapter.client.config.product == "soundcraft"
    assert list(adapter.client.config.args) == [
        "mcp",
        "--automation-read-root",
        str(adapter.workspace.private),
        "--automation-write-root",
        str(adapter.workspace.private),
    ]
    assert adapter.client.config.cwd == adapter.workspace.private


@pytest.mark.parametrize(
    "tool,args",
    [
        ("execute", {"command": "plugins.scan"}),
        ("batch", {}),
        ("new_session", {"template": "demo"}),
        ("import_audio", {"path": "tone.wav"}),
        ("save_session", {"path": "song.scraft", "replace": True}),
        ("bounce_mix", {"path": "audio.wav", "end": 48000, "normalize": True}),
        ("bounce_mix", {"path": "audio.wav", "end": "1s"}),
        ("bounce_mix", {"path": "audio.wav", "end": 48000, "start": 1}),
    ],
)
def test_unreviewed_tool_or_arguments_never_reach_native_peer(adapter, monkeypatch, tool, args):
    calls = []
    monkeypatch.setattr(adapter.client, "call", lambda *args: calls.append(args))
    with pytest.raises((ValueError, FileNotFoundError)):
        adapter.call(tool, args)
    assert calls == []


def test_native_completed_errors_do_not_publish_or_replay(adapter, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(args)
        return {"isError": True, "content": [{"type": "text", "text": "refused"}]}

    monkeypatch.setattr(adapter.client, "call", fail)
    result = adapter.call("new_session")
    assert result["ok"] is False and result["outcome"] == "native_error" and not result["artifacts"]
    assert len(calls) == 1


def test_inspection_accepts_only_read_only_detail(adapter):
    assert adapter._prepare("inspect_session", {"detail": "full"}) == ({"detail": "full"}, None)
    with pytest.raises(ValueError):
        adapter._prepare("inspect_session", {"path": "/tmp"})


def test_new_output_names_are_reserved_without_overwrite(adapter):
    (adapter.workspace.root / "song.session").mkdir()
    with pytest.raises(FileExistsError):
        adapter._prepare("save_session", {"path": "song.scraft"})
    (adapter.workspace.root / "mix.wav").write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        adapter._prepare("bounce_mix", {"path": "mix.wav", "end": 48000})


def test_staged_import_does_not_allow_other_tracks_or_nonzero_position(adapter):
    adapter.staged["tone.wav"] = adapter.workspace.private / "tone.wav"
    for args in ({"track": "other"}, {"at": {"seconds": 1}}, {"at": True}):
        with pytest.raises(ValueError):
            adapter._prepare("import_audio", {"path": "tone.wav", **args})
    args, output = adapter._prepare("import_audio", {"path": "tone.wav", "at": 0})
    assert Path(args["path"]).parent == adapter.workspace.private and output is None


def test_bounce_duration_uses_current_session_rate_and_import_attempts_are_bounded(adapter, monkeypatch):
    monkeypatch.setattr(adapter.client, "call", lambda *_: {"isError": False})
    adapter.call("new_session", {"sample_rate": 44100})
    with pytest.raises(ValueError, match="bounded"):
        adapter._prepare("bounce_mix", {"path": "too-long.wav", "end": 44100 * 120 + 1})
    adapter.staged["tone.wav"] = adapter.workspace.private / "tone.wav"
    for _ in range(16):
        adapter.call("import_audio", {"path": "tone.wav"})
    with pytest.raises(ValueError, match="16"):
        adapter.call("import_audio", {"path": "tone.wav"})


@pytest.mark.parametrize(
    "content", [{"Midi": {"sequence": {}}}, {"Video": {"source": 1}}, {"Audio": {"source": 9, "offset": 0}}]
)
def test_audio_track_cannot_hide_midi_video_or_missing_source_clips(content):
    project = session_dict()
    project["tracks"][0]["playlists"][0]["clips"] = [{"start": 0, "length": 64, "content": content}]
    with pytest.raises(ValueError):
        parse_project(json.dumps(project).encode())


@pytest.mark.parametrize(
    "output",
    [
        {"name": "wide", "first_channel": 0, "format": "Atmos916"},
        {"name": "other", "first_channel": 7, "format": "Stereo"},
    ],
)
def test_project_cannot_expand_the_bounce_channel_or_hardware_output_profile(output):
    project = session_dict()
    project["outputs"] = [output]
    with pytest.raises(ValueError, match="stereo"):
        parse_project(json.dumps(project).encode())
