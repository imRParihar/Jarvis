from __future__ import annotations

from ..policy import READ, Assessment
from .base import Prepared, Tool, ToolContext, ToolOutput, clip


class HistoryTool(Tool):
    name = "history"
    description = (
        "Search and reopen earlier conversations with Jarvis, beyond the recent recap: `search` (query, days) finds past requests, "
        "what Jarvis did (sites, commands, files, apps) and what it answered; `open` (id: a task or conversation id from search) "
        "shows that conversation's requests, every step with its inputs, and the answers, so you can redo or continue it."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["search", "open"]},
            "query": {"type": "string", "description": "search: words to look for; empty lists the most recent."},
            "days": {"type": "number", "description": "search: only the last N days."},
            "id": {"type": "string", "description": "open: a task_id or session_id from search results."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action")
        title = f"Search history for “{inp.get('query', '')}”" if a == "search" else "Open a past conversation"
        return Prepared(title=title, detail=str(inp.get("query") or inp.get("id") or ""), icon="clock.arrow.circlepath",
                        assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        mem = ctx.memory
        if inp.get("action") == "open":
            ref = str(inp.get("id") or "").strip()
            conv = mem.conversation(ref)
            if not conv["turns"]:
                return ToolOutput(f"No conversation or task with id {ref}.", "not found", ok=False)
            rows = [f"Conversation {conv['session_id']}: {conv['title']}"]
            for t in conv["turns"]:
                rows.append(f"\n[{t['when']}] User: {t['request'][:800]}")
                for s in t["steps"][:40]:
                    rows.append(f"  {s['idx']}. {s['tool']} {s['input'][:240]} → {(s['summary'] or '')[:160]}"
                                f"{'' if s['ok'] else ' [failed]'}")
                rows.append(f"  Jarvis ({t['status']}): {t['answer'][:1200]}")
            return ToolOutput(clip("\n".join(rows)), f"{len(conv['turns'])} turns")
        days = inp.get("days")
        hits = mem.search_history(str(inp.get("query") or ""), float(days) if days else None, exclude=ctx.session.id)
        if not hits:
            return ToolOutput("Nothing matching in past conversations.", "no matches")
        rows = [f"[{h['when']}] task {h['task_id']} · conversation {h['session_id']} “{h['conversation'][:60]}” · {h['steps']} steps\n"
                f"  User: {h['request']}\n  Jarvis ({h['status']}): {h['answer']}" for h in hits]
        return ToolOutput("\n".join(rows), f"{len(hits)} matches")
