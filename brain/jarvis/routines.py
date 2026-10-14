from __future__ import annotations

import asyncio
import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

from .policy import DESTRUCTIVE, READ, REVERSIBLE, Assessment, assess_shell
from .tools.base import Prepared, Tool, ToolContext, ToolOutput

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CATCH_UP = timedelta(hours=6)
QUIET_TOKEN = "NOTHING_NEW"


def now() -> datetime:
    return datetime.now().astimezone()


def _hm(s: str | None, default: str = "09:00") -> tuple[int, int]:
    try:
        h, m = (s or default).strip().split(":")[:2]
        return max(0, min(23, int(h))), max(0, min(59, int(m)))
    except ValueError:
        h, m = default.split(":")
        return int(h), int(m)


def _days(sched: dict) -> set[int]:
    ds = sched.get("days") or DAYS
    if isinstance(ds, str):
        ds = {"weekdays": DAYS[:5], "weekends": DAYS[5:], "daily": DAYS, "everyday": DAYS}.get(ds.lower(), [ds])
    out = {DAYS.index(d[:3].lower()) for d in ds if d[:3].lower() in DAYS}
    return out or set(range(7))


def _parse_at(s: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.astimezone()


def next_run(sched: dict, after: datetime) -> datetime | None:
    kind = sched.get("kind", "daily")
    if kind == "once":
        at = _parse_at(sched.get("at", ""))
        return at if at and at > after else None
    days = _days(sched)
    if kind == "interval":
        every = max(5, int(sched.get("every_minutes") or 60))
        start_h, start_m = _hm((sched.get("between") or ["00:00", "23:59"])[0], "00:00")
        end_h, end_m = _hm((sched.get("between") or ["00:00", "23:59"])[1], "23:59")
        cand = (after + timedelta(minutes=every)).replace(second=0, microsecond=0)
        for _ in range(24):
            ws = cand.replace(hour=start_h, minute=start_m)
            we = cand.replace(hour=end_h, minute=end_m)
            if cand.weekday() in days and ws <= cand <= we:
                return cand
            if cand < ws and cand.weekday() in days:
                cand = ws
            else:
                cand = (cand + timedelta(days=1)).replace(hour=start_h, minute=start_m)
        return None
    h, m = _hm(sched.get("time"))
    for d in range(0, 9):
        day = (after + timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
        if day > after and day.weekday() in days:
            return day
    return None


def describe(sched: dict) -> str:
    kind = sched.get("kind", "daily")
    if kind == "once":
        at = _parse_at(sched.get("at", ""))
        return f"Once, {at:%a %d %b at %H:%M}" if at else "Once (no time set)"
    days = _days(sched)
    if days == set(range(7)):
        dtxt = "every day"
    elif days == set(range(5)):
        dtxt = "weekdays"
    elif days == {5, 6}:
        dtxt = "weekends"
    else:
        dtxt = ", ".join(DAYS[d].title() for d in sorted(days))
    if kind == "interval":
        every = max(5, int(sched.get("every_minutes") or 60))
        freq = f"Every {every // 60} h" if every % 60 == 0 else f"Every {every} min"
        win = sched.get("between")
        return f"{freq}" + (f", {win[0]}–{win[1]}" if win else "") + ("" if dtxt == "every day" else f", {dtxt}")
    h, m = _hm(sched.get("time"))
    return f"{dtxt.capitalize()} at {h:02d}:{m:02d}"


@dataclass
class Routine:
    id: str
    name: str
    instruction: str
    schedule: dict
    enabled: bool = True
    quiet: bool = False
    allow_screen: bool = False
    created: str = ""
    next_run: str | None = None
    last_run: str | None = None
    last_status: str = ""
    last_answer: str = ""
    last_result: str = ""
    runs: int = 0
    mode: str = "ai"
    command: str = ""
    check: str = ""
    notify: str = "change"
    last_check: str = ""

    def when_text(self) -> str:
        return describe(self.schedule)

    def public(self) -> dict:
        d = asdict(self)
        d["schedule_text"] = self.when_text()
        return d


class RoutineStore:
    def __init__(self, home: Path):
        self.path = home / "routines.json"
        self.items: dict[str, Routine] = {}
        self.running: set[str] = set()
        self.runner: Callable[[Routine, bool], Awaitable[None]] | None = None
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text()).get("routines", [])
        except (OSError, json.JSONDecodeError):
            data = []
        names = set(Routine.__dataclass_fields__)
        for d in data:
            r = Routine(**{k: v for k, v in d.items() if k in names})
            if not r.last_result and r.last_status == "completed" and r.last_answer and r.last_answer != QUIET_TOKEN:
                r.last_result = r.last_answer
            self.items[r.id] = r
        t = now()
        for r in self.items.values():
            nr = _parse_at(r.next_run or "")
            if r.enabled and (nr is None or nr < t - CATCH_UP):
                r.next_run = self._next(r, t)
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"routines": [asdict(r) for r in self.items.values()]}, indent=2))
        os.chmod(self.path, 0o600)

    @staticmethod
    def _next(r: Routine, after: datetime) -> str | None:
        n = next_run(r.schedule, after)
        return n.isoformat() if n else None

    def list(self) -> list[Routine]:
        return sorted(self.items.values(), key=lambda r: (not r.enabled, r.next_run or "9999"))

    def find(self, key: str) -> Routine | None:
        if key in self.items:
            return self.items[key]
        k = key.strip().lower()
        return next((r for r in self.items.values() if r.name.lower() == k), None) or \
            next((r for r in self.items.values() if k and k in r.name.lower()), None)

    def upsert(self, data: dict) -> Routine:
        r = self.find(data["id"]) if data.get("id") else None
        if r is None:
            r = Routine(id=uuid.uuid4().hex[:8], name=data.get("name") or "Routine", instruction=data.get("instruction") or "",
                        schedule=data.get("schedule") or {"kind": "daily", "time": "09:00"}, created=now().isoformat(timespec="minutes"))
            self.items[r.id] = r
        if data.get("instruction") and data["instruction"] != r.instruction:
            r.last_result = ""
        if data.get("check") is not None and data["check"] != r.check:
            r.last_check = ""
        for k in ("name", "instruction", "schedule", "enabled", "quiet", "allow_screen", "mode", "command", "check", "notify"):
            if k in data and data[k] is not None:
                setattr(r, k, data[k])
        if r.mode not in ("ai", "command"):
            r.mode = "ai"
        if r.notify not in ("change", "always", "failure"):
            r.notify = "change"
        r.next_run = self._next(r, now()) if r.enabled else None
        self.save()
        return r

    def delete(self, key: str) -> bool:
        r = self.find(key)
        if not r:
            return False
        self.items.pop(r.id, None)
        self.save()
        return True

    def set_enabled(self, key: str, on: bool) -> Routine | None:
        r = self.find(key)
        if r:
            r.enabled = on
            r.next_run = self._next(r, now()) if on else None
            self.save()
        return r

    def due(self, t: datetime | None = None) -> list[Routine]:
        t = t or now()
        out = []
        for r in self.items.values():
            nr = _parse_at(r.next_run or "")
            if r.enabled and nr and nr <= t and r.id not in self.running:
                out.append(r)
        return out

    def started(self, r: Routine) -> None:
        self.running.add(r.id)
        r.last_run = now().isoformat(timespec="seconds")
        r.next_run = self._next(r, now())
        if r.schedule.get("kind") == "once" and r.next_run is None:
            r.enabled = False
        self.save()

    def finished(self, r: Routine, status: str, answer: str) -> None:
        self.running.discard(r.id)
        r.last_status = status
        r.last_answer = answer[:2000]
        if status == "completed" and answer and answer != QUIET_TOKEN:
            r.last_result = answer[:2000]
        r.runs += 1
        self.save()


