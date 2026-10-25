"""A protocol fixture, not evidence of official SoundCraft execution."""

import json
import sys

calls = 0
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "soundcraft", "version": "protocol-fixture"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "inspect_session",
                    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                }
            ]
        }
    elif method == "tools/call":
        calls += 1
        result = {"content": [{"type": "text", "text": json.dumps({"calls": calls})}], "isError": False}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
