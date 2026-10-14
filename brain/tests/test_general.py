import asyncio
import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis import terminal
from jarvis.policy import DESTRUCTIVE
from jarvis.procedure import direct_jumps, test_end
from jarvis.replay import Replayer, assess
from jarvis.skills import SkillStore, SkillTool
from jarvis.teach import TeachTool, build_steps, describe, substitute

from test_procedure import CheckedReplayTests, demo_events
from test_teach import CHROME, FakeHands, ReplayTests, click

FINDER = {"name": "Finder", "bundle_id": "com.apple.finder"}
TERM = {"name": "Terminal", "bundle_id": "com.apple.Terminal"}
VIEW = "https://ci/view/apps/"
JOB = "https://ci/view/apps/job/web-app/"


def b64(s):
    return base64.b64encode(s.encode()).decode()


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "Jarvis"
        self.zdot = Path(self.tmp.name) / "zdot"
        self.zdot.mkdir()
        (self.zdot / ".zshrc").write_text("export A=1")
        self.old = os.environ.get("ZDOTDIR")
        os.environ["ZDOTDIR"] = str(self.zdot)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("ZDOTDIR", None)
        else:
            os.environ["ZDOTDIR"] = self.old
        self.tmp.cleanup()

    def test_setup_adds_one_line_and_removes_it(self):
        self.assertFalse(terminal.installed(self.home))
        terminal.install(self.home)
        terminal.install(self.home)
        rc = (self.zdot / ".zshrc").read_text()
        self.assertEqual(rc.count(str(terminal.hook_path(self.home))), 2)
        self.assertTrue(rc.startswith("export A=1\n"))
        self.assertTrue((self.zdot / ".zshrc.jarvis-backup").exists())
        self.assertIn(str(terminal.flag_path(self.home)), terminal.hook_path(self.home).read_text())
        self.assertTrue(terminal.installed(self.home))
        terminal.uninstall(self.home)
        self.assertEqual((self.zdot / ".zshrc").read_text(), "export A=1\n")
        self.assertFalse(terminal.installed(self.home))

    def test_hook_records_commands_only_while_watching(self):
        terminal.install(self.home)
        folder = self.home / "teach" / "rec"
        folder.mkdir(parents=True)
        script = f'source "{terminal.hook_path(self.home)}"; cd /tmp; _jarvis_preexec "echo hi"; _jarvis_precmd' 
        os.system(f"/bin/zsh -fc '{script}'")
        self.assertFalse((folder / "shell.tsv").exists())
        terminal.begin(self.home, folder)
        started = time.time()
        os.system(f"/bin/zsh -fc '{script}'")
        terminal.end(self.home)
        events = terminal.events(folder, started - 1)
        self.assertEqual([(e["command"], e["cwd"], e["exit"]) for e in events], [("echo hi", "/tmp", 0)])

    def test_commands_become_steps_and_noise_is_left_out(self):
        rows = [("cd ~/code/app", 0), ("ls", 0), ("git pull", 0), ("make deploy ENV=dev-2", 0), ("maek", 127), ("ssh dev-2", 0)]
        events = [{"kind": "shell", "t": k, "command": c, "cwd": "/Users/x/code/app", "exit": rc, "app": TERM} for k, (c, rc) in enumerate(rows)]
        steps = build_steps(events)
        self.assertEqual([s["command"] for s in steps], ["git pull", "make deploy ENV=dev-2", "ssh dev-2"])
        self.assertTrue(steps[2].get("interactive"))
        out = substitute(steps[1], {"env": "dev-2"})
        self.assertEqual(out["command"], "make deploy ENV={env}")
        self.assertEqual(describe(steps[0]), "Run `git pull` in /Users/x/code/app")
        self.assertEqual(assess({"steps": [{"kind": "shell", "command": "rm -rf build"}]}).tier, DESTRUCTIVE)

    def test_shell_and_screen_events_merge_in_order(self):
        gui = [{"kind": "click", "t": 1.0}, {"kind": "click", "t": 5.0}]
        shell = [{"kind": "shell", "t": 3.0}, {"kind": "shell", "t": 9.0}]
        self.assertEqual([e["t"] for e in terminal.merge(gui, shell)], [1.0, 3.0, 5.0, 9.0])


