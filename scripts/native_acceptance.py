"""Opt-in genuine Core MCP -> SoundCraft save/fresh reopen -> audio/AssetSync.

The HTTP request shape follows the MIT PdfCraft acceptance helper. All runtime
ownership, validation and artifacts here belong to this independent product.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import tempfile
import urllib.request
from importlib.metadata import version
from pathlib import Path

from audio_oracle import FRAMES, RATE, inspect_authored_audio, write_original
from fetch_qualification_runtime import CLI_BYTES, CLI_SHA, COMMIT, LICENSES, REPO, TAG


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check(report, condition, message):
    report["checks"].append({"name": message, "ok": bool(condition)})
    require(condition, message)


def exception_receipt(exc):
    return {"type": type(exc).__name__, "message": str(exc)[:2000]}


class McpClient:
    def __init__(self, url):
        self.url, self.counter, self.session_id = url, 0, None

    def request(self, method, params, *, notification=False):
        self.counter += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.counter
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=headers)
        with urllib.request.urlopen(request, timeout=90) as response:
            self.session_id = response.headers.get("Mcp-Session-Id", self.session_id)
            raw = response.read(16 * 1024 * 1024 + 1)
        require(len(raw) <= 16 * 1024 * 1024, "Core MCP response exceeds this case")
        if notification and not raw:
            return None
        text = raw.decode("utf-8")
        if text.startswith("event:") or text.startswith("data:"):
            packets = [json.loads(line[5:].strip()) for line in text.splitlines() if line.startswith("data:")]
            packets = [packet for packet in packets if packet.get("id") == payload.get("id")]
            require(len(packets) == 1, "one matching MCP response is required")
            message = packets[0]
        else:
            message = json.loads(text)
        require(message.get("id") == payload.get("id"), "Core MCP response id differs")
        if "error" in message:
            error = RuntimeError(message["error"])
            error.response = message
            raise error
        return message["result"]

    def call_raw(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def tools(self):
        found, cursor, seen = [], None, set()
        for _ in range(32):
            result = self.request("tools/list", {"cursor": cursor} if cursor else {})
            found.extend(result["tools"])
            require(len(found) <= 1024, "Core tool catalog exceeds this case")
            cursor = result.get("nextCursor")
            if not cursor:
                return found
            require(cursor not in seen, "Core tool pagination repeated")
            seen.add(cursor)
        raise ValueError("Core tool pagination exceeds this case")


def tool_value(raw):
    require(not raw.get("isError", False), "MCP tool returned a completed error")
    if "structuredContent" in raw:
        result = raw["structuredContent"]
    else:
        texts = [item["text"] for item in raw.get("content", []) if item.get("type") == "text"]
        require(len(texts) == 1, "one structured tool result is required")
        result = json.loads(texts[0])
    return result["result"] if isinstance(result, dict) and "result" in result else result


def native_value(result):
    native = result["native"]
    if "structuredContent" in native and native["structuredContent"] is not None:
        return native["structuredContent"]
    texts = [item["text"] for item in native.get("content", []) if item.get("type") == "text"]
    require(len(texts) == 1, "one JSON official native result is required")
    return json.loads(texts[0])


def resolve_core_tools(rows):
    """Use this verified instance's actual Core projection, rejecting ambiguity."""
    names = [row["name"] for row in rows]
    result = {}
    for suffix in ("native_tools", "native_describe", "native_call"):
        selected = [name for name in names if name in {suffix, "soundcraft_core__" + suffix}]
        require(len(selected) == 1, "one unambiguous SoundCraft tool projection required: " + suffix)
        result[suffix] = selected[0]
    return result


