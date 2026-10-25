import concurrent.futures
import json
import socket
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from jsonschema import ValidationError
from referencing.exceptions import Unresolvable

from dcc_mcp_soundcraft._mcp_client import ManagedMcpSession, NativeOutcomeUnknown, StdioMcpConfig


@pytest.fixture
def peer(tmp_path):
    sessions = []

    def make(mode="normal", *, product="fixturecraft", timeout=3):
        log = tmp_path / (str(len(sessions)) + ".jsonl")
        config = StdioMcpConfig(
            product=product,
            binary=sys.executable,
            args=[str(Path(__file__).with_name("common_fake_stdio.py")), "--mode", mode, "--log", str(log)],
            cwd=tmp_path,
            timeout=timeout,
        )
        session = ManagedMcpSession(config)
        sessions.append(session)
        return session, log

    yield make
    for session in sessions:
        session.close()


def payload(value):
    return json.loads(value["content"][0]["text"])


def requests(path, method):
    return [row for line in path.read_text().splitlines() if (row := json.loads(line))["method"] == method]


def test_constructor_is_filesystem_only_and_config_is_immutable(peer):
    session, log = peer()
    assert session.state == "new" and not log.exists() and session._thread is None
    assert isinstance(session.config.args, tuple) and session.config.binary.is_absolute()


def test_sdk_handshake_live_schema_and_state_persist_in_owned_session(peer):
    session, log = peer()
    assert {tool["name"] for tool in session.list_tools()} == {"inspect", "mutate"}
    assert session.server_info["name"] == "fixturecraft"
    assert session.server_info["version"] == "fixture-version"
    assert session.protocol_version == "2025-06-18"
    assert payload(session.call("mutate", {"value": 37})) == {"calls": 1, "value": 37}
    assert payload(session.call("inspect")) == {"calls": 2, "value": 37}
    assert len(requests(log, "initialize")) == 1
    session.close()
    assert session.state == "closed" and not session._thread.is_alive()


def test_wrong_product_identity_is_not_readiness(peer):
    session, _ = peer(product="effectcraft")
    with pytest.raises(RuntimeError, match="initialization failed"):
        session.list_tools()
    assert session.state == "indeterminate"
    session.close()
    assert not session._thread.is_alive()


def test_idle_peer_eof_revokes_readiness_without_a_native_request(peer):
    session, log = peer("idle-eof")
    session.list_tools()
    deadline = time.monotonic() + 3
    while session.state == "ready" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert session.state == "indeterminate"
    assert "no native call in flight" in session.invalidation_reason
    with pytest.raises(RuntimeError, match="indeterminate"):
        session.call("inspect")
    session.close()
    assert not session._thread.is_alive() and session.state == "closed"
    assert requests(log, "tools/call") == []
    assert session.state == "closed"  # EOF observation cannot undo normal close.


@pytest.mark.parametrize("operation", ["list", "describe"])
def test_catalog_access_cannot_preserve_ready_after_idle_stdout_closed(peer, operation):
    session, log = peer("idle-eof")
    session.list_tools()
    # Do not read state first: these methods must observe EOF on their own.
    time.sleep(0.8)
    with pytest.raises(RuntimeError, match="indeterminate"):
        session.list_tools() if operation == "list" else session.describe_tool("inspect")
    assert session.state == "indeterminate" and requests(log, "tools/call") == []
    session.close()
    assert session.state == "closed" and not session._thread.is_alive()


@pytest.mark.parametrize("mode", ["repeat-cursor", "endless-pages", "duplicate-tools"])
def test_unusable_tool_catalog_fails_and_closes_without_restarting(peer, mode):
    session, log = peer(mode)
    with pytest.raises(RuntimeError, match="initialization failed"):
        session.list_tools()
    session.close()
    assert not session._thread.is_alive()
    assert len(requests(log, "initialize")) == 1
    assert len(requests(log, "tools/list")) <= 32


def test_catalog_uses_one_total_deadline_not_a_per_page_extension(peer):
    session, log = peer("slow-pages", timeout=0.35)
    with pytest.raises(RuntimeError, match="initialization failed"):
        session.list_tools()
    session.close()
    assert len(requests(log, "tools/list")) <= 4
    assert not session._thread.is_alive()


