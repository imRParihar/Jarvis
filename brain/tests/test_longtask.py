import asyncio
import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis.config import Config
from jarvis.learner import Learner
from jarvis.longtask import PlanTool, SubtaskTool, plan_open, render_plan
from jarvis.memory import Memory
from jarvis.policy import DESTRUCTIVE
from jarvis.routines import RoutineStore, RoutineTool
from jarvis.skills import SkillStore
from jarvis.tools.computer import SIG_H, SIG_W, Computer, _regions, describe_change
from jarvis.tools.history_tool import HistoryTool


class UI:
    def __init__(self):
        self.events = []

    async def emit(self, type, **data):
        self.events.append((type, data))

    async def approve(self, *a, **k):
        return "approve"

    async def ask(self, q):
        return ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.mem = Memory(self.home)

    def tearDown(self):
        self.mem.db.close()
        self.tmp.cleanup()

    def ctx(self, sid="s1", task="t1", **extra):
        return SimpleNamespace(memory=self.mem, session=SimpleNamespace(id=sid), ui=UI(), task_id=task, subtask=False,
                               cfg=Config(home=self.home), strict=False, **extra)


class PlanTests(Base):
    def test_plan_lifecycle(self):
        tool, ctx = PlanTool(), self.ctx()
        out = asyncio.run(tool.run({"action": "set", "steps": ["Find the VM", "Open the job", "Start the build"]}, ctx))
        self.assertIn("Plan (0/3 done)", out.content)
        asyncio.run(tool.run({"action": "update", "step": 1, "status": "done", "note": "found it"}, ctx))
        asyncio.run(tool.run({"action": "update", "step": 2, "status": "doing"}, ctx))
        out = asyncio.run(tool.run({"action": "add", "text": "Check the result"}, ctx))
        self.assertIn("✓ 1. Find the VM — found it", out.content)
        self.assertIn("▸ 2. Open the job", out.content)
        self.assertIn("○ 4. Check the result", out.content)
        self.assertEqual(len(self.mem.plan("s1")), 4)
        self.assertTrue(plan_open(self.mem.plan("s1")))
        self.assertEqual(ctx.ui.events[-1][0], "plan")
        bad = asyncio.run(tool.run({"action": "update", "step": 9, "status": "done"}, ctx))
        self.assertFalse(bad.ok)
        self.assertFalse(plan_open([{"text": "a", "status": "done"}, {"text": "b", "status": "skipped"}]))
        self.assertEqual(render_plan([]), "No plan yet.")


class FakeAgent:
    def __init__(self):
        self.subtasks = {}
        self.cancelled = []

    async def run_task(self, task_id, session_id, text, context, ui):
        await ui.emit("step.start", title="Read a page")
        await asyncio.sleep(0.05 if "slow" not in text else 5)
        return {"status": "completed", "answer": f"result for {text}", "files": [f"/tmp/{task_id}.md"]}

    def cancel(self, task_id, reason=""):
        self.cancelled.append(task_id)


class SubtaskTests(Base):
    def test_helpers_run_in_parallel_and_report(self):
        agent = FakeAgent()
        tool = SubtaskTool(agent)
        ctx = self.ctx(task="parent")

        async def flow():
            a = await tool.run({"action": "start", "instruction": "summarize source A", "title": "Source A"}, ctx)
            b = await tool.run({"action": "start", "instruction": "summarize source B", "title": "Source B"}, ctx)
            st = await tool.run({"action": "status"}, ctx)
            w = await tool.run({"action": "wait"}, ctx)
            return a, b, st, w
        a, b, st, w = asyncio.run(flow())
        self.assertIn("parent-h1", a.content)
        self.assertIn("parent-h2", b.content)
        self.assertIn("result for summarize source A", w.content)
        self.assertIn("Files: /tmp/parent-h2.md", w.content)
        self.assertTrue(w.external)
        self.assertTrue(any("Source A: Read a page" in str(e) for e in ctx.ui.events))

    def test_limits(self):
        agent = FakeAgent()
        tool = SubtaskTool(agent)
        ctx = self.ctx(task="p2")

        async def flow():
            outs = [await tool.run({"action": "start", "instruction": f"slow job {i}"}, ctx) for i in range(4)]
            for r in agent.subtasks["p2"].values():
                r["task"].cancel()
            return outs
        outs = asyncio.run(flow())
        self.assertTrue(all(o.ok for o in outs[:3]))
        self.assertFalse(outs[3].ok)
        helper = self.ctx(task="h")
        helper.subtask = True
        self.assertFalse(asyncio.run(tool.run({"action": "start", "instruction": "x"}, helper)).ok)


