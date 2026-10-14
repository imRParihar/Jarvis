import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.routines import RoutineStore, describe, next_run
from jarvis.skills import SkillStore, parse


def at(s):
    return datetime.fromisoformat(s).astimezone()


class ScheduleTests(unittest.TestCase):
    def test_daily_weekdays(self):
        sched = {"kind": "daily", "time": "09:00", "days": "weekdays"}
        fri_evening = at("2026-09-25T18:00")
        self.assertEqual(next_run(sched, fri_evening), at("2026-09-28T09:00"))
        self.assertEqual(next_run(sched, at("2026-09-28T08:59")), at("2026-09-28T09:00"))
        self.assertEqual(next_run(sched, at("2026-09-28T09:00")), at("2026-09-29T09:00"))
        self.assertEqual(describe(sched), "Weekdays at 09:00")

    def test_interval_with_window(self):
        sched = {"kind": "interval", "every_minutes": 30, "between": ["09:00", "18:00"], "days": ["mon", "tue", "wed", "thu", "fri"]}
        self.assertEqual(next_run(sched, at("2026-09-28T10:00")), at("2026-09-28T10:30"))
        self.assertEqual(next_run(sched, at("2026-09-28T17:50")), at("2026-09-29T09:00"))
        self.assertEqual(next_run(sched, at("2026-09-28T06:00")), at("2026-09-28T09:00"))
        self.assertEqual(next_run(sched, at("2026-09-26T12:00")), at("2026-09-28T09:00"))
        self.assertEqual(next_run({"kind": "interval", "every_minutes": 1}, at("2026-09-28T10:00")), at("2026-09-28T10:05"))

    def test_once(self):
        sched = {"kind": "once", "at": "2026-09-27T15:00"}
        self.assertEqual(next_run(sched, at("2026-09-27T10:00")), at("2026-09-27T15:00"))
        self.assertIsNone(next_run(sched, at("2026-09-27T16:00")))


