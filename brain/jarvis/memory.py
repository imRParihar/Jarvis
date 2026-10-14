import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

AUDIT_ANCHOR = "jarvis-audit-anchor"
HISTORY_STOP = {"what", "did", "the", "and", "yesterday", "today", "last", "week", "when", "how", "was", "were", "with", "that", "this",
                "about", "you", "for", "can", "please", "jarvis", "again", "same", "time", "done", "did", "find", "show", "from"}


def strip_context_text(text: str) -> str:
    return text.split("</context>", 1)[-1].strip() if "</context>" in text else text.strip()

PROFILE_TEMPLATE = """# About me
<!-- Jarvis reads this file before every task. Edit freely. -->
- Name:
- Work:
- Preferred browser:
- Important folders:

# Preferences
-
"""

SCHEMA = """
create table if not exists tasks(
    id text primary key, session_id text, text text, context text, status text, answer text,
    started_at real, ended_at real, steps integer default 0, cost real default 0, model text
);
create table if not exists steps(
    id integer primary key autoincrement, task_id text, idx integer, tool text, input text, summary text,
    ok integer, tier integer, decision text, ms integer, ts real
);
create table if not exists facts(
    id integer primary key autoincrement, text text, created_at real, source text, active integer default 1
);
create virtual table if not exists mem_fts using fts5(kind unindexed, ref unindexed, body, ts unindexed);
create virtual table if not exists history_fts using fts5(task_id unindexed, session_id unindexed, body, ts unindexed);
create table if not exists sessions(
    id text primary key, title text, created_at real, updated_at real, backend text, cc_session_id text, turns integer default 0
);
create table if not exists audit(
    id integer primary key autoincrement, ts real, kind text, ref text, payload text, prev text, hash text
);
create table if not exists memory_log(
    id integer primary key autoincrement, ts real, action text, kind text, text text, old text, session_id text, detail text
);
"""

CORE = {
    "about_you": ("about-you.md", "About you", 2000,
                  "What Jarvis knows about you: who you are, preferences, people and projects. One fact per line."),
    "your_mac": ("your-mac.md", "Your Mac", 2500,
                 "Your apps, folders, sites and accounts, and lessons about getting things done on this Mac. One fact per line."),
}
SECRET = re.compile(r"(?i)(pass(word|code)|api[ _-]?key|secret|token|otp|cvv)\s*[:=]|\bsk-[a-z0-9_-]{12,}|\b(?:\d[ -]?){13,19}\b")