class InterruptedTests(Base):
    def test_running_tasks_become_interrupted(self):
        self.mem.task_started("t1", "s1", "deploy the build", None, "m")
        self.mem.task_started("t2", "s2", "done one", None, "m")
        self.mem.task_finished("t2", "completed", "ok", 1, None, {})
        found = self.mem.interrupted_tasks()
        self.assertEqual([t["task_id"] for t in found], ["t1"])
        status = self.mem.db.execute("select status from tasks where id='t1'").fetchone()[0]
        self.assertEqual(status, "interrupted")
        self.assertEqual(self.mem.interrupted_tasks(), [])


class HistoryTests(Base):
    def test_search_and_open_by_what_was_done(self):
        self.mem.session_touch("old", "export the sales report", "api")
        self.mem.task_started("t1", "old", "export the sales report", None, "m")
        self.mem.step("t1", 1, "browser", {"action": "open", "url": "https://reports.acme.example/sales"}, "Sales dashboard", True, 1, "auto", 10)
        self.mem.step("t1", 2, "shell", {"command": "mv ~/Downloads/sales.csv ~/Reports/"}, "exit 0", True, 2, "approve", 10)
        self.mem.task_finished("t1", "completed", "Saved the report to ~/Reports/sales.csv", 2, None, {})
        hits = self.mem.search_history("reports.acme.example")
        self.assertEqual(hits[0]["task_id"], "t1")
        tool = HistoryTool()
        out = asyncio.run(tool.run({"action": "search", "query": "sales report"}, self.ctx(sid="now")))
        self.assertIn("task t1", out.content)
        opened = asyncio.run(tool.run({"action": "open", "id": "t1"}, self.ctx(sid="now")))
        self.assertIn("mv ~/Downloads/sales.csv", opened.content)
        self.assertIn("Saved the report", opened.content)
        self.assertFalse(asyncio.run(tool.run({"action": "open", "id": "nope"}, self.ctx())).ok)


