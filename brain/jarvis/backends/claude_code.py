from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .. import prompts
from ..hands import HandsError
from ..rpc import STREAM_LIMIT, Peer, RPCError
from ..tools import ESCALATE_SPEC, FAST_TOOLS, ToolContext
from ..tools.computer import COMPUTER_ACTIONS, computer_spec
from ..tools.shell import user_env
from ..trace import CCTraceBuilder

if TYPE_CHECKING:
    from ..agent import Agent, TaskStats
    from ..ui import UI

log = logging.getLogger("jarvis.claude_code")

CC_ADDENDUM = """

# Tools in this session
Your Jarvis tools are exposed through MCP with the prefix `mcp__jarvis__`: mcp__jarvis__shell, mcp__jarvis__files, mcp__jarvis__apps, mcp__jarvis__browser, mcp__jarvis__ui, mcp__jarvis__applescript, mcp__jarvis__system, mcp__jarvis__memory, mcp__jarvis__delegate_code, mcp__jarvis__confirm, mcp__jarvis__ask_user. The screen tool is mcp__jarvis__computer — pass an `action` (screenshot, zoom, left_click, type, key, scroll, …). For current information from the web use WebSearch and WebFetch. When this document mentions a tool by its short name (e.g. `shell`, `ui`, `confirm`), use the mcp__jarvis__ version."""


def _to_mcp_content(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content or "(empty)"}]
    out = []
    for b in content:
        if b.get("type") == "image":
            src = b.get("source", {})
            out.append({"type": "image", "data": src.get("data", ""), "mimeType": src.get("media_type", "image/png")})
        elif b.get("type") == "text":
            out.append({"type": "text", "text": b.get("text", "")})
    return out or [{"type": "text", "text": "(empty)"}]


QUICK_MODEL = "haiku"


@dataclass
class Binding:
    agent: "Agent"
    ctx: ToolContext
    ui: "UI"
    cancel: asyncio.Event
    stats: "TaskStats"
    max_steps: int
    busy: asyncio.Lock = field(default_factory=asyncio.Lock)
    tracer: object = None
    quick: bool = False
    escalated: str | None = None
    escalate: asyncio.Event = field(default_factory=asyncio.Event)