def phase(args, label, inputs, steps, report):
    from dcc_mcp_soundcraft import SoundCraftMcpServer

    directory = args.output / label
    directory.mkdir(mode=0o700)
    record = {"name": label, "calls": []}
    report["phases"].append(record)
    instance, port, results = None, None, []
    with tempfile.TemporaryDirectory(prefix="core-registry-", dir=directory) as registry:
        try:
            instance = SoundCraftMcpServer(
                cli=args.soundcraft_cli,
                workspace=directory,
                input_paths=inputs,
                registry_dir=registry,
                enable_gateway_failover=False,
            )
            handle = instance.start(install_atexit_hook=False)
            port = handle.port
            client = McpClient(handle.mcp_url())
            record["initialize"] = client.request(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "independent-soundcraft-proof", "version": "1"},
                },
            )
            client.request("notifications/initialized", {}, notification=True)
            check(
                report,
                record["initialize"]["serverInfo"]["name"] == "dcc-mcp-soundcraft",
                "genuine Core SoundCraft identity",
            )
            record["skill_load_raw"] = client.call_raw("load_skill", {"skill_name": "soundcraft-core"})
            check(
                report, tool_value(record["skill_load_raw"]).get("loaded") is True, "packaged SoundCraft Skill loaded"
            )
            record["core_tools"] = client.tools()
            record["tool_names"] = [tool["name"] for tool in record["core_tools"]]
            record["resolved_tools"] = resolve_core_tools(record["core_tools"])
            check(
                report,
                bool(record["resolved_tools"]),
                "one product Skill tool projection resolved from the verified Core instance",
            )
            record["native_catalog_raw"] = client.call_raw(record["resolved_tools"]["native_tools"], {})
            catalog = tool_value(record["native_catalog_raw"])
            record["native_identity"] = instance.native.server_info
            check(
                report,
                "soundcraft" in json.dumps(record["native_identity"]).lower(),
                "official native SoundCraft identity discovered",
            )
            native_names = {tool["name"] for tool in catalog["tools"]}
            check(
                report, {tool for tool, _ in steps} <= native_names, "actual official schemas cover the declared phase"
            )
            record["core_instance_id"] = instance.instance_id
            record["input_receipts"] = instance.input_receipts
            for tool, arguments in steps:
                attempt = {"tool": tool, "arguments": arguments, "state": "started"}
                record["calls"].append(attempt)
                try:
                    attempt["raw"] = client.call_raw(
                        record["resolved_tools"]["native_call"], {"name": tool, "arguments": arguments}
                    )
                    result = tool_value(attempt["raw"])
                    attempt["result"] = result
                    attempt["state"] = "returned"
                    check(
                        report,
                        result.get("ok") is True and result.get("outcome") == "completed",
                        "official native completed: " + tool,
                    )
                    for receipt in result.get("artifacts", []):
                        path = Path(receipt["path"])
                        check(
                            report,
                            path.is_file() and not path.is_symlink() and directory in path.parents,
                            "published artifact remains in its owned directory",
                        )
                        check(
                            report,
                            path.stat().st_size == receipt["bytes"] and sha(path) == receipt["sha256"],
                            "published artifact hash/size is exact",
                        )
                    results.append(result)
                except BaseException as exc:
                    if hasattr(exc, "response"):
                        attempt["protocol_error"] = exc.response
                    attempt["error"] = exception_receipt(exc)
                    attempt["state"] = "failed"
                    raise
        except BaseException as exc:
            record["error"] = exception_receipt(exc)
            raise
        finally:
            if instance is not None:
                try:
                    instance.stop()
                    record["native_closed"] = instance.native.state == "closed"
                    check(report, record["native_closed"], "owned native session closed")
                    if port is not None:
                        with socket.socket() as probe:
                            record["listener_closed"] = probe.connect_ex(("127.0.0.1", port)) != 0
                        check(report, record["listener_closed"], "owned Core listener closed")
                except BaseException as exc:
                    record["cleanup_error"] = exception_receipt(exc)
                    report.setdefault("cleanup_errors", []).append(record["cleanup_error"])
    require("cleanup_error" not in record, "owned phase cleanup failed")
    return results


def validate_native_project(path, report):
    document = json.loads(path.read_text(encoding="utf-8"))
    check(
        report,
        document["sample_rate"] == RATE and not document.get("videos"),
        "saved native rate and absence of video references verified independently",
    )
    sources = document["sources"]
    check(report, len(sources) == 1, "one authored native audio source retained")
    source = sources[0]
    check(
        report,
        (source["frames"], source["channels"], source["sample_rate"]) == (FRAMES, 2, RATE),
        "saved source frame/channel/rate geometry is exact",
    )
    relative = Path(source["path"])
    check(
        report,
        len(relative.parts) == 2 and relative.parts[0] == "Audio Files" and relative.suffix == ".wav",
        "saved source uses the official adjacent media layout",
    )
    audio = path.parent / relative
    report.setdefault("saved_media_oracles", []).append(inspect_authored_audio(audio, require_float=True))
    check(report, True, "saved media retains every authored sample independently")
    check(report, source.get("unsaved") is False, "native save marked media as persisted")
    for track in document["tracks"]:
        check(
            report,
            track.get("instrument") is None and not any(track["mixer"]["inserts"]),
            "saved project activates no instrument or insert plugin",
        )
    return document


