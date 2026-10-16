import asyncio
import tempfile
import unittest
from pathlib import Path

from test_agent_loop import FakeClient, FakeHands, RecUI, message, text, tool
from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory


class Interrupting(FakeClient):
    def __init__(self, script, say_on_call):
        super().__init__(script)
        self.say_on_call = say_on_call
        self.agent = None
        outer = self
        stream = self.beta.messages.stream

        class Messages:
            def stream(self, **kw):
                n = len(outer.calls)
                if n in outer.say_on_call:
                    outer.agent.interject("t1", outer.say_on_call[n])
                return stream(**kw)

        self.beta.messages = Messages()


class TalkWhileItWorks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(home=Path(self.tmp.name))
        self.cfg.backend = "api"
        self.mem = Memory(self.cfg.home)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def run_with(self, client):
        agent = Agent(self.cfg, FakeHands(), self.mem, client)
        client.agent = agent
        ui = RecUI()
        return agent, ui, asyncio.run(agent.run_task("t1", "s1", "remember my eval folder", None, ui))

    def test_what_the_user_says_reaches_the_next_tool_result(self):
        client = Interrupting([
            message([tool("memory", {"action": "remember", "text": "eval folder is ~/JarvisEval"}, "a1")], "tool_use"),
            message([text("Saved, and noted it's for the demo.")]),
        ], {0: "actually it's for the demo"})
        agent, ui, r = self.run_with(client)
        self.assertEqual(r["status"], "completed")
        sent = str([m for m in client.calls[1]["messages"] if m["role"] == "user"][-1]["content"])
        self.assertIn("<user_said_while_you_worked>", sent)
        self.assertIn("actually it's for the demo", sent)
        self.assertIn(("info", {"text": "Heard while working: “actually it's for the demo”"}), ui.events)
        done = [d for t, d in ui.events if t == "done"][0]
        self.assertNotIn("unheard", done)
        self.assertFalse(agent.interject("t1", "too late"))

    def test_words_after_the_last_step_come_back_to_the_app(self):
        client = Interrupting([
            message([tool("memory", {"action": "remember", "text": "eval folder is ~/JarvisEval"}, "a1")], "tool_use"),
            message([text("Saved.")]),
        ], {1: "and open it afterwards"})
        _, ui, r = self.run_with(client)
        done = [d for t, d in ui.events if t == "done"][0]
        self.assertEqual(done["unheard"], ["and open it afterwards"])


if __name__ == "__main__":
    unittest.main()
