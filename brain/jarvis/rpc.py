import asyncio
import itertools
import json
import logging
from typing import Any, Awaitable, Callable

log = logging.getLogger("jarvis.rpc")

Handler = Callable[[dict], Awaitable[Any]]
STREAM_LIMIT = 128 * 1024 * 1024


class RPCError(Exception):
    def __init__(self, message: str, code: int = -32000):
        super().__init__(message)
        self.code = code


class Peer:
    def __init__(self, reader: asyncio.StreamReader, writer, handlers: dict[str, Handler] | None = None,
                 on_notify: Callable[[str, dict], Awaitable[None]] | None = None, name: str = "peer"):
        self.reader = reader
        self.writer = writer
        self.handlers = handlers or {}
        self.on_notify = on_notify
        self.name = name
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()
        self.closed = asyncio.Event()

    async def _send(self, obj: dict) -> None:
        data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        async with self._write_lock:
            self.writer.write(data)
            await self.writer.drain()

    async def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        if self.closed.is_set():
            raise RPCError(f"{self.name} connection closed")
        mid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        await self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        try:
            return await asyncio.wait_for(fut, timeout) if timeout else await fut
        finally:
            self._pending.pop(mid, None)

    async def notify(self, method: str, params: dict | None = None) -> None:
        if self.closed.is_set():
            return
        try:
            await self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})
        except (ConnectionError, BrokenPipeError):
            self.closed.set()

    async def _handle_request(self, msg: dict) -> None:
        mid, method = msg.get("id"), msg.get("method", "")
        handler = self.handlers.get(method)
        try:
            if handler is None:
                raise RPCError(f"unknown method {method}", -32601)
            result = await handler(msg.get("params") or {})
            await self._send({"jsonrpc": "2.0", "id": mid, "result": result if result is not None else {}})
        except RPCError as e:
            await self._send({"jsonrpc": "2.0", "id": mid, "error": {"code": e.code, "message": str(e)}})
        except Exception as e:
            log.exception("handler %s failed", method)
            await self._send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": str(e)}})

    async def serve(self) -> None:
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    log.warning("%s: bad json line", self.name)
                    continue
                if "method" in msg:
                    if "id" in msg and msg["id"] is not None:
                        asyncio.create_task(self._handle_request(msg))
                    elif self.on_notify:
                        asyncio.create_task(self.on_notify(msg["method"], msg.get("params") or {}))
                elif "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if "error" in msg:
                            err = msg["error"] or {}
                            fut.set_exception(RPCError(err.get("message", "error"), err.get("code", -32000)))
                        else:
                            fut.set_result(msg.get("result"))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.closed.set()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RPCError(f"{self.name} connection closed"))
