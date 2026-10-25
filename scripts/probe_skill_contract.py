"""Causal Core schema probe using a labelled stdio fixture, never a vendor."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch


def probe(output):
    from mcp import StdioServerParameters
    from native_acceptance import McpClient, require, resolve_core_tools, tool_value

    from dcc_mcp_soundcraft import SoundCraftMcpServer
    from dcc_mcp_soundcraft import server as module
    from dcc_mcp_soundcraft._mcp_client import ManagedMcpSession

    output = Path(output)
    output.mkdir(mode=0o700)
    source = Path(module.__file__).parent / "skills/soundcraft-core"
    fixture = Path(__file__).resolve().parents[1] / "tests/fake_native.py"
    original = module.DccServerOptions.from_env
    records = {
        "core_version": version("dcc-mcp-core"),
        "vendor_executed": False,
        "method": "two owned Core instances; same Skill/scripts; only explicit tools.yaml pointer differs",
    }
    for label, pointer in (("before_without_pointer", False), ("after_with_pointer", True)):
        with tempfile.TemporaryDirectory(prefix="schema-probe-", dir=output) as temporary:
            base = Path(temporary)
            skill_root = base / "skills"
            skill = skill_root / "soundcraft-core"
            shutil.copytree(source, skill)
            if not pointer:
                document = skill / "SKILL.md"
                text = document.read_text(encoding="utf-8")
                require("    tools: tools.yaml\n" in text, "probe requires the real explicit sibling pointer")
                document.write_text(text.replace("    tools: tools.yaml\n", ""), encoding="utf-8")
            workspace = base / "workspace"
            workspace.mkdir()

            def options(dcc, _bundled_root, _skills=skill_root, **kwargs):
                return original(dcc, _skills, **kwargs)

            def parameters(session):
                return StdioServerParameters(command=sys.executable, args=[str(fixture)], cwd=str(session.config.cwd))

            with (
                patch.object(module.DccServerOptions, "from_env", side_effect=options),
                patch.object(ManagedMcpSession, "_parameters", parameters),
            ):
                instance = SoundCraftMcpServer(
                    cli=sys.executable, workspace=workspace, registry_dir=str(base / "registry")
                )
                try:
                    handle = instance.start(install_atexit_hook=False)
                    client = McpClient(handle.mcp_url())
                    client.request(
                        "initialize",
                        {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "nonvendor-schema-contract-probe", "version": "1"},
                        },
                    )
                    client.request("notifications/initialized", {}, notification=True)
                    loaded = client.call_raw("load_skill", {"skill_name": "soundcraft-core"})
                    require(tool_value(loaded).get("loaded") is True, "fixture Skill must load in actual Core")
                    tools = client.tools()
                    names = resolve_core_tools(tools)
                    selected = {
                        suffix: next(row for row in tools if row["name"] == name) for suffix, name in names.items()
                    }
                    records[label] = {"load_skill_raw": loaded, "tools_list_selected": selected}
                finally:
                    instance.stop()
    before = records["before_without_pointer"]["tools_list_selected"]["native_call"]
    after = records["after_with_pointer"]["tools_list_selected"]["native_call"]
    # Save observations before asserting, including unexpected loader behavior.
    (output / "actual-core-schema-before-after.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    require("name" not in before["inputSchema"].get("properties", {}), "control unexpectedly typed its name")
    require("name" in after["inputSchema"].get("properties", {}), "explicit pointer did not load typed schema")
    require(after["inputSchema"].get("required") == ["name"], "native_call must require its name")
    require(after["inputSchema"].get("additionalProperties") is False, "native_call must remain closed")
    require(after.get("annotations", {}).get("destructiveHint") is True, "destructive hint must be explicit")
    return records
