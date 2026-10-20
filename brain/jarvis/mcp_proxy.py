import asyncio
import json
import os
import sys

from .rpc import STREAM_LIMIT, Peer, RPCError

SERVER_INFO = {"name": "jarvis", "version": "0.1.0"}


async def main_async() -> None:
    sock = os.environ["JARVIS_BRIDGE_SOCKET"]
    token = os.environ["JARVIS_TASK_TOKEN"]
    reader, writer = await asyncio.open_unix_connection(sock, limit=STREAM_LIMIT)
    bridge = Peer(reader, writer, name="bridge")
    asyncio.create_task(bridge.serve())

    loop = asyncio.get_running_loop()
    stdin = asyncio.StreamReader(limit=STREAM_LIMIT)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stdin), sys.stdin)
    out_lock = asyncio.Lock()

    async def send(obj: dict) -> None:
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        async with out_lock:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()

    async def handle(msg: dict) -> None:
        mid = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                }
            elif method == "tools/list":
                result = await bridge.request("tools.list", {"token": token}, timeout=30)
            elif method == "tools/call":
                result = await bridge.request("tools.call", {"token": token, "name": params.get("name", ""),
                                                             "arguments": params.get("arguments") or {}})
            elif method == "ping":
                result = {}
            elif mid is None:
                return
            else:
                await send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})
                return
            if mid is not None:
                await send({"jsonrpc": "2.0", "id": mid, "result": result})
        except RPCError as e:
            if mid is not None:
                await send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"Jarvis error: {e}"}],
                                                                    "isError": True}})

    while True:
        line = await stdin.readline()
        if not line:
            break
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        asyncio.create_task(handle(msg))


def main() -> None:
    try:
        asyncio.run(main_async())
    except (KeyboardInterrupt, BrokenPipeError):
        pass


if __name__ == "__main__":
    main()