def test_catalog_is_bounded_after_sdk_decoding(peer, monkeypatch):
    monkeypatch.setattr("dcc_mcp_soundcraft._mcp_client.MAX_CATALOG_BYTES", 20)
    session, _ = peer()
    with pytest.raises(RuntimeError, match="initialization failed"):
        session.list_tools()
    session.close()
    assert not session._thread.is_alive()


def test_native_schema_rejects_unknown_arguments_and_discovery_returns_copies(peer):
    session, log = peer()
    tools = session.list_tools()
    tools[0]["inputSchema"]["additionalProperties"] = True
    session.describe_tool("inspect")["inputSchema"]["additionalProperties"] = True
    with pytest.raises(ValidationError):
        session.call("inspect", {"unknown": "not sent"})
    with pytest.raises(ValueError, match="not advertised"):
        session.call("not_a_tool", {})
    assert payload(session.call("inspect"))["calls"] == 1
    assert len(requests(log, "tools/call")) == 1


def test_external_schema_reference_is_rejected_without_network_or_native_request(peer, monkeypatch):
    session, log = peer("remote-ref")
    session.list_tools()
    attempted = []

    def deny(*args, **kwargs):
        attempted.append(True)
        raise AssertionError("schema retrieval must never use the network")

    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)
    with pytest.raises(Unresolvable):
        session.call("inspect")
    assert attempted == [] and requests(log, "tools/call") == []
    assert session.state == "ready"


def test_internal_schema_reference_remains_usable(peer):
    session, _ = peer("local-ref")
    assert payload(session.call("inspect", {"value": 4}))["calls"] == 1
    with pytest.raises(ValidationError):
        session.call("inspect", {"value": "not an integer"})


@pytest.mark.parametrize("mode", ["timeout", "crash"])
def test_unknown_mutation_outcome_revokes_session_and_is_not_replayed(peer, mode):
    session, log = peer()
    session.list_tools()
    session.config = replace(session.config, timeout=0.2)
    with pytest.raises(NativeOutcomeUnknown):
        session.call("mutate", {"value": 81, "mode": mode})
    assert session.state == "indeterminate"
    with pytest.raises(RuntimeError, match="indeterminate"):
        session.call("inspect")
    session.close()
    assert len(requests(log, "tools/call")) == 1
    assert not session._thread.is_alive()


def test_oversized_response_is_an_unknown_outcome_after_submission(peer, monkeypatch):
    session, log = peer()
    session.list_tools()
    monkeypatch.setattr("dcc_mcp_soundcraft._mcp_client.MAX_RESPONSE_BYTES", 20)
    with pytest.raises(NativeOutcomeUnknown):
        session.call("mutate", {"value": 19})
    assert session.state == "indeterminate"
    session.close()
    assert len(requests(log, "tools/call")) == 1


def test_explicit_tool_error_is_a_complete_result_and_does_not_retry(peer):
    session, log = peer()
    result = session.call("inspect", {"mode": "error"})
    assert result["isError"] and session.state == "ready"
    assert payload(session.call("inspect"))["calls"] == 2
    assert len(requests(log, "tools/call")) == 2


def test_product_can_invalidate_after_uncertain_publication(peer):
    session, log = peer()
    session.call("mutate", {"value": 4})
    session.invalidate("publication failed")
    assert session.state == "indeterminate"
    with pytest.raises(RuntimeError, match="indeterminate"):
        session.call("inspect")
    session.close()
    assert len(requests(log, "tools/call")) == 1


def test_parallel_callers_are_serialized_without_crossed_replies(peer):
    session, log = peer()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda value: payload(session.call("mutate", {"value": value})), range(8)))
    assert sorted(row["calls"] for row in outputs) == list(range(1, 9))
    assert sorted(row["value"] for row in outputs) == list(range(8))
    assert len(requests(log, "initialize")) == 1 and len(requests(log, "tools/call")) == 8


@pytest.mark.parametrize("timeout", [True, False, 0, -1, float("nan"), float("inf"), 121, "1"])
def test_timeout_configuration_is_explicit_bounded_and_numeric(tmp_path, timeout):
    with pytest.raises(ValueError, match="timeout"):
        StdioMcpConfig("fixturecraft", sys.executable, [], tmp_path, timeout=timeout)


@pytest.mark.parametrize("args", ["mcp", ["a\x00b"], [1], ["x"] * 65])
def test_launch_arguments_are_a_bounded_snapshot(tmp_path, args):
    with pytest.raises(ValueError, match="arguments"):
        StdioMcpConfig("fixturecraft", sys.executable, args, tmp_path)
