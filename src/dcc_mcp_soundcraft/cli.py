"""Explicit doctor/serve commands, without installation or GUI fallback."""

from __future__ import annotations

import argparse
import json
import signal
import threading

from .host import resolve_cli


def main(argv=None):
    parser = argparse.ArgumentParser(description="Core-backed, headless SoundCraft adapter candidate")
    parser.add_argument("command", choices=["doctor", "serve"])
    parser.add_argument("--cli")
    parser.add_argument("--workspace")
    parser.add_argument("--port", type=int)
    parser.add_argument("--input", action="append", default=[], metavar="NAME=PATH")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        try:
            binary, source = resolve_cli(args.cli)
            print(
                json.dumps(
                    {
                        "cli": str(binary) if binary else None,
                        "location_source": source,
                        "native_handshake_verified": False,
                        "gui_connected": False,
                        "detail": "location hint only; no process was started",
                    }
                )
            )
            return 0 if binary else 1
        except (OSError, ValueError) as exc:
            print(json.dumps({"error": str(exc), "native_handshake_verified": False, "gui_connected": False}))
            return 1
    if not args.workspace:
        parser.error("serve requires an existing task-owned --workspace")
    from .server import SoundCraftMcpServer

    stopped = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    inputs = {}
    for value in args.input:
        name, separator, source = value.partition("=")
        if not separator or not name or not source or name in inputs:
            parser.error("--input requires a unique logical-name=explicit-source-path")
        inputs[name] = source
    server = SoundCraftMcpServer(cli=args.cli, workspace=args.workspace, port=args.port, input_paths=inputs)
    try:
        handle = server.start(install_atexit_hook=False)
        print(
            json.dumps({"mcp_url": handle.mcp_url(), "native_info": server.native.server_info, "gui_connected": False})
        )
        stopped.wait()
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
