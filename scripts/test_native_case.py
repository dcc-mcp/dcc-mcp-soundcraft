"""Independent oracle and failure-evidence regressions; never starts a vendor."""

import io
import json
import struct
import sys
import tarfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import audio_oracle as audio
import fetch_qualification_runtime as fetcher
import native_acceptance as acceptance
import pytest


def float_wave(path, *, change_index=None, nonfinite=False):
    values = [sample / 32768.0 for index in range(audio.FRAMES) for sample in audio.pcm_frame(index)]
    if change_index is not None:
        values[change_index] += 0.001
    if nonfinite:
        values[2000] = float("nan")
    data = b"".join(struct.pack("<f", sample) for sample in values)
    fmt = struct.pack("<HHIIHH", 3, 2, audio.RATE, audio.RATE * 8, 8, 32)
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def test_original_pcm_and_float_bounce_contracts_are_independently_exact(tmp_path):
    original, bounced = tmp_path / "original.wav", tmp_path / "bounced.wav"
    audio.write_original(original)
    float_wave(bounced)
    for path in (original, bounced):
        result = audio.inspect_authored_audio(path)
        assert result["sample_count"] == 96_000
        assert result["maximum_sample_error"] == 0
        assert result["channel_peaks"] == [0.25, 0.125]
    assert audio.inspect_authored_audio(bounced, require_float=True)["encoding"] == 3
    with pytest.raises(ValueError, match="IEEE-float32"):
        audio.inspect_authored_audio(original, require_float=True)


@pytest.mark.parametrize("index", [1024, 50000, 94973])
def test_full_audio_oracle_rejects_even_one_damaged_sample(tmp_path, index):
    path = tmp_path / "damaged.wav"
    float_wave(path, change_index=index)
    with pytest.raises(ValueError, match="sample error"):
        audio.inspect_authored_audio(path, require_float=True)


def test_audio_oracle_rejects_nonfinite_and_truncated_data(tmp_path):
    path = tmp_path / "bad.wav"
    float_wave(path, nonfinite=True)
    with pytest.raises(ValueError, match="nonfinite"):
        audio.decode_wav(path)
    raw = path.read_bytes()
    path.write_bytes(raw[:-1])
    with pytest.raises(ValueError, match="length"):
        audio.decode_wav(path)


def test_audio_oracle_rejects_wrong_rate_even_if_pcm_is_unchanged(tmp_path):
    path = tmp_path / "bad.wav"
    audio.write_original(path)
    raw = bytearray(path.read_bytes())
    struct.pack_into("<I", raw, 24, 44_100)
    struct.pack_into("<I", raw, 28, 44_100 * 4)
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="geometry"):
        audio.inspect_authored_audio(path)


def setup_phase(monkeypatch, tmp_path, returned, *, cleanup_error=False, startup_error=False):
    module = ModuleType("dcc_mcp_soundcraft")

    class Server:
        def __init__(self, **kwargs):
            self.native = SimpleNamespace(state="ready", server_info={"name": "soundcraft"})
            self.instance_id, self.input_receipts = "test-instance", []

        def start(self, **kwargs):
            if startup_error:
                raise RuntimeError("original startup fault")
            return SimpleNamespace(port=None, mcp_url=lambda: "http://unused")

        def stop(self):
            self.native.state = "closed"
            if cleanup_error:
                raise RuntimeError("separate cleanup fault")

    class Client:
        def __init__(self, _url):
            pass

        def request(self, method, _params, **kwargs):
            return {"serverInfo": {"name": "dcc-mcp-soundcraft"}}

        def tools(self):
            return [
                {"name": "soundcraft_core__" + suffix} for suffix in ("native_call", "native_tools", "native_describe")
            ]

        def call_raw(self, name, _arguments):
            if name == "load_skill":
                return {"structuredContent": {"loaded": True}}
            if name.endswith("native_tools"):
                return {"structuredContent": {"tools": [{"name": "inspect_session"}]}}
            return returned

    module.SoundCraftMcpServer = Server
    monkeypatch.setitem(sys.modules, "dcc_mcp_soundcraft", module)
    monkeypatch.setattr(acceptance, "McpClient", Client)
    return SimpleNamespace(output=tmp_path, soundcraft_cli=Path("not-executed")), {"checks": [], "phases": []}


@pytest.mark.parametrize(
    "returned",
    [
        {"isError": True, "content": [{"type": "text", "text": "complete original vendor error"}]},
        {"structuredContent": {"ok": False, "outcome": "completed", "native": {"isError": True}}},
        {"content": [{"type": "text", "text": "invalid JSON host response"}]},
    ],
)
def test_failed_native_phase_keeps_the_actual_raw_host_result(monkeypatch, tmp_path, returned):
    args, report = setup_phase(monkeypatch, tmp_path, returned)
    with pytest.raises((ValueError, json.JSONDecodeError)):
        acceptance.phase(args, "failed", {}, [("inspect_session", {})], report)
    attempt = report["phases"][0]["calls"][0]
    assert attempt["raw"] == returned
    assert attempt["state"] == "failed"
    assert "error" in report["phases"][0]
    assert report["phases"][0]["native_closed"]


