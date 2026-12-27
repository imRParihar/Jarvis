"""Offline speed bench: how long Jarvis itself takes, with a stand-in model and a stand-in Mac.

No model, network, key or permission is used. The stand-in model streams a scripted reply after a fixed time to
first token; the stand-in Hands answers every call after a fixed delay. So the numbers show Jarvis's own overhead
plus the simulated waits, and a change to the agent loop shows up as a change here.

    cd brain && .venv/bin/python -m jarvis.bench            # every scenario, 20 runs each
    .venv/bin/python -m jarvis.bench --runs 50 --ttft 1.2 --hands-ms 20 --scenario two-keys

Clocks per run, in ms from the request: `first step` (the first tool call shown) and `done`.
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

from .agent import Agent
from .config import Config
from .memory import Memory


class _Block(SimpleNamespace):
    def to_dict(self, **_):
        return {k: v for k, v in vars(self).items() if v is not None}


def _text(t):
    return _Block(type="text", text=t)


def _key(combo, tid):
    return _Block(type="tool_use", name="key", input={"action": "key", "text": combo}, id=tid, toolset_name="computer")


def _message(content, stop="end_turn"):
    usage = SimpleNamespace(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop, usage=usage)


class _Stream:
    def __init__(self, msg, ttft: float, block_s: float):
        self.msg, self.ttft, self.block_s = msg, ttft, block_s

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            await asyncio.sleep(self.ttft)
            for i, b in enumerate(self.msg.content):
                yield SimpleNamespace(type="content_block_start", index=i, content_block=SimpleNamespace(type=b.type))
                if b.type == "text":
                    yield SimpleNamespace(type="content_block_delta", index=i, delta=SimpleNamespace(type="text_delta", text=b.text))
                await asyncio.sleep(self.block_s)
                yield SimpleNamespace(type="content_block_stop", index=i, content_block=b)
        return gen()

    async def get_final_message(self):
        return self.msg


class _Client:
    def __init__(self, script, ttft, block_s):
        outer = self
        self.script = list(script)

        class Messages:
            def stream(self, **kw):
                return _Stream(outer.script.pop(0), ttft, block_s)

        self.beta = SimpleNamespace(messages=Messages())


class _Hands:
    def __init__(self, delay: float):
        self.delay = delay

    async def call(self, method, _timeout=60, **p):
        await asyncio.sleep(self.delay)
        if method == "screen.info":
            return {"width": 1512, "height": 982, "scale": 2}
        if method == "permissions.status":
            return {"accessibility": True, "screen_recording": True}
        if method.startswith("ax."):
            return {"found": False, "lines": [], "count": 0}
        return {"ok": True}


SCENARIOS = {
    # request text, model script (None: must not call the model), config overrides
    "instant-scroll": ("scroll down", None, {}),
    "model-key": ("open the find bar", [[_key("cmd+f", "k1")], [_text("Opened the find bar.")]], {"instant_commands": False}),
    "two-keys": ("select all and copy it",
                 [[_key("cmd+a", "k1"), _key("cmd+c", "k2")], [_text("Copied.")]], {"stream_tools": True}),
    "two-keys-no-stream": ("select all and copy it",
                           [[_key("cmd+a", "k1"), _key("cmd+c", "k2")], [_text("Copied.")]], {"stream_tools": False}),
}


class _UI:
    async def emit(self, *a, **k):
        pass

    async def approve(self, *a, **k):
        return "approve"

    async def ask(self, q):
        return "yes"


async def _one(name: str, ttft: float, block_s: float, hands_ms: float) -> dict:
    text, script, overrides = SCENARIOS[name]
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Config(home=Path(tmp))
        cfg.backend, cfg.fast_path, cfg.trace_llm = "api", False, False
        for k, v in overrides.items():
            setattr(cfg, k, v)
        mem = Memory(cfg.home)
        try:
            msgs = [_message(c, "tool_use" if any(b.type == "tool_use" for b in c) else "end_turn") for c in (script or [])]
            agent = Agent(cfg, _Hands(hands_ms / 1000), mem, _Client(msgs, ttft, block_s))
            r = await agent.run_task("bench", "bench", text, None, _UI())
        finally:
            mem.db.close()
    return r["timing"] | {"status": r["status"]}


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(p * (len(xs) - 1)))]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--ttft", type=float, default=1.2, help="stand-in model's time to first token, seconds")
    ap.add_argument("--block-ms", type=float, default=150, help="time the stand-in model takes to write each block")
    ap.add_argument("--hands-ms", type=float, default=20, help="stand-in Hands delay per call")
    ap.add_argument("--scenario", action="append", choices=sorted(SCENARIOS))
    a = ap.parse_args(argv)
    print(f"{'scenario':<20} {'first step p50/p95':>20} {'done p50/p95':>16} {'model calls':>12} ok")
    for name in a.scenario or list(SCENARIOS):
        rows = [asyncio.run(_one(name, a.ttft, a.block_ms / 1000, a.hands_ms)) for _ in range(a.runs)]
        first = [r["first_step_ms"] for r in rows if r["first_step_ms"] is not None]
        done = [r["total_ms"] for r in rows]
        ok = sum(r["status"] == "completed" for r in rows)
        f = f"{_pct(first, .5):.0f} / {_pct(first, .95):.0f}" if first else "-"
        print(f"{name:<20} {f:>20} {_pct(done, .5):>7.0f} / {_pct(done, .95):<6.0f} {rows[0]['model_calls']:>12} {ok}/{len(rows)}")


if __name__ == "__main__":
    main()
