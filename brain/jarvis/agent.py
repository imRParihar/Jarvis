from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from . import prompts
from .config import Config
from .hands import Hands, HandsError
from .llm import usage_cost
from .memory import Memory
from .security import has_untrusted, network_command, redact, redact_content
from .routines import RoutineTool
from .skills import SkillStore, SkillTool
from .teach import TeachTool
from .longtask import PlanTool, SubtaskTool, plan_open, render_plan
from .policy import DESTRUCTIVE, EXTERNAL, TIER_NAMES, Assessment, escalate_for_taint
from .tools import ESCALATE_SPEC, FAST_TOOLS, TOOLSET_NAME, Computer, ToolContext, build_tools
from .tools.computer import ICONS as COMPUTER_ICONS
from .trace import NullTrace, Tracer
from .ui import UI

log = logging.getLogger("jarvis.agent")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
CONTEXT_BETA = "context-management-2025-06-27"
CONTEXT_EDITS = {
    "edits": [{
        "type": "clear_tool_uses_20250919",
        "trigger": {"type": "input_tokens", "value": 70000},
        "keep": {"type": "tool_uses", "value": 8},
        "clear_at_least": {"type": "input_tokens", "value": 20000},
        "exclude_tools": ["memory", "ask_user", "confirm"],
    }]
}
COMPUTER_MEMBERS = set(COMPUTER_ICONS)
FAST_MAX_TURNS = 5
CONFIRMABLE = {"ui", "browser"}


RECAP_TURNS = 6




class Cancelled(Exception):
    pass


def said_note(said: list[str]) -> str:
    lines = "\n".join(f"- “{x}”" for x in said)
    return ("\n\n<user_said_while_you_worked>\n" + lines + "\n</user_said_while_you_worked>\nThe user said this out loud while "
            "you were working. If it changes or adds to the task, adjust what you're doing now; if it's a new request, do it after "
            "this one; if it clearly isn't meant for you (talking to someone else), ignore it.")


class Escalate(Exception):
    pass


@dataclass
class Session:
    id: str
    messages: list = field(default_factory=list)
    cwd: str = field(default_factory=lambda: str(Path.home()))
    jobs: dict = field(default_factory=dict)
    undo: list = field(default_factory=list)
    allow: set = field(default_factory=set)
    last_used: float = field(default_factory=time.time)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    text_only: bool = True
    cc_session_id: str | None = None
    recap: list = field(default_factory=list)
    tabs: dict = field(default_factory=dict)
    confirm_pass: bool = False


@dataclass
class TaskStats:
    started: float = field(default_factory=time.monotonic)
    cost: float = 0.0
    steps: int = 0
    turns: int = 0
    cache_read: int = 0
    input_tokens: int = 0
    plan: dict = field(default_factory=dict)
    trail: list = field(default_factory=list)
    methods: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    reported_cost: float | None = None
    trace: object = field(default_factory=NullTrace)
    created: list = field(default_factory=list)

    def add_usage(self, **fields) -> None:
        for k, v in fields.items():
            if isinstance(v, (int, float)) and v:
                self.usage[k] = self.usage.get(k, 0) + int(v)

    def add_cost(self, value) -> None:
        if isinstance(value, (int, float)):
            self.reported_cost = (self.reported_cost or 0.0) + float(value)

    def used(self, method: str) -> None:
        self.methods[method] = self.methods.get(method, 0) + 1


SCREEN_LOOK = {"cursor_position", "wait"}
TOOL_METHODS = {"shell": "shell", "files": "files", "apps": "apps", "browser": "page", "ui": "accessibility", "applescript": "applescript",
                "system": "system", "delegate_code": "claude_code", "memory": "jarvis", "skill": "jarvis", "teach": "jarvis", "routine": "jarvis",
                "confirm": "jarvis", "ask_user": "jarvis", "connector": "connector"}


def method_of(name: str, is_comp: bool) -> str:
    if is_comp:
        return "screenshot" if name in ("screenshot", "zoom") else ("screen" if name in SCREEN_LOOK else "mouse")
    return TOOL_METHODS.get(name, "connector" if "__" in name else name)


def _text_of(content) -> str:
    return "".join(getattr(b, "text", "") for b in content if getattr(b, "type", "") == "text").strip()


def _cache_split(u) -> dict:
    split = getattr(u, "cache_creation", None)
    if split is None:
        return {}
    return {"cache_write_1h": getattr(split, "ephemeral_1h_input_tokens", 0) or 0,
            "cache_write_5m": getattr(split, "ephemeral_5m_input_tokens", 0) or 0}


def _jsonable(msg) -> dict:
    dump = getattr(msg, "model_dump", None)
    if callable(dump):
        return dump(mode="json", exclude_none=True)
    return {"content": [b.to_dict(mode="json", exclude_none=True) for b in getattr(msg, "content", []) or []],
            "stop_reason": getattr(msg, "stop_reason", None)}


