from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

from ..policy import DESTRUCTIVE, REVERSIBLE, Assessment
from .base import Prepared, Tool, ToolContext, ToolOutput, clip
from .shell import user_env


class DelegateCodeTool(Tool):
    name = "delegate_code"
    description = (
        "Hand a coding task (fix, feature, refactor, explain, tests) to Claude Code working in `repo`; returns a summary. Give "
        "a complete, self-contained instruction."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Absolute or ~ path of the project directory."},
            "task": {"type": "string", "description": "What Claude Code should do, with all needed context."},
            "read_only": {"type": "boolean", "description": "Only investigate/explain; don't edit files."},
            "timeout_minutes": {"type": "integer", "description": "Default 15, max 45."},
        },
        "required": ["repo", "task"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        repo = inp.get("repo", "")
        ro = bool(inp.get("read_only"))
        a = Assessment(REVERSIBLE if ro else DESTRUCTIVE, "" if ro else "Claude Code will edit files in this repo",
                       always_key=None if ro else f"delegate:{os.path.expanduser(repo)}")
        return Prepared(title=f"Ask Claude Code ({'read-only' if ro else 'can edit'}) in {Path(repo).name}", detail=inp.get("task", "")[:400],
                        icon="chevron.left.forwardslash.chevron.right", assessment=a,
                        approval_title=f"Let Claude Code edit files in {repo}?")

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        repo = Path(os.path.expanduser(inp["repo"])).resolve()
        if not repo.is_dir():
            return ToolOutput(f"repo not found: {repo}", ok=False)
        exe = shutil.which("claude", path=user_env()["PATH"]) or str(Path.home() / ".local/bin/claude")
        if not Path(exe).exists():
            return ToolOutput("Claude Code CLI (`claude`) is not installed.", ok=False)
        mode = "plan" if inp.get("read_only") else "acceptEdits"
        args = [exe, "-p", inp["task"], "--output-format", "json", "--permission-mode", mode]
        timeout = max(1, min(int(inp.get("timeout_minutes") or 15), 45)) * 60
        env = user_env()
        env.pop("ANTHROPIC_API_KEY", None)
        proc = await asyncio.create_subprocess_exec(*args, cwd=str(repo), env=env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    start_new_session=True)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            raise
        text = out.decode(errors="replace").strip()
        try:
            data = json.loads(text.splitlines()[-1]) if text else {}
        except json.JSONDecodeError:
            data = {"result": text}
        result = data.get("result") or err.decode(errors="replace")[-2000:] or "(no output)"
        cost = data.get("total_cost_usd")
        ok = proc.returncode == 0 and not data.get("is_error")
        summary = f"{'done' if ok else 'failed'}" + (f" · ${cost:.3f}" if isinstance(cost, (int, float)) else "")
        return ToolOutput(clip(result, 6000, 4000), summary, ok=ok)
