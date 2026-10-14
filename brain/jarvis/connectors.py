from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import webbrowser
import html
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from .policy import DESTRUCTIVE, EXTERNAL, READ, Assessment
from .tools.base import Prepared, Tool, ToolContext, ToolOutput, clip, untrusted

log = logging.getLogger("jarvis.connectors")

CALLBACK_PORT = 38729
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}/callback"
REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers"
MAX_NAME = 48

CATALOG: list[dict] = [
    {"id": "atlassian", "name": "Jira & Confluence", "transport": "http", "url": "https://mcp.atlassian.com/v1/mcp", "auth": "oauth",
     "description": "Search, create and update Jira issues; read Confluence pages."},
    {"id": "github", "name": "GitHub", "transport": "http", "url": "https://api.githubcopilot.com/mcp/", "auth": "token",
     "description": "Repos, pull requests, issues, code search.", "token_hint": "GitHub personal access token",
     "token_url": "https://github.com/settings/personal-access-tokens"},
    {"id": "notion", "name": "Notion", "transport": "http", "url": "https://mcp.notion.com/mcp", "auth": "oauth",
     "description": "Search and edit Notion pages and databases."},
    {"id": "linear", "name": "Linear", "transport": "http", "url": "https://mcp.linear.app/mcp", "auth": "oauth",
     "description": "Issues, projects and cycles in Linear."},
    {"id": "asana", "name": "Asana", "transport": "sse", "url": "https://mcp.asana.com/sse", "auth": "oauth",
     "description": "Tasks and projects in Asana."},
    {"id": "figma", "name": "Figma", "transport": "http", "url": "https://mcp.figma.com/mcp", "auth": "oauth",
     "description": "Read Figma designs and components."},
    {"id": "monday", "name": "monday.com", "transport": "http", "url": "https://mcp.monday.com/mcp", "auth": "oauth",
     "description": "Boards and items in monday.com."},
    {"id": "intercom", "name": "Intercom", "transport": "http", "url": "https://mcp.intercom.com/mcp", "auth": "oauth",
     "description": "Conversations and contacts in Intercom."},
    {"id": "canva", "name": "Canva", "transport": "http", "url": "https://mcp.canva.com/mcp", "auth": "oauth",
     "description": "Create and find Canva designs."},
    {"id": "box", "name": "Box", "transport": "http", "url": "https://mcp.box.com", "auth": "oauth", "description": "Files in Box."},
]


class NeedsSignIn(Exception):
    pass


def registry_entry(s: dict) -> dict | None:
    full = s.get("name", "")
    publisher, _, short = full.partition("/")
    short = short or publisher
    desc = (s.get("description") or "")[:160]
    entry = {"id": _slug(short), "name": s.get("title") or short.replace("-", " ").title(), "_short": short.lower(),
             "description": f"{desc} · by {publisher}" if desc else f"by {publisher}"}
    for r in s.get("remotes") or []:
        secret = [h for h in r.get("headers") or [] if h.get("isRequired")]
        if any(h.get("name", "").lower() != "authorization" for h in secret):
            continue
        entry.update({"transport": "sse" if r.get("type") == "sse" else "http", "url": r.get("url", ""),
                      "auth": "token" if secret else "oauth"})
        if secret:
            entry["token_hint"] = (secret[0].get("description") or "Access token")[:80]
        return entry if entry["url"].startswith("https://") else None
    for pkg in s.get("packages") or []:
        reg = pkg.get("registryType") or pkg.get("registry_type")
        ident = pkg.get("identifier", "")
        if (pkg.get("transport") or {}).get("type", "stdio") != "stdio" or not ident:
            continue
        if reg == "npm":
            entry.update({"transport": "stdio", "command": "npx", "args": ["-y", ident]})
        elif reg == "pypi":
            entry.update({"transport": "stdio", "command": "uvx", "args": [ident]})
        else:
            continue
        needed = [v for v in pkg.get("environmentVariables") or [] if v.get("isRequired")]
        if len(needed) > 1:
            return None
        if needed:
            entry.update({"auth": "token", "token_env": needed[0].get("name", ""),
                          "token_hint": (needed[0].get("description") or needed[0].get("name", ""))[:80]})
        else:
            entry["auth"] = "none"
        return entry
    return None


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_")[:24] or "conn"


