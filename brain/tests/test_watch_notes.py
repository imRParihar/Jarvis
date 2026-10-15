import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from types import SimpleNamespace

from test_teach import UI, FakeHands
from jarvis.config import Config
from jarvis.tools.computer import Computer
from jarvis.skills import SkillStore, SkillTool
from jarvis.teach import TeachTool, build_steps, render_steps

NOTES = {"name": "Notes", "bundle_id": "com.apple.Notes"}


def click(role, label, t):
    return {"kind": "click", "app": NOTES, "target": {"role": role, "label": label}, "t": t}


def say(text, t, end):
    return {"kind": "say", "text": text, "t": t, "end": end}


DEMO = [
    {"kind": "app", "app": NOTES, "t": 0.5},
    say("I need the weekly report, let me search for it first", 0.6, 2.0),
    click("AXSearchField", "Search", 2.5),
    {"kind": "type", "app": NOTES, "target": {"role": "AXSearchField", "label": "Search"}, "text": "weekly", "t": 3.5},
    say("no, search doesn't find it", 4.0, 5.0),
    click("AXButton", "Folders", 6.0),
    click("AXButton", "Reports", 7.0),
    say("it's always in the Reports folder, keep that in mind", 7.2, 9.0),
    click("AXButton", "Weekly report", 9.5),
    say("that's the one", 10.0, 10.5),
]


class Hands(FakeHands):
    def __init__(self, events):
        super().__init__()
        self.events = events
        self.folder = None

    async def call(self, method, _timeout=60, **p):
        if method == "watch.start":
            self.folder = Path(p["dir"])
            self.folder.mkdir(parents=True)
            return {"ok": True}
        if method == "watch.stop":
            return {"dir": str(self.folder), "events": self.events, "seconds": 11}
        if method == "watch.note":
            self.events.append({"kind": "say", "text": p["text"], "t": 99})
            return {"ok": True}
        return await super().call(method, _timeout, **p)


class NarrationTests(unittest.TestCase):
    def test_words_sit_where_they_were_said(self):
        steps = build_steps(DEMO)
        self.assertEqual(steps[2]["said"], ["no, search doesn't find it"])
        text = render_steps(steps)
        self.assertLess(text.index("search doesn't find it"), text.index("Click button “Folders”"))
        self.assertGreater(text.index("search doesn't find it"), text.index("Type “weekly”"))
        self.assertLess(text.index("keep that in mind"), text.index("“Weekly report”"))
        self.assertEqual(steps[-1]["said_after"], ["that's the one"])


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def ctx(self, hands):
        comp = Computer(hands)
        comp.width, comp.height = 1512, 982
        comp.ensure = lambda: asyncio.sleep(0)
        return SimpleNamespace(hands=hands, computer=comp, cfg=Config(home=self.home), ui=UI(), task_id="t1", no_screen=False,
                               subtask=False, strict=False)

    def record(self, events):
        hands = Hands(list(events))
        tool, ctx = TeachTool(self.store), self.ctx(hands)
        asyncio.run(tool.run({"action": "start", "task": "find the weekly report"}, ctx))
        asyncio.run(tool.run({"action": "note", "text": "the report is renamed every Monday"}, ctx))
        out = asyncio.run(tool.run({"action": "stop"}, ctx))
        return tool, ctx, out

    def test_stop_shows_what_the_user_said_and_how_to_shape_the_save(self):
        _, _, out = self.record(list(reversed(DEMO)))
        self.assertTrue(out.ok, out.content)
        self.assertIn("— you said: “no, search doesn't find it”", out.content)
        self.assertIn("— you said: “the report is renamed every Monday”", out.content)
        self.assertIn("tried several ways", out.content)
        self.assertLess(out.content.index("1. Open Notes"), out.content.index("2. Type “weekly”"))

    def test_the_way_that_worked_is_replayed_and_the_rest_is_kept_as_knowledge(self):
        tool, ctx, _ = self.record(DEMO)
        out = asyncio.run(tool.run({
            "action": "save", "name": "Open weekly report", "description": "Open the latest weekly report in Notes",
            "drop": [2], "tried": [{"steps": "2", "what": "Searching for “weekly”", "result": "search doesn't find it"}],
            "lessons": ["The report lives in the Reports folder"],
            "notes": [{"step": 5, "text": "pick the newest if there are two"}, {"step": 2, "text": "typing in search is pointless"}],
        }, ctx))
        self.assertTrue(out.ok, out.content)
        self.assertIn("1 lesson, 1 other way tried, 1 remark from dropped steps", out.content)
        skill = self.store.get("open-weekly-report")
        spec = json.loads((skill.path.parent / "replay.json").read_text())
        self.assertNotIn("Type", " ".join(s.get("kind", "") + str(s.get("text", "")) for s in spec["steps"]))
        last = spec["steps"][-1]
        self.assertEqual(last["notes"][-1], "pick the newest if there are two")
        self.assertIn("that's the one", last["notes"])
        self.assertEqual(spec["knowledge"]["tried"], [{"steps": "2", "what": "Searching for “weekly”", "result": "search doesn't find it"}])
        self.assertEqual(spec["knowledge"]["also_said"], ["(around dropped step 2) typing in search is pointless"])
        self.assertIn("no, search doesn't find it", spec["steps"][1]["notes"])
        self.assertIn("Learned:\n- The report lives in the Reports folder", skill.body)
        self.assertIn("note: it's always in the Reports folder, keep that in mind", skill.body)
        self.assertIn("[recorded", dict(self.store.index())["open-weekly-report"])

        hands = FakeHands(missing={"Weekly report"})
        result = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "open-weekly-report"}, self.ctx(hands)))
        self.assertFalse(result.ok)
        text = result.content if isinstance(result.content, str) else result.content[0]["text"]
        self.assertIn("What the user said or noted in this part of the demo:", text)
        self.assertIn("pick the newest if there are two", text)
        self.assertIn("From the demo:", text)
        self.assertIn("Searching for “weekly” (demo steps 2) → search doesn't find it", text)

    def test_a_demo_without_one_path_is_saved_as_guidance(self):
        tool, ctx, _ = self.record(DEMO)
        out = asyncio.run(tool.run({
            "action": "save", "name": "Find a report", "description": "Find a report someone asks for in Notes", "replay": False,
            "lessons": ["Search misses older reports; browse the folders instead"],
        }, ctx))
        self.assertTrue(out.ok, out.content)
        self.assertIn("as guidance, not a replay", out.content)
        skill = self.store.get("find-a-report")
        self.assertFalse((skill.path.parent / "replay.json").exists())
        self.assertIn("isn't replayed step by step", skill.body)
        self.assertIn("2. Type “weekly” into search field “Search”", skill.body)
        self.assertIn("note: no, search doesn't find it", skill.body)
        self.assertNotIn("[recorded", dict(self.store.index())["find-a-report"])
        edited = asyncio.run(tool.run({"action": "save", "edit": True, "name": "find-a-report", "lessons": ["Reports are renamed on Mondays"],
                                       "drop": [3]}, ctx))
        self.assertTrue(edited.ok, edited.content)
        body = self.store.get("find-a-report").body
        self.assertIn("- Reports are renamed on Mondays", body)
        self.assertNotIn("Click button “Folders”", body)


if __name__ == "__main__":
    unittest.main()