class Memory:
    def __init__(self, home: Path):
        self.home = home
        (home / "memory").mkdir(parents=True, exist_ok=True)
        (home / "journal").mkdir(parents=True, exist_ok=True)
        self.profile_path = home / "memory" / "profile.md"
        if not self.profile_path.exists():
            self.profile_path.write_text(PROFILE_TEMPLATE)
        self.db = sqlite3.connect(home / "jarvis.db", check_same_thread=False)
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()
        self.notes_dir = home / "memory" / "notes"
        self.work_dir = home / "memory" / "work"
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._migrate_core()
        self.backfill_sessions()
        self.backfill_history()

    def _migrate(self) -> None:
        cols = {r[1] for r in self.db.execute("pragma table_info(tasks)")}
        for name, kind in (("tokens_in", "integer default 0"), ("tokens_cached", "integer default 0"), ("tokens_out", "integer default 0"),
                           ("calls", "integer default 0"), ("peak_context", "integer default 0"), ("methods", "text"),
                           ("cache_write", "integer default 0"), ("web_searches", "integer default 0")):
            if name not in cols:
                self.db.execute(f"alter table tasks add column {name} {kind}")
        if "via" not in {r[1] for r in self.db.execute("pragma table_info(steps)")}:
            self.db.execute("alter table steps add column via text")
        if "learned_turns" not in {r[1] for r in self.db.execute("pragma table_info(sessions)")}:
            self.db.execute("alter table sessions add column learned_turns integer default 0")

    def audit(self, kind: str, ref: str, payload: dict) -> str:
        row = self.db.execute("select hash from audit order by id desc limit 1").fetchone()
        prev = row[0] if row else "genesis"
        ts = time.time()
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(f"{prev}|{kind}|{ref}|{body}|{ts:.6f}".encode()).hexdigest()
        self.db.execute("insert into audit(ts, kind, ref, payload, prev, hash) values(?,?,?,?,?,?)", (ts, kind, ref, body, prev, digest))
        return digest

    def audit_head(self) -> str | None:
        row = self.db.execute("select hash from audit order by id desc limit 1").fetchone()
        return row[0] if row else None

    @staticmethod
    def anchor_audit(head: str | None) -> None:
        if not head:
            return
        try:
            subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-a", os.environ.get("USER", "jarvis"), "-s",
                            AUDIT_ANCHOR, "-w", head], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    @staticmethod
    def read_anchor() -> str | None:
        try:
            out = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", AUDIT_ANCHOR, "-w"], capture_output=True,
                                 text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None

    def verify_audit(self, anchor: str | None) -> dict:
        rows = self.db.execute("select id, ts, kind, ref, payload, prev, hash from audit order by id").fetchall()
        prev, count, broken, anchored = "genesis", 0, None, 0
        for rid, ts, kind, ref, body, rprev, rhash in rows:
            expect = hashlib.sha256(f"{prev}|{kind}|{ref}|{body}|{ts:.6f}".encode()).hexdigest()
            if rprev != prev or rhash != expect:
                broken = datetime.fromtimestamp(ts).strftime("%-d %b %Y, %H:%M") if isinstance(ts, (int, float)) else str(rid)
                break
            count += 1
            prev = rhash
            if anchor and rhash == anchor:
                anchored = count
        if not anchor:
            state = "missing"
        elif anchored:
            state = "found"
        else:
            state = "not found"
        return {"ok": broken is None and state != "not found", "entries": len(rows), "checked": count, "broken_at": broken,
                "anchor": state, "anchored": anchored}

    def spent_today(self) -> float:
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        row = self.db.execute("select sum(cost) from tasks where started_at >= ? and cost is not null", (start,)).fetchone()
        return float(row[0] or 0)

    def _migrate_core(self) -> None:
        for kind in CORE:
            if self.core_path(kind).exists():
                continue
            entries: list[str] = []
            if kind == "about_you":
                for line in self.profile().splitlines():
                    line = line.strip().lstrip("-").strip()
                    if line and not line.startswith("#") and not line.endswith(":"):
                        entries.append(line)
            else:
                entries = [t for _, t, _ in self.facts(200)]
            self._write_core(kind, entries)
            for e in entries:
                self.log("added", kind, e, detail={"source": "imported from the old memory"})

    def core_path(self, kind: str) -> Path:
        return self.home / "memory" / CORE[kind][0]

    def core_entries(self, kind: str) -> list[str]:
        try:
            text = self.core_path(kind).read_text()
        except OSError:
            return []
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        out = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(("- ", "* ")) and len(line) > 2:
                out.append(line[2:].strip())
            elif line and not line.startswith("#"):
                out.append(line)
        return out

    def core(self) -> dict[str, list[str]]:
        return {k: self.core_entries(k) for k in CORE}

    @staticmethod
    def core_size(entries: list[str]) -> int:
        return sum(len(e) + 3 for e in entries)

    def _write_core(self, kind: str, entries: list[str]) -> None:
        _, title, limit, blurb = CORE[kind]
        body = (f"# {title}\n<!-- {blurb} Jarvis reads this before every request and keeps it up to date; edit freely. "
                f"Limit: {limit} characters. -->\n\n")
        body += "\n".join(f"- {e}" for e in entries) + ("\n" if entries else "")
        self.core_path(kind).write_text(body)

    def core_text(self, kind: str) -> str:
        try:
            return self.core_path(kind).read_text()
        except OSError:
            return ""

    def editable_text(self, kind: str) -> str:
        return "\n".join(f"- {e}" for e in self.core_entries(kind))

    def save_core_text(self, kind: str, text: str) -> list[str]:
        before = self.core_entries(kind)
        after = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(("- ", "* ")):
                line = line[2:].strip()
            if line and not line.startswith(("#", "<!--")):
                after.append(" ".join(line.split()))
        self._write_core(kind, after)
        if before != after:
            self.log("edited", kind, f"{len(after)} lines", detail={"source": "you"})
        return after

    @staticmethod
    def _norm(text: str) -> str:
        return " ".join(text.split()).casefold()

    def _match(self, entries: list[str], text: str) -> int | None:
        t = self._norm(text)
        if not t:
            return None
        norm = [self._norm(e) for e in entries]
        for i, e in enumerate(norm):
            if e == t:
                return i
        for i, e in enumerate(norm):
            if t in e or e in t:
                return i
        return None

    def change_core(self, kind: str, op: str, text: str = "", old: str = "", session_id: str | None = None,
                    detail: dict | None = None) -> tuple[bool, str]:
        if kind not in CORE:
            return False, f"unknown memory file {kind}"
        text = " ".join((text or "").split())[:240]
        if op in ("add", "replace") and (not text or SECRET.search(text)):
            return False, "empty, or looks like a secret"
        entries = self.core_entries(kind)
        title, limit = CORE[kind][1], CORE[kind][2]
        if op == "add":
            if self._norm(text) in {self._norm(e) for e in entries}:
                return False, "already remembered"
            if self.core_size(entries + [text]) > limit:
                return False, f"{title} is full ({limit} characters): merge or remove lines first"
            entries.append(text)
            self._write_core(kind, entries)
            self.log("added", kind, text, session_id=session_id, detail=detail)
            return True, "added"
        idx = self._match(entries, old or text)
        if idx is None:
            return False, "no matching line"
        if op == "remove":
            gone = entries.pop(idx)
            self._write_core(kind, entries)
            self.log("removed", kind, gone, session_id=session_id, detail=detail)
            return True, "removed"
        if op == "replace":
            prev = entries[idx]
            entries[idx] = text
            if self.core_size(entries) > limit:
                return False, f"{title} would exceed {limit} characters"
            self._write_core(kind, entries)
            self.log("updated", kind, text, old=prev, session_id=session_id, detail=detail)
            return True, "updated"
        return False, f"unknown op {op}"

    def log(self, action: str, kind: str, text: str, old: str = "", session_id: str | None = None,
            detail: dict | None = None) -> None:
        self.audit("memory", kind, {"action": action, "text": text, "old": old, "session": session_id})
        self.db.execute("insert into memory_log(ts, action, kind, text, old, session_id, detail) values(?,?,?,?,?,?,?)",
                        (time.time(), action, kind, text, old, session_id, json.dumps(detail or {})))
        self.db.commit()

    def memory_log(self, limit: int = 60) -> list[dict]:
        rows = self.db.execute("select id, ts, action, kind, text, old, session_id, detail from memory_log order by id desc limit ?",
                               (limit,)).fetchall()
        out = []
        for i, ts, action, kind, text, old, sid, detail in rows:
            try:
                d = json.loads(detail or "{}")
            except json.JSONDecodeError:
                d = {}
            out.append({"id": i, "when": datetime.fromtimestamp(ts).strftime("%a %d %b · %H:%M"), "action": action, "kind": kind,
                        "text": text, "old": old or "", "session_id": sid or "", "detail": d})
        return out

    def append_note(self, text: str, session_id: str | None = None) -> None:
        text = " ".join(text.split())
        if not text:
            return
        now = datetime.now()
        path = self.notes_dir / f"{now:%Y-%m-%d}.md"
        with path.open("a") as f:
            if f.tell() == 0:
                f.write(f"# Notes — {now:%A, %d %B %Y}\n\n")
            f.write(f"- {now:%H:%M} · {text}\n")
        self.db.execute("insert into mem_fts(kind, ref, body, ts) values('note', ?, ?, ?)", (session_id or "", text, time.time()))
        self.db.commit()

    def _work_path(self, session_id: str) -> Path:
        return self.work_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}.md"

    def work_notes(self, session_id: str) -> str:
        try:
            return self._work_path(session_id).read_text().strip()
        except OSError:
            return ""

    def set_work_notes(self, session_id: str, text: str) -> None:
        self._work_path(session_id).write_text(text.strip()[:4000] + "\n")

    def unlearned_turns(self, session_id: str) -> tuple[list[dict], int]:
        row = self.db.execute("select coalesce(learned_turns, 0) from sessions where id=?", (session_id,)).fetchone()
        done = row[0] if row else 0
        rows = self.db.execute(
            "select id, text, status, answer, started_at from tasks where session_id=? and status != 'running' order by started_at",
            (session_id,)).fetchall()
        turns = [{"id": t, "text": x, "status": st, "answer": a or "", "when": datetime.fromtimestamp(ts).strftime("%H:%M"),
                  "steps": self.task_steps(t)} for t, x, st, a, ts in rows]
        return turns[done:], len(turns)

    def mark_learned(self, session_id: str, count: int) -> None:
        self.db.execute("update sessions set learned_turns=? where id=?", (count, session_id))
        self.db.commit()

    def sessions_to_learn(self, within_seconds: float = 86400) -> list[str]:
        rows = self.db.execute(
            "select s.id from sessions s where s.updated_at > ? and s.id not like 'routine-%' and s.id not like 'sub-%' and "
            "(select count(*) from tasks t where t.session_id = s.id and t.status != 'running') > coalesce(s.learned_turns, 0) "
            "order by s.updated_at", (time.time() - within_seconds,)).fetchall()
        return [r[0] for r in rows]

    def profile(self) -> str:
        try:
            text = self.profile_path.read_text()
        except OSError:
            return ""
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        meaningful = [l for l in text.splitlines() if re.search(r":\s*\S", l) or (l.strip().startswith("- ") and len(l.strip()) > 2)]
        return text.strip() if meaningful else ""

    def facts(self, limit: int = 40) -> list[tuple[int, str, float]]:
        rows = self.db.execute("select id, text, created_at from facts where active=1 order by id desc limit ?", (limit,)).fetchall()
        return list(reversed(rows))

    def remember(self, text: str, source: str = "user") -> int:
        now = time.time()
        cur = self.db.execute("insert into facts(text, created_at, source) values(?,?,?)", (text.strip(), now, source))
        fid = cur.lastrowid
        self.db.execute("insert into mem_fts(kind, ref, body, ts) values('fact', ?, ?, ?)", (str(fid), text, now))
        self.db.commit()
        return fid

    def forget(self, fact_id: int) -> bool:
        cur = self.db.execute("update facts set active=0 where id=?", (fact_id,))
        self.db.execute("delete from mem_fts where kind='fact' and ref=?", (str(fact_id),))
        self.db.commit()
        return cur.rowcount > 0

    def session_touch(self, session_id: str, text: str, backend: str) -> None:
        now = time.time()
        row = self.db.execute("select id from sessions where id=?", (session_id,)).fetchone()
        if row:
            self.db.execute("update sessions set updated_at=?, turns=turns+1 where id=?", (now, session_id))
        else:
            title = text.strip().replace("\n", " ")
            title = title[:80] + ("…" if len(title) > 80 else "")
            self.db.execute("insert into sessions(id, title, created_at, updated_at, backend, turns) values(?,?,?,?,?,1)",
                            (session_id, title, now, now, backend))
        self.db.commit()

    def session_set_cc(self, session_id: str, cc_session_id: str | None) -> None:
        if cc_session_id:
            self.db.execute("update sessions set cc_session_id=? where id=?", (cc_session_id, session_id))
            self.db.commit()

    def session_info(self, session_id: str) -> dict | None:
        row = self.db.execute("select id, title, cc_session_id, backend from sessions where id=?", (session_id,)).fetchone()
        if not row:
            return None
        turns = self.db.execute(
            "select text, answer, status from tasks where session_id=? and status != 'running' order by started_at", (session_id,)
        ).fetchall()
        return {"id": row[0], "title": row[1], "cc_session_id": row[2], "backend": row[3],
                "turns": [{"text": t, "answer": a or "", "status": st} for t, a, st in turns]}

    def routine_runs(self, routine_id: str, limit: int = 10) -> list[dict]:
        rows = self.db.execute(
            "select id, session_id, started_at, ended_at, status, steps, answer, cost from tasks where session_id like ? "
            "order by started_at desc limit ?", (f"routine-{routine_id}-%", limit)).fetchall()
        return [{"task_id": t, "session_id": sid, "when": datetime.fromtimestamp(st).strftime("%a %H:%M") if st else "",
                 "seconds": round(en - st, 1) if st and en else None, "status": status, "steps": steps or 0,
                 "answer": (a or "")[:600], "cost": c} for t, sid, st, en, status, steps, a, c in rows]

    def sessions_list(self, query: str = "", limit: int = 100) -> list[dict]:
        q = """select s.id, s.title, s.updated_at, s.turns,
                      (select answer from tasks t where t.session_id = s.id order by started_at desc limit 1) as last
               from sessions s where s.id not like 'sub-%' and not (s.id like 'routine-%' and coalesce(
                   (select answer from tasks t where t.session_id = s.id order by started_at desc limit 1), '') = 'NOTHING_NEW')"""
        args: tuple = ()
        if query.strip():
            q += " and s.id in (select session_id from tasks where text like ? or answer like ?)"
            like = f"%{query.strip()}%"
            args = (like, like)
        q += " order by s.updated_at desc limit ?"
        rows = self.db.execute(q, args + (limit,)).fetchall()
        return [{"id": sid, "title": title or "(untitled)", "when": datetime.fromtimestamp(up).strftime("%a %d %b · %H:%M") if up else "",
                 "turns": turns or 0, "last_answer": (last or "")[:300]}
                for sid, title, up, turns, last in rows]

    def session_turns(self, session_id: str) -> list[dict]:
        rows = self.db.execute(
            "select id, text, status, answer, started_at, ended_at, steps, cost, tokens_in, tokens_cached, tokens_out, calls, "
            "cache_write, methods, model, web_searches from tasks where session_id=? order by started_at",
            (session_id,)).fetchall()
        out = []
        for tid, text, status, answer, st, en, steps, cost, tin, tcache, tout, calls, cwrite, methods, model, searches in rows:
            try:
                meth = json.loads(methods) if methods else {}
            except json.JSONDecodeError:
                meth = {}
            out.append({"id": tid, "text": text, "status": status, "answer": answer or "", "steps": steps or 0,
                        "when": datetime.fromtimestamp(st).strftime("%H:%M") if st else "",
                        "seconds": round((en or st) - st, 1) if st else 0, "cost": cost,
                        "usage": {"input": tin or 0, "cache_write": cwrite or 0, "cache_read": tcache or 0, "output": tout or 0,
                                  "turns": calls or 0, "web_searches": searches or 0},
                        "methods": meth, "model": model or "",
                        "step_list": self.task_steps(tid)})
        return out

    def backfill_sessions(self) -> None:
        rows = self.db.execute(
            "select session_id, min(started_at), max(coalesce(ended_at, started_at)), count(*) from tasks "
            "where session_id is not null and session_id not in (select id from sessions) group by session_id").fetchall()
        for sid, first, last, n in rows:
            t = self.db.execute("select text from tasks where session_id=? order by started_at limit 1", (sid,)).fetchone()
            title = (t[0] if t else "").strip().replace("\n", " ")[:80]
            self.db.execute("insert into sessions(id, title, created_at, updated_at, backend, turns) values(?,?,?,?,?,?)",
                            (sid, title, first, last, "", n))
        self.db.commit()

    def task_started(self, task_id: str, session_id: str, text: str, context: dict | None, model: str) -> None:
        self.audit("task", task_id, {"session": session_id, "text": text[:2000], "model": model})
        self.db.execute(
            "insert or replace into tasks(id, session_id, text, context, status, started_at, model) values(?,?,?,?,?,?,?)",
            (task_id, session_id, text, json.dumps(context or {}), "running", time.time(), model),
        )
        self.db.commit()

    def step(self, task_id: str, idx: int, tool: str, inp: dict, summary: str, ok: bool, tier: int, decision: str, ms: int,
             via: str = "") -> None:
        slim = {k: (v if not isinstance(v, str) or len(v) < 2000 else v[:2000] + "…") for k, v in (inp or {}).items()}
        self.audit("step", task_id, {"idx": idx, "tool": tool, "input": slim, "summary": summary[:500], "ok": bool(ok), "tier": tier,
                                     "decision": decision, "via": via})
        self.db.execute(
            "insert into steps(task_id, idx, tool, input, summary, ok, tier, decision, ms, ts, via) values(?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, idx, tool, json.dumps(slim), summary[:2000], int(ok), tier, decision, ms, time.time(), via),
        )
        self.db.commit()

    def task_finished(self, task_id: str, status: str, answer: str, steps: int, cost: float | None, usage: dict | None = None) -> None:
        now = time.time()
        u = usage or {}
        self.audit("done", task_id, {"status": status, "answer": (answer or "")[:1000], "steps": steps, "cost": cost, "usage": u})
        self.db.execute(
            "update tasks set status=?, answer=?, ended_at=?, steps=?, cost=?, tokens_in=?, cache_write=?, tokens_cached=?, tokens_out=?, "
            "calls=?, web_searches=?, methods=? where id=?",
            (status, answer, now, steps, cost, u.get("input", 0), u.get("cache_write", 0), u.get("cache_read", 0), u.get("output", 0),
             u.get("turns", 0), u.get("web_searches", 0), json.dumps(u.get("methods") or {}), task_id),
        )
        row = self.db.execute("select text, started_at from tasks where id=?", (task_id,)).fetchone()
        if row:
            body = f"{row[0]}\n{answer}"
            self.db.execute("insert into mem_fts(kind, ref, body, ts) values('task', ?, ?, ?)", (task_id, body, row[1]))
            self._journal(row[0], status, answer, steps, cost, row[1])
            self._index_history(task_id)
        self.db.commit()

    HISTORY_KEYS = ("url", "command", "path", "dest", "name", "query", "text", "action", "app", "labels", "source", "instruction")

    def _index_history(self, task_id: str) -> None:
        row = self.db.execute("select session_id, text, answer, started_at from tasks where id=?", (task_id,)).fetchone()
        if not row or (row[0] or "").startswith("sub-"):
            return
        sid, text, answer, ts = row
        did = []
        for tool, inp, summary in self.db.execute("select tool, input, summary from steps where task_id=? order by id", (task_id,)):
            try:
                args = json.loads(inp or "{}")
            except json.JSONDecodeError:
                args = {}
            bits = [str(args[k])[:160] for k in self.HISTORY_KEYS if isinstance(args, dict) and args.get(k)]
            did.append(f"{tool} {' '.join(bits)} {(summary or '')[:120]}")
        body = f"{strip_context_text(text or '')}\n{answer or ''}\n" + "\n".join(did)
        self.db.execute("delete from history_fts where task_id=?", (task_id,))
        self.db.execute("insert into history_fts(task_id, session_id, body, ts) values(?,?,?,?)", (task_id, sid or "", body, ts or 0))

    def backfill_history(self) -> None:
        if self.db.execute("select count(*) from history_fts").fetchone()[0]:
            return
        for (tid,) in self.db.execute("select id from tasks where status != 'running' order by started_at desc limit 5000").fetchall():
            self._index_history(tid)
        self.db.commit()

    def search_history(self, query: str = "", days: float | None = None, limit: int = 12, exclude: str = "") -> list[dict]:
        since = time.time() - days * 86400 if days else 0
        words = [w for w in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_./:-]{1,}", query) if w.lower() not in HISTORY_STOP]
        rows = []
        if words:
            match = " OR ".join('"' + w.replace('"', "") + '"' for w in words[:10])
            try:
                rows = self.db.execute(
                    "select task_id, session_id, ts from history_fts where history_fts match ? and ts >= ? order by bm25(history_fts) "
                    "limit ?", (match, since, limit * 4)).fetchall()
            except sqlite3.OperationalError:
                rows = []
        else:
            rows = self.db.execute("select id, session_id, started_at from tasks where status != 'running' and started_at >= ? "
                                   "and session_id not like 'sub-%' order by started_at desc limit ?", (since, limit * 4)).fetchall()
        out, seen = [], set()
        for tid, sid, _ in rows:
            if sid == exclude or tid in seen:
                continue
            seen.add(tid)
            t = self.db.execute("select text, answer, status, started_at, steps from tasks where id=?", (tid,)).fetchone()
            if not t:
                continue
            title = self.db.execute("select title from sessions where id=?", (sid,)).fetchone()
            out.append({"task_id": tid, "session_id": sid, "conversation": (title[0] if title else "") or "",
                        "when": datetime.fromtimestamp(t[3]).strftime("%a %d %b %Y %H:%M") if t[3] else "",
                        "request": strip_context_text(t[0] or "")[:300], "answer": (t[1] or "")[:400], "status": t[2], "steps": t[4] or 0})
            if len(out) >= limit:
                break
        return out

    def conversation(self, ref: str) -> dict:
        sid = ref
        row = self.db.execute("select session_id from tasks where id=?", (ref,)).fetchone()
        if row:
            sid = row[0]
        title = self.db.execute("select title from sessions where id=?", (sid,)).fetchone()
        turns = []
        for tid, text, status, answer, st in self.db.execute(
                "select id, text, status, answer, started_at from tasks where session_id=? order by started_at", (sid,)).fetchall():
            turns.append({"task_id": tid, "when": datetime.fromtimestamp(st).strftime("%a %d %b %Y %H:%M") if st else "",
                          "request": strip_context_text(text or ""), "status": status, "answer": answer or "", "steps": self.task_steps(tid)})
        return {"session_id": sid, "title": (title[0] if title else "") or "", "turns": turns}

    def _plan_path(self, session_id: str) -> Path:
        return self.work_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}.plan.json"

    def plan(self, session_id: str) -> list[dict]:
        try:
            data = json.loads(self._plan_path(session_id).read_text())
        except (OSError, json.JSONDecodeError):
            return []
        return data if isinstance(data, list) else []

    def set_plan(self, session_id: str, items: list[dict]) -> None:
        self._plan_path(session_id).write_text(json.dumps(items[:30], ensure_ascii=False, indent=1))

    def interrupted_tasks(self, within_hours: float = 24) -> list[dict]:
        since = time.time() - within_hours * 3600
        rows = self.db.execute("select id, session_id, text, started_at from tasks where status='running' and started_at >= ? "
                               "order by started_at", (since,)).fetchall()
        self.db.execute("update tasks set status='interrupted', answer=coalesce(answer, 'Interrupted before it finished.'), "
                        "ended_at=coalesce(ended_at, ?) where status='running'", (time.time(),))
        self.db.commit()
        return [{"task_id": t, "session_id": s, "text": strip_context_text(x or ""), "started": st} for t, s, x, st in rows]

    def _journal(self, text: str, status: str, answer: str, steps: int, cost: float, started: float) -> None:
        dt = datetime.fromtimestamp(started)
        path = self.home / "journal" / f"{dt:%Y-%m-%d}.md"
        first = (answer or "").strip().splitlines()[0][:200] if answer and answer.strip() else ""
        line = (f"- {dt:%H:%M} · {text.strip()[:200]} → **{status}**" + (f": {first}" if first else "")
                + f" _({steps} steps" + (f", ${cost:.4f}" if cost is not None else "") + ")_\n")
        with path.open("a") as f:
            if f.tell() == 0:
                f.write(f"# Jarvis journal — {dt:%A, %d %B %Y}\n\n")
            f.write(line)

    @staticmethod
    def _time_range(query: str) -> tuple[float, float] | None:
        q = query.lower()
        now = datetime.now()
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if "yesterday" in q:
            return (today - timedelta(days=1)).timestamp(), today.timestamp()
        if "today" in q or "this morning" in q:
            return today.timestamp(), now.timestamp()
        if "last week" in q or "past week" in q or "this week" in q:
            return (today - timedelta(days=7)).timestamp(), now.timestamp()
        m = re.search(r"last (\d+) days", q)
        if m:
            return (today - timedelta(days=int(m.group(1)))).timestamp(), now.timestamp()
        return None

    def recall(self, query: str, limit: int = 12) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        rng = self._time_range(query)
        if rng:
            rows = self.db.execute(
                "select id, text, status, answer, started_at from tasks where started_at between ? and ? order by started_at limit 60",
                rng,
            ).fetchall()
            for tid, text, status, answer, ts in rows:
                seen.add(tid)
                out.append({"kind": "task", "when": datetime.fromtimestamp(ts).strftime("%a %d %b %H:%M"), "request": text,
                            "status": status, "result": (answer or "")[:400]})
        words = [w for w in re.findall(r"[A-Za-z0-9_]{3,}", query)
                 if w.lower() not in {"what", "did", "the", "and", "yesterday", "today", "last", "week", "when", "how", "was", "were", "with", "that", "this", "about"}]
        if words:
            match = " OR ".join(f'"{w}"' for w in words[:8])
            try:
                rows = self.db.execute(
                    "select kind, ref, body, ts from mem_fts where mem_fts match ? order by bm25(mem_fts) limit ?",
                    (match, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for kind, ref, body, ts in rows:
                if ref in seen:
                    continue
                seen.add(ref)
                when = datetime.fromtimestamp(float(ts)).strftime("%a %d %b %H:%M")
                if kind == "fact":
                    out.append({"kind": "fact", "id": int(ref), "when": when, "fact": body})
                elif kind == "note":
                    out.append({"kind": "note", "when": when, "note": body})
                else:
                    req, _, res = body.partition("\n")
                    out.append({"kind": "task", "when": when, "request": req, "result": res[:400]})
        return out[: max(limit, len(out) if rng else limit)]

    def recent_tasks(self, n: int = 5) -> list[tuple[str, str, float]]:
        return self.db.execute(
            "select text, status, started_at from tasks where status != 'running' order by started_at desc limit ?", (n,)
        ).fetchall()

    def history(self, query: str = "", limit: int = 100) -> list[dict]:
        if query.strip():
            like = f"%{query.strip()}%"
            rows = self.db.execute(
                "select id, text, status, answer, started_at, ended_at, steps, cost, model from tasks "
                "where text like ? or answer like ? order by started_at desc limit ?", (like, like, limit)).fetchall()
        else:
            rows = self.db.execute(
                "select id, text, status, answer, started_at, ended_at, steps, cost, model from tasks order by started_at desc limit ?",
                (limit,)).fetchall()
        out = []
        for tid, text, status, answer, st, en, steps, cost, model in rows:
            out.append({"id": tid, "text": text, "status": status, "answer": (answer or "")[:600],
                        "when": datetime.fromtimestamp(st).strftime("%a %d %b · %H:%M") if st else "",
                        "seconds": round((en or st) - st, 1) if st else 0, "steps": steps or 0, "cost": round(cost or 0, 4),
                        "model": model or ""})
        return out

    def task_steps(self, task_id: str) -> list[dict]:
        rows = self.db.execute("select idx, tool, summary, ok, decision, ms, via, input from steps where task_id=? order by id",
                               (task_id,)).fetchall()
        return [{"idx": i, "tool": t, "summary": s, "ok": bool(o), "decision": d, "ms": m, "via": v or "", "input": (inp or "")[:300]}
                for i, t, s, o, d, m, v, inp in rows]

    def facts_list(self) -> list[dict]:
        return [{"id": fid, "text": text, "when": datetime.fromtimestamp(ts).strftime("%d %b %Y")} for fid, text, ts in self.facts(500)]