class StoreTests(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            st = RoutineStore(Path(d))
            r = st.upsert({"name": "Morning brief", "instruction": "Summarize my day", "schedule": {"kind": "daily", "time": "09:00"}})
            self.assertIsNotNone(r.next_run)
            self.assertIs(st.find("morning brief"), r)
            self.assertIs(st.find("brief"), r)
            r.next_run = (datetime.now().astimezone() - timedelta(minutes=1)).isoformat()
            self.assertEqual(st.due(), [r])
            st.started(r)
            self.assertEqual(st.due(), [])
            self.assertIn(r.id, st.running)
            st.finished(r, "completed", "done")
            self.assertEqual((r.runs, r.last_status), (1, "completed"))
            st.set_enabled(r.id, False)
            self.assertIsNone(r.next_run)
            reloaded = RoutineStore(Path(d))
            self.assertEqual(reloaded.find(r.id).last_answer, "done")
            self.assertTrue(st.delete("Morning brief"))

    def test_once_disables_after_run(self):
        with tempfile.TemporaryDirectory() as d:
            st = RoutineStore(Path(d))
            soon = (datetime.now().astimezone() + timedelta(minutes=5)).isoformat(timespec="minutes")
            r = st.upsert({"name": "Remind", "instruction": "x", "schedule": {"kind": "once", "at": soon}})
            st.started(r)
            self.assertTrue(r.enabled)
            st.finished(r, "completed", "")
            r.schedule["at"] = (datetime.now().astimezone() - timedelta(seconds=30)).isoformat()
            st.started(r)
            self.assertFalse(r.enabled)

    def test_missed_runs_skip_after_catch_up_window(self):
        with tempfile.TemporaryDirectory() as d:
            old = (datetime.now().astimezone() - timedelta(days=2)).isoformat()
            recent = (datetime.now().astimezone() - timedelta(hours=1)).isoformat()
            (Path(d) / "routines.json").write_text(json.dumps({"routines": [
                {"id": "a", "name": "old", "instruction": "x", "schedule": {"kind": "daily", "time": "09:00"}, "next_run": old},
                {"id": "b", "name": "recent", "instruction": "x", "schedule": {"kind": "daily", "time": "09:00"}, "next_run": recent},
            ]}))
            st = RoutineStore(Path(d))
            self.assertEqual([r.id for r in st.due()], ["b"])


class SkillTests(unittest.TestCase):
    def test_save_read_update_delete(self):
        with tempfile.TemporaryDirectory() as d:
            st = SkillStore(Path(d))
            s = st.save("Standup Report", "Daily standup from Jira. Use when asked for a standup.", "1. Open Jira\n2. Summarize")
            self.assertEqual(s.name, "standup-report")
            self.assertTrue((Path(d) / "skills/standup-report/SKILL.md").exists())
            got = st.get("standup report")
            self.assertEqual(got.description, "Daily standup from Jira. Use when asked for a standup.")
            st.record_use(got)
            self.assertEqual(st.get("standup-report").uses, 1)
            st.save("standup-report", "Updated", "new body")
            again = st.get("standup-report")
            self.assertEqual((again.description, again.uses, again.body.strip()), ("Updated", 1, "new body"))
            self.assertTrue((Path(d) / "skills/standup-report/SKILL.md.bak").exists())
            self.assertEqual(st.index(), [("standup-report", "Updated")])
            self.assertTrue(st.delete("standup-report"))
            self.assertEqual(st.all(), [])

    def test_reads_claude_style_skill_folders(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "skills/pdf-summary/SKILL.md"
            f.parent.mkdir(parents=True)
            f.write_text("---\nname: pdf-summary\ndescription: Summarize PDFs\n---\n\n# Steps\n1. read")
            meta, body = parse(f.read_text())
            self.assertEqual(meta["name"], "pdf-summary")
            self.assertEqual(SkillStore(Path(d)).get("pdf-summary").body.strip(), "# Steps\n1. read")


if __name__ == "__main__":
    unittest.main()


class WatcherMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RoutineStore(Path(self.tmp.name))
        self.r = self.store.upsert({"name": "Mail watch", "instruction": "check unread mail from acme.com", "quiet": True,
                                    "schedule": {"kind": "interval", "every_minutes": 15}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_new_keeps_the_baseline(self):
        self.store.finished(self.r, "completed", "2 unread from acme.com: Invoice, Kickoff")
        self.store.finished(self.r, "completed", "NOTHING_NEW")
        self.store.finished(self.r, "completed", "NOTHING_NEW")
        self.assertEqual(self.r.last_answer, "NOTHING_NEW")
        self.assertEqual(self.r.last_result, "2 unread from acme.com: Invoice, Kickoff")
        self.store.finished(self.r, "failed", "timed out")
        self.assertEqual(self.r.last_result, "2 unread from acme.com: Invoice, Kickoff")

    def test_new_instruction_resets_baseline(self):
        self.store.finished(self.r, "completed", "2 unread from acme.com")
        self.store.upsert({"id": self.r.id, "name": "Mail watch"})
        self.assertTrue(self.r.last_result)
        self.store.upsert({"id": self.r.id, "instruction": "check unread mail from globex.com"})
        self.assertEqual(self.r.last_result, "")

    def test_old_files_migrate(self):
        path = Path(self.tmp.name) / "routines.json"
        data = json.loads(path.read_text())
        data["routines"][0].update({"last_status": "completed", "last_answer": "1 unread from acme.com"})
        data["routines"][0].pop("last_result", None)
        path.write_text(json.dumps(data))
        again = RoutineStore(Path(self.tmp.name))
        self.assertEqual(again.items[self.r.id].last_result, "1 unread from acme.com")


class RoutineRunsTests(unittest.TestCase):
    def setUp(self):
        from jarvis.memory import Memory
        self.tmp = tempfile.TemporaryDirectory()
        self.mem = Memory(Path(self.tmp.name))

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def test_runs_listed_and_quiet_runs_hidden_from_history(self):
        for tid, answer in (("a1", "2 unread from acme.com"), ("a2", "NOTHING_NEW")):
            self.mem.session_touch(f"routine-abcd1234-{tid}", "check mail", "api")
            self.mem.task_started(tid, f"routine-abcd1234-{tid}", "check mail", None, "m")
            self.mem.task_finished(tid, "completed", answer, 1, 0.01, {})
        self.mem.session_touch("chat-1", "hello", "api")
        self.mem.task_started("u1", "chat-1", "hello", None, "m")
        self.mem.task_finished("u1", "completed", "hi", 0, None, {})
        runs = self.mem.routine_runs("abcd1234")
        self.assertEqual([r["answer"] for r in runs], ["NOTHING_NEW", "2 unread from acme.com"])
        self.assertEqual(runs[0]["cost"], 0.01)
        ids = {s["id"] for s in self.mem.sessions_list()}
        self.assertIn("routine-abcd1234-a1", ids)
        self.assertIn("chat-1", ids)
        self.assertNotIn("routine-abcd1234-a2", ids)
        self.assertEqual({s["id"] for s in self.mem.sessions_list("hello")}, {"chat-1"})


class NewOutlookNoteTests(unittest.TestCase):
    def test_empty_outlook_result_is_flagged(self):
        import asyncio
        from types import SimpleNamespace
        from jarvis.tools import mac

        class Hands:
            async def call(self, method, _timeout=60, **p):
                return {"status": 0, "stdout": "", "stderr": ""}

        tool = mac.AppleScriptTool()
        ctx = SimpleNamespace(hands=Hands())
        src = 'tell application "Microsoft Outlook" to get messages of inbox'
        old = mac.new_outlook
        try:
            mac.new_outlook = lambda: True
            out = asyncio.run(tool.run({"source": src}, ctx))
            self.assertIn("New Outlook", str(out.content))
            self.assertIn("outlook.office.com", str(out.content))
            mac.new_outlook = lambda: False
            out = asyncio.run(tool.run({"source": src}, ctx))
            self.assertNotIn("New Outlook", str(out.content))
            out = asyncio.run(tool.run({"source": 'tell application "Finder" to get name of startup disk'}, ctx))
            self.assertNotIn("New Outlook", str(out.content))
        finally:
            mac.new_outlook = old
