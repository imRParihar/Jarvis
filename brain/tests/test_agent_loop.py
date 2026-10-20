import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory


class Block(SimpleNamespace):
    def to_dict(self, **_):
        return {k: v for k, v in vars(self).items() if v is not None}


def text(t):
    return Block(type="text", text=t)


def tool(name, inp, tid):
    return Block(type="tool_use", name=name, input=inp, id=tid)


def message(content, stop="end_turn"):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop, usage=usage)


class FakeStream:
    def __init__(self, msg):
        self.msg = msg

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for b in self.msg.content:
                if b.type == "text":
                    yield SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type="text"))
                    yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=b.text))
                    yield SimpleNamespace(type="content_block_stop")
        return gen()

    async def get_final_message(self):
        return self.msg


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        outer = self

        class Messages:
            def stream(self, **kw):
                outer.calls.append(kw)
                return FakeStream(outer.script.pop(0))

        self.beta = SimpleNamespace(messages=Messages())


class FakeHands:
    async def call(self, method, _timeout=60, **p):
        if method == "screen.info":
            return {"width": 1512, "height": 982, "scale": 2}
        if method == "permissions.status":
            return {"accessibility": True, "screen_recording": True}
        raise AssertionError(f"unexpected hands call {method}")


class ClickHands(FakeHands):
    async def call(self, method, _timeout=60, **p):
        if method in ("screen.info", "permissions.status"):
            return await super().call(method, _timeout, **p)
        if method == "ax.element_at":
            return {"found": True, "chain": [{"role": "button", "label": "Send"}], "app": "Mail"}
        return {"ok": True}


class RecUI:
    def __init__(self, decision="approve"):
        self.events = []
        self.decision = decision
        self.approvals = []

    async def emit(self, type, **d):
        self.events.append((type, d))

    async def approve(self, title, detail, risk, allow_always, **opts):
        self.approvals.append(title)
        self.options = opts
        return self.decision

    async def ask(self, q):
        return "yes"


class AgentLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(home=Path(self.tmp.name))
        self.cfg.backend = "api"
        self.mem = Memory(self.cfg.home)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def run_task(self, client, text_, ui, session="s1", task_id="t1"):
        agent = Agent(self.cfg, FakeHands(), self.mem, client)
        return agent, asyncio.run(agent.run_task(task_id, session, text_, None, ui))

    def test_fast_path_answers(self):
        client = FakeClient([
            message([tool("memory", {"action": "remember", "text": "eval folder is ~/JarvisEval"}, "a1")], "tool_use"),
            message([text("Saved.")]),
        ])
        ui = RecUI()
        agent, r = self.run_task(client, "remember my eval folder is ~/JarvisEval", ui)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["answer"], "Saved.")
        self.assertEqual(client.calls[0]["model"], self.cfg.fast_model)
        self.assertTrue(any("JarvisEval" in e for e in self.mem.core_entries("about_you")))
        roles = [m["role"] for m in agent.sessions["s1"].messages]
        self.assertEqual(roles, ["user", "assistant"])

    def test_escalation_goes_to_main_model(self):
        client = FakeClient([
            message([tool("escalate", {"reason": "needs screen"}, "e1")], "tool_use"),
            message([text("Done on Opus.")]),
        ])
        agent, r = self.run_task(client, "click the blue button", RecUI())
        self.assertEqual(r["answer"], "Done on Opus.")
        self.assertEqual(client.calls[1]["model"], self.cfg.model)
        first_user = agent.sessions["s1"].messages[0]
        self.assertEqual(sum(1 for m in agent.sessions["s1"].messages if m["role"] == "user"), 1)
        self.assertIn("click the blue button", first_user["content"][0]["text"])
        specs = [t.get("name") or t.get("type") for t in client.calls[1]["tools"]]
        self.assertIn("computer_toolset_20260801", specs)

    def test_denied_shell_is_reported_to_model(self):
        self.cfg.fast_path = False
        client = FakeClient([
            message([tool("shell", {"command": "rm -rf /tmp/jarvis-test-nonexistent"}, "s1")], "tool_use"),
            message([text("You declined, so I left it.")]),
        ])
        ui = RecUI(decision="deny")
        agent, r = self.run_task(client, "delete that folder", ui)
        self.assertEqual(len(ui.approvals), 1)
        result = agent.sessions["s1"].messages[2]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertIn("denied", result["content"][0]["text"])
        self.assertEqual(r["status"], "completed")

    def test_forbidden_never_asks(self):
        self.cfg.fast_path = False
        client = FakeClient([
            message([tool("shell", {"command": "sudo purge"}, "s1")], "tool_use"),
            message([text("I can't run sudo.")]),
        ])
        ui = RecUI()
        agent, r = self.run_task(client, "free memory with sudo purge", ui)
        self.assertEqual(ui.approvals, [])
        self.assertIn("Blocked by Jarvis policy", agent.sessions["s1"].messages[2]["content"][0]["content"][0]["text"])

    def test_confirm_grants_one_screen_click(self):
        self.cfg.fast_path = False
        client = FakeClient([
            message([tool("confirm", {"action": "Send the email"}, "c1")], "tool_use"),
            message([tool("left_click", {"coordinate": [100, 100]}, "k1")], "tool_use"),
            message([tool("left_click", {"coordinate": [100, 100]}, "k2")], "tool_use"),
            message([text("done")]),
        ])
        ui = RecUI()
        agent = Agent(self.cfg, ClickHands(), self.mem, client)
        asyncio.run(agent.run_task("t1", "s1", "send it", None, ui))
        self.assertEqual(ui.approvals, ["Send the email?", "Click “Send in Mail”?"])

    def test_confirm_pass_never_covers_shell(self):
        self.cfg.fast_path = False
        client = FakeClient([
            message([tool("confirm", {"action": "Close the banner"}, "c1")], "tool_use"),
            message([tool("shell", {"command": "rm /tmp/jarvis-nonexistent-a"}, "k1")], "tool_use"),
            message([text("done")]),
        ])
        ui = RecUI()
        self.run_task(client, "tidy up", ui)
        self.assertEqual(len(ui.approvals), 2)

    def test_gui_lease_serializes_screen_use(self):
        agent = Agent(self.cfg, FakeHands(), self.mem, None)
        self.assertTrue(agent._is_gui("left_click", {}, True))
        self.assertFalse(agent._is_gui("screenshot", {}, True))
        self.assertTrue(agent._is_gui("apps", {"action": "launch"}, False))
        self.assertFalse(agent._is_gui("shell", {"command": "ls"}, False))

        async def scenario():
            ui = RecUI()
            await agent._acquire_gui("A", ui, asyncio.Event())
            order = []

            async def b():
                await agent._acquire_gui("B", ui, asyncio.Event())
                order.append("B")

            t = asyncio.create_task(b())
            await asyncio.sleep(0.3)
            order.append("A-done")
            agent.release_gui("A")
            await asyncio.wait_for(t, 3)
            return order, ui.events

        order, events = asyncio.run(scenario())
        self.assertEqual(order, ["A-done", "B"])
        self.assertTrue(any(e[0] == "info" for e in events))

    def test_step_budget_stops(self):
        self.cfg.fast_path = False
        self.cfg.max_steps = 2
        client = FakeClient([message([tool("shell", {"command": "echo hi"}, f"x{i}")], "tool_use") for i in range(5)])
        agent, r = self.run_task(client, "loop forever", RecUI())
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(r["steps"], 2)

    def test_usage_and_methods_are_reported_and_saved(self):
        self.cfg.fast_path = False
        client = FakeClient([message([tool("shell", {"command": "ls"}, "t1")], "tool_use"), message([text("done")])])
        agent = Agent(self.cfg, FakeHands(), self.mem, client)
        ui = RecUI()
        asyncio.run(agent.run_task("u1", "s9", "list files", None, ui))
        starts = [d for t, d in ui.events if t == "step.start"]
        ends = [d for t, d in ui.events if t == "step.end"]
        done = [d for t, d in ui.events if t == "done"][0]
        self.assertEqual((starts[0]["via"], ends[0]["via"]), ("shell", "shell"))
        self.assertEqual(done["usage"], {"input": 200, "output": 40, "turns": 2})
        self.assertIsNone(done["cost"])
        self.assertIn("input 200 · cache write 0 · cache read 0 · output 40", done["footer"])
        self.assertNotIn("$", done["footer"])
        turn = self.mem.session_turns("s9")[0]
        self.assertEqual(turn["usage"], {"input": 200, "cache_write": 0, "cache_read": 0, "output": 40, "turns": 2, "web_searches": 0})
        self.assertIsNone(turn["cost"])
        self.assertEqual(turn["methods"], {"shell": 1})
        self.assertEqual(turn["step_list"][0]["via"], "shell")
        row = self.mem.sessions_list()[0]
        self.assertEqual((row["id"], row["turns"]), ("s9", 1))
        self.assertNotIn("tokens", row)

    def test_each_command_starts_fresh_with_recap(self):
        self.cfg.fast_path = False
        client = FakeClient([message([tool("shell", {"command": "ls"}, "t1")], "tool_use"), message([text("found 3 files")]),
                             message([text("second answer")])])
        agent = Agent(self.cfg, FakeHands(), self.mem, client)
        asyncio.run(agent.run_task("a1", "s1", "list my files", None, RecUI()))
        s = agent.sessions["s1"]
        s.tabs["1:2"] = ("Inbox", "https://mail.example.com/")
        asyncio.run(agent.run_task("a2", "s1", "and the second one?", None, RecUI()))
        first = s.messages[0]["content"][0]["text"] if isinstance(s.messages[0]["content"], list) else s.messages[0]["content"]
        self.assertEqual([m["role"] for m in s.messages], ["user", "assistant"])
        self.assertIn("<recent_conversation", first)
        self.assertIn("User: list my files", first)
        self.assertIn("found 3 files", first)
        self.assertIn("Run", first)
        self.assertIn("1:2 “Inbox”", first)
        self.assertTrue(first.rstrip().endswith("and the second one?"))
        self.assertEqual(len(s.recap), 2)


if __name__ == "__main__":
    unittest.main()
