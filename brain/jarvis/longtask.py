from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from .policy import READ, REVERSIBLE, Assessment
from .tools.base import Prepared, Tool, ToolContext, ToolOutput, untrusted

if TYPE_CHECKING:
    from .agent import Agent

MARKS = {"todo": "○", "doing": "▸", "done": "✓", "failed": "✗", "skipped": "–"}
MAX_HELPERS = 3


def render_plan(items: list[dict]) -> str:
    if not items:
        return "No plan yet."
    done = sum(1 for i in items if i.get("status") in ("done", "skipped"))
    rows = [f"Plan ({done}/{len(items)} done)"]
    for n, i in enumerate(items, 1):
        note = f" — {i['note']}" if i.get("note") else ""
        rows.append(f"{MARKS.get(i.get('status', 'todo'), '○')} {n}. {i.get('text', '')}{note}")
    return "\n".join(rows)


def plan_open(items: list[dict]) -> bool:
    return any(i.get("status") not in ("done", "skipped") for i in items)


class PlanTool(Tool):
    name = "plan"
    description = (
        "A checklist for tasks with more than a few steps. `set` (steps) writes the plan, `update` (step: number, status: doing, done, "
        "failed or skipped, note) marks progress, `add` (text) appends a step, `show` reads it. The plan is shown to the user and saved "
        "with the conversation, so an interrupted task can continue where it stopped."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["set", "update", "add", "show"]},
            "steps": {"type": "array", "items": {"type": "string"}},
            "step": {"type": "integer"},
            "status": {"type": "string", "enum": ["todo", "doing", "done", "failed", "skipped"]},
            "note": {"type": "string"},
            "text": {"type": "string"},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        titles = {"set": "Plan the task", "update": "Update the plan", "add": "Add to the plan", "show": "Check the plan"}
        return Prepared(title=titles.get(inp.get("action", ""), "Plan"), icon="checklist", assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        sid = ctx.session.id
        items = ctx.memory.plan(sid)
        a = inp.get("action")
        if a == "set":
            steps = [str(s).strip() for s in (inp.get("steps") or []) if str(s).strip()]
            if not steps:
                return ToolOutput("set needs steps", ok=False)
            items = [{"text": s[:200], "status": "todo"} for s in steps[:30]]
        elif a == "add":
            text = str(inp.get("text") or "").strip()
            if not text:
                return ToolOutput("add needs text", ok=False)
            items.append({"text": text[:200], "status": "todo"})
        elif a == "update":
            n = int(inp.get("step") or 0)
            if not 1 <= n <= len(items):
                return ToolOutput(f"There's no step {n}; the plan has {len(items)} steps.", ok=False)
            if inp.get("status"):
                items[n - 1]["status"] = inp["status"]
            if inp.get("note") is not None:
                items[n - 1]["note"] = str(inp["note"])[:200]
        if a in ("set", "add", "update"):
            ctx.memory.set_plan(sid, items)
            await ctx.ui.emit("plan", plan_id=f"plan-{sid}", text=render_plan(items))
        text = render_plan(items)
        return ToolOutput(text, text.splitlines()[0])


class HelperUI:
    def __init__(self, parent, title: str):
        self.parent = parent
        self.title = title

    async def emit(self, type: str, **data) -> None:
        if type == "step.start":
            await self.parent.emit("info", text=f"↳ {self.title}: {data.get('title', '')}")

    async def approve(self, title: str, detail: str, risk: str, allow_always: bool, touch_id: bool = False,
                      allow_task: bool = False) -> str:
        return await self.parent.approve(f"{self.title}: {title}", detail, risk, allow_always, touch_id=touch_id, allow_task=allow_task)

    async def ask(self, question: str) -> str:
        return await self.parent.ask(f"{self.title}: {question}")


class SubtaskTool(Tool):
    name = "subtask"
    description = (
        "Run independent parts of a big job at the same time as background helpers. Helpers don't use the screen; they can use the "
        "browser in background tabs, shell, files, connectors and history. `start` (instruction, title) returns a helper id at once; "
        f"`wait` (ids, timeout seconds) returns their results; `status` lists them. Up to {MAX_HELPERS} at a time. Use it for research "
        "across several sources or work on many items; keep screen work and anything that needs the user in the main task."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["start", "wait", "status"]},
            "instruction": {"type": "string", "description": "start: a complete, self-contained instruction for the helper."},
            "title": {"type": "string", "description": "start: a short label shown to the user."},
            "ids": {"type": "array", "items": {"type": "string"}, "description": "wait: helper ids (default: all)."},
            "timeout": {"type": "number", "description": "wait: seconds to wait (default 600)."},
        },
        "required": ["action"],
    }

    def __init__(self, agent: "Agent"):
        self.agent = agent

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action")
        if a == "start":
            return Prepared(title=f"Start helper “{inp.get('title') or 'subtask'}”", detail=str(inp.get("instruction") or "")[:300],
                            icon="person.2", assessment=Assessment(REVERSIBLE))
        return Prepared(title="Wait for helpers" if a == "wait" else "Check helpers", icon="person.2", assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        if getattr(ctx, "subtask", False):
            return ToolOutput("Helpers can't start helpers of their own; do this part yourself.", ok=False)
        reg = self.agent.subtasks.setdefault(ctx.task_id, {})
        a = inp.get("action")
        if a == "start":
            instruction = str(inp.get("instruction") or "").strip()
            if not instruction:
                return ToolOutput("start needs an instruction", ok=False)
            title = (str(inp.get("title") or "").strip() or instruction[:40])[:60]
            running = [r for r in reg.values() if not r["task"].done()]
            if len(running) >= MAX_HELPERS:
                return ToolOutput(f"{len(running)} helpers are already running; wait for them before starting more.", ok=False)
            n = len(reg) + 1
            hid, sid = f"{ctx.task_id}-h{n}", f"sub-{ctx.task_id}-{n}"
            context = {"subtask": title, "unattended": True, "allow_screen": False}
            if getattr(ctx, "tainted", False):
                context["taint_source"] = getattr(ctx, "taint_source", "") or "content the main task read"
            task = asyncio.create_task(self.agent.run_task(hid, sid, instruction, context, HelperUI(ctx.ui, title)))
            reg[hid] = {"task": task, "title": title, "started": time.monotonic()}
            return ToolOutput(f"Started helper {hid} “{title}”. Use subtask wait to collect its result.", f"started “{title}”")
        if a == "status":
            if not reg:
                return ToolOutput("No helpers started in this task.", "none")
            rows = [f"{hid} “{r['title']}”: {'done' if r['task'].done() else 'running'} ({time.monotonic() - r['started']:.0f}s)"
                    for hid, r in reg.items()]
            return ToolOutput("\n".join(rows), f"{len(reg)} helpers")
        ids = [i for i in (inp.get("ids") or list(reg)) if i in reg]
        if not ids:
            return ToolOutput("No helpers to wait for.", "none", ok=False)
        pending = [reg[i]["task"] for i in ids if not reg[i]["task"].done()]
        if pending:
            await asyncio.wait(pending, timeout=max(5.0, min(float(inp.get("timeout") or 600), 1800)))
        rows, finished = [], 0
        for hid in ids:
            r = reg[hid]
            if not r["task"].done():
                rows.append(f"{hid} “{r['title']}”: still running")
                continue
            finished += 1
            try:
                res = r["task"].result()
            except Exception as e:
                rows.append(f"{hid} “{r['title']}”: failed ({type(e).__name__}: {e})")
                continue
            files = res.get("files") or []
            rows.append(f"{hid} “{r['title']}” ({res.get('status', '?')}):\n{res.get('answer', '')}"
                        + (f"\nFiles: {'; '.join(files)}" if files else ""))
        return ToolOutput(untrusted("\n\n".join(rows), "helpers"), f"{finished}/{len(ids)} finished", external=True)
