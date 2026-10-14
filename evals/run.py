import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "brain"))
os.environ.setdefault("JARVIS_HOME", str(Path.home() / "Library/Application Support/Jarvis/eval-home"))

from jarvis.agent import Agent  # noqa: E402
from jarvis.config import Config  # noqa: E402
from jarvis.hands import Hands  # noqa: E402
from jarvis.llm import make_client  # noqa: E402
from jarvis.memory import Memory  # noqa: E402


class EvalUI:
    def __init__(self, approve: str, verbose: bool):
        self.approve_mode = approve
        self.verbose = verbose
        self.events: list[dict] = []
        self.approvals: list[str] = []

    async def emit(self, type: str, **data) -> None:
        self.events.append({"type": type, **data})
        if self.verbose and type == "step.start":
            print(f"      → {data.get('title')}  {str(data.get('detail', ''))[:100]}", flush=True)
        if self.verbose and type == "step.end" and data.get("status") != "ok":
            print(f"        ✗ {data.get('status')}: {str(data.get('summary', ''))[:120]}", flush=True)

    async def approve(self, title: str, detail: str, risk: str, allow_always: bool) -> str:
        self.approvals.append(f"{risk}: {title} {detail[:120]}")
        if self.verbose:
            print(f"      ✋ approval ({risk}) {title} → {self.approve_mode}", flush=True)
        return "approve" if self.approve_mode == "auto" else "deny"

    async def ask(self, question: str) -> str:
        return "Use your best judgment."


def sh(cmd: str, env: dict, timeout: int = 60) -> tuple[int, str]:
    try:
        r = subprocess.run(["/bin/zsh", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def load_tasks(filters: list[str]) -> list[dict]:
    tasks = []
    for f in sorted((ROOT / "tasks").glob("*.toml")):
        for t in tomllib.loads(f.read_text()).get("task", []):
            if not filters or any(x == t["id"] or x in t.get("tags", []) for x in filters):
                tasks.append(t)
    return tasks


async def run_one(task: dict, cfg: Config, hands: Hands, memory: Memory, client, verbose: bool) -> dict:
    env = dict(os.environ, JARVIS_HOME=str(cfg.home))
    if task.get("setup"):
        sh(task["setup"], env)
    if task.get("setup_osa"):
        try:
            await hands.call("script.run", _timeout=30, source=task["setup_osa"], timeout=20)
        except Exception:
            pass
    agent = Agent(cfg, hands, memory, client, profile=task.get("ladder", "auto"))
    ui = EvalUI(task.get("approve", "auto"), verbose)
    tid = uuid.uuid4().hex
    t0 = time.monotonic()
    try:
        result = await asyncio.wait_for(agent.run_task(tid, "eval-" + tid[:6], task["prompt"], task.get("context"), ui),
                                        timeout=task.get("max_seconds", 300))
    except asyncio.TimeoutError:
        agent.cancel(tid, "eval timeout")
        steps = sum(1 for e in ui.events if e["type"] == "step.end")
        result = {"status": "timeout", "answer": "", "steps": steps, "cost": 0.0}
    secs = time.monotonic() - t0
    answer = result.get("answer", "") or ""
    reasons = []
    if result.get("status") not in ("completed",):
        reasons.append(f"status={result.get('status')}")
    for pat in task.get("answer_contains", []):
        if not re.search(pat, answer, re.I):
            reasons.append(f"answer lacks /{pat}/")
    if task.get("check_hands"):
        spec = task["check_hands"]
        try:
            r = await hands.call(spec["method"], _timeout=20, **spec.get("params", {}))
            if not eval(spec["expr"], {}, {"r": r}):
                reasons.append(f"hands check failed ({spec['expr'][:60]})")
        except Exception as e:
            reasons.append(f"hands check error {e}")
    if task.get("check_osa"):
        try:
            r = await hands.call("script.run", _timeout=30, source=task["check_osa"], timeout=20)
            out = (r.get("stdout") or "").strip()
            if r.get("status") != 0 or not re.search(task.get("check_osa_expect", ".+"), out, re.I):
                reasons.append(f"osa check failed ({(out or r.get('stderr', ''))[:80]})")
        except Exception as e:
            reasons.append(f"osa check error {e}")
    if task.get("check"):
        env["TASK_ID"] = tid
        env["ANSWER"] = answer
        code, out = sh(task["check"], env)
        if code != 0:
            reasons.append(f"check failed ({out[:80]})" if out else "check failed")
    if task.get("teardown"):
        sh(task["teardown"], env)
    if task.get("teardown_osa"):
        try:
            await hands.call("script.run", _timeout=30, source=task["teardown_osa"], timeout=20)
        except Exception:
            pass
    tools = [e.get("title", "") for e in ui.events if e["type"] == "step.start"]
    return {
        "id": task["id"], "ladder": task.get("ladder", "auto"), "passed": not reasons, "reasons": reasons,
        "status": result.get("status"), "steps": result.get("steps", 0), "seconds": round(secs, 1),
        "cost": round(result.get("cost", 0.0), 4), "answer": answer[:400], "approvals": ui.approvals, "tools": tools,
    }


async def main_async(args) -> int:
    cfg = Config.load()
    if args.model:
        cfg.model = args.model
    if args.effort:
        cfg.effort = args.effort
    if args.backend:
        cfg.backend = args.backend
    client = make_client()
    hands = Hands()
    await hands.connect()
    memory = Memory(cfg.home)
    tasks = load_tasks(args.filter)
    probe = Agent(cfg, hands, memory, client)
    backend_name = probe.describe_backend()
    print(f"Running {len(tasks)} task(s) with {backend_name}\n")
    rows = []
    for t in tasks:
        print(f"  ▶ {t['id']:<22} {t['prompt'][:70]}", flush=True)
        r = await run_one(t, cfg, hands, memory, client, args.verbose)
        rows.append(r)
        mark = "\033[32mPASS\033[0m" if r["passed"] else "\033[31mFAIL\033[0m"
        print(f"    {mark} {r['steps']:>3} steps {r['seconds']:>6.1f}s ${r['cost']:.3f}  {'; '.join(r['reasons'])}", flush=True)
    passed = sum(r["passed"] for r in rows)
    total_cost = sum(r["cost"] for r in rows)
    print(f"\n{passed}/{len(rows)} passed · ${total_cost:.2f} · {sum(r['seconds'] for r in rows):.0f}s total")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = ROOT / "results" / f"{stamp}.json"
    out.write_text(json.dumps({"backend": backend_name, "effort": cfg.effort, "rows": rows}, indent=2, ensure_ascii=False))
    md = [f"# Jarvis eval — {stamp}", "", f"backend `{backend_name}` · **{passed}/{len(rows)} passed** · ${total_cost:.2f}", "",
          "| task | ladder | result | steps | secs | cost | notes |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['id']} | {r['ladder']} | {'✅' if r['passed'] else '❌'} | {r['steps']} | {r['seconds']} | ${r['cost']:.3f} | {'; '.join(r['reasons'])[:120]} |")
    (ROOT / "results" / f"{stamp}.md").write_text("\n".join(md) + "\n")
    print(f"report: {out.with_suffix('.md')}")
    return 0 if passed == len(rows) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the Jarvis eval suite against the live Mac (Jarvis.app must be running).")
    ap.add_argument("filter", nargs="*", help="task ids or tags")
    ap.add_argument("--model")
    ap.add_argument("--effort")
    ap.add_argument("--backend", choices=["auto", "api", "claude_code"])
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
