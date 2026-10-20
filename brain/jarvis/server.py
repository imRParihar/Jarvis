import asyncio
import logging
import os
import sys
from pathlib import Path

from . import providers, sandbox
from .agent import Agent
from .config import Config
from .connectors import ConnectorHub, classify
from .routines import QUIET_TOKEN, RoutineStore, describe
from .skills import SkillStore
from .hands import Hands, HandsError
from .learner import Learner
from .memory import CORE
from .llm import make_client
from .memory import Memory
from .rpc import STREAM_LIMIT, Peer, RPCError
from .trace import Tracer
from .trace_report import build_session_report
from .tools.base import untrusted
from .tools.shell import user_env
from .ui import QuietUI, StdioUI

log = logging.getLogger("jarvis.server")
SETTINGS_KEYS = ("security_level", "shell_sandbox", "screenshot_max_edge", "daily_spend_limit_usd", "automations_paused", "trace_llm",
                 "trace_keep_days")


async def stdio_peer(handlers) -> Peer:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=STREAM_LIMIT)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    out_fd = os.dup(1)
    os.dup2(2, 1)
    out_file = os.fdopen(out_fd, "wb", buffering=0)
    transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, out_file)
    writer = asyncio.StreamWriter(transport, protocol, None, loop)
    return Peer(reader, writer, handlers, name="app")