def test_native_failure_remains_primary_when_cleanup_also_fails(monkeypatch, tmp_path):
    returned = {"isError": True, "content": [{"type": "text", "text": "native failure"}]}
    args, report = setup_phase(monkeypatch, tmp_path, returned, cleanup_error=True)
    with pytest.raises(ValueError, match="completed error"):
        acceptance.phase(args, "failed", {}, [("inspect_session", {})], report)
    phase = report["phases"][0]
    assert phase["calls"][0]["raw"] == returned
    assert "completed error" in phase["error"]["message"]
    assert phase["cleanup_error"]["message"] == "separate cleanup fault"


def test_startup_failure_stays_visible_before_any_native_call(monkeypatch, tmp_path):
    args, report = setup_phase(monkeypatch, tmp_path, {}, startup_error=True)
    with pytest.raises(RuntimeError, match="original startup fault"):
        acceptance.phase(args, "failed", {}, [("inspect_session", {})], report)
    phase = report["phases"][0]
    assert phase["calls"] == [] and phase["error"]["message"] == "original startup fault"


@pytest.mark.parametrize("prefix", ["", "soundcraft_core__"])
def test_resolve_native_tools_uses_current_instance_projection(prefix):
    suffixes = ("native_call", "native_tools", "native_describe")
    resolved = acceptance.resolve_core_tools([{"name": prefix + suffix} for suffix in suffixes])
    assert resolved == {suffix: prefix + suffix for suffix in suffixes}


@pytest.mark.parametrize("extra", ["native_call", "soundcraft_core__native_call"])
def test_resolve_native_tools_rejects_ambiguous_aliases(extra):
    names = ["native_call", "native_tools", "native_describe", extra]
    with pytest.raises(ValueError, match="unambiguous"):
        acceptance.resolve_core_tools([{"name": name} for name in names])


def test_resolve_native_tools_does_not_route_another_products_suffix():
    names = ["effectcraft_core__native_call", "native_tools", "native_describe"]
    with pytest.raises(ValueError, match="unambiguous"):
        acceptance.resolve_core_tools([{"name": name} for name in names])


def test_protocol_error_retains_the_full_reply(monkeypatch, tmp_path):
    args, report = setup_phase(monkeypatch, tmp_path, {})
    raw = {"jsonrpc": "2.0", "id": 5, "error": {"code": -32603, "data": {"native": "exact error"}}}
    previous = acceptance.McpClient.call_raw

    def protocol_failure(self, name, arguments):
        if name.endswith("native_call"):
            error = RuntimeError("protocol fault")
            error.response = raw
            raise error
        return previous(self, name, arguments)

    monkeypatch.setattr(acceptance.McpClient, "call_raw", protocol_failure)
    with pytest.raises(RuntimeError, match="protocol fault"):
        acceptance.phase(args, "failed", {}, [("inspect_session", {})], report)
    assert report["phases"][0]["calls"][0]["protocol_error"] == raw


def fake_archive(tmp_path, members):
    path = tmp_path / "fake.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, body, kind in members:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            entry.size = len(body) if kind == tarfile.REGTYPE else 0
            if kind == tarfile.SYMTYPE:
                entry.linkname = "outside"
            archive.addfile(entry, io.BytesIO(body) if entry.isfile() else None)
    return path


@pytest.mark.parametrize(
    "members,expected",
    [
        ([("../outside", b"", tarfile.REGTYPE)], "unsafe"),
        ([("some-link", b"", tarfile.SYMTYPE)], "links"),
        ([("a", b"", tarfile.REGTYPE), ("a", b"", tarfile.REGTYPE)], "duplicate"),
        ([("soundcraft-cli", b"not-a-real-program", tarfile.REGTYPE)], "licenses"),
    ],
)
def test_qualification_archive_refuses_paths_links_duplicates_and_missing_notices(tmp_path, members, expected):
    path = fake_archive(tmp_path, members)
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(ValueError, match=expected):
        fetcher.extract_cli(path, output)
    assert list(output.iterdir()) == []


def test_qualification_tag_drift_fails_before_any_download(monkeypatch):
    monkeypatch.setattr(
        fetcher.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout=json.dumps({"object": {"type": "commit", "sha": "0" * 40}}).encode()
        ),
    )
    with pytest.raises(ValueError, match="audited source"):
        fetcher.verify_tag()


def test_qualification_runtime_cannot_start_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(fetcher.platform, "system", lambda: "Windows")
    monkeypatch.setattr(fetcher, "verify_tag", lambda: pytest.fail("no gh call should happen on this platform"))
    output = tmp_path / "not-created"
    with pytest.raises(SystemExit):
        fetcher.main(["--output", str(output)])
    assert not output.exists()