class StepCleanupTests(unittest.TestCase):
    def test_a_near_miss_before_the_real_click_is_dropped(self):
        cell = {"role": "AXCell", "text": "core -app -build -deploy", "frame": [500, 580, 300, 30], "page": VIEW}
        steps = build_steps([
            {"kind": "click", "app": CHROME, "target": cell, "url": VIEW},
            click(CHROME, "AXLink", "core -app -build -deploy", url=VIEW, target={"frame": [523, 588, 147, 15], "page": VIEW}),
            click(CHROME, "AXLink", "Build", url=JOB),
        ])
        self.assertEqual([(s.get("target") or {}).get("role") for s in steps if s["kind"] == "click"], ["AXLink", "AXLink"])

    def test_finder_double_clicks_open_the_file(self):
        target = {"role": "AXTextField", "label": "report.xlsx", "file": str(Path.home() / "Documents/report.xlsx"), "window": "Documents"}
        steps = build_steps([{"kind": "click", "app": FINDER, "target": target},
                             {"kind": "click", "app": FINDER, "target": target, "count": 2}])
        self.assertEqual(steps, [{"kind": "open_file", "app": FINDER, "path": "~/Documents/report.xlsx", "id": 1}])

    def test_click_throughs_to_a_fixed_page_become_one_jump(self):
        steps = build_steps([
            {"kind": "app", "app": CHROME},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "ci/view/apps"},
            {"kind": "key", "app": CHROME, "combo": "return"},
            click(CHROME, "AXLink", "apps", url=VIEW),
            click(CHROME, "AXLink", "core -app -build -deploy", url=VIEW),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter", "page": JOB}, "text": "10.0.0.7", "url": JOB},
            click(CHROME, "AXLink", "#2931 9:44 AM", url=JOB, target={"shape": "#0 0:0 am", "nth": 0, "by": "position"}),
            {"kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Rebuild", "page": JOB + "2931/"}, "url": JOB + "2931/"},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "near": "Branch", "page": JOB + "2931/rebuild"}, "text": "main",
             "url": JOB + "2931/rebuild"},
        ])
        out, notes = direct_jumps(steps)
        self.assertEqual([(s["kind"], (s.get("target") or {}).get("label") or s.get("url")) for s in out],
                         [("app", None), ("open_url", JOB), ("type", "Filter"), ("click", "#2931 9:44 AM"), ("click", "Rebuild"),
                          ("type", JOB + "2931/rebuild")])
        self.assertEqual(len(notes), 1)
        self.assertIn("became one jump to https://ci/view/apps/job/web-app/", notes[0])

    def test_jumps_never_skip_what_depends_on_inputs_or_tokens(self):
        steps = build_steps([
            {"kind": "app", "app": CHROME},
            click(CHROME, "AXLink", "x9dev-2", url="https://portal/vms"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "x"}, "text": "a", "url": "https://portal/vm/x9dev-2"},
        ])
        steps = [substitute(s, {"vm": "dev-2"}) for s in steps]
        self.assertEqual(direct_jumps(steps)[1], [])
        steps = build_steps([
            {"kind": "app", "app": CHROME},
            click(CHROME, "AXLink", "Sign in", url="https://a/"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "x"}, "text": "a", "url": "https://a/cb?code=123"},
        ])
        self.assertEqual(direct_jumps(steps)[1], [])

    def test_the_test_stops_before_anything_that_changes_things(self):
        steps = build_steps(demo_events())
        self.assertEqual(test_end(steps)[0], 7)
        chat = [{"kind": "type", "target": {"role": "AXTextArea"}, "text": "hi"}, {"kind": "key", "combo": "return"}]
        self.assertEqual(test_end(chat)[0], 1)
        self.assertEqual(test_end([{"kind": "shell", "command": "git pull"}])[0], 0)
        self.assertEqual(test_end([{"kind": "shell", "command": "git status"}])[0], 1)
        self.assertEqual(test_end([{"kind": "shell", "command": "echo hi > out.txt"}])[0], 0)
        self.assertEqual(test_end([{"kind": "shell", "command": "grep x f 2>/dev/null"}])[0], 1)


