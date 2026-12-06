"""Bounded consumer case regressions. No FilmCraft/vendor process is executed."""

import asyncio
import base64
import copy
import hashlib
import io
import json
import struct
import tarfile
from contextlib import asynccontextmanager
from types import SimpleNamespace

import fetch_filmcraft_consumer_runtime as fetcher
import filmcraft_consumer as consumer
import pytest


def sequence():
    return {
        "id": 2,
        "settings": {
            "sample_rate": 48000,
            "audio_master": "Stereo",
            "frame_rate": consumer.SEQUENCE_FRAME_RATE,
        },
        "duration": consumer.SEQUENCE_TICKS,
        "durationFrames": 24,
        "markers": [],
        "video": [{"items": []}],
        "audio": [
            {
                "items": [
                    {
                        "clip": 8,
                        "item": 1,
                        "start": 0,
                        "sourceIn": 0,
                        "duration": consumer.SEQUENCE_TICKS,
                        "end": consumer.SEQUENCE_TICKS,
                        "sourceOut": consumer.SEQUENCE_TICKS,
                        "speed": 1.0,
                        "reverse": False,
                        "gainDb": 0.0,
                        "enabled": True,
                    }
                ]
            }
        ],
    }


def project():
    return {
        "format": "filmcraft.project",
        "schema_version": 15,
        "project": {
            "items": {
                "1": {
                    "id": 1,
                    "kind": {
                        "Media": {
                            "info": {
                                "kind": "AudioOnly",
                                "video": None,
                                "duration": consumer.TICKS_PER_SECOND,
                                "file_size": consumer.SOUND_WAV_BYTES,
                                "audio_streams": [{"sample_rate": 48000, "channels": 2, "bits_per_sample": 32}],
                            },
                            "media": {"File": {"path": "/private-owned/media-123.wav"}},
                            "offline": False,
                            "proxy": None,
                        }
                    },
                },
                "2": {"id": 2, "kind": {"Sequence": {}}},
            }
        },
    }


def test_sequence_tracks_timing_and_channels_are_read_back():
    value = sequence()
    assert consumer.inspect_sequence(value, 1) == {
        "item": 1,
        "clip": 8,
        "duration_ticks": consumer.SEQUENCE_TICKS,
        "rate": 48000,
        "channels": 2,
        "source_frames": 48000,
        "export_frames": 48048,
        "trailing_silent_padding_frames": 48,
    }
    alternate = copy.deepcopy(value)
    alternate["playhead"], alternate["selection"] = 100, [8]
    assert consumer.sequence_content(value) == consumer.sequence_content(alternate)


def test_predeclared_padding_follows_actual_integer_floor_ceil_and_nearest_policy():
    value = consumer.placement_contract()
    assert value["source_containing_frame_index_floor"] == 23
    assert value["source_ticks"] == 254_016_000_000
    assert value["upper_boundary_ticks_ceil"] == 254_270_016_000
    assert value["upper_distance_ticks"] < value["lower_distance_ticks"]
    assert value["sequence_duration_ticks"] == value["upper_boundary_ticks_ceil"]
    assert value["sequence_duration_frames"] == 24
    assert value["export_sample_frames_floor"] == 48048 and value["trailing_silent_padding_frames"] == 48


@pytest.mark.parametrize(
    "field,value",
    [
        ("start", 1),
        ("sourceIn", 1),
        ("duration", 1),
        ("item", 3),
        ("reverse", True),
        ("gainDb", -6),
        ("enabled", False),
    ],
)
def test_sequence_rejects_native_timing_gain_item_or_state_drift(field, value):
    model = sequence()
    model["audio"][0]["items"][0][field] = value
    with pytest.raises(ValueError):
        consumer.inspect_sequence(model, 1)


@pytest.mark.parametrize("mutation", ["video", "duplicate_audio", "mono", "wrong_rate", "wrong_duration"])
def test_sequence_rejects_extra_content_or_wrong_geometry(mutation):
    model = sequence()
    if mutation == "video":
        model["video"][0]["items"] = [{}]
    elif mutation == "duplicate_audio":
        model["audio"].append(copy.deepcopy(model["audio"][0]))
    elif mutation == "mono":
        model["settings"]["audio_master"] = "Mono"
    elif mutation == "wrong_rate":
        model["settings"]["sample_rate"] = 44100
    else:
        model["duration"] -= 1
    with pytest.raises(ValueError):
        consumer.inspect_sequence(model, 1)


