"""Opt-in exact SoundCraft WAV -> Core AssetSync -> existing FilmCraft adapter.

This case is deliberately limited to FilmCraft b210's same-process reopen API.
It never calls the upstream CLI directly or claims cross-process restoration.
The source WAV is the retained, already-qualified native SoundCraft bounce.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path

from audio_oracle import FRAMES, MAX_SAMPLE_ERROR, RATE, decode_wav, inspect_authored_audio, pcm_frame

SOUND_HEAD = "d9bb1aeeae4e925e86dbf9752c62c8326eaa98a8"
SOUND_WAV_SHA = "dc860b5c61659e920d84a004ac14d374a7afa728be293c03fa8519917cf3c093"
SOUND_WAV_BYTES = 384116
FILM_REPO = "dcc-mcp/dcc-mcp-filmcraft"
FILM_HEAD = "b2109ba45833438aadea935401e536dc6f74bc0e"
FILM_TAG = "v0.12.0"
FILM_SOURCE = "274c4cf85ba638d4b6f867d97ca3f6478a993c8d"
FILM_CLI_SHA = "05982fe44214f6174ffb54166d100e2362cf90811f2480235f3ecbaa0a3a75c2"
# SoundCraft's own AssetSync floor. The reviewed FilmCraft b210 metadata pins
# dcc-mcp-core<0.21; installing it with its dependencies silently downgrades
# Core below this floor. The consumer fails closed if the effective Core drifts.
CORE_FLOOR = (0, 22, 2)
CORE_CEILING = (0, 23, 0)
FILMCRAFT_DECLARED_CORE_PIN = "dcc-mcp-core<0.21,>=0.20.44"
FILM_PROJECT_SCHEMA = 15
TICKS_PER_SECOND = 254_016_000_000
SEQUENCE_FRAME_RATE = {"num": 24_000, "den": 1001}


def placement_contract():
    """Mirror only the audited integer time conversion, not FilmCraft's renderer.

    Rust Tick::from_units truncates this positive rational; frame_index uses
    Euclidean floor; frame_boundary uses ceiling; snap_nearest chooses the lower
    boundary on ties; make_track_item clamps to at least one frame; AudioOut's
    positive end.to_units_floor uses Euclidean floor. Every intermediate here is
    far inside Rust i128/i64, so no saturating overflow branch is involved.
    """
    num, den = SEQUENCE_FRAME_RATE["num"], SEQUENCE_FRAME_RATE["den"]
    source_ticks = FRAMES * TICKS_PER_SECOND // RATE
    frame_index = source_ticks * num // (TICKS_PER_SECOND * den)

    def boundary(frame):
        numerator = frame * TICKS_PER_SECOND * den
        return numerator // num + int(numerator % num != 0)

    lower, upper = boundary(frame_index), boundary(frame_index + 1)
    nearest = lower if source_ticks - lower <= upper - source_ticks else upper
    one_frame = TICKS_PER_SECOND * den // num
    duration = max(nearest, one_frame)
    export_frames = duration * RATE // TICKS_PER_SECOND
    return {
        "tick_arithmetic": "integer; positive products fit i128 and results fit i64; no float or saturation",
        "source_frames": FRAMES,
        "source_rate": RATE,
        "source_ticks": source_ticks,
        "frame_rate": SEQUENCE_FRAME_RATE,
        "source_containing_frame_index_floor": frame_index,
        "lower_boundary_ticks_ceil": lower,
        "upper_boundary_ticks_ceil": upper,
        "lower_distance_ticks": source_ticks - lower,
        "upper_distance_ticks": upper - source_ticks,
        "snap_tie_policy": "lower boundary",
        "minimum_one_frame_ticks_floor": one_frame,
        "sequence_duration_ticks": duration,
        "sequence_duration_frames": duration * num // (TICKS_PER_SECOND * den),
        "export_sample_frames_floor": export_frames,
        "trailing_silent_padding_frames": export_frames - FRAMES,
    }


TIMING = placement_contract()
SEQUENCE_FRAMES = TIMING["sequence_duration_frames"]
SEQUENCE_TICKS = TIMING["sequence_duration_ticks"]
EXPORT_FRAMES = TIMING["export_sample_frames_floor"]
MAX_ARTIFACT = 32 * 1024 * 1024
CHUNK = 262144
OPERATIONS = frozenset(
    {
        "inspect",
        "create_project",
        "import_media",
        "create_sequence",
        "inspect_sequence",
        "save_project",
        "reopen_project",
        "export_media",
        "list_jobs",
        "read_export",
        "read_artifact",
        "disconnect",
    }
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check(report, condition, message):
    report["checks"].append({"name": message, "ok": bool(condition)})
    require(condition, message)


def failure(exc):
    return {"type": type(exc).__name__, "message": str(exc)[:2000]}


def persist(report, output):
    (output / "filmcraft-consumer-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


@asynccontextmanager
async def recorded_context(manager, report, output, label):
    """Persist a body failure before context exit can replace it with cleanup.

    SDK transport and session contexts remain the resource owners. This helper
    neither retries calls nor suppresses their errors; an original body failure
    stays primary even if one or both owning contexts also fail while closing.
    """
    primary, entered = None, False
    try:
        async with manager as value:
            entered = True
            try:
                yield value
            except BaseException as exc:
                primary = exc
                report.setdefault("primary_error", failure(exc))
                persist(report, output)
                raise
    except BaseException as exc:
        if primary is not None and exc is not primary:
            report.setdefault("cleanup_errors", []).append({"context": label, **failure(exc)})
            persist(report, output)
            raise primary from exc
        if primary is None:
            if entered:
                report.setdefault("cleanup_errors", []).append({"context": label, **failure(exc)})
            else:
                report.setdefault("primary_error", failure(exc))
            persist(report, output)
        raise
    if primary is not None:
        # Even a context that suppresses the body error cannot manufacture a
        # passing consumer qualification or clear an unknown operation outcome.
        raise primary


def parse_version_tuple(raw):
    """Return the numeric release segment of a PEP 440 version without packaging."""
    import re

    match = re.match(r"^(\d+(?:\.\d+)*)", raw.strip())
    require(match is not None, "unrecognised installed Core version: " + raw)
    return tuple(int(part) for part in match.group(1).split("."))


def verify_core_environment(report):
    """Fail closed unless the in-process Core meets the SoundCraft AssetSync floor.

    FilmCraft's reviewed metadata declares dcc-mcp-core<0.21, so a plain
    ``pip install ./filmcraft-consumer-source`` downgrades Core and leaves pip
    reporting an unresolved conflict. The adapter itself only uses Core's
    ToolDispatcher/ToolRegistry, which work at the SoundCraft floor, so the
    consumer is installed without its dependencies and this check is the
    authoritative guard: the same Python process that runs the native case
    must see a compatible Core, and nothing may have silently changed it.
    """
    installed = version("dcc-mcp-core")
    parsed = parse_version_tuple(installed)
    compatible = CORE_FLOOR <= parsed < CORE_CEILING
    # The adapter is only installed in the native job. Its declared pin is
    # informational here; the effective Core check below is authoritative and
    # must work in the unit jobs too, where FilmCraft is intentionally absent.
    filmcraft_requirement = None
    try:
        requirements = distribution("dcc-mcp-filmcraft").requires or ()
    except PackageNotFoundError:
        pass
    else:
        filmcraft_requirement = next((line for line in requirements if line.lower().startswith("dcc-mcp-core")), None)
    report["core_environment"] = {
        "installed_core": installed,
        "required_minimum": ".".join(str(part) for part in CORE_FLOOR),
        "required_below": ".".join(str(part) for part in CORE_CEILING),
        "compatible": compatible,
        "filmcraft_declared_requirement": filmcraft_requirement,
        "filmcraft_declared_core_pin_expected": FILMCRAFT_DECLARED_CORE_PIN,
    }
    check(report, compatible, "effective Core meets the SoundCraft AssetSync dependency floor")
    return installed


def verify_source(source):
    """The consumer uses this existing repository, never an embedded adapter copy."""
    source = source.resolve(strict=True)
    command = ["git", "-C", str(source)]
    head = subprocess.check_output([*command, "rev-parse", "HEAD"], text=True, timeout=20).strip()
    require(head == FILM_HEAD, "FilmCraft adapter source must match the reviewed exact commit")
    dirty = subprocess.check_output([*command, "status", "--porcelain", "--untracked-files=no"], timeout=20)
    require(not dirty.strip(), "FilmCraft adapter tracked source must be unchanged")
    require((source / "python/dcc_mcp_filmcraft/native.py").is_file(), "FilmCraft Python source layout differs")
    return source


def verify_input(path):
    require(not path.is_symlink(), "retained SoundCraft input must not be a symbolic link")
    path = path.resolve(strict=True)
    require(path.is_file(), "retained SoundCraft input must be a regular file")
    require(path.stat().st_size == SOUND_WAV_BYTES and digest(path) == SOUND_WAV_SHA, "retained native WAV differs")
    return inspect_authored_audio(path, require_float=True)


def materialize(source, output, report):
    from dcc_mcp_core import AssetSyncConflictError, FileAssetSyncStore

    store = FileAssetSyncStore(output / "asset-sync-store")
    revision = store.publish(
        source,
        channel_id="soundcraft-filmcraft-consumer",
        asset_id="qualified-original-stereo",
        format="wav",
        mime="audio/wav",
        expected_head_revision=0,
        metadata={"producer": "SoundCraft0.13.1", "purpose": "original PCM consumer acceptance"},
    )
    manifest = revision.to_dict()
    check(report, revision.revision == 1 and revision.digest == "sha256:" + SOUND_WAV_SHA, "exact Core revision one")
    encoded = json.dumps(manifest)
    check(report, str(source) not in encoded and str(output) not in encoded, "path-free Core revision manifest")
    try:
        store.publish(
            source,
            channel_id="soundcraft-filmcraft-consumer",
            asset_id="qualified-original-stereo",
            format="wav",
            mime="audio/wav",
            expected_head_revision=0,
        )
    except AssetSyncConflictError:
        conflict = True
    else:
        conflict = False
    check(
        report, conflict and store.read_head(revision.channel_id, revision.asset_id) == revision, "stale head conflicts"
    )
    destination = output / "consumer-inputs"
    destination.mkdir(mode=0o700)
    path = store.materialize(revision, destination)
    check(report, path.parent == destination and digest(path) == SOUND_WAV_SHA, "exact WAV materialized for FilmCraft")
    report["asset_sync"] = {"manifest": manifest, "conflict_rejected": conflict}
    (output / "asset-sync-revision.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path


def sequence_content(sequence):
    """Persisted sequence facts; editor selection/playhead are transient."""
    return {key: sequence[key] for key in ("id", "settings", "duration", "durationFrames", "video", "audio", "markers")}


def inspect_sequence(sequence, media_item):
    settings = sequence["settings"]
    require(settings["sample_rate"] == RATE and settings["audio_master"] == "Stereo", "48kHz stereo sequence required")
    require(settings["frame_rate"] == SEQUENCE_FRAME_RATE, "pinned default 24000/1001 sequence frame grid")
    require(
        sequence["duration"] == SEQUENCE_TICKS and sequence["durationFrames"] == SEQUENCE_FRAMES,
        "sequence duration must be exactly 24 frames / 1.001 seconds",
    )
    require(
        not [clip for track in sequence["video"] for clip in track["items"]], "audio source must create no video clips"
    )
    clips = [clip for track in sequence["audio"] for clip in track["items"]]
    require(len(clips) == 1, "one imported stereo source must create one audio clip")
    clip = clips[0]
    require(clip["item"] == media_item, "sequence clip must reference the actual imported item")
    require(
        (clip["start"], clip["sourceIn"], clip["duration"], clip["end"], clip["sourceOut"])
        == (0, 0, SEQUENCE_TICKS, SEQUENCE_TICKS, SEQUENCE_TICKS),
        "sample-zero timeline/source alignment with the declared frame-grid padding",
    )
    require(
        clip["speed"] == 1 and clip["reverse"] is False and clip["gainDb"] == 0, "unmodified forward unity-gain clip"
    )
    require(clip["enabled"] is True, "imported audio clip must remain enabled")
    return {
        "item": media_item,
        "clip": clip["clip"],
        "duration_ticks": sequence["duration"],
        "rate": RATE,
        "channels": 2,
        "source_frames": FRAMES,
        "export_frames": EXPORT_FRAMES,
        "trailing_silent_padding_frames": EXPORT_FRAMES - FRAMES,
    }


def inspect_consumed_audio(path):
    """Check original samples plus exactly 48 declared silent frame-grid frames.

    FilmCraft v0.12 snaps a new audio clip to 24 frames at 24000/1001 fps.
    This is a separate consumer timing contract; the SoundCraft oracle is not
    changed, and its original maximum sample error ceiling remains in force.
    """
    info, samples = decode_wav(path)
    require(
        (info["rate"], info["channels"], info["frames"], info["encoding"], info["bits"])
        == (RATE, 2, EXPORT_FRAMES, 1, 16),
        "pinned FilmCraft default PCM16 48kHz stereo output with 48048 frames",
    )
    expected = [sample / 32768.0 for index in range(FRAMES) for sample in pcm_frame(index)]
    expected.extend([0.0] * (2 * (EXPORT_FRAMES - FRAMES)))
    differences = [abs(actual - wanted) for actual, wanted in zip(samples, expected, strict=True)]
    maximum = max(differences)
    require(maximum <= MAX_SAMPLE_ERROR, "consumer samples exceed the unchanged original error ceiling")
    require(all(value == 0 for value in samples[2 * FRAMES :]), "declared frame-grid tail must contain exact silence")
    return dict(
        info,
        original_samples_compared=2 * FRAMES,
        total_samples_compared=len(samples),
        trailing_silent_padding_frames=EXPORT_FRAMES - FRAMES,
        maximum_sample_error=maximum,
        maximum_allowed_sample_error=MAX_SAMPLE_ERROR,
        rms_error=math.sqrt(sum(error * error for error in differences) / len(differences)),
        channel_peaks=[max(abs(value) for value in samples[channel::2]) for channel in range(2)],
        all_samples_compared=True,
    )


def inspect_saved_project(data, media_item):
    require(0 < len(data) <= 16 * 1024 * 1024, "bounded native project required")
    document = json.loads(data)
    require(
        document["format"] == "filmcraft.project" and document["schema_version"] == FILM_PROJECT_SCHEMA,
        "pinned native schema 15 from the actual source migration table",
    )
    items = document["project"]["items"]
    media = [item for item in items.values() if "Media" in item["kind"]]
    sequences = [item for item in items.values() if "Sequence" in item["kind"]]
    require(len(media) == len(sequences) == 1 and media[0]["id"] == media_item, "one native media item and sequence")
    model = media[0]["kind"]["Media"]
    info = model["info"]
    require(info["kind"] == "AudioOnly" and info["video"] is None, "native media must remain audio-only")
    require(
        info["duration"] == TICKS_PER_SECOND and info["file_size"] == SOUND_WAV_BYTES, "native source duration/size"
    )
    require(
        len(info["audio_streams"]) == 1
        and info["audio_streams"][0]["sample_rate"] == RATE
        and info["audio_streams"][0]["channels"] == 2
        and info["audio_streams"][0]["bits_per_sample"] == 32,
        "native source metadata must retain one 48kHz stereo Float32 stream",
    )
    require(model["offline"] is False and model["proxy"] is None, "native source must be online without a proxy")
    path = model["media"]["File"]["path"]
    require(
        isinstance(path, str) and Path(path).name.startswith("media-") and path.endswith(".wav"),
        "owned native WAV path",
    )
    return {"schema_version": FILM_PROJECT_SCHEMA, "media_path": path, "media_info": info, "sequence_count": 1}


def bind_saved_media(saved_project, workspace):
    """Bind persisted media to the unique hash-verified imported owned file.

    The schema-only reader above cannot prove ownership from a basename. This
    case's configured workspace and its actual imported bytes supply that proof
    before reopen/export, and are checked again after the SDK contexts close.
    """
    require(not workspace.is_symlink(), "consumer workspace must not be a symbolic link")
    root = workspace.resolve(strict=True)
    copies = list(root.glob("*/media-*.wav"))
    require(len(copies) == 1, "exactly one owned imported native WAV is required")
    owned = copies[0]
    require(
        not owned.is_symlink() and not owned.parent.is_symlink() and owned.is_file(),
        "owned imported media and session directory must not be links",
    )
    resolved = owned.resolve(strict=True)
    require(resolved.parent.parent == root, "imported media must remain in the configured private workspace")
    require(digest(resolved) == SOUND_WAV_SHA, "owned imported media hash must equal the retained native bounce")
    persisted = Path(saved_project["media_path"])
    require(
        persisted.is_absolute() and not persisted.is_symlink(), "native project must reference an owned absolute file"
    )
    target = persisted.resolve(strict=True)
    require(
        target.parent.parent == root and target == resolved,
        "saved native media path must resolve to the unique hash-verified owned imported WAV",
    )
    return resolved


class FilmClient:
    def __init__(self, client, report, output):
        self.client, self.report, self.output = client, report, output

    async def call(self, operation, arguments=None):
        require(operation in OPERATIONS, "case operation must use the reviewed FilmCraft adapter")
        arguments = arguments or {}
        public_args = dict(arguments)
        if "data" in public_args:
            public_args["data"] = {"encoding": "base64", "decoded_sha256": SOUND_WAV_SHA}
        attempt = {"operation": operation, "arguments": public_args, "state": "started"}
        self.report["calls"].append(attempt)
        persist(self.report, self.output)
        try:
            result = await self.client.call_tool("filmcraft_" + operation, arguments)
            attempt["raw"] = result.model_dump(mode="json", exclude_none=True)
            attempt["state"] = "returned"
            persist(self.report, self.output)
            check(self.report, not result.isError, "adapter MCP " + operation)
            content = result.structuredContent
            require(
                isinstance(content, dict) and content.get("ok") is True, "successful typed adapter envelope required"
            )
            return content["result"]
        except BaseException as exc:
            attempt.update(state="failed", error=failure(exc))
            persist(self.report, self.output)
            raise

    async def artifact(self, metadata, name):
        data, offset = bytearray(), 0
        require(0 < metadata["size"] <= MAX_ARTIFACT, "bounded immutable artifact required")
        while True:
            chunk = await self.call(
                "read_artifact", {"artifact": metadata["artifact"], "offset": offset, "size": CHUNK}
            )
            raw = base64.b64decode(chunk["data"], validate=True)
            require(
                chunk["offset"] == offset and chunk["next_offset"] == offset + len(raw), "exact artifact chunk offsets"
            )
            require(len(raw) <= CHUNK and len(data) + len(raw) <= metadata["size"], "bounded artifact chunks")
            data.extend(raw)
            offset += len(raw)
            if chunk["eof"]:
                break
            require(raw, "artifact read must make progress")
        check(
            self.report,
            len(data) == metadata["size"] and hashlib.sha256(data).hexdigest() == metadata["sha256"],
            "verified immutable artifact " + name,
        )
        path = self.output / name
        with path.open("xb") as stream:
            stream.write(data)
        self.report["artifacts"].append({"name": name, "bytes": len(data), "sha256": digest(path)})
        return path


async def exercise(args, report, source):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    private_home = args.output / "home"
    private_home.mkdir(mode=0o700)
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP"}
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update(
        HOME=str(private_home),
        PYTHONPATH=str(args.filmcraft_source / "python"),
        PYTHONNOUSERSITE="1",
        DCC_MCP_DISABLE_DEFAULT_SKILL_PATHS="1",
        DCC_MCP_DISABLE_FILE_LOGGING="1",
        DCC_MCP_DISABLE_TELEMETRY="1",
        DCC_MCP_LOG_DIR=str(args.output / "logs"),
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "dcc_mcp_filmcraft.cli",
            "serve",
            "--mode",
            "native",
            "--native-cli",
            str(args.filmcraft_cli),
            "--workspace",
            str(args.output / "workspace"),
            "--evidence-dir",
            str(args.output / "native-logs"),
        ],
        env=env,
    )
    with (args.output / "adapter.stderr.log").open("x", encoding="utf-8") as errlog:
        async with recorded_context(stdio_client(params, errlog=errlog), report, args.output, "MCP stdio") as streams:
            reader, writer = streams
            async with recorded_context(ClientSession(reader, writer), report, args.output, "MCP session") as client:
                initialized = await client.initialize()
                report["initialize"] = initialized.model_dump(mode="json")
                check(
                    report,
                    initialized.serverInfo.name == "dcc-mcp-filmcraft",
                    "existing FilmCraft adapter MCP identity",
                )
                tools = (await client.list_tools()).tools
                report["tools"] = [tool.model_dump(mode="json", exclude_none=True) for tool in tools]
                names = [tool.name for tool in tools]
                check(
                    report,
                    len(names) == len(set(names)) == 18 and {"filmcraft_" + name for name in OPERATIONS} <= set(names),
                    "existing 18 native typed tools without generic command access",
                )
                check(
                    report,
                    all(tool.inputSchema.get("additionalProperties") is False for tool in tools),
                    "closed typed schemas",
                )
                api = FilmClient(client, report, args.output)
                initial = await api.call("inspect")
                check(
                    report,
                    initial["capabilities"]["mode"] == "native-headless"
                    and initial["capabilities"]["gui"] is False
                    and initial["capabilities"]["runtime_version"] == "0.12.0",
                    "owned pinned native FilmCraft engine without browser or desktop",
                )
                report["capabilities"] = initial["capabilities"]
                await api.call("create_project", {"name": "SoundCraft original PCM handoff"})
                imported = await api.call(
                    "import_media",
                    {"name": "soundcraft-original.wav", "data": base64.b64encode(source.read_bytes()).decode("ascii")},
                )
                check(
                    report,
                    len(imported.get("items", [])) == 1 and not imported.get("errors"),
                    "one real native imported WAV",
                )
                item = imported["items"][0]
                await api.call("create_sequence", {"name": "SoundCraft stereo sequence", "from_item": item})
                project = await api.call("inspect")
                sequence_id = project["activeSequence"]
                sequence = await api.call("inspect_sequence", {"sequence": sequence_id})
                report["sequence_before_save"] = sequence
                report["source_timeline_contract"] = inspect_sequence(sequence, item)
                saved = await api.call("save_project", {"name": "soundcraft-handoff"})
                project_file = await api.artifact(saved["bytes"], "soundcraft-handoff.fcproj")
                report["saved_native_project"] = inspect_saved_project(project_file.read_bytes(), item)
                bound_media = bind_saved_media(report["saved_native_project"], args.output / "workspace")
                report["saved_media_binding"] = {"resolved_media_path": str(bound_media), "sha256": digest(bound_media)}
                check(report, True, "saved project references the unique hash-verified owned native media")
                await api.call("reopen_project", {"path": saved["path"]})
                reopened = await api.call("inspect_sequence", {"sequence": sequence_id})
                report["sequence_after_same_process_reopen"] = reopened
                check(
                    report,
                    sequence_content(sequence) == sequence_content(reopened),
                    "same-process save/reopen preserves persisted timeline",
                )
                inspect_sequence(reopened, item)
                job = await api.call(
                    "export_media", {"name": "soundcraft-consumed", "sequence": sequence_id, "format": "wav"}
                )
                report["export_job"] = job
                deadline = time.monotonic() + 120
                while True:
                    jobs = await api.call("list_jobs")
                    terminal = next((value for value in jobs if value.get("id") == job["job"]), None)
                    if terminal and terminal.get("finished"):
                        break
                    require(time.monotonic() < deadline, "owned export not terminal; it is never replayed")
                    await asyncio.sleep(0.1)
                report["export_terminal"] = terminal
                check(
                    report,
                    not terminal.get("error")
                    and not (terminal.get("result") or {}).get("error")
                    and not terminal.get("offlineMedia"),
                    "actual native WAV export succeeds without offline media",
                )
                result = await api.call("read_export", {"path": job["path"]})
                rendered = await api.artifact(result, "filmcraft-consumed.wav")
                report["consumer_pcm_oracle"] = inspect_consumed_audio(rendered)
                check(
                    report,
                    report["consumer_pcm_oracle"]["original_samples_compared"] == 2 * FRAMES,
                    "all original 96000 samples independently compared",
                )
                disconnected = await api.call("disconnect")
                check(
                    report,
                    disconnected["filesPreserved"] and disconnected["documentPreserved"],
                    "adapter preserves saved project/media at disconnect",
                )
    report["owned_adapter_context_closed"] = True
    retained = bind_saved_media(report["saved_native_project"], args.output / "workspace")
    check(
        report,
        str(retained) == report["saved_media_binding"]["resolved_media_path"],
        "native project and workspace retain the same hash-bound imported SoundCraft file",
    )
    report["imported_native_audio_oracle"] = inspect_authored_audio(retained, require_float=True)


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--input-wav", type=Path, required=True)
    result.add_argument("--filmcraft-source", type=Path, required=True)
    result.add_argument("--filmcraft-cli", type=Path, required=True)
    result.add_argument("--output", type=Path, required=True)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    require(platform.system() == "Linux", "this opt-in qualification executes on Linux only")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    report = {
        "passed": False,
        "complete_fresh_process_chain_passed": False,
        "qualified_scope": "Core AssetSync -> existing FilmCraft adapter -> same-process save/reopen -> PCM WAV",
        "fresh_process_reopen": {
            "implemented": False,
            "run": False,
            "reason": "FilmCraft b210 only accepts this process's _saved handles",
        },
        "producer_qualified_head": SOUND_HEAD,
        "filmcraft_adapter_repository": FILM_REPO,
        "filmcraft_adapter_head": FILM_HEAD,
        "filmcraft_upstream_tag": FILM_TAG,
        "filmcraft_upstream_source_commit": FILM_SOURCE,
        "filmcraft_cli_sha256": FILM_CLI_SHA,
        "declared_integer_timing_contract": TIMING,
        "checks": [],
        "calls": [],
        "artifacts": [],
        "gui_run": False,
        "browser_run": False,
        "ffmpeg_used": False,
        "input_license": "MIT; original authored acceptance signal, not final promotional audio",
        "versions": {"core": version("dcc-mcp-core"), "mcp": version("mcp")},
    }
    persist(report, args.output)
    try:
        # Authoritative dependency gate: fail before any native call if the
        # environment was silently downgraded by the consumer install step.
        verify_core_environment(report)
        args.filmcraft_source = verify_source(args.filmcraft_source)
        args.filmcraft_cli = args.filmcraft_cli.resolve(strict=True)
        check(report, digest(args.filmcraft_cli) == FILM_CLI_SHA, "pinned official FilmCraft CLI hash before execution")
        report["input_audio_oracle"] = verify_input(args.input_wav)
        path = materialize(args.input_wav, args.output, report)
        asyncio.run(exercise(args, report, path))
        check(
            report, digest(args.input_wav) == SOUND_WAV_SHA, "previously delivered SoundCraft input remains unchanged"
        )
        report["passed"] = True
        return 0
    except BaseException as exc:
        report["error"] = failure(exc)
        return 1
    finally:
        persist(report, args.output)
        print(
            json.dumps(
                {key: report[key] for key in ("passed", "complete_fresh_process_chain_passed", "fresh_process_reopen")}
            )
        )


if __name__ == "__main__":
    raise SystemExit(main())
