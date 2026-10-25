import json
import socket
import sys
import urllib.request
from pathlib import Path

import pytest
from mcp import StdioServerParameters

from dcc_mcp_soundcraft import NativeSession, SoundCraftMcpServer
from dcc_mcp_soundcraft import server as module
from dcc_mcp_soundcraft._mcp_client import ManagedMcpSession


class CoreClient:
    def __init__(self, url):
        self.url = url
        self.session = None
        self.request_id = 0

    def rpc(self, method, params):
        self.request_id += 1
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(
            self.url,
            headers=headers,
            data=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": self.request_id,
                    "method": method,
                    "params": params,
                }
            ).encode(),
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            self.session = response.headers.get("Mcp-Session-Id", self.session)
            return json.load(response)["result"]

    def call(self, name, arguments=None):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        assert not result.get("isError"), result
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def test_real_core_mcp_skill_routing_and_native_stdio_lifecycle(monkeypatch, tmp_path):
    # The transport peer is fake. Core's listener, loader, dispatch and the
    # official MCP client are real; this does not qualify vendor behavior.
    fake = Path(__file__).parent / "fake_native.py"
    monkeypatch.setattr(
        ManagedMcpSession,
        "_parameters",
        lambda self: StdioServerParameters(command=sys.executable, args=[str(fake)], cwd=str(self.config.cwd)),
    )
    captured = []
    original = module.DccServerOptions.from_env

    def options(*args, **kwargs):
        configured = original(*args, **kwargs)
        captured.append(configured)
        return configured

    monkeypatch.setattr(module.DccServerOptions, "from_env", options)
    instance = SoundCraftMcpServer(cli=sys.executable, workspace=tmp_path, registry_dir=str(tmp_path / "registry"))
    try:
        handle = instance.start(install_atexit_hook=False)
        assert instance.native.state == "ready"
        assert captured[0].instance_type == "standalone"
        assert captured[0].diagnostics.dcc_pid is None
        assert captured[0].gateway.remote_host == "127.0.0.1"
        assert captured[0].gateway.remote_port == 0
        assert captured[0].gateway.port == 0
        client = CoreClient(handle.mcp_url())
        initialized = client.rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "soundcraft-core-test", "version": "1"},
            },
        )
        assert initialized["serverInfo"]["name"] == "dcc-mcp-soundcraft"
        skills = client.call("list_skills")
        assert any(skill["name"] == "soundcraft-core" for skill in skills["skills"])
        loaded = client.call("load_skill", {"skill_name": "soundcraft-core"})
        assert loaded["loaded"] and loaded["tool_count"] == 3
        assert "soundcraft_core__native_call" in loaded["registered_tools"]
        tools = client.call("soundcraft_core__native_tools")
        assert tools["server_info"]["name"] == "soundcraft"
        described = client.call("soundcraft_core__native_describe", {"name": "inspect_session"})
        assert described["inputSchema"]["type"] == "object"
        first = client.call("soundcraft_core__native_call", {"name": "inspect_session"})
        second = client.call("soundcraft_core__native_call", {"name": "inspect_session"})
        assert json.loads(first["native"]["content"][0]["text"])["calls"] == 1
        assert json.loads(second["native"]["content"][0]["text"])["calls"] == 2
        rejected = client.rpc(
            "tools/call",
            {"name": "soundcraft_core__native_call", "arguments": {"name": "script_run", "arguments": {}}},
        )
        assert rejected.get("isError"), rejected
        assert instance._readiness.published
    finally:
        instance.stop()
    assert instance.native.state == "closed" and not instance.native.client._thread.is_alive()
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(("127.0.0.1", handle.port)) != 0


def test_core_is_not_ready_from_a_location_hint_alone(monkeypatch, tmp_path):
    def fail(self):
        raise RuntimeError("native handshake refused")

    monkeypatch.setattr(NativeSession, "list_tools", fail)
    instance = SoundCraftMcpServer(cli=sys.executable, workspace=tmp_path, registry_dir=str(tmp_path / "registry"))
    with pytest.raises(RuntimeError, match="handshake refused"):
        instance.start(install_atexit_hook=False)
    assert instance._handle is None
    assert instance.native.state == "closed"