def test_saved_project_reads_actual_native_audio_metadata():
    data = json.dumps(project()).encode()
    result = consumer.inspect_saved_project(data, 1)
    assert result["schema_version"] == 15 and result["sequence_count"] == 1
    assert result["media_info"]["audio_streams"][0]["channels"] == 2


def owned_media_fixture(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    directory = workspace / "owned-session"
    directory.mkdir(parents=True)
    media = directory / "media-owned.wav"
    media.write_bytes(b"inert unit bytes for path ownership; no vendor runs")
    monkeypatch.setattr(consumer, "SOUND_WAV_SHA", consumer.digest(media))
    return workspace, media


def test_saved_project_media_binds_to_actual_unique_hash_verified_owned_file(monkeypatch, tmp_path):
    workspace, media = owned_media_fixture(monkeypatch, tmp_path)
    assert consumer.bind_saved_media({"media_path": str(media)}, workspace) == media.resolve()


@pytest.mark.parametrize("exists", [False, True])
def test_saved_project_rejects_foreign_media_path_even_when_name_and_hash_match(monkeypatch, tmp_path, exists):
    workspace, media = owned_media_fixture(monkeypatch, tmp_path)
    foreign = tmp_path / "not-the-native-workspace" / "media-foreign.wav"
    if exists:
        foreign.parent.mkdir()
        foreign.write_bytes(media.read_bytes())
    data = project()
    data["project"]["items"]["1"]["kind"]["Media"]["media"]["File"]["path"] = str(foreign)
    parsed = consumer.inspect_saved_project(json.dumps(data).encode(), 1)
    with pytest.raises((ValueError, FileNotFoundError)):
        consumer.bind_saved_media(parsed, workspace)


@pytest.mark.parametrize("mutation", ["changed_hash", "ambiguous_copy", "relative_path"])
def test_saved_project_binding_rejects_changed_or_ambiguous_owned_copy(monkeypatch, tmp_path, mutation):
    workspace, media = owned_media_fixture(monkeypatch, tmp_path)
    path = str(media)
    if mutation == "changed_hash":
        media.write_bytes(b"changed owned bytes")
    elif mutation == "ambiguous_copy":
        media.with_name("media-second.wav").write_bytes(media.read_bytes())
    else:
        path = media.name
    with pytest.raises(ValueError):
        consumer.bind_saved_media({"media_path": path}, workspace)


def test_original_oracle_error_stays_primary_when_both_sdk_contexts_fail_cleanup(tmp_path):
    @asynccontextmanager
    async def context(label):
        try:
            yield None
        finally:
            raise RuntimeError(label + " cleanup failed")

    report = {}

    async def exercise():
        async with consumer.recorded_context(context("stdio"), report, tmp_path, "stdio"):
            async with consumer.recorded_context(context("session"), report, tmp_path, "session"):
                model = sequence()
                model["duration"] = 1
                consumer.inspect_sequence(model, 1)

    with pytest.raises(ValueError, match="sequence duration must be exactly"):
        asyncio.run(exercise())
    persisted = json.loads((tmp_path / "filmcraft-consumer-report.json").read_text())
    assert "sequence duration must be exactly" in persisted["primary_error"]["message"]
    assert [error["context"] for error in persisted["cleanup_errors"]] == ["session", "stdio"]
    assert persisted["cleanup_errors"][0]["message"] == "session cleanup failed"
    assert persisted["cleanup_errors"][1]["message"] == "stdio cleanup failed"


def test_sdk_cleanup_failure_without_body_failure_still_fails_qualification(tmp_path):
    @asynccontextmanager
    async def context():
        yield None
        raise RuntimeError("actual cleanup failure")

    report = {}

    async def exercise():
        async with consumer.recorded_context(context(), report, tmp_path, "stdio"):
            pass

    with pytest.raises(RuntimeError, match="actual cleanup failure"):
        asyncio.run(exercise())
    assert report["cleanup_errors"] == [
        {"context": "stdio", "type": "RuntimeError", "message": "actual cleanup failure"}
    ]


def test_sdk_context_cannot_suppress_a_primary_oracle_error(tmp_path):
    @asynccontextmanager
    async def context():
        try:
            yield None
        except ValueError:
            pass

    report = {}

    async def exercise():
        async with consumer.recorded_context(context(), report, tmp_path, "stdio"):
            raise ValueError("must remain a failed oracle")

    with pytest.raises(ValueError, match="must remain a failed oracle"):
        asyncio.run(exercise())
    assert report["primary_error"]["message"] == "must remain a failed oracle"


def write_consumer_pcm(path, *, mutation=None):
    values = [sample for index in range(consumer.FRAMES) for sample in consumer.pcm_frame(index)]
    values.extend([0] * (2 * (consumer.EXPORT_FRAMES - consumer.FRAMES)))
    if mutation == "sample":
        values[50000] += 1
    elif mutation == "tail":
        values[-1] = 1
    elif mutation == "swapped":
        values = [value for index in range(0, len(values), 2) for value in (values[index + 1], values[index])]
    elif mutation == "short":
        values = values[:-96]
    payload = b"".join(struct.pack("<h", value) for value in values)
    fmt = struct.pack("<HHIIHH", 1, 2, 48000, 48000 * 4, 4, 16)
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(payload)) + payload
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def test_consumer_pcm_oracle_compares_original_and_predeclared_frame_grid_silence(tmp_path):
    path = tmp_path / "expected.wav"
    write_consumer_pcm(path)
    result = consumer.inspect_consumed_audio(path)
    assert result["original_samples_compared"] == 96000
    assert result["total_samples_compared"] == 96096
    assert result["trailing_silent_padding_frames"] == 48
    assert result["maximum_sample_error"] == result["rms_error"] == 0
    assert result["maximum_allowed_sample_error"] == 1e-6
    assert result["channel_peaks"] == [0.25, 0.125]


