import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory

from test_agent_loop import Block, FakeHands, message, text


def comp(action, tid, **inp):
    return Block(type="tool_use", name=action, input={"action": action, **inp}, id=tid, toolset_name="computer")


class LoggingStream:
    """Streams a message's blocks; tool blocks get a stop event, and the stream pauses before it ends."""

    def __init__(self, msg, log):
        self.msg, self.log = msg, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for i, b in enumerate(self.msg.content):
                yield SimpleNamespace(type="content_block_start", index=i, content_block=SimpleNamespace(type=b.type))
                if b.type == "text":
                    yield SimpleNamespace(type="content_block_delta", index=i, delta=SimpleNamespace(type="text_delta", text=b.text))
                yield SimpleNamespace(type="content_block_stop", index=i, content_block=b)
                await asyncio.sleep(0.05)
            self.log.append("stream end")
        return gen()

    async def get_final_message(self):
        return self.msg


class Client:
    def __init__(self, script, log):
        self.calls = []
        outer = self

        class Messages:
            def stream(self, **kw):
                outer.calls.append(kw)
                return LoggingStream(script.pop(0), log)

        self.beta = SimpleNamespace(messages=Messages())


class LogUI:
    def __init__(self, log):
        self.log = log
        self.events = []

    async def emit(self, type, **d):
        self.events.append((type, d))
        if type in ("step.start", "step.end"):
            self.log.append(f"{type} {d.get('title', '')}".strip())

    async def approve(self, *a, **k):
        return "approve"

    async def ask(self, q):
        return "yes"


class StreamTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(home=Path(self.tmp.name))
        self.cfg.backend = "api"
        self.cfg.fast_path = False
        self.cfg.instant_commands = False
        self.mem = Memory(self.cfg.home)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def run_with(self, stream_tools: bool):
        self.cfg.stream_tools = stream_tools
        log: list[str] = []
        script = [
            message([text("Waiting twice."), comp("wait", "w1", duration=0.01), comp("wait", "w2", duration=0.01)], "tool_use"),
            message([text("Done.")]),
        ]
        client = Client(script, log)
        agent = Agent(self.cfg, FakeHands(), self.mem, client)
        r = asyncio.run(agent.run_task("t1", "s1", "wait a moment twice", None, LogUI(log)))
        return r, log, client

    def test_first_tool_starts_before_the_reply_ends(self):
        r, log, client = self.run_with(True)
        self.assertEqual(r["status"], "completed")
        self.assertLess(log.index("step.start Wait 0.01s"), log.index("stream end"))
        results = client.calls[1]["messages"][2]["content"]
        self.assertEqual([x["tool_use_id"] for x in results], ["w1", "w2"])
        self.assertTrue(all(x["toolset_name"] == "computer" for x in results))
        self.assertEqual(r["timing"]["model_calls"], 2)
        self.assertIsNotNone(r["timing"]["first_step_ms"])

    def test_off_runs_tools_after_the_reply(self):
        r, log, client = self.run_with(False)
        self.assertEqual(r["status"], "completed")
        self.assertGreater(log.index("step.start Wait 0.01s"), log.index("stream end"))
        self.assertEqual([x["tool_use_id"] for x in client.calls[1]["messages"][2]["content"]], ["w1", "w2"])



class LeanScreens(unittest.TestCase):
    def test_prunes_in_batches_to_the_newest(self):
        from jarvis.agent import Session
        s = Session("s")
        for i in range(9):
            s.messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                            "content": [{"type": "image", "n": i}]}]})
        Agent._prune_images(s, 8, 3)
        kept = [b["content"][0].get("n") for m in s.messages for b in m["content"]]
        self.assertEqual(kept, [None] * 6 + [6, 7, 8])
        Agent._prune_images(s, 8, 3)  # under the limit again: nothing more changes
        self.assertEqual([b["content"][0].get("n") for m in s.messages for b in m["content"]], kept)


if __name__ == "__main__":
    unittest.main()