class Agent:
    def __init__(self, cfg: Config, hands: Hands, memory: Memory, client: anthropic.AsyncAnthropic | None, profile: str = "auto",
                 hub=None, routines=None):
        self.cfg = cfg
        self.hands = hands
        self.memory = memory
        self.tracer = Tracer(cfg.home, cfg)
        self.client = client
        self.hub = hub if profile == "auto" else None
        self.base_tools, self.use_computer = build_tools(profile)
        self.skills = SkillStore(cfg.home)
        self.subtasks: dict[str, dict] = {}
        if profile == "auto":
            self.base_tools += [SkillTool(self.skills), TeachTool(self.skills)]
            self.base_tools += [PlanTool(), SubtaskTool(self)]
            if routines is not None:
                self.base_tools.append(RoutineTool(routines))
        self.tools = list(self.base_tools)
        self.web_tools = profile == "auto" and cfg.web_tools
        self.tool_map = {t.name: t for t in self.tools}
        self.refresh_tools()
        self.computer = Computer(hands, cfg.screenshot_max_edge, cfg.screenshot_format)
        self.sessions: dict[str, Session] = {}
        self.cancels: dict[str, asyncio.Event] = {}
        self.cancel_reasons: dict[str, str] = {}
        self._fallbacks_ok = cfg.fallbacks
        self._ctx_edit_ok = cfg.context_editing
        self.gui_owner: str | None = None
        self.gui_until = 0.0
        self.gui_changed = asyncio.Event()
        self.running_tasks: dict[str, dict] = {}
        self.heard: dict[str, list[str]] = {}
        self.cc = None
        self.oa = None
        from . import providers
        self.selection = providers.resolve(cfg)
        kind = self.selection.kind
        if kind == "claude_code":
            from .backends.claude_code import ClaudeCodeBackend
            cfg.cc_model = self.selection.model or cfg.cc_model
            self.cc = ClaudeCodeBackend(self)
            self.backend = "claude_code"
        elif kind == "openai":
            from .backends.openai_compat import OpenAICompatBackend
            self.oa = OpenAICompatBackend(self, self.selection)
            self.backend = "openai"
        else:
            if self.selection.key and self.client is None:
                self.client = anthropic.AsyncAnthropic(api_key=self.selection.key, max_retries=3)
            cfg.model = self.selection.model or cfg.model
            self.backend = "api"

    def refresh_tools(self) -> None:
        from .connectors import build_tools as connector_tools
        extra = connector_tools(self.hub, {t.name for t in self.base_tools} | {"computer"})
        self.tools = list(self.base_tools) + extra
        self.tool_map = {t.name: t for t in self.tools}

    def system_blocks(self) -> list[dict]:
        from .connectors import prompt_services
        return prompts.system_blocks(self.memory.core(), prompt_services(self.hub), self.skills.index())

    def describe_backend(self) -> str:
        if self.cc is not None and not self.cc.exe:
            return "no backend (no API key, no claude CLI)"
        return self.selection.describe()

    def tool_specs(self) -> list[dict]:
        specs = [t.spec() for t in self.tools]
        if self.use_computer:
            specs.append({"type": "computer_toolset_20260801"})
        if self.web_tools:
            specs.append({"type": "web_search_20260209", "name": "web_search", "max_uses": 8})
            specs.append({"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 8})
        return specs

    def interject(self, task_id: str, text: str) -> bool:
        if task_id not in self.running_tasks or not text.strip():
            return False
        self.heard.setdefault(task_id, []).append(text.strip())
        return True

    def cancel(self, task_id: str, reason: str = "Stopped by you") -> bool:
        ev = self.cancels.get(task_id)
        if ev is None:
            return False
        self.cancel_reasons[task_id] = reason
        ev.set()
        for hid, r in self.subtasks.get(task_id, {}).items():
            if not r["task"].done():
                self.cancel(hid, "The main task was stopped")
        return True

    def _session(self, sid: str) -> Session:
        now = time.time()
        for k in [k for k, s in self.sessions.items() if now - s.last_used > 3600 and not s.lock.locked()]:
            self.sessions.pop(k, None)
        s = self.sessions.get(sid)
        if s is None:
            s = self.sessions[sid] = Session(sid)
            self._restore(s)
        s.last_used = now
        return s

    def _restore(self, s: Session) -> None:
        try:
            info = self.memory.session_info(s.id)
        except Exception:
            info = None
        if not info:
            return
        s.cc_session_id = info.get("cc_session_id")
        for t in info["turns"][-RECAP_TURNS:]:
            if t["text"]:
                s.recap.append({"text": t["text"], "steps": [], "answer": t["answer"], "status": t["status"], "when": ""})

    def recap_text(self, session: Session) -> str:
        notes = self.memory.work_notes(session.id)
        plan = self.memory.plan(session.id)
        if not session.recap and not session.tabs and not notes and not plan_open(plan):
            return ""
        lines = []
        for r in session.recap[-RECAP_TURNS:]:
            text = " ".join(prompts.strip_context(r["text"]).split())
            lines.append(f"{('[' + r['when'] + '] ') if r.get('when') else ''}User: {text[:300]}")
            if r.get("steps"):
                lines.append("  Jarvis did: " + " → ".join(r["steps"])[:600])
            if r.get("answer"):
                lines.append(f"  Jarvis {'answered' if r.get('status') in ('completed', 'stopped') else r.get('status', 'said')}: "
                             + " ".join(r["answer"].split())[:400])
            if r.get("files"):
                lines.append("  Files Jarvis saved: " + "; ".join(r["files"]))
        if session.tabs:
            lines.append("Browser tabs Jarvis used (most recent last): " + "; ".join(
                f"{tid} “{title[:60]}” <{url[:100]}>" for tid, (title, url) in list(session.tabs.items())[-4:]))
        if notes:
            lines.append("Progress notes for this conversation (yours, via memory progress):\n" + notes)
        if plan_open(plan):
            lines.append("The plan for this conversation (yours, via the plan tool):\n" + render_plan(plan))
        return "\n".join(lines)

    async def complete(self, system: str, prompt: str) -> tuple[str, dict, float | None]:
        trace = self.tracer.start(f"learn-{uuid.uuid4().hex[:10]}", kind="memory learning", text="Memory learning pass",
                                  backend=self.backend, model=self.describe_backend())
        t0 = time.monotonic()
        try:
            text, usage, cost = await self._complete(system, prompt)
        except Exception as e:
            trace.close(status="failed", answer=str(e)[:500])
            raise
        trace.call(model=self.describe_backend(), system=[{"type": "text", "text": system}],
                   messages=[{"role": "user", "content": [{"type": "text", "text": prompt}]}],
                   response={"content": [{"type": "text", "text": text}]}, usage=usage, ms=int((time.monotonic() - t0) * 1000),
                   note="memory learning")
        trace.close(status="completed", answer=text[:4000], usage=usage, cost=cost, seconds=round(time.monotonic() - t0, 2))
        return text, usage, cost

    async def _complete(self, system: str, prompt: str) -> tuple[str, dict, float | None]:
        if self.cc is not None:
            return await self.cc.complete(system, prompt)
        if self.oa is not None:
            r = await self.oa.client.chat.completions.create(
                model=self.oa.api_model or self.selection.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}])
            usage = {"input": r.usage.prompt_tokens or 0, "output": r.usage.completion_tokens or 0, "turns": 1} if r.usage else {}
            cost = getattr(r.usage, "cost", None) if r.usage else None
            return (r.choices[0].message.content or ""), usage, cost if isinstance(cost, (int, float)) else None
        if self.client is not None:
            r = await self.client.messages.create(model=self.cfg.fast_model, max_tokens=2000, system=system,
                                                  messages=[{"role": "user", "content": prompt}])
            u = r.usage
            usage = {"input": u.input_tokens or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
                     "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "output": u.output_tokens or 0, "turns": 1}
            return "".join(getattr(b, "text", "") for b in r.content), usage, None
        raise RuntimeError("no AI provider is set up")

    @staticmethod
    def _repair(session: Session) -> None:
        if not session.messages:
            return
        last = session.messages[-1]
        if last["role"] != "assistant":
            return
        pending = [b for b in last["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
        if pending:
            results = []
            for b in pending:
                r = {"type": "tool_result", "tool_use_id": b["id"], "content": "Interrupted: the task was stopped before this ran.",
                     "is_error": True}
                if b.get("toolset_name"):
                    r["toolset_name"] = b["toolset_name"]
                results.append(r)
            session.messages.append({"role": "user", "content": results})

    @staticmethod
    def _prune_images(session: Session, max_images: int = 14, keep: int = 6) -> None:
        locs = []
        for mi, m in enumerate(session.messages):
            if m["role"] != "user" or not isinstance(m["content"], list):
                continue
            for bi, b in enumerate(m["content"]):
                if isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                    for ci, c in enumerate(b["content"]):
                        if isinstance(c, dict) and c.get("type") == "image":
                            locs.append((mi, bi, ci))
        if len(locs) <= max_images:
            return
        for mi, bi, ci in locs[:-keep]:
            session.messages[mi]["content"][bi]["content"][ci] = {"type": "text", "text": "[older screenshot removed]"}

    def _add_user_text(self, session: Session, text: str) -> None:
        block = {"type": "text", "text": text}
        if session.messages and session.messages[-1]["role"] == "user":
            content = session.messages[-1]["content"]
            if isinstance(content, str):
                session.messages[-1]["content"] = [{"type": "text", "text": content}, block]
            else:
                content.append(block)
        else:
            session.messages.append({"role": "user", "content": [block]})

    async def _call_model(self, messages: list, system: list[dict], ui: UI, cancel: asyncio.Event, fast: bool = False, trace=None):
        if fast:
            kwargs = dict(
                model=self.cfg.fast_model,
                max_tokens=4096,
                system=system,
                tools=[t.spec() for t in self.tools if t.name in FAST_TOOLS] + [ESCALATE_SPEC],
                messages=messages,
                cache_control={"type": "ephemeral"},
            )
        else:
            kwargs = dict(
                model=self.cfg.model,
                max_tokens=self.cfg.max_tokens,
                system=system,
                tools=self.tool_specs(),
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.cfg.effort},
                cache_control={"type": "ephemeral"},
            )
            betas = []
            if self._fallbacks_ok:
                betas.append(FALLBACK_BETA)
                kwargs["fallbacks"] = "default"
            if self._ctx_edit_ok:
                betas.append(CONTEXT_BETA)
                kwargs["context_management"] = CONTEXT_EDITS
            if betas:
                kwargs["betas"] = betas

        async def go():
            in_text = False
            async with self.client.beta.messages.stream(**kwargs) as stream:
                async for event in stream:
                    et = event.type
                    if et == "content_block_start":
                        in_text = event.content_block.type == "text"
                    elif et == "content_block_delta" and event.delta.type == "text_delta":
                        await ui.emit("narration", text=event.delta.text, delta=True)
                    elif et == "content_block_stop" and in_text:
                        in_text = False
                        await ui.emit("narration.end")
                return await stream.get_final_message()

        t0 = time.monotonic()
        task = asyncio.create_task(go())
        waiter = asyncio.create_task(cancel.wait())
        done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            raise Cancelled()
        waiter.cancel()
        try:
            result = task.result()
        except anthropic.BadRequestError as e:
            msg = str(e).lower()
            if not fast and "fallback" in msg and self._fallbacks_ok:
                log.warning("disabling fallbacks: %s", e)
                self._fallbacks_ok = False
                return await self._call_model(messages, system, ui, cancel, trace=trace)
            if not fast and ("context_management" in msg or "clear_tool_uses" in msg) and self._ctx_edit_ok:
                log.warning("disabling context editing: %s", e)
                self._ctx_edit_ok = False
                return await self._call_model(messages, system, ui, cancel, trace=trace)
            raise
        if trace is not None and trace.enabled:
            try:
                u = result.usage
                trace.call(model=kwargs["model"], system=kwargs["system"], tools=kwargs["tools"], messages=kwargs["messages"],
                           params={k: v for k, v in kwargs.items() if k not in ("model", "system", "tools", "messages")},
                           response=_jsonable(result),
                           usage={"input": getattr(u, "input_tokens", 0) or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
                                  "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "output": getattr(u, "output_tokens", 0) or 0,
                                  "web_searches": getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0,
                                  **_cache_split(u)},
                           ms=int((time.monotonic() - t0) * 1000), note="fast" if fast else "")
            except Exception:
                log.warning("trace record failed", exc_info=True)
        return result

    async def _with_cancel(self, coro, cancel: asyncio.Event):
        task = asyncio.create_task(coro)
        waiter = asyncio.create_task(cancel.wait())
        done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            raise Cancelled()
        waiter.cancel()
        return task.result()

    GUI_APPS_ACTIONS = {"launch", "activate", "arrange", "open_url", "open_file", "reveal", "quit", "hide"}
    GUI_LEASE_SECONDS = 20.0

    def _is_gui(self, name: str, inp: dict, is_comp: bool) -> bool:
        if is_comp:
            return name not in ("screenshot", "zoom", "cursor_position", "wait")
        if name == "ui":
            return inp.get("action") in ("act", "press", "menu")
        if name == "skill":
            return inp.get("action") in ("run", "test")
        if name == "apps":
            return inp.get("action") in self.GUI_APPS_ACTIONS
        if name == "browser":
            return (inp.get("action") == "activate" or (inp.get("action") == "click" and bool(inp.get("real")))
                    or (inp.get("action") == "media" and inp.get("op") == "skip_ad"))
        if name == "applescript":
            src = str(inp.get("source", "")).lower()
            return any(k in src for k in ("keystroke", "key code", "click ", "activate"))
        return False

    def _gui_free_for(self, task_id: str) -> bool:
        return self.gui_owner in (None, task_id) or time.monotonic() > self.gui_until

    async def _acquire_gui(self, task_id: str, ui: UI, cancel: asyncio.Event) -> None:
        waited = False
        while not self._gui_free_for(task_id):
            if not waited:
                waited = True
                await ui.emit("info", text="Waiting for another Jarvis task to finish using the screen…")
            self.gui_changed.clear()
            try:
                await self._with_cancel(asyncio.wait_for(self.gui_changed.wait(), 1.0), cancel)
            except asyncio.TimeoutError:
                pass
        self.gui_owner = task_id
        self.gui_until = time.monotonic() + self.GUI_LEASE_SECONDS

    def release_gui(self, task_id: str) -> None:
        if self.gui_owner == task_id:
            self.gui_owner = None
            self.gui_until = 0.0
            self.gui_changed.set()

    async def execute_one(self, name: str, inp: dict, is_comp: bool, ctx: ToolContext, ui: UI, cancel: asyncio.Event,
                          stats: TaskStats) -> tuple[str | list[dict], bool]:
        session = ctx.session
        if self._is_gui(name, inp, is_comp):
            try:
                await self._acquire_gui(ctx.task_id, ui, cancel)
            except Cancelled:
                return "Cancelled by the user.", False
        if is_comp and ctx.no_screen and name not in ("wait",):
            return ("Screen control is off for this background routine. Use connectors, shell, AppleScript reads or `browser` "
                    "background tabs instead, or tell the user the routine needs screen access."), False
        step_id = uuid.uuid4().hex[:10]
        t0 = time.monotonic()
        tool = None
        try:
            if is_comp:
                title, detail = self.computer.describe(name, inp)
                icon = COMPUTER_ICONS.get(name, "cursorarrow")
                assessment, target = await self.computer.assess(name, inp)
                approval_title = f"Click “{target}”?" if target else f"{title}?"
            else:
                tool = self.tool_map.get(name)
                if tool is None:
                    return f"Unknown tool {name}", False
                prep = await tool.prepare(inp, ctx)
                title, detail, icon, assessment = prep.title, prep.detail, prep.icon, prep.assessment
                approval_title = prep.approval_title or f"{title}?"
        except Exception as e:
            log.exception("prepare failed")
            title, detail, icon, assessment, approval_title = name, "", "gearshape", Assessment(DESTRUCTIVE, str(e)), f"{name}?"
        strict = ctx.strict
        if ctx.tainted and not is_comp:
            assessment = escalate_for_taint(name, inp, assessment, ctx.taint_source, strict)

        via = method_of(name, is_comp)
        await ui.emit("step.start", step_id=step_id, title=title, detail=detail, icon=icon, via=via)
        decision = "auto"
        status, summary, content, ok = "ok", "", "", True
        external = False
        guarded = ctx.tainted and strict
        confirmed = False
        if session.confirm_pass and name != "confirm" and assessment.needs_approval and not assessment.forbidden:
            session.confirm_pass = False
            confirmed = is_comp or name in CONFIRMABLE

        if assessment.forbidden:
            decision, status, ok = "blocked", "denied", False
            content = f"Blocked by Jarvis policy: {assessment.reason}. Don't try to work around this; tell the user they can do it themselves."
            summary = f"blocked: {assessment.reason}"
        elif confirmed:
            decision = "confirmed"
        elif assessment.needs_approval and assessment.tier == DESTRUCTIVE and ctx.allow_task and not guarded and not assessment.ask_each:
            decision = "task"
        elif assessment.needs_approval and not (assessment.always_key and assessment.always_key in session.allow and not guarded):
            detail_txt = detail + (f"\n\nWhy approval: {assessment.reason}" if assessment.reason else "")
            try:
                decision = await self._with_cancel(
                    ui.approve(approval_title, detail_txt.strip(), TIER_NAMES.get(assessment.tier, ""),
                               assessment.tier == DESTRUCTIVE and bool(assessment.always_key) and not guarded,
                               touch_id=strict and assessment.tier >= EXTERNAL, allow_task=assessment.tier == DESTRUCTIVE and not guarded and not assessment.ask_each),
                    cancel,
                )
            except Cancelled:
                decision = "cancelled"
            if decision == "always" and assessment.always_key:
                session.allow.add(assessment.always_key)
                decision = "approve"
            if decision == "task":
                ctx.allow_task = True
                decision = "approve"
            if decision == "approve" and name == "confirm":
                session.confirm_pass = True
            if decision != "approve":
                status, ok = "denied", False
                content = ("The user denied this action. Don't retry it; adapt your approach or ask what they'd like."
                           if decision != "cancelled" else "Cancelled by the user.")
                summary = "denied" if decision != "cancelled" else "cancelled"

        if ok:
            try:
                if is_comp:
                    out = await self._with_cancel(self.computer.execute(name, inp), cancel)
                    content = out
                    summary = "done" if out == "OK" else ("captured" if isinstance(out, list) else str(out)[:120])
                else:
                    o = await self._with_cancel(tool.run(inp, ctx), cancel)
                    content, summary, ok = o.content, o.summary, o.ok
                    external = o.external
                    stats.created.extend(p for p in o.created if p not in stats.created)
                    via = o.via or via
                    status = "ok" if ok else "failed"
            except Cancelled:
                content, summary, ok, status = "Cancelled by the user.", "cancelled", False, "failed"
            except HandsError as e:
                content, summary, ok, status = f"Error: {e}", str(e)[:140], False, "failed"
            except Exception as e:
                log.exception("tool %s failed", name)
                content, summary, ok, status = f"Error: {type(e).__name__}: {e}", str(e)[:140], False, "failed"

        if ok or content:
            content, hidden = redact_content(content)
            summary = redact(summary or "")[0]
            if hidden:
                note = f"\n(Jarvis hid {hidden} secret{'s' if hidden != 1 else ''} from this output.)"
                content = content + note if isinstance(content, str) else content + [{"type": "text", "text": note.strip()}]
            if not ctx.tainted and ((has_untrusted(content) if strict else external)
                                    or (name == "shell" and network_command(str(inp.get("command") or "")))):
                ctx.tainted = True
                ctx.taint_source = title
        ms = int((time.monotonic() - t0) * 1000)
        stats.steps += 1
        brief = title if not detail or len(title) > 50 else f"{title} ({' '.join(str(detail).split())[:60]})"
        stats.trail.append(brief + ("" if ok else f" [{status}]"))
        stats.used(via)
        await ui.emit("step.end", step_id=step_id, status=status, summary=summary, ms=ms, ok=ok, via=via)
        said = self.heard.pop(ctx.task_id, None)
        if said:
            note = said_note(said)
            content = content + note if isinstance(content, str) else list(content) + [{"type": "text", "text": note.strip()}]
            await ui.emit("info", text="Heard while working: " + " · ".join(f"“{x}”" for x in said))
        try:
            self.memory.step(ctx.task_id, stats.steps, (TOOLSET_NAME + "." if is_comp else "") + name, inp, summary, ok,
                             assessment.tier, decision, ms, via)
        except Exception:
            log.exception("journal step failed")
        return content, ok

    async def _run_tools(self, tool_uses, ctx: ToolContext, ui: UI, cancel: asyncio.Event, stats: TaskStats) -> list[dict]:
        results: list[dict] = []
        computer_failed = False
        for block in tool_uses:
            name = block.name
            inp = block.input if isinstance(block.input, dict) else {}
            is_comp = getattr(block, "toolset_name", None) == TOOLSET_NAME or (name in COMPUTER_MEMBERS and name not in self.tool_map)
            res: dict = {"type": "tool_result", "tool_use_id": block.id}
            if is_comp:
                res["toolset_name"] = TOOLSET_NAME
            if cancel.is_set():
                res.update(content="Cancelled by the user.", is_error=True)
            elif is_comp and computer_failed:
                res.update(content="Not executed: an earlier computer action in this turn failed.", is_error=True)
            else:
                content, ok = await self.execute_one(name, inp, is_comp, ctx, ui, cancel, stats)
                if is_comp and not ok:
                    computer_failed = True
                res["content"] = content if isinstance(content, list) else [{"type": "text", "text": str(content) or "(empty)"}]
                if not ok:
                    res["is_error"] = True
            results.append(res)
        return results

    def _fast_candidate(self, text: str, session: Session) -> bool:
        if not self.cfg.fast_path or self.tools is None:
            return False
        if not session.text_only or "\n" in text.strip():
            return False
        return len(text.split()) <= self.cfg.fast_max_words and all(t in self.tool_map for t in ("shell", "apps", "system"))

    async def _fast(self, session: Session, text: str, context: dict | None, ui: UI, cancel: asyncio.Event, stats: TaskStats,
                    ctx: ToolContext) -> tuple[str, str]:
        system = self.system_blocks()
        system = [dict(b) for b in system]
        system[0] = {"type": "text", "text": system[0]["text"] + prompts.FAST_ADDENDUM, "cache_control": dict(prompts.PREFIX_CACHE)}
        history = [m for m in session.messages if isinstance(m.get("content"), str) or all(
            isinstance(b, dict) and b.get("type") == "text" for b in m["content"])][-6:]
        while history and history[0]["role"] != "user":
            history = history[1:]
        if history and history[-1]["role"] == "user":
            history = history[:-1]
        messages = list(history) + [{"role": "user", "content": [{"type": "text", "text": prompts.user_turn(text, context)}]}]
        for _ in range(FAST_MAX_TURNS):
            msg = await self._call_model(messages, system, ui, cancel, fast=True, trace=stats.trace)
            stats.turns += 1
            stats.cost += usage_cost(self.cfg.fast_model, msg.usage)
            stats.add_usage(input=getattr(msg.usage, "input_tokens", 0), cache_write=getattr(msg.usage, "cache_creation_input_tokens", 0),
                            cache_read=getattr(msg.usage, "cache_read_input_tokens", 0), output=getattr(msg.usage, "output_tokens", 0), turns=1)
            tool_uses = [b for b in msg.content if b.type == "tool_use"]
            if any(b.name == "escalate" for b in tool_uses):
                raise Escalate(next(b.input.get("reason", "") for b in tool_uses if b.name == "escalate"))
            messages.append({"role": "assistant", "content": [b.to_dict(mode="json", exclude_none=True) for b in msg.content]})
            if not tool_uses:
                answer = _text_of(msg.content)
                session.messages.append({"role": "user", "content": [{"type": "text", "text": prompts.user_turn(text, context)}]})
                session.messages.append({"role": "assistant", "content": [{"type": "text", "text": answer or "Done."}]})
                return answer, "completed"
            results = await self._run_tools(tool_uses, ctx, ui, cancel, stats)
            messages.append({"role": "user", "content": results})
        raise Escalate("quick mode ran out of turns")

    async def run_task(self, task_id: str, session_id: str, text: str, context: dict | None, ui: UI) -> dict:
        self._session(session_id).confirm_pass = False
        recap = self.recap_text(self._session(session_id))
        if recap:
            context = {**(context or {}), "recap": recap}
        if self.client is None and self.cc is None and self.oa is None:
            await ui.emit("error", text="No Anthropic API key found. Add it with: security add-generic-password -a \"$USER\" -s jarvis-anthropic-api-key -w  — then choose Restart brain from the menu.")
            await ui.emit("done", status="failed", footer="no API key")
            return {"status": "failed"}
        session = self._session(session_id)
        cancel = asyncio.Event()
        self.cancels[task_id] = cancel
        self.running_tasks[task_id] = {"task_id": task_id, "session_id": session_id, "text": text[:200], "started": time.time()}
        stats = TaskStats()
        stats.trace = self.tracer.start(task_id, session_id=session_id, text=text, backend=self.backend,
                                        model=self.describe_backend(), kind="routine" if (context or {}).get("routine") else "command")
        status, answer = "completed", ""
        async with session.lock:
            self.memory.task_started(task_id, session_id, text, context, self.describe_backend())
            try:
                self.memory.session_touch(session_id, text, self.backend)
            except Exception:
                log.exception("session touch failed")
            session.messages = []
            session.text_only = True
            system = self.system_blocks()
            unattended = bool((context or {}).get("unattended"))
            selected = bool((context or {}).get("selected_text"))
            inherited = str((context or {}).get("taint_source") or "")
            ctx = ToolContext(hands=self.hands, computer=self.computer, memory=self.memory, cfg=self.cfg, session=session, ui=ui,
                              task_id=task_id, unattended=unattended,
                              no_screen=unattended and not (context or {}).get("allow_screen"),
                              tainted=selected or bool(inherited),
                              taint_source=inherited or ("the selected text" if selected else ""),
                              subtask=bool((context or {}).get("subtask")))
            try:
                await self.computer.refresh()
            except HandsError as e:
                log.warning("screen info unavailable: %s", e)
            model_used = self.cfg.model
            fast_done = False
            if self.cc is not None:
                model_used = f"claude-code/{self.cfg.cc_model}"
                try:
                    status, answer = await self.cc.run(task_id, session, text, context, ui, cancel, stats, ctx)
                except Exception as e:
                    log.exception("claude code backend failed")
                    status, answer = "failed", f"Claude Code backend error: {type(e).__name__}: {e}"
                fast_done = True
            elif self.oa is not None:
                try:
                    status, answer = await self.oa.run(task_id, session, text, context, ui, cancel, stats, ctx)
                    model_used = f"{self.selection.provider.id}/{self.selection.model}"
                except Cancelled:
                    status, answer = "cancelled", self.cancel_reasons.get(task_id, "Stopped.")
                    model_used = f"{self.selection.provider.id}/{self.selection.model}"
                except Exception as e:
                    model_used = f"{self.selection.provider.id}/{self.selection.model}"
                    log.exception("openai-compatible backend failed")
                    status, answer = "failed", f"{self.selection.provider.name} error: {type(e).__name__}: {e}"
                fast_done = True
            elif self._fast_candidate(text, session):
                try:
                    answer, status = await self._fast(session, text, context, ui, cancel, stats, ctx)
                    fast_done = True
                    model_used = self.cfg.fast_model
                except Escalate as e:
                    await ui.emit("info", text="Handing off to the full agent…")
                    log.info("escalated: %s", e)
                except Cancelled:
                    status, answer, fast_done = "cancelled", self.cancel_reasons.get(task_id, "Stopped."), True
                except Exception:
                    log.exception("fast path failed; falling back to full agent")
            if not fast_done:
                self._add_user_text(session, prompts.user_turn(text, context))
            try:
                while not fast_done:
                    if cancel.is_set():
                        raise Cancelled()
                    elapsed = time.monotonic() - stats.started
                    if stats.steps >= self.cfg.max_steps or stats.cost >= self.cfg.max_cost_usd or elapsed > self.cfg.max_minutes * 60:
                        which = "step" if stats.steps >= self.cfg.max_steps else ("cost" if stats.cost >= self.cfg.max_cost_usd else "time")
                        status = "stopped"
                        answer = f"I paused because this task reached its {which} budget. Tell me to continue if you want me to keep going."
                        break
                    msg = await self._call_model(session.messages, system, ui, cancel, trace=stats.trace)
                    stats.turns += 1
                    stats.cost += usage_cost(self.cfg.model, msg.usage)
                    stats.cache_read += getattr(msg.usage, "cache_read_input_tokens", 0) or 0
                    stats.input_tokens += (getattr(msg.usage, "input_tokens", 0) or 0)
                    stats.add_usage(input=getattr(msg.usage, "input_tokens", 0), cache_write=getattr(msg.usage, "cache_creation_input_tokens", 0),
                                    cache_read=getattr(msg.usage, "cache_read_input_tokens", 0), output=getattr(msg.usage, "output_tokens", 0),
                                    turns=1, web_searches=getattr(getattr(msg.usage, "server_tool_use", None), "web_search_requests", 0))
                    session.messages.append({"role": "assistant", "content": [b.to_dict(mode="json", exclude_none=True) for b in msg.content]})
                    session.text_only = False
                    if msg.stop_reason == "refusal":
                        status = "refused"
                        answer = "I can't help with that one."
                        break
                    if msg.stop_reason == "pause_turn":
                        continue
                    for b in msg.content:
                        if b.type == "server_tool_use" and not ctx.tainted:
                            ctx.tainted, ctx.taint_source = True, "a web search"
                        if b.type == "server_tool_use":
                            q = (b.input or {}).get("query") or (b.input or {}).get("url") or ""
                            sid = uuid.uuid4().hex[:10]
                            label = "Search the web" if b.name == "web_search" else ("Read web page" if b.name == "web_fetch" else b.name)
                            await ui.emit("step.start", step_id=sid, title=label, detail=str(q)[:200], icon="globe")
                            await ui.emit("step.end", step_id=sid, status="ok", summary="", ms=0, ok=True)
                    tool_uses = [b for b in msg.content if b.type == "tool_use"]
                    if not tool_uses:
                        answer = _text_of(msg.content)
                        if msg.stop_reason == "max_tokens":
                            answer += "\n\n_(response was cut off)_"
                        break
                    results = await self._run_tools(tool_uses, ctx, ui, cancel, stats)
                    session.messages.append({"role": "user", "content": results})
                    self._prune_images(session)
            except Cancelled:
                status = "cancelled"
                answer = self.cancel_reasons.get(task_id, "Stopped.")
            except anthropic.AuthenticationError:
                status, answer = "failed", "The Anthropic API key was rejected. Update it in the Keychain and restart the brain."
            except anthropic.RateLimitError:
                status, answer = "failed", "Rate limited by the Anthropic API — try again in a moment."
            except anthropic.APIConnectionError:
                status, answer = "failed", "Couldn't reach the Anthropic API. Check the internet connection."
            except anthropic.APIStatusError as e:
                log.exception("api error")
                status, answer = "failed", f"API error {e.status_code}: {getattr(e, 'message', str(e))[:300]}"
            except Exception as e:
                log.exception("task failed")
                status, answer = "failed", f"Something broke inside Jarvis: {type(e).__name__}: {e}"
            finally:
                self._repair(session)
                self.cancels.pop(task_id, None)
                self.cancel_reasons.pop(task_id, None)
                self.running_tasks.pop(task_id, None)
                unheard = self.heard.pop(task_id, [])
                self.release_gui(task_id)

            secs = time.monotonic() - stats.started
            u = stats.usage
            cost_txt = f"input {u.get('input', 0):,} · cache write {u.get('cache_write', 0):,} · cache read {u.get('cache_read', 0):,} · output {u.get('output', 0):,}"
            if stats.reported_cost is not None:
                cost_txt = f"${stats.reported_cost:.4f} · " + cost_txt
            if self.cc is not None and stats.plan:
                cost_txt += " · plan " + "/".join(f"{round(v * 100)}%" for v in stats.plan.values())
            shown_model = model_used.split("/", 1)[-1]
            footer = f"{'⚡ ' if model_used == self.cfg.fast_model else ''}{shown_model} · {stats.steps} steps · {secs:.1f}s · {cost_txt}"
            if answer:
                await ui.emit("answer" if status in ("completed", "stopped") else "error", text=answer)
            await ui.emit("done", status=status, footer=footer, steps=stats.steps, seconds=round(secs, 2), cost=stats.reported_cost,
                          usage=stats.usage, methods=stats.methods, **({"unheard": unheard} if unheard else {}))
            session.recap.append({"text": text, "steps": stats.trail[-10:], "answer": answer, "status": status, "files": stats.created[-6:],
                                  "when": time.strftime("%H:%M")})
            del session.recap[:-RECAP_TURNS]
            try:
                self.memory.task_finished(task_id, status, answer, stats.steps, stats.reported_cost, {**stats.usage, "methods": stats.methods})
                self.memory.session_set_cc(session_id, session.cc_session_id)
            except Exception:
                log.exception("journal finish failed")
            stats.trace.close(status=status, answer=answer[:4000], steps=stats.steps, seconds=round(secs, 2), usage=stats.usage,
                              cost=stats.reported_cost, model=model_used)
            for hid, r in self.subtasks.pop(task_id, {}).items():
                if not r["task"].done():
                    self.cancel(hid, "The main task finished")
            return {"status": status, "answer": answer, "steps": stats.steps, "seconds": secs, "cost": stats.reported_cost or 0.0,
                    "files": list(stats.created),
                    "turns": stats.turns, "cache_read": stats.cache_read}