async def main_async() -> None:
    cfg = Config.load()
    memory = Memory(cfg.home)
    tracer = Tracer(cfg.home, cfg)
    hands = Hands()
    hub = ConnectorHub(cfg.home)
    routines = RoutineStore(cfg.home)
    box: dict = {"agent": Agent(cfg, hands, memory, make_client(), hub=hub, routines=routines)}
    background: set[asyncio.Task] = set()
    running: dict[str, asyncio.Task] = {}
    peer_box: dict[str, Peer] = {}

    def agent() -> Agent:
        return box["agent"]

    async def status(ready: bool, message: str) -> None:
        await peer_box["peer"].notify("brain.status", {"ready": ready, "message": message, "model": agent().describe_backend()})

    async def announce() -> None:
        a = agent()
        if a.client is None and a.cc is None and a.oa is None:
            await status(False, "No AI provider is set up. Open Settings → Model to pick one.")
            return
        if a.cc is not None and not a.cc.exe:
            await status(False, "Claude Code CLI not found. Pick another provider in Settings → Model.")
            return
        if a.oa is not None and a.selection.provider.needs_key and not a.selection.key:
            await status(False, f"No API key for {a.selection.provider.name}. Add it in Settings → Model.")
            return
        perms = {}
        try:
            perms = await hands.call("permissions.status")
        except HandsError:
            pass
        missing = [k.replace("_", " ") for k, v in perms.items() if not v and k != "full_disk_access"]
        await status(True, f"Ready · {a.describe_backend()}" + (f" · missing permission: {', '.join(missing)}" if missing else ""))

    def over_limit() -> str:
        limit = float(cfg.daily_spend_limit_usd or 0)
        if limit <= 0:
            return ""
        spent = memory.spent_today()
        if spent < limit:
            return ""
        return (f"Today's spending limit of ${limit:.2f} is reached (providers reported ${spent:.4f} today). Raise or turn off the "
                "limit in Settings → General to continue.")

    async def task_run(p: dict) -> dict:
        tid = p.get("task_id") or os.urandom(6).hex()
        ui = StdioUI(peer_box["peer"], tid)
        a = agent()
        blocked = over_limit()
        if blocked:
            async def refuse():
                await ui.emit("error", text=blocked)
                await ui.emit("done", status="failed", footer="spending limit reached")
            spawn(refuse())
            return {"accepted": True, "task_id": tid}

        async def runner():
            sid = p.get("session_id") or "default"
            try:
                await a.run_task(tid, sid, p.get("text", ""), p.get("context"), ui)
            except Exception as e:
                log.exception("task crashed")
                await ui.emit("error", text=f"Jarvis crashed: {e}")
                await ui.emit("done", status="failed", footer="crashed")
            finally:
                running.pop(tid, None)
                learner.schedule(sid)
                await asyncio.to_thread(memory.anchor_audit, memory.audit_head())

        running[tid] = asyncio.create_task(runner())
        return {"accepted": True, "task_id": tid}

    async def task_cancel(p: dict) -> dict:
        tid = p.get("task_id", "")
        reason = p.get("reason") or "Stopped by you"
        return {"ok": any(a.cancel(tid, reason) for a in {id(agent()): agent(), **box.get("old", {})}.values())}

    async def task_interject(p: dict) -> dict:
        tid, text = str(p.get("task_id") or ""), str(p.get("text") or "")
        return {"delivered": any(a.interject(tid, text) for a in {id(agent()): agent(), **box.get("old", {})}.values())}

    async def ping(p: dict) -> dict:
        return {"pong": True, "backend": agent().describe_backend()}

    async def history_list(p: dict) -> dict:
        return {"tasks": memory.history(p.get("query", ""), int(p.get("limit", 100)))}

    async def history_steps(p: dict) -> dict:
        return {"steps": memory.task_steps(p.get("task_id", ""))}

    async def tasks_running(p: dict) -> dict:
        return {"tasks": list(agent().running_tasks.values())}

    async def sessions_list(p: dict) -> dict:
        return {"sessions": memory.sessions_list(p.get("query", ""), int(p.get("limit", 100)))}

    async def session_turns(p: dict) -> dict:
        return {"turns": memory.session_turns(p.get("session_id", ""))}

    async def memory_get(p: dict) -> dict:
        files = {}
        for kind, (fname, title, limit, blurb) in CORE.items():
            entries = memory.core_entries(kind)
            files[kind] = {"title": title, "blurb": blurb, "limit": limit, "size": memory.core_size(entries), "count": len(entries),
                           "text": memory.editable_text(kind), "path": str(memory.core_path(kind))}
        return {"files": files, "learning": bool(cfg.memory_learning), "log": memory.memory_log(int(p.get("limit", 60))),
                "notes_dir": str(memory.notes_dir)}

    async def memory_save(p: dict) -> dict:
        kind = p.get("kind", "")
        if kind not in CORE:
            raise RPCError(f"unknown memory file {kind}")
        entries = memory.save_core_text(kind, p.get("text", ""))
        size, limit = memory.core_size(entries), CORE[kind][2]
        return {"ok": True, "size": size, "limit": limit, "over": size > limit}

    async def memory_learning(p: dict) -> dict:
        cfg.save_value("memory_learning", bool(p.get("enabled")))
        return {"learning": bool(cfg.memory_learning)}

    async def memory_learn_now(p: dict) -> dict:
        sid = p.get("session_id") or next(iter(reversed(memory.sessions_to_learn(7 * 86400))), "")
        if not sid:
            return {"status": "nothing new"}
        return await learner.learn(sid)

    async def providers_list(p: dict) -> dict:
        return {"providers": providers.public_list(cfg), "current": agent().describe_backend()}

    async def providers_models(p: dict) -> dict:
        tmp = Config.load()
        tmp.provider = p.get("provider") or cfg.provider
        if p.get("base_url"):
            tmp.base_urls = {**(tmp.base_urls or {}), tmp.provider: p["base_url"]}
        return {"models": await providers.list_models(providers.resolve(tmp))}

    async def providers_set_key(p: dict) -> dict:
        ok = providers.set_key(p.get("provider", ""), p.get("key", ""))
        if ok and p.get("provider") == agent().selection.provider.id:
            await rebuild()
        return {"ok": ok}

    async def rebuild() -> None:
        old = agent()
        if old.running_tasks:
            box.setdefault("old", {})[id(old)] = old
        box["agent"] = Agent(cfg, hands, memory, make_client(), hub=hub, routines=routines)
        try:
            await agent().computer.refresh()
        except HandsError:
            pass
        await announce()

    async def providers_select(p: dict) -> dict:
        pid = p.get("provider", "")
        if pid not in providers.BY_ID:
            raise RPCError(f"unknown provider {pid}")
        cfg.save_selection(pid, p.get("model") or None, p.get("base_url"))
        await rebuild()
        return {"ok": True, "current": agent().describe_backend()}

    async def providers_test(p: dict) -> dict:
        a = agent()
        t0 = asyncio.get_running_loop().time()
        try:
            if a.oa is not None:
                sel = a.selection
                model = sel.model or (await providers.list_models(sel) or [""])[0]
                r = await a.oa.client.chat.completions.create(model=model, messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                                                              max_tokens=10)
                text = (r.choices[0].message.content or "").strip()
            elif a.cc is not None:
                return {"ok": bool(a.cc.exe), "reply": "Claude Code CLI found" if a.cc.exe else "claude CLI not found", "ms": 0}
            elif a.client is not None:
                r = await a.client.messages.create(model=a.cfg.model, max_tokens=16, messages=[{"role": "user", "content": "Reply with exactly: OK"}])
                text = "".join(getattr(b, "text", "") for b in r.content).strip()
            else:
                return {"ok": False, "reply": "No provider configured", "ms": 0}
        except Exception as e:
            return {"ok": False, "reply": f"{type(e).__name__}: {str(e)[:300]}", "ms": 0}
        return {"ok": True, "reply": text[:80], "ms": int((asyncio.get_running_loop().time() - t0) * 1000)}

    def spawn(coro) -> None:
        t = asyncio.create_task(coro)
        background.add(t)
        t.add_done_callback(background.discard)

    async def changed() -> None:
        await peer_box["peer"].notify("connectors.changed", {"connectors": hub.public()})

    async def connect_bg(cid: str, interactive: bool) -> None:
        try:
            await hub.connect(cid, interactive)
        except Exception:
            log.exception("connect %s failed", cid)
        agent().refresh_tools()
        await changed()

    def need(p: dict) -> str:
        cid = p.get("id", "")
        if cid not in hub.conns:
            raise RPCError(f"unknown connector {cid}")
        return cid

    async def connectors_list(p: dict) -> dict:
        return {"connectors": hub.public(), "catalog": hub.catalog()}

    async def connectors_add(p: dict) -> dict:
        entry = hub.add(p.get("entry") or {})
        if p.get("token"):
            hub.set_token(entry["id"], p["token"])
        spawn(connect_bg(entry["id"], interactive=True))
        return {"id": entry["id"]}

    async def connectors_connect(p: dict) -> dict:
        spawn(connect_bg(need(p), interactive=True))
        return {"ok": True}

    async def connectors_remove(p: dict) -> dict:
        await hub.remove(need(p))
        agent().refresh_tools()
        return {"ok": True}

    async def connectors_toggle(p: dict) -> dict:
        cid = need(p)
        on = bool(p.get("enabled"))
        hub.conns[cid].cfg["enabled"] = on
        hub.save()
        if on:
            spawn(connect_bg(cid, interactive=False))
        else:
            await hub.disconnect(cid)
            agent().refresh_tools()
        return {"ok": True}

    async def connectors_set_token(p: dict) -> dict:
        cid = need(p)
        ok = hub.set_token(cid, p.get("token", ""))
        if ok:
            await hub.disconnect(cid)
            spawn(connect_bg(cid, interactive=False))
        return {"ok": ok}

    async def connectors_cancel(p: dict) -> dict:
        await hub.disconnect(need(p))
        agent().refresh_tools()
        return {"ok": True}

    async def connectors_sign_out(p: dict) -> dict:
        cid = need(p)
        await hub.disconnect(cid)
        hub.storage(cid).clear()
        agent().refresh_tools()
        return {"ok": True}

    async def connectors_search(p: dict) -> dict:
        return {"results": await hub.search_registry(p.get("query", ""))}

    async def connectors_importable(p: dict) -> dict:
        return {"servers": hub.importable_from_claude()}

    async def connectors_tools(p: dict) -> dict:
        c = hub.conns[need(p)]
        from .policy import TIER_NAMES
        return {"tools": [{"name": t.name, "title": getattr(t, "title", None) or t.name, "description": (t.description or "")[:300],
                           "tier": TIER_NAMES.get(classify(c, t).tier, "")} for t in c.tools]}

    async def run_cmd(command: str, timeout: float = 300) -> tuple[int, str]:
        env = await asyncio.to_thread(user_env)
        argv = ["/bin/zsh", "-lc", command]
        if cfg.security_level == "strict" or cfg.shell_sandbox:
            argv, _ = sandbox.wrap(argv, str(cfg.home), command, False)
        proc = await asyncio.create_subprocess_exec(*argv, cwd=str(Path.home()), env=env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            return 124, f"timed out after {timeout:.0f} s"
        return proc.returncode or 0, out.decode(errors="replace").strip()[-20000:]

    async def stay_awake():
        try:
            return await asyncio.create_subprocess_exec("/usr/bin/caffeinate", "-i", stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            return None

    async def run_command_routine(r, manual: bool) -> None:
        routines.started(r)
        tid = os.urandom(6).hex()
        sid = f"routine-{r.id}-{tid[:6]}"
        memory.task_started(tid, sid, f"{r.name}: {r.command}", {"routine": r.name}, "command")
        memory.session_touch(sid, f"{r.name}: {r.command}", "command")
        status, answer, rc, out = "failed", "", 1, ""
        try:
            rc, out = await run_cmd(r.command)
            status = "completed" if rc == 0 else "failed"
            changed = out != r.last_result
            answer = out if (changed or r.notify == "always" or manual or rc != 0) else QUIET_TOKEN
        except Exception as e:
            log.exception("command routine %s crashed", r.name)
            out = answer = f"Couldn't run the command: {e}"
        finally:
            memory.task_finished(tid, status, answer or "(no output)", 1, None, {})
            routines.finished(r, status, answer or "(no output)")
        if status != "completed":
            body = f"Failed (exit {rc}): {out[-600:] or 'no output'}"
        elif manual or r.notify == "always" or (r.notify == "change" and answer != QUIET_TOKEN):
            body = out[:700] or "(no output)"
        else:
            body = ""
        if body:
            await peer_box["peer"].notify("routine.alert", {"session_id": sid, "name": r.name, "text": body, "instruction": r.command})
        await peer_box["peer"].notify("routines.changed", {})

    async def run_routine(r, manual: bool = False) -> None:
        if r.id in routines.running:
            return
        if (cfg.automations_paused and not manual) or over_limit():
            return
        awake = await stay_awake()
        try:
            if r.mode == "command":
                await run_command_routine(r, manual)
            else:
                await run_ai_routine(r, manual)
        finally:
            if awake is not None and awake.returncode is None:
                awake.terminate()

    async def run_ai_routine(r, manual: bool) -> None:
        check_sig = None
        extra = ""
        if r.check:
            rc, out = await run_cmd(r.check)
            check_sig = f"{rc}\n{out}"
            if check_sig == r.last_check and not manual and r.last_status == "completed":
                routines.started(r)
                tid = os.urandom(6).hex()
                memory.task_started(tid, f"routine-{r.id}-{tid[:6]}", f"{r.name}: check `{r.check}`", {"routine": r.name}, "check")
                memory.task_finished(tid, "completed", QUIET_TOKEN, 0, None, {})
                routines.finished(r, "completed", QUIET_TOKEN)
                await peer_box["peer"].notify("routines.changed", {})
                return
            extra = f"\n\nThe check command `{r.check}` now shows (exit {rc}):\n{untrusted(out[:4000], 'check command')}"
            if r.last_check:
                prev_rc, _, prev_out = r.last_check.partition("\n")
                extra += f"\n\nLast time it showed (exit {prev_rc}):\n{untrusted(prev_out[:4000], 'check command')}"
        routines.started(r)
        tid = os.urandom(6).hex()
        sid = f"routine-{r.id}-{tid[:6]}"
        text = r.instruction + extra
        prev = r.last_result[:1500]
        first = r.quiet and not manual and not prev
        if r.quiet and manual:
            text += (f"\n\n(The user started this check by hand. Previous result: {prev or 'none yet'}. Reply with what you found "
                     "in a few lines and say plainly whether anything is new since the previous result.)")
        elif r.quiet and prev:
            text += (f"\n\n(This is an automatic check — {r.when_text().lower()}. Previous result: {prev}. If there's nothing "
                     f"new or noteworthy compared with that, reply with exactly {QUIET_TOKEN} and nothing else. Otherwise reply with "
                     "a short alert about what's new.)")
        elif first:
            text += (f"\n\n(This is the first automatic check — {r.when_text().lower()}. Reply with what you found right "
                     "now in a few lines; it becomes the starting point for later checks. Make sure your method really sees the "
                     "data: an empty result from an app's script can mean the app ignores scripting, so confirm once another way "
                     "before reporting that there's nothing.)")
        ctx = {"routine": r.name, "unattended": True, "allow_screen": r.allow_screen}
        if r.check:
            ctx["taint_source"] = "the routine's check output"
        quiet = r.quiet and not manual
        ui = QuietUI() if quiet else StdioUI(peer_box["peer"], tid)
        if not quiet:
            await peer_box["peer"].notify("routine.started", {"task_id": tid, "session_id": sid, "name": r.name, "text": r.instruction})
        status, answer = "failed", ""
        routine_tasks[r.id] = tid
        try:
            res = await agent().run_task(tid, sid, text, ctx, ui)
            status, answer = res.get("status", "failed"), (res.get("answer") or "").strip()
        except Exception as e:
            log.exception("routine %s crashed", r.name)
            answer = f"Routine crashed: {e}"
        finally:
            routine_tasks.pop(r.id, None)
            if check_sig is not None and status == "completed":
                r.last_check = check_sig
            routines.finished(r, status, answer)
            await asyncio.to_thread(memory.anchor_audit, memory.audit_head())
        if quiet and (status != "completed" or answer != QUIET_TOKEN):
            body = answer if status == "completed" else f"Couldn't finish ({status}): {answer}"
            if first and status == "completed":
                body = f"First check — later alerts compare against this:\n{body}"
            if getattr(ui, "denied", None):
                body += f"\n(It needed your OK for: {'; '.join(ui.denied)[:200]} — run it from Settings → Routines to approve.)"
            await peer_box["peer"].notify("routine.alert", {"session_id": sid, "name": r.name, "text": body, "instruction": r.instruction})
        await peer_box["peer"].notify("routines.changed", {})

    routines.runner = run_routine
    routine_tasks: dict[str, str] = {}

    async def routine_loop() -> None:
        while True:
            try:
                for r in ([] if cfg.automations_paused else routines.due()):
                    spawn(run_routine(r))
            except Exception:
                log.exception("routine loop")
            await asyncio.sleep(20)

    async def routines_runs(p: dict) -> dict:
        r = routines.find(p.get("id") or "")
        if not r:
            raise RPCError("unknown routine")
        return {"runs": memory.routine_runs(r.id, int(p.get("limit") or 10))}

    async def routines_list(p: dict) -> dict:
        return {"routines": [r.public() for r in routines.list()], "paused": bool(cfg.automations_paused)}

    async def routines_pause_all(p: dict) -> dict:
        paused = bool(p.get("paused"))
        cfg.save_value("automations_paused", paused)
        stopped = 0
        if paused:
            for tid in list(routine_tasks.values()):
                stopped += int(any(a.cancel(tid, "Routines paused") for a in {id(agent()): agent(), **box.get("old", {})}.values()))
        await peer_box["peer"].notify("routines.changed", {})
        return {"paused": paused, "stopped": stopped}

    async def settings_get(p: dict) -> dict:
        return {k: getattr(cfg, k) for k in SETTINGS_KEYS}

    async def settings_set(p: dict) -> dict:
        key = p.get("key", "")
        if key not in SETTINGS_KEYS:
            raise RPCError(f"{key} can't be changed here")
        value = p.get("value")
        if key == "daily_spend_limit_usd":
            value = float(value or 0)
        elif key == "trace_keep_days":
            value = max(1, min(365, int(value or 14)))
        elif key == "security_level":
            if value not in ("standard", "strict"):
                raise RPCError("security_level must be standard or strict")
        elif key == "screenshot_max_edge":
            value = int(value or 1280)
            if value not in (1024, 1280, 1512):
                raise RPCError("screenshot_max_edge must be 1024, 1280 or 1512")
        else:
            value = bool(value)
        cfg.save_value(key, value)
        if key == "screenshot_max_edge":
            for a in [agent(), *box.get("old", {}).values()]:
                a.computer.max_edge = value
        return {k: getattr(cfg, k) for k in SETTINGS_KEYS}

    async def trace_report(p: dict) -> dict:
        sid = str(p.get("session_id") or "")
        if not sid and p.get("task_id"):
            path = tracer.find(str(p["task_id"]))
            sid = tracer.header(path).get("session_id", "") if path else ""
        paths = await asyncio.to_thread(tracer.find_session, sid) if sid else []
        if not paths:
            raise RPCError("There's no trace for this conversation. Traces are recorded while Settings → General → Model traces "
                           "is on, and kept for the number of days set there.")
        out = await asyncio.to_thread(build_session_report, paths, tracer.root, sid)
        return {"path": str(out)}

    async def trace_info(p: dict) -> dict:
        return await asyncio.to_thread(tracer.info)

    async def trace_clear(p: dict) -> dict:
        await asyncio.to_thread(tracer.clear)
        return await asyncio.to_thread(tracer.info)

    async def trace_cleanup_loop() -> None:
        while True:
            try:
                await asyncio.to_thread(tracer.cleanup, cfg.trace_keep_days)
            except Exception:
                log.exception("trace cleanup")
            await asyncio.sleep(6 * 3600)

    async def audit_verify(p: dict) -> dict:
        return memory.verify_audit(await asyncio.to_thread(memory.read_anchor))

    async def routines_save(p: dict) -> dict:
        r = routines.upsert(p.get("routine") or {})
        return {"routine": r.public()}

    async def routines_delete(p: dict) -> dict:
        return {"ok": routines.delete(p.get("id", ""))}

    async def routines_toggle(p: dict) -> dict:
        r = routines.set_enabled(p.get("id", ""), bool(p.get("enabled")))
        return {"routine": r.public() if r else None}

    async def routines_run(p: dict) -> dict:
        r = routines.find(p.get("id", ""))
        if r is None:
            raise RPCError("unknown routine")
        spawn(run_routine(r, True))
        return {"ok": True}

    async def skills_list(p: dict) -> dict:
        store = agent().skills
        return {"skills": [{"name": s.name, "description": s.description, "uses": s.uses, "path": str(s.path),
                            "created": s.meta.get("created", ""), "last_used": s.meta.get("last_used", "")} for s in store.all()],
                "dir": str(store.dir)}

    async def skills_delete(p: dict) -> dict:
        return {"ok": agent().skills.delete(p.get("name", ""))}

    async def browser_status(p: dict) -> dict:
        from .tools.browser import Browser, BrowserError
        b = Browser(hands, cfg)
        app = await b.pick()
        try:
            await b.run("""
if (!app.running()) throw new Error("NOT_RUNNING");
const w = firstWindow();
if (!w) throw new Error("NO_WINDOW");
JSON.stringify({value: w.activeTab().execute({javascript: "1+1"})})""", timeout=10, app=app)
            return {"browser": app, "state": "on", "message": f"Jarvis can read and operate pages in {app}."}
        except BrowserError as e:
            msg = str(e)
            state = "off" if "switch is off" in msg else ("closed" if "isn't open" in msg or "no open window" in msg else "error")
            return {"browser": app, "state": state, "message": msg}
        except HandsError as e:
            return {"browser": app, "state": "error", "message": str(e)}

    async def notify_app(method: str, params: dict) -> None:
        await peer_box["peer"].notify(method, params)

    async def learn_complete(system: str, prompt: str):
        return await agent().complete(system, prompt)

    learner = Learner(memory, learn_complete, notify_app, lambda: bool(cfg.memory_learning), cfg.learn_idle_seconds,
                      skills=SkillStore(cfg.home))

    async def initial_sweep() -> None:
        await asyncio.sleep(30)
        try:
            await learner.sweep()
        except Exception:
            log.exception("memory sweep failed")

    peer = await stdio_peer({
        "task.run": task_run, "task.cancel": task_cancel, "task.interject": task_interject, "brain.ping": ping, "history.list": history_list,
        "history.steps": history_steps, "sessions.list": sessions_list, "tasks.running": tasks_running,
        "sessions.turns": session_turns, "memory.get": memory_get, "memory.save": memory_save, "memory.learning": memory_learning,
        "memory.learn_now": memory_learn_now,
        "providers.list": providers_list, "providers.models": providers_models, "providers.set_key": providers_set_key,
        "providers.select": providers_select, "providers.test": providers_test,
        "connectors.list": connectors_list, "connectors.add": connectors_add, "connectors.connect": connectors_connect,
        "connectors.remove": connectors_remove, "connectors.toggle": connectors_toggle, "connectors.set_token": connectors_set_token,
        "connectors.sign_out": connectors_sign_out, "connectors.cancel": connectors_cancel, "connectors.search": connectors_search,
        "connectors.importable": connectors_importable, "connectors.tools": connectors_tools,
        "routines.list": routines_list, "routines.runs": routines_runs, "routines.save": routines_save, "routines.delete": routines_delete,
        "routines.toggle": routines_toggle, "routines.run": routines_run, "skills.list": skills_list, "skills.delete": skills_delete,
        "browser.status": browser_status, "routines.pause_all": routines_pause_all, "settings.get": settings_get,
        "settings.set": settings_set, "audit.verify": audit_verify, "trace.report": trace_report, "trace.info": trace_info,
        "trace.clear": trace_clear,
    })
    peer_box["peer"] = peer
    serve = asyncio.create_task(peer.serve())

    try:
        await hands.connect(retries=10, delay=0.5)
        await agent().computer.refresh()
    except HandsError as e:
        log.error("hands unavailable: %s", e)
        await status(False, f"Can't reach Jarvis hands: {e}")
    await announce()

    async def start_connectors() -> None:
        for cid, c in list(hub.conns.items()):
            if c.cfg.get("enabled", True):
                spawn(connect_bg(cid, interactive=False))

    await start_connectors()
    spawn(routine_loop())
    interrupted = memory.interrupted_tasks()

    async def report_interrupted() -> None:
        await asyncio.sleep(4)
        for t in interrupted:
            if t["session_id"].startswith(("routine-", "sub-")):
                continue
            await peer_box["peer"].notify("routine.alert", {
                "session_id": t["session_id"], "name": "Interrupted", "instruction": t["text"],
                "text": f"I was interrupted while working on “{t['text'][:140]}”. Open this conversation and say “continue” to pick up where I left off."})

    spawn(report_interrupted())
    spawn(trace_cleanup_loop())
    spawn(initial_sweep())
    log.info("brain ready (backend=%s)", agent().describe_backend())
    await serve
    for t in running.values():
        t.cancel()


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
