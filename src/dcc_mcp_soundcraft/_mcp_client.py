"""One owned official MCP SDK session local to this SoundCraft adapter.

This module does not choose a product's executable, launch flags, filesystem
roots or callable tool subset. Those are product policy. It never reconnects,
restarts a peer or replays a request after an incomplete result.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import json
import math
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema.validators import validator_for
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from referencing import Registry

MAX_ARGUMENT_BYTES = 1024 * 1024
MAX_CATALOG_BYTES = 4 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_TOOLS = 1024
MAX_PAGES = 32
_PRODUCT = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")


class NativeOutcomeUnknown(RuntimeError):
    """A submitted call had no complete usable result; never replay it."""


@dataclass(frozen=True)
class StdioMcpConfig:
    product: str
    binary: Path | str
    args: tuple[str, ...] | list[str]
    cwd: Path | str
    timeout: float = 30.0

    def __post_init__(self):
        if not isinstance(self.product, str) or not _PRODUCT.fullmatch(self.product):
            raise ValueError("a lowercase product identity is required")
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, (float, int)):
            raise ValueError("timeout must be finite and between 0.1 and 120 seconds")
        if not math.isfinite(self.timeout) or not 0.1 <= self.timeout <= 120:
            raise ValueError("timeout must be finite and between 0.1 and 120 seconds")
        if not isinstance(self.args, (list, tuple)):
            raise ValueError("launch arguments must be a sequence of strings")
        arguments = tuple(self.args)
        if len(arguments) > 64 or any(not isinstance(arg, str) or "\0" in arg or len(arg) > 4096 for arg in arguments):
            raise ValueError("launch arguments exceed this host profile")
        binary, cwd = (
            Path(self.binary).expanduser().resolve(strict=True),
            Path(self.cwd).expanduser().resolve(strict=True),
        )
        if not binary.is_file() or (os.name != "nt" and not os.access(binary, os.X_OK)):
            raise ValueError("the selected native CLI is not executable")
        if not cwd.is_dir():
            raise ValueError("native working directory must exist")
        object.__setattr__(self, "binary", binary)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "args", arguments)


def validate_arguments(schema: dict, arguments: dict) -> None:
    """Validate the live schema without retrieving any external reference."""
    validator_for(schema)(schema, registry=Registry()).validate(arguments)


class ManagedMcpSession:
    """Lazy, serialized SDK client with one async context owner and owned child.

    Readiness means the configured peer actually completed MCP initialization
    and catalog discovery. It is separate from filesystem location hints and
    never denotes a GUI attachment. Schema discovery does not grant execution
    policy: product wrappers must restrict native calls before invoking this
    transport.
    """

    def __init__(self, config: StdioMcpConfig):
        self.config = config
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._owner_task: asyncio.Task | None = None
        self._queue: asyncio.Queue | None = None
        self._lock = threading.RLock()
        self._liveness_lock = threading.Lock()
        self._ready = threading.Event()
        self._inflight = threading.Event()
        self._read_stream: Any = None
        self._state = "new"
        self._startup_error: BaseException | None = None
        self._tools: dict[str, dict] = {}
        self.server_info: dict = {}
        self.protocol_version: str | None = None
        self.invalidation_reason: str | None = None

    @property
    def state(self) -> str:
        self._refresh_peer_state()
        return self._state

    def _refresh_peer_state(self) -> None:
        # The SDK's stdout reader owns the sole sender of this public AnyIO
        # memory stream. Zero senders is terminal EOF, even if buffered packets
        # remain. Observe it without another reader, ping or protocol parser.
        changed = False
        with self._liveness_lock:
            if self._state != "ready" or self._read_stream is None:
                return
            try:
                terminal = self._read_stream.statistics().open_send_streams == 0
            except Exception:
                terminal = True
            if terminal and self._state == "ready":
                self._state = "indeterminate"
                self.invalidation_reason = (
                    "native stdout reached EOF during a submitted call; its outcome must be inspected"
                    if self._inflight.is_set()
                    else "native stdout reached EOF with no native call in flight"
                )
                changed = True
        if changed:
            # Only the existing owner task exits its AnyIO contexts. Pending
            # futures become unknown in _owner's existing finally path.
            self._cancel_owner()

    def _parameters(self) -> StdioServerParameters:
        return StdioServerParameters(
            command=str(self.config.binary), args=list(self.config.args), cwd=str(self.config.cwd)
        )

    def _cancel_owner(self) -> None:
        if self._loop is not None and self._loop.is_running() and self._owner_task is not None:
            try:
                self._loop.call_soon_threadsafe(self._owner_task.cancel)
            except RuntimeError:
                pass  # The owning loop already completed its shutdown.

    def _start(self) -> None:
        self._refresh_peer_state()
        if self._state == "new":
            self._state = "starting"
            self._thread = threading.Thread(
                target=self._thread_main, name=self.config.product + "-native-mcp", daemon=True
            )
            self._thread.start()
            if not self._ready.wait(self.config.timeout + 5):
                self._state = "indeterminate"
                self._cancel_owner()
                raise NativeOutcomeUnknown("native initialization did not complete; the session cannot be reused")
        self._refresh_peer_state()
        if self._startup_error is not None:
            raise RuntimeError(self.config.product + " MCP initialization failed") from self._startup_error
        if self._state != "ready":
            raise RuntimeError(
                "native session is " + self._state + "; inspect artifacts before starting a new workflow"
            )

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._owner())
        except BaseException as exc:
            if not self._ready.is_set():
                self._startup_error = exc
            if self._state not in {"closing", "closed"}:
                self._state = "indeterminate"
        finally:
            self._ready.set()

    async def _initialize(self, session: ClientSession) -> None:
        initialized = await session.initialize()
        self.server_info = initialized.serverInfo.model_dump(mode="json")
        self.protocol_version = initialized.protocolVersion
        if self.server_info.get("name") != self.config.product:
            raise RuntimeError("configured CLI did not identify as the selected product MCP server")
        cursor, seen_cursors = None, set()
        for _ in range(MAX_PAGES):
            page = await session.list_tools(cursor=cursor)
            for tool in page.tools:
                if tool.name in self._tools or len(self._tools) >= MAX_TOOLS:
                    raise RuntimeError("invalid or excessive native tool catalog")
                validator_for(tool.inputSchema).check_schema(tool.inputSchema)
                self._tools[tool.name] = tool.model_dump(mode="json", by_alias=True)
            if len(json.dumps(self._tools, allow_nan=False).encode()) > MAX_CATALOG_BYTES:
                raise RuntimeError("native tool catalog exceeds 4 MiB")
            cursor = page.nextCursor
            if not cursor:
                return
            if cursor in seen_cursors:
                raise RuntimeError("native tool pagination repeated its cursor")
            seen_cursors.add(cursor)
        raise RuntimeError("native tool catalog exceeds 32 pages")

    async def _owner(self) -> None:
        self._loop, self._owner_task = asyncio.get_running_loop(), asyncio.current_task()
        self._queue = asyncio.Queue()
        current: concurrent.futures.Future | None = None
        try:
            # AnyIO context creation and teardown must remain in this same task.
            with open(os.devnull, "w", encoding="utf-8") as stderr:
                async with stdio_client(self._parameters(), errlog=stderr) as (read, write):
                    if not callable(getattr(read, "statistics", None)):
                        raise RuntimeError("native stdout transport does not expose its public EOF observation")
                    self._read_stream = read
                    async with ClientSession(read, write) as session:
                        # One deadline includes initialize and the entire catalog,
                        # rather than renewing the budget for each empty page.
                        await asyncio.wait_for(self._initialize(session), self.config.timeout)
                        if self._state != "starting":
                            return
                        self._state = "ready"
                        self._ready.set()
                        while True:
                            request = await self._queue.get()
                            if request is None:
                                break
                            name, arguments, current = request
                            try:
                                result = await asyncio.wait_for(session.call_tool(name, arguments), self.config.timeout)
                                payload = result.model_dump(mode="json", by_alias=True)
                                if len(json.dumps(payload, allow_nan=False).encode()) > MAX_RESPONSE_BYTES:
                                    raise ValueError("native result exceeds 16 MiB")
                                if not current.done():
                                    current.set_result(payload)
                            except BaseException:
                                self._state = "indeterminate"
                                if not current.done():
                                    current.set_exception(
                                        NativeOutcomeUnknown("native call outcome is unknown; never auto-replay")
                                    )
                                break
                            finally:
                                current = None
        finally:
            if current is not None and not current.done():
                current.set_exception(NativeOutcomeUnknown("native session closed before a complete result"))
            if self._queue is not None:
                while not self._queue.empty():
                    pending = self._queue.get_nowait()
                    if pending is not None and not pending[2].done():
                        pending[2].set_exception(
                            NativeOutcomeUnknown("native session closed; queued calls were not replayed")
                        )

    def list_tools(self) -> list[dict]:
        with self._lock:
            self._start()
            return copy.deepcopy(list(self._tools.values()))

    def describe_tool(self, name: str) -> dict:
        with self._lock:
            self._start()
            if name not in self._tools:
                raise ValueError("tool was not advertised by the installed native server")
            return copy.deepcopy(self._tools[name])

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict:
        with self._lock:
            arguments = {} if arguments is None else copy.deepcopy(arguments)
            if (
                not isinstance(arguments, dict)
                or len(json.dumps(arguments, allow_nan=False).encode()) > MAX_ARGUMENT_BYTES
            ):
                raise ValueError("native arguments must be a JSON object of at most 1 MiB")
            self._start()
            if name not in self._tools:
                raise ValueError("tool was not advertised by the installed native server")
            validate_arguments(self._tools[name]["inputSchema"], arguments)
            self._refresh_peer_state()
            if self._state != "ready":
                raise RuntimeError("native session is " + self._state + "; no request was submitted")
            assert self._loop is not None and self._queue is not None
            future: concurrent.futures.Future = concurrent.futures.Future()

            def submit():
                if self._state != "ready" or self._owner_task is None or self._owner_task.done():
                    if not future.done():
                        future.set_exception(
                            RuntimeError("native session closed before request submission; no call sent")
                        )
                    return
                self._inflight.set()
                self._queue.put_nowait((name, arguments, future))

            try:
                try:
                    self._loop.call_soon_threadsafe(submit)
                except RuntimeError as exc:
                    self._state = "indeterminate"
                    raise RuntimeError("native owner stopped before request submission; no call sent") from exc
                return future.result(timeout=self.config.timeout + 5)
            except concurrent.futures.TimeoutError as exc:
                self._state = "indeterminate"
                self._cancel_owner()
                raise NativeOutcomeUnknown("native call did not finish; session reuse is revoked") from exc
            finally:
                self._inflight.clear()

    def invalidate(self, reason: str = "native output could not be verified") -> None:
        """Revoke use after a product's uncertain publication/readback result."""
        with self._lock:
            if self._state == "closed":
                return
            self.invalidation_reason = str(reason)[:240]
            self._state = "indeterminate"
            self._cancel_owner()

    def close(self) -> None:
        with self._lock:
            if self._state == "closed":
                return
            prior = self._state
            self._state = "closing"
            if self._loop is not None and self._loop.is_running() and self._queue is not None:
                if prior in {"starting", "indeterminate"}:
                    self._cancel_owner()
                else:
                    try:
                        self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
                    except RuntimeError:
                        pass
            if self._thread is not None:
                self._thread.join(timeout=self.config.timeout + 10)
                if self._thread.is_alive():
                    self._state = "indeterminate"
                    raise RuntimeError("owned native child shutdown remains pending")
            self._state = "closed"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