class FileTokenStorage(TokenStorage):
    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data))
        os.chmod(self.path, 0o600)

    async def get_tokens(self) -> OAuthToken | None:
        t = self._read().get("tokens")
        return OAuthToken.model_validate(t) if t else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        d = self._read()
        d["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        self._write(d)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        c = self._read().get("client")
        return OAuthClientInformationFull.model_validate(c) if c else None

    async def set_client_info(self, info: OAuthClientInformationFull) -> None:
        d = self._read()
        d["client"] = info.model_dump(mode="json", exclude_none=True)
        self._write(d)

    def has_tokens(self) -> bool:
        return bool(self._read().get("tokens"))

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


class CallbackServer:
    def __init__(self):
        self.pending: dict[str, asyncio.Future] = {}
        self.server: asyncio.base_events.Server | None = None

    async def expect(self, auth_url: str) -> None:
        if self.server is None:
            self.server = await asyncio.start_server(self._handle, "localhost", CALLBACK_PORT)
        state = (parse_qs(urlparse(auth_url).query).get("state") or [""])[0]
        self.pending[state] = asyncio.get_running_loop().create_future()

    async def _handle(self, reader, writer) -> None:
        try:
            line = (await reader.readline()).decode(errors="replace")
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass
            path = line.split(" ")[1] if " " in line else "/"
            q = parse_qs(urlparse(path).query)
            state = (q.get("state") or [""])[0]
            fut = self.pending.get(state) or (next(iter(self.pending.values())) if len(self.pending) == 1 else None)
            ok = "code" in q and fut is not None
            if ok:
                body = "<h2>Jarvis is connected.</h2><p>You can close this tab and go back to Jarvis.</p>"
            else:
                why = (q.get("error_description") or q.get("error") or ["this sign-in link has expired"])[0]
                body = f"<h2>Sign-in didn't complete.</h2><p>{html.escape(why)}</p>"
            data = body.encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n"
                         + f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            await writer.drain()
            if fut is not None and not fut.done():
                if ok:
                    fut.set_result(AuthorizationCodeResult(code=q["code"][0], state=state or None, iss=(q.get("iss") or [None])[0]))
                elif "error" in q:
                    fut.set_exception(NeedsSignIn(q["error"][0]))
        finally:
            writer.close()

    async def wait(self, timeout: float = 300) -> AuthorizationCodeResult:
        if not self.pending:
            raise NeedsSignIn("sign-in was not started")
        state, fut = next(reversed(self.pending.items()))
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise NeedsSignIn("sign-in timed out") from None
        finally:
            self.pending.pop(state, None)


@dataclass
class Conn:
    cfg: dict
    status: str = "off"
    error: str = ""
    tools: list = field(default_factory=list)
    session: ClientSession | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def id(self) -> str:
        return self.cfg["id"]

    @property
    def name(self) -> str:
        return self.cfg.get("name") or self.id


class ConnectorHub:
    def __init__(self, home: Path):
        self.home = home
        self.path = home / "connectors.json"
        self.oauth_dir = home / "oauth"
        self.conns: dict[str, Conn] = {}
        self.callback = CallbackServer()
        for c in self._load():
            self.conns[c["id"]] = Conn(cfg=c)

    def _load(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text()).get("connectors", [])
        except (OSError, json.JSONDecodeError):
            return []

    def save(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"connectors": [c.cfg for c in self.conns.values()]}, indent=2))
        os.chmod(self.path, 0o600)

    def storage(self, cid: str) -> FileTokenStorage:
        return FileTokenStorage(self.oauth_dir / f"{cid}.json")

    def _token(self, cid: str) -> str | None:
        try:
            out = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", f"jarvis-connector-{cid}", "-w"],
                                 capture_output=True, text=True, timeout=5)
            return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    def set_token(self, cid: str, token: str) -> bool:
        out = subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-a", os.environ.get("USER", "jarvis"),
                              "-s", f"jarvis-connector-{cid}", "-w", token.strip()], capture_output=True, timeout=5)
        return out.returncode == 0

    def public(self) -> list[dict]:
        out = []
        for c in self.conns.values():
            auth = c.cfg.get("auth", "none")
            signed_in = (self.storage(c.id).has_tokens() if auth == "oauth" else bool(self._token(c.id)) if auth == "token" else True)
            out.append({"id": c.id, "name": c.name, "enabled": c.cfg.get("enabled", True), "status": c.status, "error": c.error[:300],
                        "tools": len(c.tools), "auth": auth, "signed_in": signed_in, "transport": c.cfg.get("transport"),
                        "url": c.cfg.get("url", ""), "command": " ".join([c.cfg.get("command", "")] + c.cfg.get("args", [])).strip(),
                        "description": c.cfg.get("description", ""), "token_url": c.cfg.get("token_url", ""),
                        "token_hint": c.cfg.get("token_hint", "")})
        return out

    def catalog(self) -> list[dict]:
        return [{**c, "added": c["id"] in self.conns} for c in CATALOG]

    async def search_registry(self, query: str) -> list[dict]:
        q = query.strip().lower()
        variants = list(dict.fromkeys([q, q.replace(" ", "-"), q.replace(" ", "")]))
        items: list[dict] = []
        async with httpx.AsyncClient(timeout=10) as client:
            for v in variants:
                try:
                    r = await client.get(REGISTRY, params={"search": v, "limit": 60})
                    r.raise_for_status()
                    items.extend(r.json().get("servers", []))
                except (httpx.HTTPError, ValueError):
                    continue
        seen, out = set(), []
        for item in items:
            s = item.get("server", item)
            meta = (item.get("_meta") or {}).get("io.modelcontextprotocol.registry/official") or {}
            if meta.get("isLatest") is False or meta.get("status") not in (None, "active"):
                continue
            full = s.get("name", "")
            if not full or full in seen:
                continue
            entry = registry_entry(s)
            if entry is None:
                continue
            seen.add(full)
            out.append(entry)
        words = [w for w in re.split(r"[\s-]+", q) if w]
        out.sort(key=lambda e: (-sum(w in e["_short"] for w in words), e["transport"] == "stdio", len(e["_short"])))
        for e in out:
            e.pop("_short", None)
            e["added"] = e["id"] in self.conns
        return out[:25]

    def importable_from_claude(self) -> list[dict]:
        try:
            data = json.loads((Path.home() / ".claude.json").read_text())
        except (OSError, json.JSONDecodeError):
            return []
        found = []
        servers = dict(data.get("mcpServers") or {})
        for name, s in servers.items():
            t = s.get("type", "stdio")
            if t == "stdio" and s.get("command"):
                found.append({"id": _slug(name), "name": name, "transport": "stdio", "command": s["command"], "args": s.get("args", []),
                              "env": s.get("env", {}), "auth": "none", "description": "Imported from Claude Code"})
            elif t in ("http", "sse") and s.get("url"):
                found.append({"id": _slug(name), "name": name, "transport": t, "url": s["url"], "headers": s.get("headers", {}),
                              "auth": "none" if s.get("headers") else "oauth", "description": "Imported from Claude Code"})
        return [f for f in found if f["id"] not in self.conns]

    def add(self, cfg: dict) -> dict:
        cfg = dict(cfg)
        cfg["id"] = _slug(cfg.get("id") or cfg.get("name") or "conn")
        base, n = cfg["id"], 2
        while cfg["id"] in self.conns and self.conns[cfg["id"]].cfg != cfg:
            cfg["id"] = f"{base}{n}"
            n += 1
        cfg.setdefault("enabled", True)
        cfg.pop("added", None)
        self.conns[cfg["id"]] = Conn(cfg=cfg)
        self.save()
        return cfg

    async def remove(self, cid: str) -> None:
        await self.disconnect(cid)
        self.conns.pop(cid, None)
        self.storage(cid).clear()
        self.save()

    async def disconnect(self, cid: str) -> None:
        c = self.conns.get(cid)
        if not c or not c.task:
            return
        task, c.task = c.task, None
        c.stop.set()
        if c.status != "connected":
            task.cancel()
        try:
            await asyncio.wait_for(task, 5)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
        c.session, c.tools, c.status = None, [], "off"

    async def connect(self, cid: str, interactive: bool) -> dict:
        c = self.conns[cid]
        async with c.lock:
            if c.status == "connected" and c.session is not None:
                return {"status": c.status, "error": "", "tools": len(c.tools)}
            await self.disconnect(cid)
            c.stop = asyncio.Event()
            ready = c.ready = asyncio.Event()
            c.status, c.error = "connecting", ""
            c.task = asyncio.create_task(self._run(c, interactive))
        try:
            await asyncio.wait_for(ready.wait(), 330 if interactive else 45)
        except asyncio.TimeoutError:
            if c.ready is ready and c.status == "connecting":
                c.status, c.error = "error", "timed out connecting"
        return {"status": c.status, "error": c.error, "tools": len(c.tools)}

    def _oauth(self, c: Conn, interactive: bool) -> OAuthClientProvider:
        async def redirect(url: str) -> None:
            if not interactive:
                raise NeedsSignIn("sign-in required")
            await self.callback.expect(url)
            webbrowser.open(url)

        async def callback() -> AuthorizationCodeResult:
            return await self.callback.wait()

        meta = OAuthClientMetadata(client_name="Jarvis (personal Mac agent)", redirect_uris=[REDIRECT_URI],
                                   grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                                   token_endpoint_auth_method="none")
        return OAuthClientProvider(server_url=c.cfg["url"], client_metadata=meta, storage=self.storage(c.id),
                                   redirect_handler=redirect, callback_handler=callback)

    async def _run(self, c: Conn, interactive: bool) -> None:
        cfg = c.cfg
        ready = c.ready
        try:
            async with AsyncExitStack() as stack:
                transport = cfg.get("transport", "http")
                if transport == "stdio":
                    env = {**os.environ, **(cfg.get("env") or {})}
                    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "")
                    if cfg.get("auth") == "token" and cfg.get("token_env"):
                        tok = self._token(c.id)
                        if not tok:
                            raise NeedsSignIn("add a token")
                        env[cfg["token_env"]] = tok
                    params = StdioServerParameters(command=cfg["command"], args=cfg.get("args", []), env=env)
                    streams = await stack.enter_async_context(stdio_client(params))
                else:
                    headers = dict(cfg.get("headers") or {})
                    auth = None
                    if cfg.get("auth") == "token":
                        tok = self._token(c.id)
                        if not tok:
                            raise NeedsSignIn("add a token")
                        headers["Authorization"] = f"Bearer {tok}"
                    elif cfg.get("auth") == "oauth":
                        if not interactive and not self.storage(c.id).has_tokens():
                            raise NeedsSignIn("sign-in required")
                        auth = self._oauth(c, interactive)
                    if transport == "sse":
                        streams = await stack.enter_async_context(sse_client(cfg["url"], headers=headers, auth=auth, timeout=30))
                    else:
                        client = create_mcp_http_client(headers=headers, auth=auth, timeout=httpx.Timeout(60.0, read=300.0))
                        await stack.enter_async_context(client)
                        streams = await stack.enter_async_context(streamable_http_client(cfg["url"], http_client=client))
                read, write = streams[0], streams[1]
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
                c.tools = list(listed.tools)
                c.session = session
                c.status = "connected"
                ready.set()
                log.info("connector %s connected (%d tools)", c.id, len(c.tools))
                await c.stop.wait()
        except NeedsSignIn as e:
            c.status, c.error = "needs_sign_in", str(e)
        except asyncio.CancelledError:
            c.status = "off"
            raise
        except BaseException as e:
            msg = str(e) or type(e).__name__
            if isinstance(e, BaseExceptionGroup):
                msg = "; ".join(str(x) for x in e.exceptions)[:300]
            c.status = "needs_sign_in" if "401" in msg or "nauthorized" in msg or "sign-in" in msg else "error"
            c.error = msg[:300]
            log.warning("connector %s failed: %s", c.id, msg[:300])
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            c.session = None
            if c.status == "connected":
                c.status = "off"
            ready.set()

    def tool_entries(self) -> list[tuple[Conn, object]]:
        out = []
        for c in sorted(self.conns.values(), key=lambda c: c.id):
            if c.status == "connected" and c.cfg.get("enabled", True):
                out.extend((c, t) for t in sorted(c.tools, key=lambda t: t.name))
        return out

    def connected(self) -> list[tuple[str, str]]:
        return [(c.name, c.id) for c in self.conns.values() if c.status == "connected" and c.cfg.get("enabled", True)]

    async def call(self, cid: str, tool: str, args: dict) -> ToolOutput:
        c = self.conns.get(cid)
        if c is None:
            return ToolOutput(f"The {cid} connector was removed.", ok=False)
        if c.session is None:
            await self.connect(cid, interactive=False)
        if c.session is None:
            return ToolOutput(f"{c.name} isn't connected ({c.status}: {c.error}). The user can reconnect it in Settings → Connectors.", ok=False)
        try:
            result = await c.session.call_tool(tool, args, read_timeout_seconds=180)
        except Exception as e:
            if isinstance(e, MCPError) and e.code != CONNECTION_CLOSED:
                raise
            log.warning("connector %s call failed (%s); reconnecting once", c.id, type(e).__name__)
            await self.disconnect(cid)
            await self.connect(cid, interactive=False)
            if c.session is None:
                return ToolOutput(f"{c.name} disconnected and couldn't reconnect ({c.status}: {c.error}).", ok=False)
            result = await c.session.call_tool(tool, args, read_timeout_seconds=180)
        parts, images = [], []
        for item in getattr(result, "content", []) or []:
            t = getattr(item, "type", "")
            if t == "text":
                parts.append(item.text)
            elif t == "image":
                images.append({"type": "image", "source": {"type": "base64", "media_type": item.mime_type, "data": item.data}})
            elif t == "resource":
                res = getattr(item, "resource", None)
                parts.append(getattr(res, "text", "") or f"[resource {getattr(res, 'uri', '')}]")
        if not parts and getattr(result, "structured_content", None):
            parts.append(json.dumps(result.structured_content)[:20000])
        text = clip("\n".join(parts) or "(no content)", 12000, 8000)
        ok = not getattr(result, "is_error", False)
        body = untrusted(text, c.name)
        if images:
            return ToolOutput([{"type": "text", "text": body}] + images, text.splitlines()[0][:140] if text else "", ok=ok, external=True)
        return ToolOutput(body, " ".join(text.split())[:140], ok=ok, external=True)


