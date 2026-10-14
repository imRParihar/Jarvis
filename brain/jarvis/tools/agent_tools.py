from __future__ import annotations

import json

from ..policy import EXTERNAL, READ, REVERSIBLE, Assessment
from .base import Prepared, Tool, ToolContext, ToolOutput


class MemoryTool(Tool):
    name = "memory"
    description = (
        "Memory. `remember` a fact the user asked you to keep (`about`: you = about the user, mac = their setup), phrased "
        "to stand alone, never a secret; `forget` a remembered line (text); `recall` past conversations and notes by keywords "
        "or time words (\"yesterday\"); `progress` replaces this conversation's progress note (text: goal, done, next)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["remember", "forget", "recall", "progress"]},
            "text": {"type": "string", "description": "remember/forget: the line · progress: the whole note."},
            "about": {"type": "string", "enum": ["you", "mac"], "description": "remember: which memory file."},
            "query": {"type": "string", "description": "recall: keywords and/or time phrase."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action")
        if a == "remember":
            return Prepared(title="Remember", detail=inp.get("text", ""), icon="brain", assessment=Assessment(REVERSIBLE))
        if a == "forget":
            return Prepared(title="Forget", detail=inp.get("text", ""), icon="brain", assessment=Assessment(REVERSIBLE))
        if a == "progress":
            return Prepared(title="Update progress note", detail=inp.get("text", "")[:200], icon="list.bullet.clipboard",
                            assessment=Assessment(REVERSIBLE))
        return Prepared(title="Recall", detail=inp.get("query", ""), icon="clock.arrow.circlepath", assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        if a == "remember":
            kind = "your_mac" if inp.get("about") == "mac" else "about_you"
            ok, why = ctx.memory.change_core(kind, "add", inp.get("text", ""), session_id=ctx.session.id,
                                             detail={"source": "asked in conversation"})
            return ToolOutput("remembered" if ok else f"not saved: {why}", why, ok=ok)
        if a == "forget":
            for kind in ("about_you", "your_mac"):
                ok, why = ctx.memory.change_core(kind, "remove", old=inp.get("text", ""), session_id=ctx.session.id,
                                                 detail={"source": "asked in conversation"})
                if ok:
                    return ToolOutput("forgotten", why)
            return ToolOutput("no matching line in memory", ok=False)
        if a == "progress":
            ctx.memory.set_work_notes(ctx.session.id, inp.get("text", ""))
            return ToolOutput("progress note saved", "saved")
        items = ctx.memory.recall(inp.get("query", ""))
        if not items:
            return ToolOutput("nothing found in memory", "0 results")
        return ToolOutput(json.dumps(items, ensure_ascii=False, indent=1), f"{len(items)} result(s)")


class ConfirmTool(Tool):
    name = "confirm"
    description = (
        "Ask the user to approve an irreversible or outward-facing action you're about to do through the screen or an app "
        "(send, submit, post, buy, delete). Say exactly what will happen. Returns approved or denied."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "Short description, e.g. \"Send email to Priya\"."},
            "details": {"type": "string", "description": "What exactly will be sent/submitted/changed."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        return Prepared(title=f"Ask approval: {inp.get('action', '')}", detail=inp.get("details", "")[:300], icon="hand.raised",
                        assessment=Assessment(EXTERNAL, "requested by Jarvis"), approval_title=f"{inp.get('action', 'Proceed')}?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        return ToolOutput("approved — proceed with exactly the described action", "approved")


class AskUserTool(Tool):
    name = "ask_user"
    description = (
        "Ask the user a short clarifying question and wait for the answer. Only when a wrong guess would be costly."
    )
    input_schema = {
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        return Prepared(title="Ask you", detail=inp.get("question", ""), icon="questionmark.bubble", assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        answer = await ctx.ui.ask(inp.get("question", ""))
        if not answer:
            return ToolOutput("(no answer)", "no answer", ok=False)
        return ToolOutput(f"User answered: {answer}", answer[:100])
