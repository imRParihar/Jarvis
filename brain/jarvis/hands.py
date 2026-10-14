import asyncio
import os
from pathlib import Path
from typing import Any

from .rpc import STREAM_LIMIT, Peer, RPCError

SUPPORT = Path.home() / "Library/Application Support/Jarvis"


class HandsError(Exception):
    pass


class Hands:
    def __init__(self, socket_path: str | None = None, token: str | None = None):
        self.socket_path = socket_path or os.environ.get("JARVIS_HANDS_SOCKET") or str(SUPPORT / "hands.sock")
        self._token = token or os.environ.pop("JARVIS_HANDS_TOKEN", None)
        self._fixed_token = self._token is not None
        self.peer: Peer | None = None
        self._serve_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.methods: list[str] = []

    def _read_token(self) -> str:
        if self._token:
            return self._token
        return (SUPPORT / "hands.token").read_text().strip()

    async def connect(self, retries: int = 1, delay: float = 1.0) -> None:
        last: Exception | None = None
        for _ in range(max(1, retries)):
            try:
                reader, writer = await asyncio.open_unix_connection(self.socket_path, limit=STREAM_LIMIT)
                self.peer = Peer(reader, writer, name="hands")
                self._serve_task = asyncio.create_task(self.peer.serve())
                hello = await self.peer.request("hello", {"token": self._read_token()}, timeout=5)
                self.methods = hello.get("methods", [])
                return
            except (OSError, RPCError, asyncio.TimeoutError, FileNotFoundError) as e:
                last = e
                if not self._fixed_token:
                    self._token = None
                await asyncio.sleep(delay)
        raise HandsError(f"cannot reach Jarvis.app hands at {self.socket_path}: {last}")

    async def call(self, method: str, _timeout: float = 60, **params: Any) -> Any:
        async with self._lock:
            if self.peer is None or self.peer.closed.is_set():
                await self.connect(retries=3)
        try:
            return await self.peer.request(method, params, timeout=_timeout)
        except RPCError as e:
            if "connection closed" in str(e):
                await self.connect(retries=3)
                try:
                    return await self.peer.request(method, params, timeout=_timeout)
                except RPCError as e2:
                    raise HandsError(str(e2)) from e2
            raise HandsError(str(e)) from e
        except asyncio.TimeoutError as e:
            raise HandsError(f"{method} timed out after {_timeout}s") from e