READ_PREFIX = re.compile(r"^(get|list|search|read|fetch|find|lookup|query|describe|view|show|retrieve|count|check)", re.I)
EXTERNAL_WORDS = re.compile(r"(delete|remove|merge|send|publish|post|comment|reply|message|email|invite|share|close|archive|"
                            r"destroy|revoke|transfer|pay|purchase)", re.I)


SQL_READ = re.compile(r"^\s*(select|with|explain|show|describe|desc|values|table)\b", re.I)
SQL_WRITE = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|merge|copy|call|do|vacuum|reindex|cluster|"
                       r"refresh|lock|comment|set|reset|prepare|execute|into)\b", re.I)


def read_only_sql(inp: dict | None) -> bool:
    for key in ("sql", "query", "statement"):
        v = (inp or {}).get(key)
        if isinstance(v, str) and v.strip():
            body = v.strip().rstrip(";")
            return ";" not in body and bool(SQL_READ.match(body)) and not SQL_WRITE.search(body)
    return False


def classify(conn: Conn, tool, inp: dict | None = None) -> Assessment:
    ann = getattr(tool, "annotations", None)
    name = tool.name
    if ann is not None and getattr(ann, "read_only_hint", None) is True:
        return Assessment(READ)
    if re.search(r"(query|sql)", name, re.I) and read_only_sql(inp):
        return Assessment(READ)
    if READ_PREFIX.match(name) or "search" in name.lower():
        return Assessment(READ)
    if EXTERNAL_WORDS.search(name) or (ann is not None and getattr(ann, "destructive_hint", None) is True):
        return Assessment(EXTERNAL, f"changes data in {conn.name}")
    return Assessment(DESTRUCTIVE, f"changes data in {conn.name}", always_key=f"mcp:{conn.id}:{name}")