class SkillLearningTests(Base):
    def turns(self, steps, skill_used=None):
        rows = [{"tool": "browser", "input": "{}", "ok": True} for _ in range(steps)]
        if skill_used:
            rows.insert(0, {"tool": "skill", "input": json.dumps({"action": "read", "name": skill_used}), "ok": True})
        return [{"text": "do the thing", "steps": rows, "answer": "done", "status": "completed", "when": "10:00"}]

    def learner(self):
        async def notify(*a):
            pass
        return Learner(self.mem, None, notify, lambda: True, skills=SkillStore(self.home))

    def test_creates_only_for_real_procedures(self):
        lr = self.learner()
        op = {"op": "create", "name": "export-report", "description": "Export a report", "instructions": "1. Open the reports page\n2. Export CSV\n3. Move it"}
        self.assertEqual(lr._apply_skills([op], self.turns(2), "s1", "x"), [])
        done = lr._apply_skills([op], self.turns(5), "s1", "x")
        self.assertEqual(done[0]["op"], "skill_create")
        self.assertIsNotNone(SkillStore(self.home).get("export-report"))

    def test_updates_only_used_skills_and_rejects_secrets(self):
        store = SkillStore(self.home)
        store.save("export-report", "Export a report", "1. Open the page\n2. Export")
        lr = self.learner()
        upd = {"op": "update", "name": "export-report", "instructions": "1. Open the page\n2. Wait for it to load\n3. Export CSV"}
        self.assertEqual(lr._apply_skills([upd], self.turns(5), "s1", "x"), [])
        self.assertEqual(lr._apply_skills([upd], self.turns(5, skill_used="export-report"), "s1", "x")[0]["op"], "skill_update")
        self.assertIn("Wait for it to load", store.get("export-report").body)
        secret = {"op": "create", "name": "login", "description": "Log in", "instructions": "1. Type password: hunter2hunter2 into the box\n2. Submit"}
        self.assertEqual(lr._apply_skills([secret], self.turns(6), "s1", "x"), [])

    def test_recorded_skills_get_cases_not_rivals(self):
        store = SkillStore(self.home)
        rec = store.save("Rebuild web-app deploy on CI server for a cloud VM", "Rebuild for a VM", "Stages: ...")
        self.assertEqual(rec.name, "rebuild-web-app-deploy-on-ci-server-for-a-cloud")
        (rec.path.parent / "replay.json").write_text(json.dumps({"version": 3, "params": [], "steps": [], "variations": []}))
        lr = self.learner()
        turns = self.turns(6)
        turns[0]["steps"].insert(0, {"tool": "skill", "input": json.dumps({"action": "run", "name": rec.name}), "ok": False})
        rival = {"op": "create", "name": "redeploy-dev-vm-from-branch", "description": "Redeploy a dev VM",
                 "instructions": "1. Find the IP in the cloud console\n2. Open the CI server\n3. Rebuild the build for that IP"}
        rewrite = {"op": "update", "name": rec.name, "instructions": "1. If the skill run fails, do it all in the browser\n2. Rebuild"}
        learn = {"op": "learn", "name": rec.name, "when": "The newest build in the list is for another IP",
                 "do": "filter the build list by the IP again and open the newest matching build's Rebuild page"}
        done = lr._apply_skills([rival, rewrite], turns, "s1", "x")
        self.assertEqual(done, [])
        self.assertIsNone(store.get("redeploy-dev-vm-from-branch"))
        self.assertEqual(store.get(rec.name).body.strip(), "Stages: ...")
        done = lr._apply_skills([learn], turns, "s1", "x")
        self.assertEqual(done[0]["op"], "skill_learn")
        spec = json.loads((rec.path.parent / "replay.json").read_text())
        self.assertEqual(spec["variations"][0]["when"], "the newest build in the list is for another IP")
        self.assertIn("Variations learned:", store.get(rec.name).body)

    def test_no_new_skill_beside_a_similar_one(self):
        store = SkillStore(self.home)
        store.save("rebuild-web-app-deploy-on-ci-server-for-a-cloud-vm", "Rebuild", "1. a\n2. b\n3. c")
        lr = self.learner()
        twin = {"op": "create", "name": "rebuild-web-app-deploy-on-ci-server-for-a-cloud", "description": "Rebuild",
                "instructions": "1. Find the IP\n2. Open the CI server\n3. Rebuild it"}
        self.assertEqual(lr._apply_skills([twin], self.turns(6), "s1", "x"), [])


class RoutineKindsTests(Base):
    def test_command_and_check_fields(self):
        store = RoutineStore(self.home)
        r = store.upsert({"name": "Disk", "instruction": "", "mode": "command", "command": "df -h", "notify": "always",
                          "schedule": {"kind": "interval", "every_minutes": 30}})
        self.assertIsNotNone(r.next_run)
        self.assertEqual(r.when_text(), "Every 30 min")
        self.assertEqual(RoutineStore(self.home).items[r.id].mode, "command")
        w = store.upsert({"name": "Watch", "instruction": "act on what changed", "check": "ls ~/x",
                          "schedule": {"kind": "interval", "every_minutes": 10}})
        w.last_check = "0\na.txt"
        store.upsert({"id": w.id, "check": "ls ~/x"})
        self.assertEqual(w.last_check, "0\na.txt")
        store.upsert({"id": w.id, "check": "ls ~/y"})
        self.assertEqual(w.last_check, "")
        self.assertNotIn("trigger", w.public())

    def test_creating_routines_checks_their_commands(self):
        tool = RoutineTool(RoutineStore(self.home))
        ctx = self.ctx()
        sudo = asyncio.run(tool.prepare({"action": "create", "name": "x", "mode": "command", "command": "sudo rm -rf /tmp/x",
                                         "schedule": {"kind": "daily"}}, ctx))
        self.assertTrue(sudo.assessment.forbidden)
        ok = asyncio.run(tool.prepare({"action": "create", "name": "x", "mode": "command", "command": "df -h",
                                       "schedule": {"kind": "daily"}}, ctx))
        self.assertEqual(ok.assessment.tier, DESTRUCTIVE)
        self.assertIn("df -h", ok.detail)