@pytest.mark.parametrize("mutation", ["sample", "tail", "swapped", "short"])
def test_consumer_pcm_oracle_rejects_corruption_extra_tail_channel_swap_or_missing_padding(tmp_path, mutation):
    path = tmp_path / "bad.wav"
    write_consumer_pcm(path, mutation=mutation)
    with pytest.raises(ValueError):
        consumer.inspect_consumed_audio(path)


@pytest.mark.parametrize("mutation", ["version", "rate", "channels", "offline", "proxy", "size", "item", "video"])
def test_saved_project_rejects_missing_wrong_or_offline_native_audio(mutation):
    model = project()
    media = model["project"]["items"]["1"]["kind"]["Media"]
    if mutation == "version":
        model["schema_version"] = 16
    elif mutation in {"rate", "channels"}:
        key = "sample_rate" if mutation == "rate" else "channels"
        media["info"]["audio_streams"][0][key] = 44100 if mutation == "rate" else 1
    elif mutation == "offline":
        media["offline"] = True
    elif mutation == "proxy":
        media["proxy"] = {"File": {"path": "/outside/proxy.wav"}}
    elif mutation == "size":
        media["info"]["file_size"] -= 1
    elif mutation == "item":
        model["project"]["items"]["1"]["id"] = 10
    else:
        media["info"]["video"] = {"width": 10}
    with pytest.raises(ValueError):
        consumer.inspect_saved_project(json.dumps(model).encode(), 1)


def test_source_requires_exact_reviewed_adapter_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(consumer.subprocess, "check_output", lambda *args, **kwargs: "wrong-head")
    with pytest.raises(ValueError, match="exact commit"):
        consumer.verify_source(tmp_path)


def test_source_rejects_tracked_modifications(monkeypatch, tmp_path):
    def output(command, **kwargs):
        return consumer.FILM_HEAD + "\n" if "rev-parse" in command else b" M python/dcc_mcp_filmcraft/native.py\n"

    monkeypatch.setattr(consumer.subprocess, "check_output", output)
    with pytest.raises(ValueError, match="unchanged"):
        consumer.verify_source(tmp_path)


def test_input_fails_on_the_previous_native_bounce_hash_not_just_waveform(tmp_path):
    path = tmp_path / "different-container.wav"
    path.write_bytes(b"x" * consumer.SOUND_WAV_BYTES)
    with pytest.raises(ValueError, match="differs"):
        consumer.verify_input(path)