def validate_inspection(result, report):
    session = native_value(result)
    check(
        report,
        (session["sample_rate"], session["length_samples"]) == (RATE, FRAMES),
        "native inspection retains exact authored rate and timeline length",
    )
    sources = session["sources"]
    check(
        report,
        len(sources) == 1 and sources[0]["loaded"] is True,
        "native inspection confirms the authored media is actually decoded",
    )
    check(
        report,
        (sources[0]["frames"], sources[0]["channels"]) == (FRAMES, 2),
        "decoded native source has the authored frame/channel geometry",
    )
    audio = [track for track in session["tracks"] if track["kind"] == "audio"]
    check(report, len(audio) == 1 and len(audio[0]["clips"]) == 1, "native inspection retains one original audio clip")
    clip = audio[0]["clips"][0]
    check(
        report,
        (clip["start"], clip["length"], clip["offset"]) == (0, FRAMES, 0),
        "native clip start, length and source offset are exact",
    )
    check(
        report,
        not audio[0]["inserts"] and not audio[0].get("instrument") and not audio[0]["record_arm"],
        "native inspection confirms no plugin/instrument or recording activation",
    )
    return session


def sync_audio(source, output, report):
    from dcc_mcp_core import AssetSyncConflictError, FileAssetSyncStore

    digest = sha(source)
    store = FileAssetSyncStore(output / "asset-sync-store")
    revision = store.publish(
        source,
        channel_id="soundcraft-filmcraft",
        asset_id="original-stereo",
        format="wav",
        mime="audio/wav",
        expected_head_revision=0,
        metadata={"producer": "SoundCraft0.13.1", "purpose": "original interoperability acceptance signal"},
    )
    manifest = revision.to_dict()
    check(
        report,
        revision.revision == 1 and revision.digest == "sha256:" + digest,
        "Core AssetSync revision1 retains exact native WAV digest",
    )
    encoded = json.dumps(manifest)
    check(
        report,
        str(source) not in encoded and str(output) not in encoded,
        "Core asset manifest contains no process-local path",
    )
    conflict = False
    try:
        store.publish(
            source,
            channel_id="soundcraft-filmcraft",
            asset_id="original-stereo",
            format="wav",
            mime="audio/wav",
            expected_head_revision=0,
        )
    except AssetSyncConflictError:
        conflict = True
    check(
        report,
        conflict and store.read_head("soundcraft-filmcraft", "original-stereo").to_dict() == manifest,
        "stale revision conflicts without changing the asset head",
    )
    consumer_root = output / "consumer-inputs"
    consumer_root.mkdir(mode=0o700)
    materialized = store.materialize(revision, consumer_root)
    check(
        report,
        materialized.parent == consumer_root and sha(materialized) == digest,
        "Core materializes exact native WAV in an operator-owned consumer directory",
    )
    report["materialized_audio_oracle"] = inspect_authored_audio(materialized, require_float=True)
    report["asset_sync"] = {
        "manifest": manifest,
        "conflict_rejected": conflict,
        "materialized_sha256": sha(materialized),
        "filmcraft_native_consumer_run": False,
    }
    (output / "asset-sync-revision.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--soundcraft-cli", type=Path, required=True)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if os.name != "posix":
        parser.error("this native output profile requires Linux/POSIX publication support")
    args.soundcraft_cli = args.soundcraft_cli.resolve(strict=True)
    args.output = args.output.resolve()
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {
        "passed": False,
        "checks": [],
        "phases": [],
        "transport": "Core MCP HTTP -> packaged Skill -> official SDK -> owned native CLI",
        "sample_label": "Interoperability acceptance signal, not final promotional material",
        "gui_verified": False,
        "audio_device_used": False,
        "external_plugins_used": False,
    }
    exit_code = 1
    try:
        provenance = json.loads(args.provenance.read_text(encoding="utf-8"))
        report["runtime_provenance"] = provenance
        check(
            report,
            (provenance.get("repository"), provenance.get("tag"), provenance.get("source_commit"))
            == (REPO, TAG, COMMIT),
            "official runtime provenance identifies the audited source/tag",
        )
        check(
            report,
            provenance.get("license_receipts") == LICENSES,
            "audited release license and NOTICE hashes are retained",
        )
        check(
            report,
            provenance.get("cli_sha256") == CLI_SHA
            and args.soundcraft_cli.stat().st_size == CLI_BYTES
            and sha(args.soundcraft_cli) == CLI_SHA,
            "actual native CLI bytes match the qualified runtime",
        )
        report["package_versions"] = {name: version(name) for name in ("dcc-mcp-core", "mcp", "dcc-mcp-soundcraft")}
        from probe_skill_contract import probe

        report["core_schema_contract_probe"] = probe(args.output / "schema-contract")
        check(report, True, "actual Core tools/list schema and annotations follow the explicit sibling declaration")
        fixture = args.output / "original-stereo.wav"
        report["original"] = write_original(fixture)
        report["original_oracle"] = inspect_authored_audio(fixture)
        first = phase(
            args,
            "create",
            {"original.wav": fixture},
            [
                ("new_session", {"name": "Original SoundCraft handoff", "sample_rate": RATE, "template": "blank"}),
                ("import_audio", {"path": "original.wav", "at": 0}),
                ("inspect_session", {"detail": "full"}),
                ("save_session", {"path": "handoff.scraft"}),
                (
                    "bounce_mix",
                    {
                        "path": "original-mix.wav",
                        "format": "wav",
                        "bit_depth": "32f",
                        "start": 0,
                        "end": FRAMES,
                        "normalize": False,
                    },
                ),
            ],
            report,
        )
        project = Path(first[3]["bundle_dir"]) / "handoff.scraft"
        validate_inspection(first[2], report)
        check(report, project.is_file(), "editable native session and adjacent media were published")
        validate_native_project(project, report)
        first_wav = args.output / "create/original-mix.wav"
        report["initial_bounce_oracle"] = inspect_authored_audio(first_wav, require_float=True)
        check(report, True, "initial native bounce matches every authored sample")
        original_project_sha = sha(project)
        second = phase(
            args,
            "fresh-reopen",
            {"handoff.scraft": project},
            [
                ("open_session", {"path": "handoff.scraft"}),
                ("inspect_session", {"detail": "full"}),
                ("save_session", {"path": "reopened.scraft"}),
                (
                    "bounce_mix",
                    {
                        "path": "reopened-mix.wav",
                        "format": "wav",
                        "bit_depth": "32f",
                        "start": 0,
                        "end": FRAMES,
                        "normalize": False,
                    },
                ),
            ],
            report,
        )
        reopened = native_value(second[0])
        check(report, reopened.get("missing") == [], "fresh official process loaded every saved media reference")
        validate_inspection(second[1], report)
        reopened_project = Path(second[2]["bundle_dir"]) / "reopened.scraft"
        validate_native_project(reopened_project, report)
        second_wav = args.output / "fresh-reopen/reopened-mix.wav"
        report["fresh_bounce_oracle"] = inspect_authored_audio(second_wav, require_float=True)
        check(
            report,
            sha(first_wav) == sha(second_wav),
            "fresh saved-session reopening yields a byte-identical native WAV",
        )
        check(
            report,
            sha(project) == original_project_sha and sha(fixture) == report["original"]["sha256"],
            "original PCM and editable source project were not modified by consumption",
        )
        sync_audio(second_wav, args.output, report)
        report["native_steps"] = sum(len(record["calls"]) for record in report["phases"])
        report["artifacts"] = [
            {
                "path": str(path.relative_to(args.output)).replace("\\", "/"),
                "bytes": path.stat().st_size,
                "sha256": sha(path),
            }
            for path in sorted(args.output.rglob("*"))
            if path.is_file() and not path.is_symlink()
        ]
        require(not report.get("cleanup_errors"), "a native phase did not cleanly close")
        report["passed"], exit_code = True, 0
    except BaseException as exc:
        report["error"] = exception_receipt(exc)
    finally:
        (args.output / "native-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]), "error": report.get("error")}))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
