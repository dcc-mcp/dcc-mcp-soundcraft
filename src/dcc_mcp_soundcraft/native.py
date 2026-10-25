"""SoundCraft-only policy around one owned official SDK stdio session."""

from __future__ import annotations

import copy
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from ._mcp_client import ManagedMcpSession, NativeOutcomeUnknown, StdioMcpConfig
from .audio import SAMPLE_RATES, inspect_wave
from .bundle import publish_bundle, read_bundle, write_bundle
from .host import resolve_cli
from .workspace import Workspace, logical_name, require_publication_support

REVIEWED_TOOLS = frozenset(
    {"inspect_session", "new_session", "open_session", "save_session", "import_audio", "bounce_mix"}
)


@dataclass(frozen=True)
class SessionConfig:
    cli: str | Path | None
    workspace: str | Path
    timeout: float = 30


class NativeSession:
    def __init__(self, config: SessionConfig):
        self.config, self._lock = config, RLock()
        self.binary, self.binary_source = resolve_cli(config.cli)
        if self.binary is None:
            raise FileNotFoundError("SoundCraft CLI not found; configure SOUNDCRAFT_CLI or cli explicitly")
        self.workspace = Workspace(Path(config.workspace))
        self.staged: dict[str, Path] = {}
        self._staged_rates: dict[str, int] = {}
        self._sample_rate, self._import_attempts = 48000, 0
        root = str(self.workspace.private)
        self.client = ManagedMcpSession(
            StdioMcpConfig(
                product="soundcraft",
                binary=self.binary,
                args=["mcp", "--automation-read-root", root, "--automation-write-root", root],
                cwd=root,
                timeout=config.timeout,
            )
        )

    @property
    def state(self):
        return self.client.state

    @property
    def server_info(self):
        return self.client.server_info

    def list_tools(self):
        with self._lock:
            return [dict(row, adapter_callable=row["name"] in REVIEWED_TOOLS) for row in self.client.list_tools()]

    def describe_tool(self, name):
        with self._lock:
            return dict(self.client.describe_tool(name), adapter_callable=name in REVIEWED_TOOLS)

    def stage_input(self, source, name=None):
        with self._lock:
            if self.state not in {"new", "ready"}:
                raise RuntimeError("cannot stage into a closed or indeterminate session")
            source = Path(source)
            name = logical_name(name or source.name)
            if name in self.staged or source.suffix.lower() != Path(name).suffix.lower():
                raise ValueError("input names must be new and preserve their native extension")
            if source.suffix.lower() == ".wav":
                receipt = self.workspace.stage(source, name)
                inspect_wave(self.workspace.path(name).read_bytes())
                self.staged[name] = self.workspace.path(name)
                return {"logical_name": name, "artifacts": [receipt]}
            if source.suffix.lower() == ".scraft":
                files, project = read_bundle(source)
                if name != source.name:
                    files[name] = files.pop(source.name)
                destination = Path(tempfile.mkdtemp(prefix=".staged-session-", dir=self.workspace.private))
                receipts = write_bundle(files, destination)
                self.staged[name] = destination / name
                self._staged_rates[name] = project["sample_rate"]
                return {"logical_name": name, "artifacts": receipts}
            raise ValueError("only reviewed .wav or audio-only .scraft+Audio Files inputs are admitted")

    def _prepare(self, name, arguments):
        if name not in REVIEWED_TOOLS:
            raise ValueError("native tool is outside this adapter's reviewed audio-only subset")
        if not isinstance(arguments, dict):
            raise ValueError("native arguments must be an object")
        args = copy.deepcopy(arguments)
        allowed = {
            "inspect_session": {"detail"},
            "new_session": {"name", "sample_rate", "template"},
            "open_session": {"path"},
            "save_session": {"path", "replace"},
            "import_audio": {"path", "track", "at"},
            "bounce_mix": {"path", "format", "bit_depth", "start", "end", "normalize"},
        }[name]
        if set(args) - allowed:
            raise ValueError("arguments contain unreviewed parameters")
        if name == "inspect_session":
            if args.get("detail", "full") != "full":
                raise ValueError("only full read-only session inspection is admitted")
            return args, None
        require_publication_support()
        if name == "new_session":
            title = args.get("name", "DCC audio handoff")
            if not isinstance(title, str) or not 1 <= len(title) <= 128 or "\0" in title:
                raise ValueError("session name must be bounded text")
            if args.get("template", "blank") != "blank" or args.get("sample_rate", 48000) not in SAMPLE_RATES:
                raise ValueError("only a blank session at a reviewed sample rate is admitted")
            return {"name": title, "sample_rate": args.get("sample_rate", 48000), "template": "blank"}, None
        if name in {"open_session", "import_audio"}:
            logical = logical_name(args.get("path"))
            suffix = ".scraft" if name == "open_session" else ".wav"
            if Path(logical).suffix.lower() != suffix or logical not in self.staged:
                raise ValueError("input must be an explicitly staged matching logical name")
            args["path"] = str(self.staged[logical])
            if name == "import_audio":
                if self._import_attempts >= 16:
                    raise ValueError("this session permits at most16 import attempts")
                if "track" in args:
                    raise ValueError("import creates its own track in this first workflow")
                if args.get("at", 0) != 0 or isinstance(args.get("at", 0), bool):
                    raise ValueError("this workflow admits import at sample zero only")
                args["at"] = 0
            return args, None
        logical = logical_name(args.get("path"))
        if name == "save_session":
            if Path(logical).suffix != ".scraft" or args.get("replace", False) is not False:
                raise ValueError("save requires a new .scraft name, without replacement")
            bundle_name = logical_name(Path(logical).stem + ".session")
            if os.path.lexists(self.workspace.root / bundle_name):
                raise FileExistsError("output session bundle already exists")
            directory = Path(tempfile.mkdtemp(prefix=".native-save-", dir=self.workspace.private))
            args.update(path=str(directory / logical), replace=False)
            return args, ("bundle", directory / logical, bundle_name)
        if (
            Path(logical).suffix != ".wav"
            or args.get("format", "wav") != "wav"
            or args.get("bit_depth", "32f") != "32f"
            or args.get("normalize", False) is not False
        ):
            raise ValueError("bounce is a new unnormalized32f WAV only")
        if os.path.lexists(self.workspace.root / logical) or os.path.lexists(self.workspace.path(logical)):
            raise FileExistsError("bounce output already exists")
        start, end = args.get("start", 0), args.get("end")
        if (
            isinstance(start, bool)
            or start != 0
            or isinstance(end, bool)
            or not isinstance(end, (int, float))
            or not math.isfinite(end)
            or not 0 < end <= 120 * self._sample_rate
        ):
            raise ValueError("bounce requires sample-zero start and a bounded explicit end sample")
        # Positions are native sample counts. Keeping them integral avoids any
        # seconds/bars conversion or unexpectedly large default render range.
        if not isinstance(end, int):
            raise ValueError("bounce end must be an integer sample count")
        args.update(
            path=str(self.workspace.path(logical)), format="wav", bit_depth="32f", start=0, end=end, normalize=False
        )
        return args, ("wave", self.workspace.path(logical), logical)

    def call(self, name, arguments=None):
        with self._lock:
            args, output = self._prepare(name, {} if arguments is None else arguments)
            if name == "import_audio":
                self._import_attempts += 1
            native = self.client.call(name, args)
            completed = not native.get("isError", False)
            if completed and name == "new_session":
                self._sample_rate, self._import_attempts = args["sample_rate"], 0
            elif completed and name == "open_session":
                logical = arguments["path"]
                self._sample_rate, self._import_attempts = self._staged_rates[logical], 0
            result = {
                "ok": completed,
                "outcome": "completed" if completed else "native_error",
                "native": native,
                "artifacts": [],
            }
            if output is not None and not native.get("isError", False):
                try:
                    kind, path, logical = output
                    if kind == "bundle":
                        result.update(publish_bundle(path, self.workspace.root, logical))
                    else:
                        inspect_wave(path.read_bytes())
                        result["artifacts"] = [self.workspace.publish(logical)]
                except BaseException as exc:
                    self.client.invalidate("native write completed but artifact admission/publication failed")
                    raise NativeOutcomeUnknown(
                        "native write completed; publication failed; inspect artifacts without replay"
                    ) from exc
            return result

    def close(self):
        with self._lock:
            self.client.close()