class ConnectorTool(Tool):
    def __init__(self, hub: ConnectorHub, conn: Conn, tool, name: str):
        self.hub = hub
        self.conn = conn
        self.tool = tool
        self.name = name
        desc = (tool.description or getattr(tool, "title", None) or tool.name or "").strip()
        self.description = f"[{conn.name}] {desc}"[:1024]
        schema = {k: v for k, v in dict(tool.input_schema or {}).items() if k != "$schema"}
        schema["type"] = "object"
        schema.setdefault("properties", {})
        self.input_schema = schema

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        label = (getattr(self.tool, "title", None) or self.tool.name).replace("_", " ")
        detail = ", ".join(f"{k}={str(v)[:60]}" for k, v in list(inp.items())[:4])
        return Prepared(title=f"{self.conn.name}: {label}", detail=detail, icon="puzzlepiece.extension",
                        assessment=classify(self.conn, self.tool, inp), approval_title=f"Let Jarvis {label} in {self.conn.name}?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        return await self.hub.call(self.conn.id, self.tool.name, inp)


DIRECT_BUDGET = 8000


def _schema_size(tool) -> int:
    return len(tool.name) + len(tool.description or "") + len(json.dumps(tool.input_schema or {}))


def lazy_mode(hub: ConnectorHub | None) -> bool:
    return bool(hub) and sum(_schema_size(t) for _, t in hub.tool_entries()) > DIRECT_BUDGET


def build_tools(hub: ConnectorHub | None, taken: set[str]) -> list[Tool]:
    if hub is None or not hub.tool_entries():
        return []
    if lazy_mode(hub):
        return [ConnectorGateway(hub)]
    out, used = [], set(taken)
    for conn, tool in hub.tool_entries():
        base = re.sub(r"[^A-Za-z0-9_-]", "_", f"{conn.id}__{tool.name}")[:MAX_NAME]
        name, n = base, 2
        while name in used:
            name = f"{base[:MAX_NAME - 3]}_{n}"
            n += 1
        used.add(name)
        out.append(ConnectorTool(hub, conn, tool, name))
    return out


def prompt_services(hub: ConnectorHub | None) -> str:
    if not hub or not hub.tool_entries():
        return ""
    if not lazy_mode(hub):
        names = ", ".join(f"{c.name} (tools named `{c.id}__<tool>`)" for c in sorted(hub.conns.values(), key=lambda c: c.id)
                          if c.status == "connected" and c.cfg.get("enabled", True))
        return f"The user has connected: {names}."
    rows = []
    for c in sorted(hub.conns.values(), key=lambda c: c.id):
        if c.status == "connected" and c.cfg.get("enabled", True):
            rows.append(f"- {c.name} (id `{c.id}`): " + ", ".join(sorted(t.name for t in c.tools)))
    return ("The user has connected these services; use them through the `connector` tool (`describe` a tool to see its inputs, "
            "then `call` it — or call directly when the inputs are obvious):\n" + "\n".join(rows))


class ConnectorGateway(Tool):
    name = "connector"
    description = (
        "Use the user's connected services (see the Connectors section). `describe` (connector, tool) returns a tool's purpose "
        "and input schema; `call` (connector, tool, arguments) runs it; `tools` (connector) lists its tools with one-line "
        "descriptions."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["tools", "describe", "call"]},
            "connector": {"type": "string"},
            "tool": {"type": "string"},
            "arguments": {"type": "object"},
        },
        "required": ["action", "connector"],
    }

    def __init__(self, hub: ConnectorHub):
        self.hub = hub

    def _find(self, cid: str, tool: str | None):
        conn = self.hub.conns.get(cid) or next((c for c in self.hub.conns.values() if c.name.lower() == str(cid).lower()), None)
        if conn is None:
            return None, None
        t = next((x for x in conn.tools if x.name == tool), None) if tool else None
        return conn, t

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        conn, tool = self._find(inp.get("connector", ""), inp.get("tool"))
        cname = conn.name if conn else inp.get("connector", "")
        if inp.get("action") != "call" or tool is None:
            label = f"Look up {cname} tools" if inp.get("action") != "describe" else f"Look up {cname}: {inp.get('tool', '')}"
            return Prepared(title=label, icon="puzzlepiece.extension", assessment=Assessment(READ))
        args = inp.get("arguments") or {}
        label = (getattr(tool, "title", None) or tool.name).replace("_", " ")
        detail = ", ".join(f"{k}={str(v)[:60]}" for k, v in list(args.items())[:4])
        return Prepared(title=f"{cname}: {label}", detail=detail, icon="puzzlepiece.extension", assessment=classify(conn, tool, args),
                        approval_title=f"Let Jarvis {label} in {cname}?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        conn, tool = self._find(inp.get("connector", ""), inp.get("tool"))
        if conn is None:
            return ToolOutput(f"No connected service “{inp.get('connector')}”.", ok=False)
        if a == "tools":
            rows = [f"- {t.name}: {((t.description or '').strip().split(chr(10))[0])[:140]}" for t in conn.tools]
            return ToolOutput("\n".join(rows) or "no tools", f"{len(rows)} tools")
        if tool is None:
            return ToolOutput(f"{conn.name} has no tool “{inp.get('tool')}”. Tools: {', '.join(t.name for t in conn.tools)}", ok=False)
        if a == "describe":
            schema = {k: v for k, v in dict(tool.input_schema or {}).items() if k != "$schema"}
            return ToolOutput(f"{tool.name}: {(tool.description or '').strip()[:1500]}\ninput schema: {json.dumps(schema)[:4000]}", tool.name)
        return await self.hub.call(conn.id, tool.name, inp.get("arguments") or {})
