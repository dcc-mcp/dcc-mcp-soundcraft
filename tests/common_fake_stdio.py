"""Real stdio protocol test child; never evidence of a vendor qualification."""

import argparse
import json
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--product", default="fixturecraft")
parser.add_argument("--mode", default="normal")
parser.add_argument("--log", type=Path, required=True)
options = parser.parse_args()
state = {"calls": 0, "value": 0}
pages = 0
schema = {
    "type": "object",
    "properties": {"mode": {"type": "string"}, "value": {"type": "integer"}},
    "additionalProperties": False,
}
if options.mode == "remote-ref":
    schema = {"$ref": "https://example.invalid/not-a-schema.json"}
elif options.mode == "local-ref":
    schema = {
        "type": "object",
        "properties": {"value": {"$ref": "#/$defs/Integer"}},
        "$defs": {"Integer": {"type": "integer"}},
        "additionalProperties": False,
    }
catalog = [{"name": name, "inputSchema": schema} for name in ("inspect", "mutate")]
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    with options.log.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"method": method, "params": request.get("params", {})}) + "\n")
    if method == "initialize":
        if options.mode == "slow-init":
            time.sleep(3)
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": options.product, "version": "fixture-version"},
        }
    elif method == "tools/list":
        pages += 1
        if options.mode == "repeat-cursor":
            result = {"tools": [], "nextCursor": "same"}
        elif options.mode in {"endless-pages", "slow-pages"}:
            if options.mode == "slow-pages":
                time.sleep(0.1)
            result = {"tools": [], "nextCursor": str(pages)}
        elif options.mode == "duplicate-tools":
            result = {"tools": [catalog[0], catalog[0]]}
        else:
            result = {"tools": catalog}
    elif method == "tools/call":
        state["calls"] += 1
        arguments = request["params"].get("arguments", {})
        if request["params"]["name"] == "mutate":
            state["value"] = arguments.get("value", state["value"])
        if arguments.get("mode") == "crash":
            sys.exit(0)
        if arguments.get("mode") == "timeout":
            time.sleep(3)
        result = {
            "content": [{"type": "text", "text": json.dumps(state)}],
            "isError": arguments.get("mode") == "error",
        }
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
    if method == "tools/list" and options.mode == "idle-eof":
        time.sleep(0.5)
        break
