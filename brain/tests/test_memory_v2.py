import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from jarvis.learner import Learner, build_input, parse
from jarvis.memory import Memory


def seed(mem: Memory, sid: str, text: str, answer: str) -> str:
    tid = f"t{time.time_ns()}"
    mem.task_started(tid, sid, text, None, "test")
    mem.session_touch(sid, text, "test")
    mem.step(tid, 1, "browser", {"action": "open", "url": "https://www.youtube.com"}, "YouTube", True, 1, "auto", 900, "page")
    mem.task_finished(tid, "completed", answer, 1, None, {})
    return tid


class CoreFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.mem = Memory(self.dir)

    def test_add_replace_remove_and_limits(self):
        self.assertEqual(self.mem.change_core("about_you", "add", "Name is Sam"), (True, "added"))
        self.assertEqual(self.mem.change_core("about_you", "add", "name is  Sam")[0], False)
        self.assertEqual(self.mem.change_core("about_you", "add", "api key: " + "sk-" + "abcdefghijklmnopqrstuv")[0], False)
        self.assertTrue(self.mem.change_core("about_you", "replace", "Name is Sam Rivera", old="name is sam")[0])
        self.assertEqual(self.mem.core_entries("about_you"), ["Name is Sam Rivera"])
        self.assertTrue(self.mem.change_core("about_you", "remove", old="Sam Rivera")[0])
        self.assertEqual(self.mem.core_entries("about_you"), [])
        long = "x" * 200
        added = sum(self.mem.change_core("about_you", "add", f"{i} {long}")[0] for i in range(20))
        self.assertLess(self.mem.core_size(self.mem.core_entries("about_you")), 2001)
        self.assertLess(added, 20)
        actions = [e["action"] for e in self.mem.memory_log()]
        self.assertIn("updated", actions)
        self.assertIn("removed", actions)

    def test_user_edit_and_prompt_block(self):
        self.mem.save_core_text("your_mac", "# Your Mac\n\n- Music plays in Chrome on YouTube\n- Work repos live in ~/Documents/Workspace\n")
        self.assertEqual(len(self.mem.core()["your_mac"]), 2)
        from jarvis.prompts import system_blocks
        blocks = system_blocks(self.mem.core())
        self.assertIn("<their_mac>", blocks[-1]["text"])
        self.assertIn("~/Documents/Workspace", blocks[-1]["text"])
        self.assertEqual(self.mem.memory_log()[0]["action"], "edited")
        self.assertEqual(self.mem.editable_text("your_mac"), "- Music plays in Chrome on YouTube\n- Work repos live in ~/Documents/Workspace")
        self.assertIn("<!--", self.mem.core_text("your_mac"))

    def test_migrates_old_facts(self):
        d = Path(tempfile.mkdtemp())
        old = Memory(d)
        for f in d.joinpath("memory").glob("*.md"):
            if f.name != "profile.md":
                f.unlink()
        old.remember("The Jarvis project lives in ~/Documents/Workspace/Jarvis")
        new = Memory(d)
        self.assertIn("The Jarvis project lives in ~/Documents/Workspace/Jarvis", new.core_entries("your_mac"))

    def test_work_notes_and_notes_search(self):
        self.mem.set_work_notes("s1", "Goal: summarize 5 articles. Done: 2. Next: article 3.")
        self.assertIn("article 3", self.mem.work_notes("s1"))
        self.mem.append_note("Sam set up a morning brief routine", "s1")
        found = self.mem.recall("morning brief")
        self.assertTrue(any(r.get("kind") == "note" for r in found))


class LearnerTests(unittest.TestCase):
    def setUp(self):
        self.mem = Memory(Path(tempfile.mkdtemp()))
        self.sent = []

    def make(self, reply: str, enabled: bool = True):
        async def complete(system, prompt):
            self.prompt = prompt
            return reply, {"input": 900, "output": 60, "turns": 1}, 0.0012

        async def notify(method, params):
            self.sent.append((method, params))

        return Learner(self.mem, complete, notify, lambda: enabled, idle_seconds=0.01)

    def test_learns_applies_and_marks(self):
        seed(self.mem, "s1", "<context>\napp: Chrome\n</context>\n\nplay my usual arijit singh mix on youtube", "Playing it.")
        reply = ('```json\n{"changes": [{"file": "about_you", "op": "add", "text": "Likes Arijit Singh mixes on YouTube"},'
                 ' {"file": "your_mac", "op": "add", "text": "password: hunter2"}], "note": "Played music on YouTube."}\n```')
        learner = self.make(reply)
        res = asyncio.run(learner.learn("s1"))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(self.mem.core_entries("about_you"), ["Likes Arijit Singh mixes on YouTube"])
        self.assertEqual(self.mem.core_entries("your_mac"), [])
        self.assertNotIn("<context>", self.prompt)
        self.assertIn("browser", self.prompt)
        self.assertEqual(self.sent[0][0], "memory.learned")
        self.assertEqual(len(self.sent[0][1]["items"]), 1)
        self.assertEqual(asyncio.run(learner.learn("s1"))["status"], "nothing new")
        run = [e for e in self.mem.memory_log() if e["action"] == "run"][0]
        self.assertEqual(run["detail"]["cost"], 0.0012)
        notes = list(self.mem.notes_dir.glob("*.md"))
        self.assertTrue(notes and "Played music" in notes[0].read_text())

    def test_schedule_skips_routines_and_disabled(self):
        learner = self.make('{"changes": []}')
        learner.schedule("routine-abc-123")
        self.assertEqual(learner.pending, {})
        off = self.make('{"changes": []}', enabled=False)
        off.schedule("s2")
        self.assertEqual(off.pending, {})

    def test_schedule_runs_after_idle(self):
        seed(self.mem, "s3", "I work at Acme as an engineer", "Noted.")
        learner = self.make('{"changes": [{"file": "about_you", "op": "add", "text": "Works at Acme as an engineer"}], "note": ""}')

        async def go():
            learner.schedule("s3")
            await asyncio.sleep(0.2)
        asyncio.run(go())
        self.assertIn("Works at Acme as an engineer", self.mem.core_entries("about_you"))
        self.assertEqual(self.mem.sessions_to_learn(), [])

    def test_parse_tolerates_wrapping(self):
        self.assertEqual(parse('Sure!\n```json\n{"changes": [], "note": "x"}\n```'), {"changes": [], "note": "x"})
        self.assertEqual(parse("no json here"), {})

    def test_input_shows_file_usage(self):
        self.mem.change_core("your_mac", "add", "Uses Chrome for YouTube")
        tid = seed(self.mem, "s4", "hi", "hello")
        turns, _ = self.mem.unlearned_turns("s4")
        text = build_input(self.mem, turns)
        self.assertIn("your_mac (Your Mac)", text)
        self.assertIn("/2500 characters used", text)
        self.assertIn("- Uses Chrome for YouTube", text)


if __name__ == "__main__":
    unittest.main()