class ClickCheckTests(unittest.TestCase):
    def comp(self):
        c = Computer(SimpleNamespace())
        c.width, c.height = 1512, 982
        return c

    def test_change_detection(self):
        comp = self.comp()
        same = bytes([100]) * (SIG_W * SIG_H)
        changed = bytearray(same)
        for y in range(55, 65):
            for x in range(90, 102):
                changed[y * SIG_W + x] = 220
        ch = comp.change(same, bytes(changed), [756, 491])
        self.assertGreater(ch.local, 0.1)
        self.assertIn("the screen changed at", describe_change(ch))
        self.assertIn("nothing visible on the screen changed", describe_change(comp.change(same, same, [756, 491])))
        elsewhere = bytearray(same)
        for i in range(0, 600):
            elsewhere[i] = 230
        self.assertIn("nothing changed at the spot you clicked", describe_change(comp.change(same, bytes(elsewhere), [756, 491])))
        small = bytearray(same)
        for i in (5000, 5001, 5193, 5194, 5390):
            small[i] = 125
        self.assertEqual(comp.change(same, bytes(small)).changed, 5)
        self.assertEqual(describe_change(comp.change(same, bytes(small)), "the element you pressed"), "the screen changed.")

    def test_moving_content_is_ignored(self):
        comp = self.comp()
        before = bytes([100]) * (SIG_W * SIG_H)
        live = [False] * (SIG_W * SIG_H)
        video = bytearray(before)
        for y in range(20, 80):
            for x in range(100, 180):
                live[y * SIG_W + x] = True
                video[y * SIG_W + x] = 200
        ignored = comp.change(before, bytes(video), live=live)
        self.assertEqual(ignored.changed, 0)
        text = describe_change(ignored, "the element you pressed", "click it with the mouse")
        self.assertIn("apart from content that was already moving", text)
        self.assertIn("click it with the mouse", text)
        pressed = bytearray(video)
        for y in range(85, 92):
            for x in range(104, 114):
                pressed[y * SIG_W + x] = 30
        self.assertEqual(describe_change(comp.change(before, bytes(pressed), live=live), "the element you pressed"), "the screen changed.")
        inside = comp.change(before, bytes(video), [1100, 400], live)
        self.assertTrue(inside.target_moving)
        self.assertIn("already moving", describe_change(inside))

    def test_scattered_motion_masks_the_whole_area(self):
        mask = [False] * (SIG_W * SIG_H)
        for x, y in [(60, 30), (72, 36), (84, 42), (66, 50), (80, 58)]:
            mask[y * SIG_W + x] = True
        area = _regions(mask)
        self.assertTrue(area[45 * SIG_W + 74])
        self.assertTrue(area[33 * SIG_W + 83])
        self.assertFalse(area[90 * SIG_W + 74])
        self.assertFalse(area[45 * SIG_W + 150])

    def test_click_reports_the_effect(self):
        frames = [bytes([90]) * (SIG_W * SIG_H)] * 3

        class Hands:
            async def call(self, method, _timeout=60, **p):
                if method == "screen.signature":
                    return {"data": base64.b64encode(frames.pop(0)).decode()}
                if method == "screen.info":
                    return {"width": 1512, "height": 982, "scale": 2}
                return {}
        comp = Computer(Hands())
        comp.width, comp.height = 1512, 982
        comp.ensure = lambda: asyncio.sleep(0)
        out = asyncio.run(comp.execute("left_click", {"coordinate": [100, 100]}))
        self.assertIn("nothing visible on the screen changed", out)


if __name__ == "__main__":
    unittest.main()
