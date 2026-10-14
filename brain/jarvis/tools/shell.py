from __future__ import annotations

import asyncio
import os
import subprocess
import time
import uuid
from pathlib import Path

from .. import sandbox
from ..policy import assess_shell
from .base import Prepared, Tool, ToolContext, ToolOutput, clip

_USER_PATH: str | None = None


def user_env() -> dict:
    global _USER_PATH
    env = dict(os.environ)
    if _USER_PATH is None:
        try:
            out = subprocess.run(["/bin/zsh", "-ilc", "print -r -- $PATH"], capture_output=True, text=True, timeout=6,
                                 stdin=subprocess.DEVNULL)
            lines = [l for l in out.stdout.strip().splitlines() if "/" in l]
            _USER_PATH = lines[-1] if lines else ""
        except (OSError, subprocess.TimeoutExpired):
            _USER_PATH = ""
    base = "/opt/homebrew/bin:/usr/local/bin:" + str(Path.home() / ".local/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"
    env["PATH"] = (_USER_PATH + ":" if _USER_PATH else "") + base
    for k in ("JARVIS_HANDS_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "JARVIS_EMBEDDED"):
        env.pop(k, None)
    env["TERM"] = "dumb"
    env["NO_COLOR"] = "1"
    env["GIT_PAGER"] = "cat"
    env["PAGER"] = "cat"
    return env


class ShellTool(Tool):
    name = "shell"
    description = (
        "Run a zsh command (non-interactive, user's environment) and get its output. First choice for files, processes, git, "
        "network, system info and CLIs. The working directory persists across calls; background=true for servers/watchers "
        "(returns a job id and log path). Prefer `files` for moving/trashing."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The zsh command line to run."},
            "cwd": {"type": "string", "description": "Working directory (defaults to the conversation's current directory, initially ~)."},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed (default 60, max 900)."},
            "background": {"type": "boolean", "description": "Start detached and return immediately (for servers/watchers)."},
            "network": {"type": "boolean", "description": "Set when a command that isn't an obvious network tool needs internet access."},
        },
        "required": ["command"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        cmd = inp.get("command", "")
        a = assess_shell(cmd, ctx.strict, inp.get("cwd") or ctx.session.cwd)
        title = "Run in background" if inp.get("background") else "Run command"
        cwd = inp.get("cwd") or ctx.session.cwd
        return Prepared(title=title, detail=cmd, icon="terminal", assessment=a,
                        approval_title=f"Run this command in {cwd.replace(str(Path.home()), '~')}?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        cmd = inp["command"]
        cwd = os.path.expanduser(inp.get("cwd") or ctx.session.cwd)
        if not os.path.isdir(cwd):
            return ToolOutput(f"cwd does not exist: {cwd}", "bad cwd", ok=False)
        env = await asyncio.to_thread(user_env)
        sbx_info: dict = {}

        def argv(*args: str) -> list[str]:
            nonlocal sbx_info
            if not (getattr(ctx.cfg, "shell_sandbox", False) or ctx.strict):
                return list(args)
            wrapped_argv, sbx_info = sandbox.wrap(list(args), str(ctx.cfg.home), cmd, bool(getattr(ctx, "tainted", False)),
                                                  bool(inp.get("network")))
            return wrapped_argv

        if inp.get("background"):
            jobs = ctx.cfg.home / "jobs"
            jobs.mkdir(exist_ok=True)
            jid = uuid.uuid4().hex[:8]
            logf = jobs / f"{jid}.log"
            fh = open(logf, "wb")
            proc = await asyncio.create_subprocess_exec(
                *argv("/bin/zsh", "-lc", cmd), cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=fh, stderr=fh,
                start_new_session=True,
            )
            fh.close()
            await asyncio.sleep(1.5)
            early = logf.read_text(errors="replace")[-3000:] if logf.exists() else ""
            status = "exited early with code %s" % proc.returncode if proc.returncode is not None else "running"
            ctx.session.jobs[jid] = {"pid": proc.pid, "cmd": cmd, "log": str(logf)}
            return ToolOutput(
                f"job {jid} {status} (pid {proc.pid}); log: {logf}\n--- first output ---\n{early}",
                f"job {jid} · pid {proc.pid} · {status}", ok=proc.returncode in (None, 0),
            )
        timeout = max(1, min(int(inp.get("timeout") or 60), 900))
        marker = f"__JARVIS_CWD_{uuid.uuid4().hex[:6]}__"
        wrapped = f"{cmd}\n__jarvis_rc=$?\nprint -r -- \"{marker}$PWD\"\nexit $__jarvis_rc"
        t0 = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *argv("/bin/zsh", "-lc", wrapped), cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            timed_out = False
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            out, timed_out = b"", True
        except asyncio.CancelledError:
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            raise
        text = out.decode(errors="replace")
        if marker in text:
            text, _, tail = text.rpartition(marker)
            new_cwd = tail.strip().splitlines()[0] if tail.strip() else ""
            if new_cwd and os.path.isdir(new_cwd):
                ctx.session.cwd = new_cwd
        rc = proc.returncode
        secs = time.monotonic() - t0
        if timed_out:
            return ToolOutput(f"Timed out after {timeout}s (killed). Consider background=true.", f"timed out after {timeout}s", ok=False)
        body = clip(text.rstrip()) or "(no output)"
        if rc != 0 and sbx_info:
            hint = sandbox.explain_block(text, sbx_info)
            if hint:
                body += f"\n({hint})"
        summary_line = next((l for l in text.strip().splitlines()[:1]), "")[:140]
        return ToolOutput(f"exit code {rc}\n{body}", f"exit {rc}" + (f" · {summary_line}" if summary_line else "") + f" · {secs:.1f}s",
                          ok=rc == 0)