def test_failed_mcp_result_retains_raw_reply_before_assertion(tmp_path):
    raw = {"isError": True, "content": [{"type": "text", "text": "actual native failure"}]}

    class Response:
        isError = True

        def model_dump(self, **kwargs):
            return raw

    class Client:
        async def call_tool(self, name, arguments):
            assert name == "filmcraft_inspect"
            return Response()

    report = {"calls": [], "checks": []}
    api = consumer.FilmClient(Client(), report, tmp_path)
    with pytest.raises(ValueError):
        asyncio.run(api.call("inspect"))
    assert report["calls"][0]["raw"] == raw and report["calls"][0]["state"] == "failed"
    assert json.loads((tmp_path / "filmcraft-consumer-report.json").read_text())["calls"][0]["raw"] == raw


def test_case_never_dispatches_arbitrary_upstream_tool(tmp_path):
    report = {"calls": [], "checks": []}
    api = consumer.FilmClient(SimpleNamespace(), report, tmp_path)
    with pytest.raises(ValueError, match="reviewed"):
        asyncio.run(api.call("command_run", {"id": "file.open"}))
    assert report["calls"] == []


@pytest.mark.parametrize("bad", ["offset", "hash", "eof"])
def test_immutable_artifact_rejects_bad_chunk_contract(tmp_path, bad):
    raw = b"owned-original"
    metadata = {"artifact": "a" * 64, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    chunk = {"data": base64.b64encode(raw).decode(), "offset": 0, "next_offset": len(raw), "eof": True}
    if bad == "offset":
        chunk["next_offset"] += 1
    elif bad == "hash":
        metadata["sha256"] = "b" * 64
    else:
        chunk["eof"] = False

    class API(consumer.FilmClient):
        count = 0

        async def call(self, operation, arguments=None):
            self.count += 1
            require_once = self.count == 1
            if not require_once:
                return {"data": "", "offset": len(raw), "next_offset": len(raw), "eof": False}
            return chunk

    api = API(None, {"calls": [], "checks": [], "artifacts": []}, tmp_path)
    with pytest.raises(ValueError):
        asyncio.run(api.artifact(metadata, "output.wav"))
    assert not (tmp_path / "output.wav").exists()


def test_materialization_uses_actual_core_revision_conflict_and_exact_input(monkeypatch, tmp_path):
    source = tmp_path / "authored.wav"
    source.write_bytes(b"exact owned media bytes")
    monkeypatch.setattr(consumer, "SOUND_WAV_SHA", consumer.digest(source))
    output = tmp_path / "case"
    output.mkdir()
    report = {"checks": []}
    destination = consumer.materialize(source, output, report)
    assert destination.read_bytes() == source.read_bytes()
    assert all(row["ok"] for row in report["checks"])
    assert report["asset_sync"]["conflict_rejected"]
    assert str(tmp_path) not in json.dumps(report["asset_sync"]["manifest"])


def test_native_launch_never_uses_browser_or_inherits_credentials(monkeypatch, tmp_path):
    from mcp.client import stdio

    captured = {}

    @asynccontextmanager
    async def intercept(parameters, **kwargs):
        captured["parameters"] = parameters
        raise RuntimeError("deliberate non-vendor launch intercept")
        yield

    monkeypatch.setattr(stdio, "stdio_client", intercept)
    monkeypatch.setenv("GH_TOKEN", "test-not-a-token")
    monkeypatch.setenv("PYPI_TOKEN", "test-not-a-token")
    args = SimpleNamespace(output=tmp_path, filmcraft_source=tmp_path / "film", filmcraft_cli=tmp_path / "never-run")
    with pytest.raises(RuntimeError, match="intercept"):
        asyncio.run(consumer.exercise(args, {}, tmp_path / "not-opened.wav"))
    parameters = captured["parameters"]
    index = parameters.args.index("--mode")
    assert parameters.args[index + 1] == "native"
    assert not {"--headless", "--chromium", "--runtime-zip"}.intersection(parameters.args)
    assert parameters.env["PYTHONPATH"] == str(args.filmcraft_source / "python")
    assert not {"GH_TOKEN", "PYPI_TOKEN"}.intersection(parameters.env)


def test_fetcher_verifies_actual_tag_before_any_vendor_download(monkeypatch):
    monkeypatch.setattr(fetcher, "gh_json", lambda path: {"object": {"type": "commit", "sha": "other"}})
    with pytest.raises(ValueError, match="tag differs"):
        fetcher.source_provenance()


def test_fetcher_checks_original_source_license_bytes_not_a_relabelled_file(monkeypatch):
    def document(path):
        if "git/ref" in path:
            return {"object": {"type": "commit", "sha": consumer.FILM_SOURCE}}
        return {"type": "file", "encoding": "base64", "content": base64.b64encode(b"wrong license").decode()}

    monkeypatch.setattr(fetcher, "gh_json", document)
    with pytest.raises(ValueError, match="license/NOTICE hash"):
        fetcher.source_provenance()


@pytest.mark.parametrize("kind", ["symlink", "duplicate", "wrong_hash", "existing"])
def test_fetcher_extracts_only_one_pinned_regular_cli_without_overwrite(monkeypatch, tmp_path, kind):
    data = b"inert unit fixture; never executable"
    archive = tmp_path / "fake.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for _ in range(2 if kind == "duplicate" else 1):
            info = tarfile.TarInfo(fetcher.MEMBER)
            if kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, "outside"
                bundle.addfile(info)
            else:
                info.size = len(data)
                bundle.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(fetcher, "FILM_CLI_SHA", "0" * 64 if kind == "wrong_hash" else hashlib.sha256(data).hexdigest())
    target = tmp_path / "filmcraft-cli"
    if kind == "existing":
        target.write_bytes(b"must remain unchanged")
    with pytest.raises((ValueError, FileExistsError)):
        fetcher.extract_cli(archive, tmp_path)
    if kind == "existing":
        assert target.read_bytes() == b"must remain unchanged"
    else:
        assert not target.exists()


@pytest.mark.parametrize("installed", ["0.22.2", "0.22.5", "0.22.2.post1"])
def test_core_environment_accepts_the_soundcraft_asset_sync_floor(monkeypatch, tmp_path, installed):
    monkeypatch.setattr(consumer, "version", lambda name: installed)
    report = {"checks": []}
    assert consumer.verify_core_environment(report) == installed
    assert all(row["ok"] for row in report["checks"])
    assert report["core_environment"]["compatible"] is True
    assert report["core_environment"]["installed_core"] == installed


@pytest.mark.parametrize("installed", ["0.20.55", "0.20.44", "0.21.0", "0.23.0", "1.0.0"])
def test_core_environment_rejects_the_filmcraft_downgrade_or_a_new_major(monkeypatch, tmp_path, installed):
    monkeypatch.setattr(consumer, "version", lambda name: installed)
    report = {"checks": []}
    with pytest.raises(ValueError, match="dependency floor"):
        consumer.verify_core_environment(report)
    assert report["core_environment"]["compatible"] is False
    assert any("dependency floor" in row["name"] and not row["ok"] for row in report["checks"])


def test_core_environment_records_the_stale_filmcraft_declared_pin(monkeypatch):
    monkeypatch.setattr(consumer, "version", lambda name: "0.22.2")
    monkeypatch.setattr(
        consumer,
        "distribution",
        lambda name: SimpleNamespace(requires=["dcc-mcp-core<0.21,>=0.20.44", "mcp>=1.30,<2"]),
    )
    report = {"checks": []}
    consumer.verify_core_environment(report)
    env = report["core_environment"]
    assert env["filmcraft_declared_requirement"] == "dcc-mcp-core<0.21,>=0.20.44"
    assert env["filmcraft_declared_core_pin_expected"] == consumer.FILMCRAFT_DECLARED_CORE_PIN
    assert "0.20.55" not in env["installed_core"]


@pytest.mark.parametrize("installed", ["not-a-version", ""])
def test_core_environment_rejects_an_unparseable_version(monkeypatch, installed):
    monkeypatch.setattr(consumer, "version", lambda name: installed)
    with pytest.raises(ValueError, match="unrecognised installed Core version"):
        consumer.verify_core_environment({"checks": []})


def test_core_environment_gate_does_not_require_filmcraft_to_be_installed(monkeypatch):
    """Unit jobs run without the adapter; the effective Core check must still work."""
    from importlib.metadata import PackageNotFoundError

    def absent(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(consumer, "version", lambda name: "0.22.2")
    monkeypatch.setattr(consumer, "distribution", absent)
    report = {"checks": []}
    assert consumer.verify_core_environment(report) == "0.22.2"
    assert report["core_environment"]["compatible"] is True
    assert report["core_environment"]["filmcraft_declared_requirement"] is None
    assert all(row["ok"] for row in report["checks"])