class HealingTests(unittest.TestCase):
    ctx = ReplayTests.ctx

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)
        self.store.save("open-job", "Open the job", "1. ...")
        self.folder = self.store.get("open-job").path.parent
        self.wait = Replayer.PAGE_WAIT
        Replayer.PAGE_WAIT = 0.6

    def tearDown(self):
        Replayer.PAGE_WAIT = self.wait
        self.tmp.cleanup()

    def write(self, steps):
        (self.folder / "replay.json").write_text(json.dumps({"version": 3, "params": [], "steps": steps}))

    def run_it(self, hands):
        return asyncio.run(SkillTool(self.store).run({"action": "run", "name": "open-job"}, self.ctx(hands)))

    def test_a_click_whose_page_is_already_open_is_skipped_and_remembered(self):
        self.write([
            {"id": 1, "kind": "open_url", "app": CHROME, "url": VIEW},
            {"id": 2, "kind": "click", "app": CHROME, "target": {"role": "AXCell", "text": "web-app"}, "url": VIEW},
            {"id": 3, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "web-app"}, "url": VIEW,
             "expect": [{"type": "page", "url": "https://ci/view/<*>/job/<*>"}]},
            {"id": 4, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Build"}, "url": JOB}])
        hands = FakeHands()
        base = hands.call

        async def call(method, _timeout=60, **p):
            if method == "input.click":
                hands.url = JOB
            if method == "ax.locate" and p["target"] == {"role": "AXLink", "label": "web-app"}:
                hands.calls.append((method, p))
                from jarvis.hands import HandsError
                raise HandsError("couldn't find the link “web-app”")
            return await base(method, _timeout, **p)
        hands.call = call
        out = self.run_it(hands)
        self.assertTrue(out.ok, out.content)
        self.assertIn("3. Click link “web-app” in Google Chrome — skipped, its result was already on screen; marked optional", out.content)
        saved = json.loads((self.folder / "replay.json").read_text())
        self.assertTrue(saved["steps"][2]["optional"])

    def test_buttons_are_never_skipped(self):
        self.write([
            {"id": 1, "kind": "open_url", "app": CHROME, "url": VIEW},
            {"id": 2, "kind": "click", "app": CHROME, "target": {"role": "AXButton", "label": "Enable"}, "url": VIEW},
            {"id": 3, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Build"}, "url": VIEW}])
        hands = FakeHands(missing={"Enable"})
        hands.url = VIEW
        out = self.run_it(hands)
        self.assertFalse(out.ok)
        self.assertIn("stopped at step 2 of 3", out.content[0]["text"])

    def test_skip_ahead_needs_the_same_page_in_the_demo(self):
        self.write([
            {"id": 1, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Gone"}, "url": VIEW},
            {"id": 2, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Build"}, "url": VIEW}])
        out = self.run_it(FakeHands(missing={"Gone"}))
        self.assertTrue(out.ok, out.content)
        self.write([
            {"id": 1, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Gone"}, "url": VIEW},
            {"id": 2, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Build"}, "url": JOB}])
        self.assertFalse(self.run_it(FakeHands(missing={"Gone"})).ok)


class ShellReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)
        self.store.save("build", "Build it", "1. ...")
        self.folder = self.store.get("build").path.parent

    def tearDown(self):
        self.tmp.cleanup()

    def ctx(self):
        c = ReplayTests.ctx(self, FakeHands())
        c.session = SimpleNamespace(cwd=self.tmp.name, jobs={})
        c.tainted = False
        return c

    def test_commands_run_with_inputs_and_must_succeed(self):
        (self.folder / "replay.json").write_text(json.dumps({"version": 3, "params": [{"name": "env", "example": "dev"}], "steps": [
            {"id": 1, "kind": "shell", "command": "echo deploying {env} > out.txt && cat out.txt", "cwd": self.tmp.name},
            {"id": 2, "kind": "shell", "command": "test -s out.txt", "cwd": self.tmp.name}]}))
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build", "params": {"env": "qa"}}, self.ctx()))
        self.assertTrue(out.ok, out.content)
        self.assertEqual((Path(self.tmp.name) / "out.txt").read_text().strip(), "deploying qa")
        (self.folder / "replay.json").write_text(json.dumps({"version": 3, "params": [], "steps": [
            {"id": 1, "kind": "shell", "command": "echo boom; exit 3", "cwd": self.tmp.name},
            {"id": 2, "kind": "shell", "command": "ssh box", "cwd": self.tmp.name, "interactive": True}]}))
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build"}, self.ctx()))
        self.assertIn("the command failed (exit code 3): boom", out.content[0]["text"])


class TestAndEditTests(CheckedReplayTests):
    def test_a_saved_skill_is_tested_up_to_the_final_step(self):
        hands = self.hands(reads=("10.0.0.7",), pages={"dev-2-vm": "https://portal/vm/dev-2-vm/overview"})
        tool = SkillTool(self.store)
        prep = asyncio.run(tool.prepare({"action": "test", "name": "rebuild-env"}, self.ctx(hands)))
        self.assertIn("stops before step 8", prep.title)
        out = asyncio.run(tool.run({"action": "test", "name": "rebuild-env"}, self.ctx(hands)))
        self.assertTrue(out.ok, out.content)
        self.assertIn("with the demo's values (vm=dev-2): replays cleanly", out.content)
        self.assertIn("✓ before step 8: before: field next to “CLIENT_IP” shows 10.0.0.7", out.content)
        self.assertIn("Stopped before step 8", out.content)
        self.assertNotIn("Rebuild", self.pressed(hands))
        broken = self.hands(pages={})
        out = asyncio.run(tool.run({"action": "test", "name": "rebuild-env"}, self.ctx(broken)))
        self.assertFalse(out.ok)
        self.assertIn("did not replay cleanly", out.content[0]["text"])

    def test_a_saved_skill_can_be_corrected_later_in_words(self):
        spec = json.loads((self.store.get("rebuild-env").path.parent / "replay.json").read_text())
        self.assertEqual([s["src"] for s in spec["steps"]], list(range(1, 9)))
        self.assertTrue((self.store.get("rebuild-env").path.parent / "source" / "recording.json").exists())
        out = asyncio.run(TeachTool(self.store).run({"action": "save", "edit": True, "name": "rebuild-env", "drop": [3],
                                                     "params": [{"name": "vm_name", "value": "dev-2-vm"}]}, self.ctx(FakeHands())))
        self.assertTrue(out.ok, out.content)
        self.assertTrue(out.content.startswith("Updated skill “rebuild-env” with 7 recorded steps"))
        spec = json.loads((self.store.get("rebuild-env").path.parent / "replay.json").read_text())
        self.assertNotIn("Filter", [(s.get("target") or {}).get("label") for s in spec["steps"]])
        self.assertEqual({p["name"] for p in spec["params"]}, {"vm_name"})
        self.assertEqual(spec["steps"][2]["target"]["label"], "{vm_name}")
        again = asyncio.run(TeachTool(self.store).run({"action": "save", "edit": True, "name": "rebuild-env",
                                                       "description": "Rebuild a VM's job"}, self.ctx(FakeHands())))
        self.assertIn("with 7 recorded steps", again.content)
        self.assertEqual(self.store.get("rebuild-env").description, "Rebuild a VM's job")


if __name__ == "__main__":
    unittest.main()
