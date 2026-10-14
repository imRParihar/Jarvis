from __future__ import annotations

import asyncio
import sys
from typing import Protocol

from .rpc import Peer


class UI(Protocol):
    async def emit(self, type: str, **data) -> None: ...
    async def approve(self, title: str, detail: str, risk: str, allow_always: bool, touch_id: bool = False,
                      allow_task: bool = False) -> str: ...
    async def ask(self, question: str) -> str: ...


class StdioUI:
    def __init__(self, peer: Peer, task_id: str):
        self.peer = peer
        self.task_id = task_id

    async def emit(self, type: str, **data) -> None:
        await self.peer.notify("task.event", {"task_id": self.task_id, "type": type, **data})

    async def approve(self, title: str, detail: str, risk: str, allow_always: bool, touch_id: bool = False,
                      allow_task: bool = False) -> str:
        r = await self.peer.request("ui.approve", {"task_id": self.task_id, "title": title, "detail": detail, "risk": risk,
                                                   "allow_always": allow_always, "touch_id": touch_id, "allow_task": allow_task})
        return (r or {}).get("decision", "deny")

    async def ask(self, question: str) -> str:
        r = await self.peer.request("ui.ask", {"task_id": self.task_id, "question": question})
        return (r or {}).get("answer", "")


class QuietUI:
    def __init__(self):
        self.denied: list[str] = []

    async def emit(self, type: str, **data) -> None:
        pass

    async def approve(self, title: str, detail: str, risk: str, allow_always: bool, touch_id: bool = False,
                      allow_task: bool = False) -> str:
        self.denied.append(title)
        return "deny"

    async def ask(self, question: str) -> str:
        return ""


class ConsoleUI:
    def __init__(self, auto_approve: bool = False, quiet: bool = False):
        self.auto_approve = auto_approve
        self.quiet = quiet
        self.events: list[dict] = []
        self._narrating = False

    def _p(self, s: str) -> None:
        print(s, flush=True)

    async def emit(self, type: str, **data) -> None:
        self.events.append({"type": type, **data})
        if self.quiet:
            return
        if type == "narration":
            if data.get("delta"):
                if not self._narrating:
                    sys.stdout.write("  \033[2m")
                    self._narrating = True
                sys.stdout.write(data.get("text", ""))
                sys.stdout.flush()
            return
        if self._narrating:
            sys.stdout.write("\033[0m\n")
            self._narrating = False
        if type == "step.start":
            self._p(f"  → {data.get('title')}" + (f"  \033[2m{data.get('detail', '')[:160]}\033[0m" if data.get("detail") else ""))
        elif type == "step.end":
            mark = {"ok": "\033[32m✓\033[0m", "denied": "\033[33m✋\033[0m"}.get(data.get("status", ""), "\033[31m✗\033[0m")
            self._p(f"    {mark} {data.get('summary', '')[:160]} ({data.get('ms', 0)}ms)")
        elif type == "answer":
            self._p(f"\n\033[1m{data.get('text', '')}\033[0m\n")
        elif type in ("error", "info"):
            self._p(f"  [{type}] {data.get('text', '')}")
        elif type == "done":
            self._p(f"  — {data.get('status')} · {data.get('footer', '')}")

    async def approve(self, title: str, detail: str, risk: str, allow_always: bool, touch_id: bool = False,
                      allow_task: bool = False) -> str:
        if self.auto_approve:
            self._p(f"  [auto-approved] {title} {detail[:120]}")
            return "approve"
        self._p(f"\n  \033[33mAPPROVAL ({risk})\033[0m {title}\n    {detail}")
        ans = await asyncio.to_thread(input, "    approve? [y/N/a=always] ")
        return {"y": "approve", "yes": "approve", "a": "always"}.get(ans.strip().lower(), "deny")

    async def ask(self, question: str) -> str:
        if self.auto_approve or not sys.stdin.isatty():
            self._p(f"  [asked] {question} → (no interactive answer)")
            return ""
        return await asyncio.to_thread(input, f"\n  Jarvis asks: {question}\n  > ")
