import argparse
import asyncio
import base64
import json
import logging
import sys
import time
import uuid
from pathlib import Path

from .agent import Agent
from .config import Config
from .hands import Hands
from .llm import make_client
from .memory import Memory
from .ui import ConsoleUI


async def hands_check(out_dir: Path) -> None:
    h = Hands()
    await h.connect()
    print("methods:", len(h.methods))
    print("permissions:", await h.call("permissions.status"))
    print("screen:", await h.call("screen.info"))
    print("frontmost:", (await h.call("apps.list"))["frontmost"])
    print("context:", await h.call("context.capture"))
    try:
        snap = await h.call("ax.snapshot", max_nodes=60)
        print("ax snapshot:\n" + snap["outline"][:3000])
    except Exception as e:
        print("ax snapshot failed:", e)
    try:
        t = time.monotonic()
        shot = await h.call("screen.capture", width=1512, height=982, format="jpeg")
        path = out_dir / "hands-check.jpg"
        path.write_bytes(base64.b64decode(shot["data"]))
        print(f"screenshot {shot['width']}x{shot['height']} → {path} ({(time.monotonic() - t) * 1000:.0f}ms)")
    except Exception as e:
        print("screenshot failed:", e)


async def run(args) -> dict:
    cfg = Config.load()
    if args.model:
        cfg.model = args.model
    if args.effort:
        cfg.effort = args.effort
    if args.backend:
        cfg.backend = args.backend
    memory = Memory(cfg.home)
    hands = Hands()
    await hands.connect()
    client = make_client()
    agent = Agent(cfg, hands, memory, client, profile=args.only)
    ui = ConsoleUI(auto_approve=args.yes, quiet=args.quiet)
    print(f"▶ {args.task}  [{agent.describe_backend()} · ladder={args.only}]")
    result = await agent.run_task(uuid.uuid4().hex, "dev-" + uuid.uuid4().hex[:6], args.task, None, ui)
    result["profile"] = args.only
    result["model"] = agent.describe_backend()
    return result


def main() -> None:
    ap = argparse.ArgumentParser(prog="jarvis-dev", description="Developer harness for the Jarvis brain (not the product UI).")
    ap.add_argument("task", nargs="?", help="task to run")
    ap.add_argument("--only", default="auto", choices=["auto", "vision", "ax", "script", "shell"], help="restrict the action ladder")
    ap.add_argument("--model")
    ap.add_argument("--backend", choices=["auto", "api", "claude_code"])
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("-y", "--yes", action="store_true", help="auto-approve (for evals only)")
    ap.add_argument("-q", "--quiet", action="store_true")
    ap.add_argument("--json", help="write the result JSON here")
    ap.add_argument("--hands-check", action="store_true", help="exercise Hands without calling the model")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    if args.hands_check:
        out = Path(__file__).resolve().parents[2] / "build"
        out.mkdir(exist_ok=True)
        asyncio.run(hands_check(out))
        return
    if not args.task:
        ap.error("task required")
    result = asyncio.run(run(args))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
