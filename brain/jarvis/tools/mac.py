from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

from ..hands import HandsError
from ..policy import DESTRUCTIVE, READ, REVERSIBLE, Assessment, assess_applescript
from . import window
from .base import Prepared, Tool, ToolContext, ToolOutput, clip, untrusted

SCRIPTED_ELSEWHERE = {"com.google.Chrome", "com.google.Chrome.canary", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser",
                      "com.vivaldi.Vivaldi", "org.chromium.Chromium", "com.apple.Safari", "com.apple.Terminal", "com.googlecode.iterm2",
                      "dev.warp.Warp-Stable", "com.mitchellh.ghostty", "net.kovidgoyal.kitty", "io.alacritty", "com.github.wez.wezterm"}


def as_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")


class AppsTool(Tool):
    name = "apps"
    description = (
        "Open, switch, quit, hide and arrange apps; open files and URLs: `launch`, `activate`, `quit`, `hide`, `running`, "
        "`installed` (search; marks scriptable/Electron), `windows`, `arrange` (preset), `open_url` (default browser unless "
        "`app`), `open_file`, `reveal` (in Finder)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["launch", "activate", "quit", "hide", "running", "installed", "windows", "arrange",
                                                   "open_url", "open_file", "reveal"]},
            "app": {"type": "string", "description": "App name or bundle id (e.g. \"Safari\", \"com.spotify.client\")."},
            "url": {"type": "string"},
            "path": {"type": "string"},
            "preset": {"type": "string", "enum": ["left", "right", "top", "bottom", "maximize", "center"]},
            "query": {"type": "string", "description": "installed: filter by name."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        app = inp.get("app") or ""
        titles = {
            "launch": f"Open {app}", "activate": f"Switch to {app}", "quit": f"Quit {app}", "hide": f"Hide {app}",
            "running": "List running apps", "installed": "Look up installed apps", "windows": "List windows",
            "arrange": f"Arrange {app or 'window'} → {inp.get('preset', '')}", "open_url": "Open URL", "open_file": "Open file",
            "reveal": "Reveal in Finder",
        }
        detail = inp.get("url") or (inp.get("path") or "").replace(str(Path.home()), "~")
        tier = READ if a in ("running", "installed", "windows") else REVERSIBLE
        return Prepared(title=titles.get(a, a), detail=detail, icon="app.badge", assessment=Assessment(tier))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        h = ctx.hands
        a = inp.get("action")
        app = inp.get("app")
        if a in ("launch", "activate"):
            r = await h.call("apps.launch" if a == "launch" else "apps.activate", _timeout=30, name=app or "")
            text = f"{r.get('name')} is open and frontmost (pid {r.get('pid')})"
            if r.get("bundle_id") not in SCRIPTED_ELSEWHERE and not ctx.no_screen:
                v = await window.opened(h, {"pid": r.get("pid")}, 3.0 if a == "launch" else 1.2)
                if v and v.get("count"):
                    text += ("\n" + untrusted(v["outline"], "app window")
                             + "\nAct on these with ui act id=… (or ui view for more, ui read for the text).")
            return ToolOutput(text, r.get("name", ""))
        if a == "quit":
            r = await h.call("apps.quit", name=app or "")
            return ToolOutput(f"asked {r.get('app')} to quit (ok={r.get('ok')})", r.get("app", ""))
        if a == "hide":
            await h.call("apps.hide", name=app or "")
            return ToolOutput("hidden")
        if a == "running":
            r = await h.call("apps.list")
            front = r.get("frontmost") or {}
            names = [f"{x['name']}{' (hidden)' if x.get('hidden') else ''}" for x in r.get("running", [])]
            return ToolOutput(f"frontmost: {front.get('name', 'none')}\nrunning: " + ", ".join(names), f"{len(names)} apps")
        if a == "installed":
            r = await h.call("apps.installed", query=inp.get("query") or app or None)
            rows = [f"{x['name']} ({x['bundle_id']}){' [scriptable]' if x['scriptable'] else ''}{' [electron]' if x['electron'] else ''}"
                    for x in r.get("apps", [])]
            return ToolOutput("\n".join(rows[:150]) or "no match", f"{len(rows)} apps")
        if a == "windows":
            r = await h.call("apps.windows")
            rows = [f"{w['app']}: \"{w['title']}\" frame={w['frame']}" for w in r.get("windows", [])]
            return ToolOutput("\n".join(rows) or "no windows", f"{len(rows)} windows")
        if a == "arrange":
            r = await h.call("ax.window_frame", app=app or "frontmost", preset=inp.get("preset", "maximize"))
            return ToolOutput(f"window frame now {r.get('frame')}", str(r.get("frame")))
        if a == "open_url":
            await h.call("apps.open_url", url=inp.get("url", ""), app=app)
            return ToolOutput(f"opened {inp.get('url')}" + (f" in {app}" if app else ""), inp.get("url", "")[:80])
        if a in ("open_file", "reveal"):
            r = await h.call("apps.open_file", path=inp.get("path", ""), app=app, reveal=(a == "reveal"))
            return ToolOutput(json.dumps(r), Path(inp.get("path", "")).name)
        return ToolOutput(f"unknown action {a}", ok=False)


OUTLOOK = re.compile(r'application\s+(id\s+)?"(microsoft outlook|com\.microsoft\.outlook)"', re.I)
NEW_OUTLOOK_NOTE = ("(Note: Outlook is in New Outlook mode, which ignores most AppleScript, so an empty or missing result here doesn't "
                    "mean there's nothing. Read mail in Outlook on the web instead: open https://outlook.office.com/mail/ in a background "
                    "browser tab, which uses the user's existing sign-in, or use the ui tool while an Outlook window is open.)")
_new_outlook: dict = {}


def new_outlook() -> bool:
    if time.monotonic() - _new_outlook.get("at", -1e9) > 300:
        try:
            out = subprocess.run(["/usr/bin/defaults", "read", "com.microsoft.Outlook", "IsRunningNewOutlook"], capture_output=True,
                                 text=True, timeout=3)
            _new_outlook["value"] = out.stdout.strip() == "1"
        except (OSError, subprocess.TimeoutExpired):
            _new_outlook["value"] = False
        _new_outlook["at"] = time.monotonic()
    return bool(_new_outlook.get("value"))


class AppleScriptTool(Tool):
    name = "applescript"
    description = (
        "Run AppleScript (or JXA with language=javascript) against scriptable apps — Finder, Mail, Calendar, Notes, Reminders, "
        "Contacts, Music, Spotify, Messages, System Events, iWork, Office. Best for reading app data and direct actions. "
        "Scripts that send, delete or run shell commands ask the user first."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "The script source."},
            "language": {"type": "string", "enum": ["applescript", "javascript"]},
            "timeout": {"type": "integer", "description": "Seconds (default 30)."},
        },
        "required": ["source"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        src = inp.get("source", "")
        first = next((l.strip() for l in src.splitlines() if l.strip()), "")
        return Prepared(title="Run AppleScript" if inp.get("language") != "javascript" else "Run JXA", detail=src[:600],
                        icon="applescript", assessment=assess_applescript(src, ctx.strict), approval_title="Run this script?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        t = float(inp.get("timeout") or 30)
        r = await ctx.hands.call("script.run", _timeout=t + 5, source=inp["source"], language=inp.get("language", "applescript"), timeout=t)
        outlook = bool(OUTLOOK.search(inp["source"])) and await asyncio.to_thread(new_outlook)
        if r.get("timed_out"):
            return ToolOutput("script timed out" + (f"\n{NEW_OUTLOOK_NOTE}" if outlook else ""), "timed out", ok=False)
        if r.get("status") != 0:
            err = r.get("stderr") or "unknown error"
            hint = ""
            if "-1743" in err or "Not authorized" in err:
                hint = "\n(macOS blocked automation: the user must allow Jarvis to control this app in System Settings → Privacy & Security → Automation.)"
            if outlook:
                hint += f"\n{NEW_OUTLOOK_NOTE}"
            return ToolOutput(f"AppleScript error: {err}{hint}", err[:140], ok=False)
        out = r.get("stdout", "")
        body = untrusted(clip(out), "applescript") if len(out) > 300 else (out or "(no result)")
        if outlook:
            body += f"\n{NEW_OUTLOOK_NOTE}"
        summary = out.strip().splitlines()[0][:140] if out.strip() else ("no result · New Outlook ignores AppleScript" if outlook else "done")
        return ToolOutput(body, summary)


SYSTEM_SCRIPTS = {
    "dark_mode_on": 'tell application "System Events" to tell appearance preferences to set dark mode to true',
    "dark_mode_off": 'tell application "System Events" to tell appearance preferences to set dark mode to false',
    "dark_mode_toggle": 'tell application "System Events" to tell appearance preferences to set dark mode to not dark mode',
    "mute": "set volume with output muted",
    "unmute": "set volume without output muted",
    "status": 'set v to output volume of (get volume settings)\nset m to output muted of (get volume settings)\n'
              'tell application "System Events" to set d to dark mode of appearance preferences\n'
              'return "volume " & v & "%, muted " & m & ", dark mode " & d',
}


RECORDINGS = Path.home() / "Movies" / "Jarvis Recordings"
SCREENCAPTURE = "/usr/sbin/screencapture"
_recorder: dict = {}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class SystemTool(Tool):
    name = "system"
    description = (
        "Quick controls: `volume` (level), `mute`/`unmute`, `dark_mode` (mode), `status`, `clipboard_get`/`clipboard_set` "
        "(text), `notify` (title, message), `shortcuts_list`, `shortcut_run` (name, input — Focus, smart home, the user's "
        "automations), `screenshot_file` (path), `record_start` (audio) / `record_stop` / `record_status` — record the user's "
        "screen to a video (to learn a replayable skill, use `teach` instead); `video_text` (path, every) — read a video as timestamped "
        "on-screen text (defaults to the last recording)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["volume", "mute", "unmute", "dark_mode", "status", "clipboard_get", "clipboard_set",
                                                   "notify", "shortcuts_list", "shortcut_run", "screenshot_file", "record_start",
                                                   "record_stop", "record_status", "video_text"]},
            "audio": {"type": "boolean", "description": "record_start: also record the microphone."},
            "every": {"type": "number", "description": "video_text: seconds between samples (default 2)."},
            "level": {"type": "integer"},
            "mode": {"type": "string", "enum": ["on", "off", "toggle"]},
            "text": {"type": "string"},
            "title": {"type": "string"},
            "message": {"type": "string"},
            "name": {"type": "string"},
            "input": {"type": "string"},
            "path": {"type": "string"},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        titles = {"volume": f"Set volume {inp.get('level')}%", "dark_mode": f"Dark mode {inp.get('mode', 'toggle')}",
                  "clipboard_get": "Read clipboard", "clipboard_set": "Copy to clipboard", "notify": "Show notification",
                  "shortcut_run": f"Run shortcut “{inp.get('name', '')}”", "shortcuts_list": "List shortcuts",
                  "status": "Check system status", "screenshot_file": "Save screenshot", "record_start": "Start screen recording",
                  "record_stop": "Stop screen recording", "record_status": "Check screen recording", "video_text": "Read the recording"}
        tier = READ if a in ("status", "clipboard_get", "shortcuts_list", "record_status", "video_text") else REVERSIBLE
        return Prepared(title=titles.get(a, a.replace("_", " ").capitalize()), detail=(inp.get("text") or inp.get("input") or "")[:200],
                        icon="gearshape.2", assessment=Assessment(tier))

    async def _osa(self, ctx: ToolContext, src: str) -> str:
        r = await ctx.hands.call("script.run", _timeout=25, source=src, timeout=20)
        if r.get("status") != 0:
            raise HandsError(r.get("stderr") or "script failed")
        return r.get("stdout", "")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        h = ctx.hands
        if a == "volume":
            lvl = max(0, min(100, int(inp.get("level", 50))))
            await self._osa(ctx, f"set volume output volume {lvl}\nset volume without output muted")
            return ToolOutput(f"volume {lvl}%", f"{lvl}%")
        if a in ("mute", "unmute"):
            await self._osa(ctx, SYSTEM_SCRIPTS[a])
            return ToolOutput(a + "d")
        if a == "dark_mode":
            mode = inp.get("mode", "toggle")
            await self._osa(ctx, SYSTEM_SCRIPTS[f"dark_mode_{mode}"])
            return ToolOutput(f"dark mode {mode}")
        if a == "status":
            return ToolOutput(await self._osa(ctx, SYSTEM_SCRIPTS["status"]))
        if a == "clipboard_get":
            r = await h.call("clipboard.get")
            if r.get("concealed"):
                return ToolOutput("The clipboard holds a password or other concealed item, so Jarvis doesn't read it.", "concealed")
            files = r.get("files")
            text = r.get("text", "")
            body = (f"files: {files}\n" if files else "") + clip(text)
            return ToolOutput(untrusted(body, "clipboard") if body else "(clipboard empty)", f"{len(text)} chars")
        if a == "clipboard_set":
            await h.call("clipboard.set", text=inp.get("text", ""))
            return ToolOutput("copied to clipboard")
        if a == "notify":
            title = as_text(str(inp.get("title") or "Jarvis"))
            msg = as_text(str(inp.get("message") or inp.get("text") or ""))
            await self._osa(ctx, f'display notification "{msg}" with title "{title}"')
            return ToolOutput("notified")
        if a == "shortcuts_list":
            r = await h.call("script.shortcut", list=True)
            return ToolOutput("\n".join(r.get("shortcuts", [])) or "no shortcuts", f"{len(r.get('shortcuts', []))} shortcuts")
        if a == "shortcut_run":
            r = await h.call("script.shortcut", _timeout=100, name=inp.get("name", ""), input=inp.get("input"), timeout=90)
            ok = r.get("status") == 0
            return ToolOutput((r.get("output") or "done") if ok else f"failed: {r.get('stderr')}", "ran" if ok else "failed", ok=ok)
        if a == "screenshot_file":
            path = str(Path(inp.get("path") or "~/Desktop/Jarvis screenshot.png").expanduser())
            await ctx.computer.ensure()
            await h.call("screen.capture", width=ctx.computer.width * 2, height=ctx.computer.height * 2, format="png",
                         save_to=path, omit_data=True, _timeout=20)
            return ToolOutput(f"saved {path}", Path(path).name)
        if a == "record_start":
            return await self._record_start(inp, ctx)
        if a == "record_stop":
            return await self._record_stop(ctx)
        if a == "record_status":
            st = self._rec_state(ctx)
            if st.get("pid") and _alive(st["pid"]):
                return ToolOutput(f"Recording to {st['path']} since {st['started']}.", "recording")
            return ToolOutput("Not recording." + (f" Last recording: {st['last']}" if st.get("last") else ""), "not recording")
        if a == "video_text":
            return await self._video_text(inp, ctx)
        return ToolOutput(f"unknown action {a}", ok=False)

    @staticmethod
    def _rec_state(ctx: ToolContext) -> dict:
        try:
            return json.loads((ctx.cfg.home / "recording.json").read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _save_rec(ctx: ToolContext, data: dict) -> None:
        (ctx.cfg.home / "recording.json").write_text(json.dumps(data))

    async def _record_start(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        st = self._rec_state(ctx)
        if st.get("pid") and _alive(st["pid"]):
            return ToolOutput(f"Already recording to {st['path']} since {st['started']}.", "already recording")
        folder = RECORDINGS
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Recording {datetime.now():%Y-%m-%d at %H.%M.%S}.mov"
        logs = ctx.cfg.home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        args = [SCREENCAPTURE, "-v", "-C", "-k", "-x", *(["-g"] if inp.get("audio") else []), str(path)]
        with open(logs / "recording.log", "ab") as log:
            proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log,
                                                        start_new_session=True)
        await asyncio.sleep(1.5)
        if proc.returncode is not None:
            tail = (logs / "recording.log").read_text(errors="replace")[-300:].strip()
            return ToolOutput(f"Screen recording didn't start (exit {proc.returncode}). {tail} If macOS asked for Screen Recording "
                              "permission, the user should allow Jarvis and try again.", "didn't start", ok=False)
        _recorder["proc"] = proc
        self._save_rec(ctx, {"pid": proc.pid, "path": str(path), "started": datetime.now().strftime("%H:%M:%S"), "last": st.get("last")})
        return ToolOutput(f"Recording the screen to {path}. When the user says they're done, use record_stop, then video_text.",
                          "recording")

    async def _record_stop(self, ctx: ToolContext) -> ToolOutput:
        st = self._rec_state(ctx)
        if not st.get("pid"):
            return ToolOutput("Nothing is being recorded." + (f" The last recording is {st['last']}." if st.get("last") else ""),
                              "not recording")
        pid, path = st["pid"], Path(st["path"])
        proc = _recorder.get("proc")
        proc = proc if proc is not None and proc.pid == pid else None

        async def ended(timeout: float) -> bool:
            if proc is not None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout)
                    return True
                except asyncio.TimeoutError:
                    return False
            t0 = time.monotonic()
            while time.monotonic() - t0 < timeout:
                if not _alive(pid):
                    return True
                await asyncio.sleep(0.3)
            return False

        stopped = False
        for _ in range(2):
            try:
                os.kill(pid, signal.SIGINT)
            except ProcessLookupError:
                stopped = True
                break
            if await ended(20):
                stopped = True
                break
        if not stopped:
            return ToolOutput("The recording is still finishing; try record_stop again in a few seconds.", "still finishing", ok=False)
        size, t0 = -1, time.monotonic()
        while time.monotonic() - t0 < 8:
            now = path.stat().st_size if path.exists() else -1
            if now > 0 and now == size:
                break
            size = now
            await asyncio.sleep(0.5)
        _recorder.pop("proc", None)
        if path.exists() and path.stat().st_size > 0:
            self._save_rec(ctx, {"last": str(path)})
            return ToolOutput(f"Saved the recording: {path} ({path.stat().st_size / 1e6:.0f} MB). Use video_text to read what happened.",
                              path.name, created=(str(path),))
        self._save_rec(ctx, {"last": st.get("last")})
        return ToolOutput("The recording stopped but macOS didn't save a video. Check that Jarvis has Screen Recording permission "
                          "in System Settings → Privacy & Security.", "no video saved", ok=False)

    async def _video_text(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        path = inp.get("path") or self._rec_state(ctx).get("last")
        if not path:
            return ToolOutput("There's no recording to read yet. Record one first, or give a video path.", "no recording", ok=False)
        path = str(Path(path).expanduser())
        r = await ctx.hands.call("media.video_text", _timeout=900, path=path, every=float(inp.get("every") or 2))
        frames = r.get("frames") or []
        duration = float(r.get("duration") or 0)
        rows = [f"{Path(path).name}: {duration:.0f} s of video, read every {float(r.get('every') or 2):g} s; the screen changed at "
                f"{len(frames)} moments. Each line is the text that newly appeared on screen (OCR), so typing and clicks show up as "
                "their results."]
        total = 0
        for f in frames:
            t = int(f.get("t") or 0)
            row = (f"[{t // 60}:{t % 60:02d}] " + " | ".join(f.get("new") or f.get("lines") or []))[:1500]
            total += len(row)
            if total > 40000:
                rows.append("… cut off here; call again with a larger `every` for an overview.")
                break
            rows.append(row)
        return ToolOutput(untrusted("\n".join(rows), "screen recording"), f"{len(frames)} moments · {duration:.0f} s")
