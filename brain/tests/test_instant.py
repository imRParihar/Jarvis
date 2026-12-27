import asyncio
import tempfile
import unittest
from pathlib import Path

from jarvis import instant
from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory

from test_agent_loop import FakeClient, RecUI, message, text


def tools_of(steps):
    return [(s.tool, s.input) for s in steps] if steps else steps


class Matching(unittest.TestCase):
    def test_scroll(self):
        self.assertEqual(tools_of(instant.match("scroll down")),
                         [("scroll", {"action": "scroll", "scroll_direction": "down", "scroll_amount": instant.DEFAULT_SCROLL})])
        self.assertEqual(instant.match("Please scroll up 3.")[0].input["scroll_amount"], 3)
        self.assertEqual(instant.match("jarvis, scroll down a bit")[0].input["scroll_amount"], 2)
        self.assertEqual(instant.match("page down")[0].input["scroll_amount"], instant.PAGE_SCROLL)
        self.assertEqual(instant.match("scroll down 99")[0].input["scroll_amount"], instant.MAX_SCROLL)

    def test_tabs_zoom_keys(self):
        self.assertEqual(instant.match("next tab")[0].input, {"action": "key", "text": "ctrl+tab"})
        self.assertEqual(instant.match("go to the previous tab")[0].input["text"], "ctrl+shift+tab")
        self.assertEqual(instant.match("zoom in")[0].input["text"], "cmd+=")
        self.assertEqual(instant.match("press command + t")[0].input["text"], "cmd+t")
        self.assertEqual(instant.match("press escape")[0].input["text"], "escape")

    def test_risky_keys_go_to_the_model(self):
        for t in ("press return", "press enter", "press cmd+q", "press cmd+w", "press cmd+shift+w", "press cmd+delete",
                  "press cmd+option+escape", "press ctrl+cmd+q", "press cmd+h", "press banana+x", "hit cmd+cmd+t"):
            self.assertIsNone(instant.match(t), t)

    def test_browser_only_shortcuts(self):
        self.assertIsNone(instant.match("reload", {"bundle_id": "com.apple.TextEdit"}))
        self.assertEqual(instant.match("reload", {"bundle_id": "com.google.Chrome"})[0].input["text"], "cmd+r")
        self.assertEqual(instant.match("go back", {"bundle_id": "com.apple.Safari"})[0].input["text"], "cmd+[")

    def test_type(self):
        self.assertEqual(instant.match("type hello")[0].input, {"action": "type", "text": "hello"})
        self.assertEqual(instant.match('type "see you at 5, ok"')[0].input["text"], "see you at 5, ok")
        self.assertIsNone(instant.match("type a reply to Anna"))
        self.assertIsNone(instant.match("type a long unquoted sentence with many words in it"))

    def test_open(self):
        self.assertEqual(tools_of(instant.match("open Safari")), [("apps", {"action": "launch", "app": "Safari"})])
        self.assertEqual(tools_of(instant.match("open the Notes app")), [("apps", {"action": "launch", "app": "Notes"})])
        self.assertEqual(tools_of(instant.match("open github.com/trending")),
                         [("apps", {"action": "open_url", "url": "https://github.com/trending"})])
        self.assertIsNone(instant.match("open the settings and turn on dark mode"))
        self.assertIsNone(instant.match("open my latest invoice"))

    def test_tasks_go_to_the_model(self):
        for t in ("scroll down to the comments", "find Jev in the directory", "what's on my screen?", "click the send button",
                  "summarize this page", "", "open Safari\nand search"):
            self.assertIsNone(instant.match(t), t)

    def test_click_marks_pointer(self):
        s = instant.match("double click")[0]
        self.assertEqual(s.input, {"action": "double_click", "at_pointer": True})

    def test_again_repeats_a_recent_scroll(self):
        st = instant.InstantState()
        first = instant.match("scroll down 8", state=st, now=100.0)
        instant.remember(st, first, now=100.0)
        self.assertEqual(instant.match("again", state=st, now=105.0)[0].input["scroll_amount"], 8)
        self.assertEqual(instant.match("a little more", state=st, now=105.0)[0].input["scroll_amount"], 4)
        self.assertIsNone(instant.match("again", state=st, now=200.0))


class RecHands:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    async def call(self, method, _timeout=60, **p):
        self.calls.append((method, p))
        if method in self.fail:
            from jarvis.hands import HandsError
            raise HandsError(f"{method} failed")
        if method == "screen.info":
            return {"width": 1512, "height": 982, "scale": 2}
        if method == "permissions.status":
            return {"accessibility": True, "screen_recording": True}
        if method.startswith("ax."):
            return {"found": False, "lines": [], "count": 0}
        if method == "apps.launch":
            return {"name": p.get("name"), "pid": 1, "bundle_id": "x"}
        return {"ok": True}


class AgentInstant(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(home=Path(self.tmp.name))
        self.cfg.backend = "api"
        self.mem = Memory(self.cfg.home)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def test_scroll_runs_without_a_model_call(self):
        client = FakeClient([])
        hands = RecHands()
        agent = Agent(self.cfg, hands, self.mem, client)
        ui = RecUI()
        r = asyncio.run(agent.run_task("t1", "s1", "scroll down", None, ui))
        self.assertEqual(r["status"], "completed")
        self.assertEqual(client.calls, [])
        self.assertIn(("input.scroll", {"direction": "down", "amount": instant.DEFAULT_SCROLL}), hands.calls)
        self.assertEqual(r["answer"], "Scrolled down.")
        done = [d for t, d in ui.events if t == "done"][0]
        self.assertTrue(done["footer"].startswith("instant"))

    def test_failed_instant_hands_over_to_the_model(self):
        client = FakeClient([message([text("Opened the folder.")])])
        hands = RecHands(fail={"apps.launch"})
        agent = Agent(self.cfg, hands, self.mem, client)
        r = asyncio.run(agent.run_task("t1", "s1", "open Downloads", None, RecUI()))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(r["answer"], "Opened the folder.")

    def test_turned_off_uses_the_model(self):
        self.cfg.instant_commands = False
        client = FakeClient([message([text("ok")])])
        agent = Agent(self.cfg, RecHands(), self.mem, client)
        asyncio.run(agent.run_task("t1", "s1", "scroll down", None, RecUI()))
        self.assertEqual(len(client.calls), 1)

    def test_routines_never_take_the_instant_path(self):
        client = FakeClient([message([text("ok")])])
        agent = Agent(self.cfg, RecHands(), self.mem, client)
        asyncio.run(agent.run_task("t1", "s1", "scroll down", {"routine": "x", "unattended": True}, RecUI()))
        self.assertEqual(len(client.calls), 1)


if __name__ == "__main__":
    unittest.main()