class ToolBridge:
    _shared: dict[str, "ToolBridge"] = {}

    @classmethod
    def shared(cls, path: Path) -> "ToolBridge":
        key = str(path)
        if key not in cls._shared:
            cls._shared[key] = cls(path)
        return cls._shared[key]

    def __init__(self, path: Path):
        self.path = path
        self.bindings: dict[str, Binding] = {}
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        if self._server is not None:
            return
        if self.path.exists():
            self.path.unlink()
        self._server = await asyncio.start_unix_server(self._client, str(self.path), limit=STREAM_LIMIT)
        os.chmod(self.path, 0o600)

    async def _client(self, reader, writer) -> None:
        peer = Peer(reader, writer, {"tools.list": self._list, "tools.call": self._call}, name="mcp-proxy")
        await peer.serve()

    def _binding(self, p: dict) -> Binding:
        b = self.bindings.get(p.get("token", ""))
        if b is None:
            raise RPCError("no active Jarvis task for this session")
        return b

    async def _list(self, p: dict) -> dict:
        b = self._binding(p)
        comp = b.agent.computer
        try:
            await comp.ensure()
        except HandsError:
            pass
        w, h = comp.shot_size
        tools = [{"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in b.agent.tools]
        if b.quick:
            tools = [t for t in tools if t["name"] in FAST_TOOLS]
            tools.append({"name": "escalate", "description": ESCALATE_SPEC["description"], "inputSchema": ESCALATE_SPEC["input_schema"]})
        elif b.agent.use_computer and not b.ctx.no_screen:
            tools.append(computer_spec(w, h))
        if b.tracer is not None:
            b.tracer.set_tools([{**t, "name": f"mcp__jarvis__{t['name']}"} for t in tools])
        return {"tools": tools}

    async def _call(self, p: dict) -> dict:
        b = self._binding(p)
        name = p.get("name", "")
        args = dict(p.get("arguments") or {})
        if b.cancel.is_set():
            return {"content": [{"type": "text", "text": "Cancelled by the user. Stop now."}], "isError": True}
        if b.stats.steps >= b.max_steps:
            return {"content": [{"type": "text", "text": "Step budget reached. Stop and summarize what you did and what's left."}],
                    "isError": True}
        if name == "escalate" and b.quick:
            b.escalated = str(args.get("reason") or "it needs the full agent")
            b.escalate.set()
            return {"content": [{"type": "text", "text": "Handing over to the full agent now. Stop here."}]}
        is_comp = name == "computer"
        if is_comp:
            name = args.pop("action", "screenshot")
            if name not in COMPUTER_ACTIONS:
                return {"content": [{"type": "text", "text": f"unknown computer action {name}"}], "isError": True}
        async with b.busy:
            content, ok = await b.agent.execute_one(name, args, is_comp, b.ctx, b.ui, b.cancel, b.stats)
        return {"content": _to_mcp_content(content), "isError": not ok}


class ClaudeCodeBackend:
    def __init__(self, agent: "Agent"):
        self.agent = agent
        self.cfg = agent.cfg
        self.bridge = ToolBridge.shared(self.cfg.home / "bridge.sock")
        self.exe = self.find_cli()

    @staticmethod
    def find_cli() -> str | None:
        found = shutil.which("claude", path=user_env()["PATH"])
        if found:
            return found
        fallback = Path.home() / ".local/bin/claude"
        return str(fallback) if fallback.exists() else None

    async def ensure_started(self) -> None:
        await self.bridge.start()

    def _system_prompt(self) -> str:
        blocks = self.agent.system_blocks()
        return blocks[0]["text"] + CC_ADDENDUM + ("\n\n" + blocks[1]["text"] if len(blocks) > 1 else "")

    def _quick(self, text: str, session, context: dict | None, ctx: ToolContext) -> bool:
        c = context or {}
        if c.get("routine") or c.get("subtask") or ctx.no_screen:
            return False
        try:
            return bool(self.agent._fast_candidate(text, session))
        except Exception:
            return False

    async def run(self, task_id: str, session, text: str, context: dict | None, ui: "UI", cancel: asyncio.Event,
                  stats: "TaskStats", ctx: ToolContext) -> tuple[str, str]:
        await self.ensure_started()
        if not self.exe:
            return "failed", "Claude Code CLI (`claude`) isn't installed, and there's no Anthropic API key."
        note = ""
        if self._quick(text, session, context, ctx):
            status, answer, reason = await self._run_once(task_id, session, text, context, ui, cancel, stats, ctx, True, "")
            if reason is None:
                return status, answer
            log.info("quick model handed over: %s", reason)
            await ui.emit("info", text="Handing this to the full model")
            done = "; ".join(stats.trail[-8:]) or "nothing yet"
            note = (f"\n\n(A quick model started on this and handed it to you because: {reason}. What it already did: {done}. "
                    "Carry on from there without repeating it.)")
        status, answer, _ = await self._run_once(task_id, session, text, context, ui, cancel, stats, ctx, False, note)
        return status, answer

    async def _run_once(self, task_id: str, session, text: str, context: dict | None, ui: "UI", cancel: asyncio.Event,
                        stats: "TaskStats", ctx: ToolContext, quick: bool, note: str) -> tuple[str, str, str | None]:
        token = secrets.token_hex(16)
        model = QUICK_MODEL if quick else self.cfg.cc_model
        system_prompt = self._system_prompt() + (prompts.FAST_ADDENDUM.replace("`escalate`", "`mcp__jarvis__escalate`") if quick else "")
        prompt = prompts.user_turn(text, context) + note
        tb = CCTraceBuilder(stats.trace, system_prompt, prompt, model)
        binding = Binding(agent=self.agent, ctx=ctx, ui=ui, cancel=cancel, stats=stats, max_steps=self.cfg.max_steps, tracer=tb,
                          quick=quick)
        self.bridge.bindings[token] = binding
        mcp = {"mcpServers": {"jarvis": {
            "type": "stdio", "command": sys.executable, "args": ["-m", "jarvis.mcp_proxy"],
            "env": {"JARVIS_BRIDGE_SOCKET": str(self.bridge.path), "JARVIS_TASK_TOKEN": token,
                    "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
        }}}
        args = [
            self.exe, "-p", prompt,
            "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--tools", "WebSearch,WebFetch",
            "--allowedTools", "mcp__jarvis", "WebSearch", "WebFetch",
            "--setting-sources", "project",
            "--strict-mcp-config", "--mcp-config", json.dumps(mcp),
            "--system-prompt", system_prompt,
            "--model", model,
        ]
        env = user_env()
        env.update({"MCP_TOOL_TIMEOUT": "1800000", "MCP_TIMEOUT": "30000", "DISABLE_AUTOUPDATER": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
        workdir = self.cfg.home / "cc-workspace"
        workdir.mkdir(exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(workdir), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=STREAM_LIMIT,
        )
        status, answer = "failed", ""
        in_text = False
        builtin_steps: dict[str, tuple[str, float]] = {}
        deadline = time.monotonic() + self.cfg.max_minutes * 60

        async def read_events():
            nonlocal status, answer, in_text
            async for raw in proc.stdout:
                try:
                    ev = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                try:
                    tb.feed(ev)
                except Exception:
                    log.exception("trace feed failed")
                t = ev.get("type")
                if t == "stream_event":
                    e = ev.get("event", {})
                    et = e.get("type")
                    if et == "content_block_start":
                        in_text = (e.get("content_block") or {}).get("type") == "text"
                    elif et == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                        await ui.emit("narration", text=e["delta"].get("text", ""), delta=True)
                    elif et == "content_block_stop" and in_text:
                        in_text = False
                        await ui.emit("narration.end")
                elif t == "assistant":
                    for b in (ev.get("message") or {}).get("content", []):
                        if b.get("type") == "tool_use" and b.get("name") in ("WebSearch", "WebFetch"):
                            sid = b.get("id", secrets.token_hex(4))
                            inp = b.get("input") or {}
                            label = "Search the web" if b["name"] == "WebSearch" else "Read web page"
                            builtin_steps[sid] = (label, time.monotonic())
                            if not ctx.tainted:
                                ctx.tainted, ctx.taint_source = True, "a web search"
                            await ui.emit("step.start", step_id=sid, title=label, detail=str(inp.get("query") or inp.get("url") or "")[:200],
                                          icon="globe", via="web")
                            stats.used("web")
                elif t == "user":
                    for b in (ev.get("message") or {}).get("content", []):
                        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in builtin_steps:
                            label, t0 = builtin_steps.pop(b["tool_use_id"])
                            await ui.emit("step.end", step_id=b["tool_use_id"], status="failed" if b.get("is_error") else "ok",
                                          summary="", ms=int((time.monotonic() - t0) * 1000), ok=not b.get("is_error"))
                            stats.steps += 1
                elif t == "rate_limit_event":
                    info = ev.get("rate_limit_info") or {}
                    windows = info.get("unifiedWindows") or {}
                    for key, label in (("five_hour", "5h"), ("seven_day", "week")):
                        u = (windows.get(key) or {}).get("utilization")
                        if isinstance(u, (int, float)):
                            stats.plan[label] = u
                    if info.get("status") not in (None, "allowed", "allowed_warning"):
                        await ui.emit("info", text=f"Claude plan limit: {info.get('status')} ({info.get('rateLimitType', '')})")
                elif t == "result":
                    answer = ev.get("result") or ""
                    status = "failed" if ev.get("is_error") else "completed"
                    if ev.get("subtype") == "error_max_turns":
                        status = "stopped"
                    session.cc_session_id = ev.get("session_id") or getattr(session, "cc_session_id", None)
                    u = ev.get("usage") or {}
                    stats.usage = {"input": u.get("input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0,
                                   "cache_read": u.get("cache_read_input_tokens") or 0, "output": u.get("output_tokens") or 0,
                                   "turns": ev.get("num_turns") or 0,
                                   "web_searches": (u.get("server_tool_use") or {}).get("web_search_requests") or 0}
                    if isinstance(ev.get("total_cost_usd"), (int, float)):
                        stats.reported_cost = ev["total_cost_usd"]
                    stats.turns += int(ev.get("num_turns") or 0)

        reader = asyncio.create_task(read_events())
        waiter = asyncio.create_task(cancel.wait())
        handover = asyncio.create_task(binding.escalate.wait())
        try:
            remaining = max(1.0, deadline - time.monotonic())
            done, _ = await asyncio.wait({reader, waiter, handover}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if reader not in done:
                self._kill(proc)
                reader.cancel()
                if waiter in done:
                    return "cancelled", self.agent.cancel_reasons.get(task_id, "Stopped."), None
                if handover in done:
                    return "escalated", "", binding.escalated
                return "stopped", "I paused because this task hit its time budget. Tell me to continue if you want me to keep going.", None
            await proc.wait()
            if binding.escalated and quick:
                return "escalated", "", binding.escalated
            if not answer and status == "failed":
                err = (await proc.stderr.read()).decode(errors="replace").strip()
                answer = f"Claude Code exited without a result: {err[-600:] or f'exit code {proc.returncode}'}"
                if "login" in err.lower() or "auth" in err.lower():
                    answer += "\nRun `claude` in Terminal and log in, then try again."
            return status, answer, None
        finally:
            tb.finish()
            waiter.cancel()
            handover.cancel()
            self.bridge.bindings.pop(token, None)
            if proc.returncode is None:
                self._kill(proc)

    async def complete(self, system: str, prompt: str, model: str = "haiku") -> tuple[str, dict, float | None]:
        if not self.exe:
            raise RuntimeError("Claude Code CLI not found")
        env = user_env()
        env.update({"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "MAX_THINKING_TOKENS": "0"})
        workdir = self.cfg.home / "cc-workspace"
        workdir.mkdir(exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            self.exe, "-p", prompt, "--output-format", "json", "--tools", "", "--model", model, "--system-prompt", system,
            "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            cwd=str(workdir), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=STREAM_LIMIT)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 180)
        except asyncio.TimeoutError:
            self._kill(proc)
            raise RuntimeError("Claude Code didn't answer in time")
        try:
            ev = json.loads(out)
        except json.JSONDecodeError:
            raise RuntimeError((err or out).decode(errors="replace")[-300:] or "no output from Claude Code")
        if ev.get("is_error"):
            raise RuntimeError(str(ev.get("result") or "Claude Code error")[:300])
        u = ev.get("usage") or {}
        usage = {"input": u.get("input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0,
                 "cache_read": u.get("cache_read_input_tokens") or 0, "output": u.get("output_tokens") or 0,
                 "turns": ev.get("num_turns") or 0}
        cost = ev.get("total_cost_usd")
        return str(ev.get("result") or ""), usage, cost if isinstance(cost, (int, float)) else None

    @staticmethod
    def _kill(proc) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return

        async def hard():
            await asyncio.sleep(2)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        asyncio.create_task(hard())