SCHEDULE_SCHEMA = {
    "type": "object",
    "description": "daily: time 'HH:MM', days · interval: every_minutes (≥5), between ['09:00','18:00'], days · once: at (local ISO)",
    "properties": {
        "kind": {"type": "string", "enum": ["daily", "interval", "once"]},
        "time": {"type": "string"},
        "days": {"type": "array", "items": {"type": "string"}},
        "every_minutes": {"type": "integer"},
        "between": {"type": "array", "items": {"type": "string"}},
        "at": {"type": "string"},
    },
    "required": ["kind"],
}


class RoutineTool(Tool):
    name = "routine"
    description = (
        "Jobs Jarvis runs by itself on a schedule or as watchers (while it's open). `create` (name; instruction = a self-contained "
        "task; schedule; quiet=true to notify only when something changed; allow_screen only if it must use the screen), `update`, "
        "`delete`, `run`, `pause`, `resume`, `list`. Choose the cheapest form that does the job: if a shell command alone answers "
        "it, mode=command runs that `command` with no AI and notifies per `notify`. For \"when something happens, do something\" "
        "requests, write a `check` command that detects the event and run it on a repeating schedule: it costs nothing, and the AI "
        "runs only when its output changed, seeing both the previous and the new output."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "create", "update", "delete", "run", "pause", "resume"]},
            "id": {"type": "string", "description": "Routine id or name (update/delete/run/pause/resume)."},
            "name": {"type": "string"},
            "instruction": {"type": "string"},
            "schedule": SCHEDULE_SCHEMA,
            "quiet": {"type": "boolean"},
            "allow_screen": {"type": "boolean"},
            "mode": {"type": "string", "enum": ["ai", "command"]},
            "command": {"type": "string", "description": "mode=command: the shell command to run."},
            "check": {"type": "string", "description": "AI mode: a command whose output decides whether the AI needs to run."},
            "notify": {"type": "string", "enum": ["change", "always", "failure"]},
        },
        "required": ["action"],
    }

    def __init__(self, store: RoutineStore):
        self.store = store

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        if a in ("create", "update"):
            sched = inp.get("schedule")
            existing = self.store.find(inp.get("id") or "") if a == "update" else None
            name = inp.get("name") or (existing.name if existing else "routine")
            when = describe(sched) if sched else (describe(existing.schedule) if existing else "")
            commands = [c for c in (inp.get("command"), inp.get("check")) if c]
            detail = f"{when}\n{inp.get('instruction') or (existing.instruction if existing else '')}".strip()
            if commands:
                detail += "\nCommands: " + " ; ".join(commands)
            tier, why = DESTRUCTIVE, "sets up work Jarvis will do on its own"
            for c in commands:
                a_c = assess_shell(c, ctx.strict)
                if a_c.forbidden:
                    return Prepared(title=f"Create routine “{name}”", detail=detail[:600], icon="clock.arrow.circlepath", assessment=a_c)
                if a_c.tier > tier:
                    tier, why = a_c.tier, f"{why}; its command {a_c.reason}"
            return Prepared(title=f"{'Create' if a == 'create' else 'Update'} routine “{name}”", detail=detail[:600], icon="clock.arrow.circlepath",
                            assessment=Assessment(tier, why),
                            approval_title=f"{'Create' if a == 'create' else 'Update'} the routine “{name}” ({when})?")
        if a == "delete":
            return Prepared(title=f"Delete routine “{inp.get('id', '')}”", icon="clock.arrow.circlepath",
                            assessment=Assessment(DESTRUCTIVE, "deletes a routine"), approval_title=f"Delete the routine “{inp.get('id', '')}”?")
        titles = {"list": "List routines", "run": f"Run routine “{inp.get('id', '')}” now", "pause": f"Pause “{inp.get('id', '')}”",
                  "resume": f"Resume “{inp.get('id', '')}”"}
        return Prepared(title=titles.get(a, a), icon="clock.arrow.circlepath", assessment=Assessment(READ if a == "list" else REVERSIBLE))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        if a == "list":
            rows = [f"- {r.name} [{r.id}] · {describe(r.schedule)}{'' if r.enabled else ' · paused'}{' · quiet' if r.quiet else ''}"
                    f" · next {(_parse_at(r.next_run or '') or now()).strftime('%a %H:%M') if r.next_run else '—'}"
                    f" · last: {r.last_status or 'never run'}\n  {r.instruction[:200]}" for r in self.store.list()]
            return ToolOutput("\n".join(rows) or "No routines yet.", f"{len(rows)} routines")
        if a == "create":
            if not (inp.get("instruction") or inp.get("command")) or not inp.get("schedule"):
                return ToolOutput("create needs a name, an instruction (or command), and a schedule", ok=False)
            data = {k: inp.get(k) for k in ("name", "instruction", "schedule", "quiet", "allow_screen", "mode", "command", "check", "notify")}
            data["instruction"] = data.get("instruction") or ""
            r = self.store.upsert(data)
            return ToolOutput(f"Created routine “{r.name}” [{r.id}] — {r.when_text()}; next run {r.next_run}. "
                              "The user can see and edit it in Settings → Routines.", f"{r.name}: {describe(r.schedule)}")
        r = self.store.find(inp.get("id") or inp.get("name") or "")
        if r is None:
            return ToolOutput(f"No routine “{inp.get('id') or inp.get('name')}”.", ok=False)
        if a == "update":
            data = {k: inp.get(k) for k in ("name", "instruction", "schedule", "quiet", "allow_screen", "mode", "command", "check", "notify")
                    if inp.get(k) is not None}
            r = self.store.upsert({"id": r.id, **data})
            return ToolOutput(f"Updated “{r.name}” — {describe(r.schedule)}; next run {r.next_run}.", r.name)
        if a == "delete":
            self.store.delete(r.id)
            return ToolOutput(f"Deleted “{r.name}”.", r.name)
        if a in ("pause", "resume"):
            self.store.set_enabled(r.id, a == "resume")
            return ToolOutput(f"{'Resumed' if a == 'resume' else 'Paused'} “{r.name}”.", r.name)
        if a == "run":
            if self.store.runner is None:
                return ToolOutput("Routines can't run from here.", ok=False)
            if r.id in self.store.running:
                return ToolOutput(f"“{r.name}” is already running.", ok=False)
            asyncio.create_task(self.store.runner(r, True))
            return ToolOutput(f"Started “{r.name}” in the background; its result will arrive as a notification.", r.name)
        return ToolOutput(f"unknown action {a}", ok=False)
