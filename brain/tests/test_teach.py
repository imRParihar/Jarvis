import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jarvis.config import Config
from jarvis.hands import HandsError
from jarvis.policy import DESTRUCTIVE, REVERSIBLE
from jarvis.replay import assess, fill, needed
from jarvis.teach import produced
from jarvis.skills import SkillStore, SkillTool
from jarvis.teach import TeachTool, build_steps, describe, substitute
from jarvis.tools.computer import SIG_H, SIG_W, Computer

CHROME = {"name": "Google Chrome", "bundle_id": "com.google.Chrome"}
NOTES = {"name": "Notes", "bundle_id": "com.apple.Notes"}


def click(app, role, label, **extra):
    return {"kind": "click", "app": app, "target": {"role": role, "label": label, **extra.pop("target", {})}, **extra}


class BuildStepsTests(unittest.TestCase):
    def test_browser_flow_becomes_url_and_controls(self):
        events = [
            {"kind": "app", "app": NOTES},
            {"kind": "app", "app": CHROME},
            click(CHROME, "AXTextField", "Address and search bar"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "ci.local/job/deploy"},
            {"kind": "key", "app": CHROME, "combo": "return"},
            click(CHROME, "AXLink", "Build with Parameters", url="https://ci.local/job/deploy/"),
            click(CHROME, "AXTextField", "BRANCH"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "BRANCH"}, "text": "release/2.4"},
            click(CHROME, "AXButton", "Build"),
            {"kind": "app", "app": NOTES},
        ]
        steps = build_steps(events)
        self.assertEqual([s["kind"] for s in steps], ["app", "open_url", "click", "type", "click"])
        self.assertEqual(steps[1]["url"], "https://ci.local/job/deploy/")
        self.assertEqual(describe(steps[3]), "Type “release/2.4” into field “BRANCH”")
        self.assertEqual([s["id"] for s in steps], [1, 2, 3, 4, 5])

    def test_menus_double_clicks_and_return(self):
        item = {"role": "AXMenuItem", "label": "Export as PDF…", "path": ["AXMenuBarItem:File", "AXMenu"]}
        events = [
            click(NOTES, "AXMenuBarItem", "File"),
            {"kind": "click", "app": NOTES, "target": item},
            click(NOTES, "AXCell", "", target={"text": "Groceries"}),
            {"kind": "click", "app": NOTES, "target": {"role": "AXCell", "label": "", "text": "Groceries"}, "count": 2},
            {"kind": "type", "app": NOTES, "target": {"role": "AXTextArea", "id": "body"}, "text": "milk\n"},
            {"kind": "key", "app": NOTES, "combo": "return"},
        ]
        steps = build_steps(events)
        self.assertEqual(steps[1], {"kind": "menu", "app": NOTES, "path": ["File", "Export as PDF…"], "shot": None, "id": 2})
        self.assertEqual(steps[2]["count"], 2)
        self.assertEqual(describe(steps[2]), "Double-click item “Groceries” in Notes")
        self.assertEqual(steps[3]["text"], "milk")
        self.assertEqual(steps[4]["combo"], "return")

    def test_parameters_replace_values_everywhere(self):
        step = {"kind": "click", "app": CHROME, "url": "https://x/INC-42", "target": {"role": "AXLink", "label": "INC-42 crash", "id": "INC-42"}}
        out = substitute(step, {"ticket": "INC-42"})
        self.assertEqual(out["url"], "https://x/{ticket}")
        self.assertEqual(out["target"]["label"], "{ticket} crash")
        self.assertEqual(out["target"]["id"], "{ticket}")
        self.assertEqual(needed({"steps": [out]}), ["ticket"])
        self.assertEqual(fill(out, {"ticket": "INC-7"})["target"]["label"], "INC-7 crash")


class CopyAndLabelTests(unittest.TestCase):
    def test_copied_value_becomes_a_read_step_used_later(self):
        ip = {"role": "AXStaticText", "text": "10.0.10.49", "near": "Private IP address", "path": ["AXGroup:Properties"]}
        events = [
            {"kind": "app", "app": CHROME},
            click(CHROME, "AXLink", "x9dev-demo", url="https://cloud.example.com/x"),
            {"kind": "click", "app": CHROME, "target": ip}, {"kind": "click", "app": CHROME, "target": ip},
            {"kind": "key", "app": CHROME, "combo": "cmd+c"},
            {"kind": "clipboard", "app": CHROME, "text": "10.0.10.49"},
            click(CHROME, "AXButton", "New Tab"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "ci.local"},
            {"kind": "key", "app": CHROME, "combo": "return"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXTextField", "near": "GIT_BRANCH"}, "url": "https://ci.local/b"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXTextField", "near": "CLIENT_IP"}},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "near": "CLIENT_IP"}, "text": "10.0.10.49"},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "near": "GIT_BRANCH"}, "text": "main"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXGroup", "subrole": "AXEmptyGroup"}},
        ]
        steps = build_steps(events)
        self.assertEqual([s["kind"] for s in steps], ["app", "open_url", "click", "read", "open_url", "type", "type"])
        read = steps[3]
        self.assertEqual(read["var"], "private_ip_address")
        self.assertNotIn("text", read["target"])
        self.assertEqual(describe(read), "Read the value next to “Private IP address” (10.0.10.49 in the demo) in Google Chrome into {private_ip_address}")
        self.assertEqual(steps[5]["text"], "{private_ip_address}")
        self.assertEqual(describe(steps[6]), "Type “main” into field next to “GIT_BRANCH”")
        self.assertEqual(produced(steps), ["private_ip_address"])
        self.assertEqual(needed({"steps": steps}), [])
        self.assertEqual(needed({"steps": steps}, start_at=5), ["private_ip_address"])

    def test_page_changes_without_a_click_become_go_to_steps(self):
        home, compute = "https://cloud.example.com/#home", "https://cloud.example.com/#view/compute"
        events = [
            {"kind": "click", "app": CHROME, "target": {"role": "AXGroup", "page": home}},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter", "page": compute}, "text": "dev-2"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "x9dev-2", "page": compute}},
            {"kind": "click", "app": CHROME, "target": {"role": "AXStaticText", "text": "10.0.0.5", "near": "Private IP address", "page": "https://cloud.example.com/#vm"}},
            {"kind": "clipboard", "app": CHROME, "text": "10.0.0.5"},
            {"kind": "key", "app": CHROME, "combo": "cmd+c"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Rebuild", "page": "https://ci/job"}},
        ]
        steps = build_steps(events)
        kinds = [(s["kind"], s.get("url", "")) for s in steps]
        self.assertEqual(kinds[:4], [("app", ""), ("open_url", compute), ("type", compute), ("click", compute)])
        self.assertEqual([s["kind"] for s in steps[4:]], ["read", "open_url", "click"])
        self.assertEqual(steps[5]["url"], "https://ci/job")

    def test_list_positions_are_kept_only_for_fixed_labels(self):
        build = {"role": "AXLink", "label": "#2903 9:17 AM", "shape": "#0 0:0 am", "nth": 0}
        step = substitute({"kind": "click", "app": CHROME, "target": build}, {"build": "2903"})
        self.assertEqual(step["target"]["shape"], "#0 0:0 am")
        self.assertEqual(step["target"]["label"], "#{build} 9:17 AM")

    def test_copy_uses_the_element_that_shows_the_copied_text(self):
        row = {"role": "AXGroup", "text": "Private IP address", "near": "Public IP address (IPv6)", "page": "https://portal/vm"}
        source = {"role": "AXStaticText", "text": "10.0.10.15", "near": "Private IP address", "page": "https://portal/vm"}
        events = [
            {"kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "x9dev-10", "page": "https://portal/list"}},
            {"kind": "click", "app": CHROME, "target": row},
            {"kind": "click", "app": CHROME, "target": row, "count": 3},
            {"kind": "key", "app": CHROME, "combo": "cmd+c"},
            {"kind": "clipboard", "app": CHROME, "text": "10.0.10.15", "source": source},
            {"kind": "click", "app": CHROME, "target": {"role": "AXButton", "label": "Copy to clipboard", "page": "https://portal/vm"}},
            {"kind": "clipboard", "app": CHROME, "text": "dev-env-rg", "source": {"role": "AXLink", "label": "dev-env-rg", "near": "Resource group"}},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter", "page": "https://ci/job"}, "text": "10.0.10.15"},
        ]
        steps = build_steps(events)
        self.assertEqual([s["kind"] for s in steps], ["app", "open_url", "click", "read", "read", "open_url", "type"])
        self.assertEqual(describe(steps[3]), "Read the value next to “Private IP address” (10.0.10.15 in the demo) in Google Chrome into {private_ip_address}")
        self.assertEqual(steps[4]["var"], "resource_group")
        self.assertNotIn("label", steps[4]["target"])
        self.assertEqual(steps[6]["text"], "{private_ip_address}")

    def test_marked_steps_and_repeated_go_tos(self):
        events = [
            {"kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "Home", "page": "https://a/home"}},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "a/list"},
            {"kind": "key", "app": CHROME, "combo": "return"},
            {"kind": "click", "app": CHROME, "target": {"role": "AXButton", "label": "Rebuild", "page": "https://a/list"}, "marked": True},
        ]
        steps = build_steps(events)
        self.assertEqual([s["kind"] for s in steps], ["app", "open_url", "click", "open_url", "click"])
        self.assertTrue(steps[-1]["marked"])
        self.assertIn("marked in the demo, not pressed then", describe(steps[-1]))
        jumps = build_steps([{"kind": "app", "app": CHROME},
                             {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "x"},
                             {"kind": "key", "app": CHROME, "combo": "return"},
                             {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter", "page": "https://b/list"}, "text": "y"}])
        self.assertEqual([s["kind"] for s in jumps], ["app", "open_url", "type"])

    def test_copy_button_captures_the_clipboard(self):
        events = [
            click(NOTES, "AXButton", "Copy link"),
            {"kind": "clipboard", "app": NOTES, "text": "https://share/abc"},
            {"kind": "type", "app": NOTES, "target": {"role": "AXTextArea", "id": "body"}, "text": "see https://share/abc"},
        ]
        steps = build_steps(events)
        self.assertEqual(steps[1]["capture"], "copied")
        self.assertEqual(steps[2]["text"], "see {copied}")
        self.assertIn("keeping what it copies as {copied}", describe(steps[1]))

    def test_buttons_pressed_twice_stay_twice(self):
        seven = click(NOTES, "AXButton", "7")
        steps = build_steps([seven, dict(seven), click(NOTES, "AXTextField", "Search"), click(NOTES, "AXTextField", "Search")])
        self.assertEqual([describe(s) for s in steps[1:]], ["Click button “7” in Notes", "Click button “7” in Notes"])


class FakeHands:
    def __init__(self, missing=(), deaf=()):
        self.calls = []
        self.missing, self.deaf = set(missing), set(deaf)
        self.frame = bytes([80]) * (SIG_W * SIG_H)
        self.ids = {}
        self.url = ""
        self.pages = {}

    async def call(self, method, _timeout=60, **p):
        self.calls.append((method, p))
        if method == "screen.signature":
            import base64
            return {"data": base64.b64encode(self.frame).decode()}
        if method == "ax.locate":
            label = p["target"].get("label") or p["target"].get("text")
            if label in self.missing:
                raise HandsError(f"couldn't find the button “{label}”")
            i = len(self.ids) + 1
            self.ids[i] = label
            return {"id": i, "frame": [100, 100, 40, 20]}
        if method == "apps.open_url":
            self.url = p["url"]
        if method == "script.run" and "set URL of" in p.get("source", ""):
            self.url = p["source"].rsplit(" to ", 1)[1].strip('"')
        if method == "context.capture":
            return {"app": "Google Chrome", "url": self.url, "page_title": "Page"}
        if method == "ax.act":
            if p.get("op") == "press" and self.ids.get(p["id"]) not in self.deaf:
                self.frame = bytes([(self.frame[0] + 90) % 256]) * (SIG_W * SIG_H)
                self.url = self.pages.get(self.ids.get(p["id"]), self.url)
            return {"ok": True, "via": "ax", **({"value": p["value"]} if "value" in p else {})}
        return {"ok": True}


class UI:
    def __init__(self):
        self.events = []

    async def emit(self, type, **d):
        self.events.append((type, d))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)
        rec = self.home / "teach" / "20261007-100000"
        (rec / "shots").mkdir(parents=True)
        (rec / "shots" / "step-002.jpg").write_bytes(b"\xff\xd8fakejpeg")
        steps = build_steps([
            {"kind": "app", "app": CHROME},
            click(CHROME, "AXLink", "Deploy ACME", url="https://ci/acme", shot="shots/step-002.jpg"),
            {"kind": "type", "app": CHROME, "target": {"role": "AXSecureTextField", "label": "Password"}, "secret": True},
            click(CHROME, "AXButton", "Delete old builds"),
        ])
        (rec / "recording.json").write_text(json.dumps({"task": "deploy", "steps": steps}))

    def tearDown(self):
        self.tmp.cleanup()

    def ctx(self, hands):
        comp = Computer(hands)
        comp.width, comp.height = 1512, 982
        comp.ensure = lambda: asyncio.sleep(0)
        return SimpleNamespace(hands=hands, computer=comp, cfg=Config(home=self.home), ui=UI(), task_id="t1", no_screen=False,
                               subtask=False, strict=False)

    def save(self, hands):
        out = asyncio.run(TeachTool(self.store).run({"action": "save", "name": "Deploy client", "description": "Deploy a client build",
                                                     "params": [{"name": "client", "value": "ACME"}]}, self.ctx(hands)))
        self.assertTrue(out.ok, out.content)

    def test_save_makes_inputs_and_hides_secrets(self):
        self.save(FakeHands())
        skill = self.store.get("deploy-client")
        spec = json.loads((skill.path.parent / "replay.json").read_text())
        self.assertEqual([p["name"] for p in spec["params"]], ["client", "password"])
        self.assertEqual(needed(spec), ["client", "password"])
        self.assertIn("Type the password into", skill.body)
        self.assertTrue((skill.path.parent / "shots" / "step-002.jpg").exists())
        self.assertIn("[recorded; inputs: client, password]", dict(self.store.index())["deploy-client"])
        self.assertEqual(assess(spec).tier, DESTRUCTIVE)

    def test_run_needs_inputs_then_replays(self):
        hands = FakeHands()
        self.save(hands)
        tool, ctx = SkillTool(self.store), self.ctx(hands)
        asked = asyncio.run(tool.run({"action": "run", "name": "deploy-client", "params": {"client": "Globex"}}, ctx))
        self.assertFalse(asked.ok)
        self.assertIn("password", asked.content)
        out = asyncio.run(tool.run({"action": "run", "name": "deploy-client", "params": {"client": "Globex", "password": "pw"}}, ctx))
        self.assertTrue(out.ok, out.content)
        located = [p["target"].get("label") for m, p in hands.calls if m == "ax.locate"]
        self.assertEqual(located, ["Deploy Globex", "Password", "Delete old builds"])
        typed = [p for m, p in hands.calls if m == "ax.act" and p.get("op") == "set_value"]
        self.assertEqual(typed[0]["value"], "pw")
        self.assertNotIn("pw", out.content)
        self.assertEqual(ctx.ui.events[-1][0], "plan")

    def test_ignored_press_falls_back_to_the_mouse_but_never_in_browsers(self):
        hands = FakeHands(deaf={"Deploy Globex"})
        self.save(hands)
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "deploy-client", "params": {"client": "Globex", "password": "x"}},
                                                    self.ctx(hands)))
        self.assertNotIn("clicked with the mouse", out.content)
        self.assertFalse([c for c in hands.calls if c[0] == "input.click"])
        self.store.save("photo", "Take a photo", "1. Click the shutter")
        folder = self.store.get("photo").path.parent
        booth = {"name": "Photo Booth", "bundle_id": "com.apple.PhotoBooth"}
        (folder / "replay.json").write_text(json.dumps({"version": 2, "params": [], "steps": [
            {"id": 1, "kind": "click", "app": booth, "target": {"role": "AXButton", "label": "Deploy Globex"}}]}))
        hands2 = FakeHands(deaf={"Deploy Globex"})
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "photo"}, self.ctx(hands2)))
        self.assertIn("clicked with the mouse", out.content)
        self.assertIn(("input.click", {"point": [120.0, 110.0]}), hands2.calls)

    def test_container_clicks_use_the_mouse_at_the_demo_spot(self):
        self.store.save("cell", "Open a job", "1. Click the job cell")
        folder = self.store.get("cell").path.parent
        (folder / "replay.json").write_text(json.dumps({"version": 2, "params": [], "steps": [
            {"id": 1, "kind": "click", "app": CHROME, "target": {"role": "AXCell", "text": "web-app", "offset": [10, 5]}}]}))
        hands = FakeHands()
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "cell"}, self.ctx(hands)))
        self.assertTrue(out.ok, out.content)
        self.assertIn(("input.click", {"point": [110, 105], "button": "left", "count": 1}), hands.calls)
        self.assertFalse([c for c in hands.calls if c[0] == "ax.act"])

    def test_failed_step_hands_back_with_the_recorded_picture(self):
        hands = FakeHands(missing={"Deploy Globex"})
        self.save(hands)
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "deploy-client", "params": {"client": "Globex", "password": "x"}},
                                                    self.ctx(hands)))
        self.assertFalse(out.ok)
        text = out.content[0]["text"]
        self.assertIn("stopped at step 3 of 5", text)
        self.assertIn("✓ 2. Go to https://ci/acme", text)
        self.assertIn("5. Click button “Delete old builds”", text)
        self.assertIn("Do step 3 yourself", text)
        self.assertIn("start_at=4", text)
        self.assertEqual(out.content[1]["type"], "image")

    def test_reads_values_resumes_and_cleans_up(self):
        rec = self.home / "teach" / "20261008-090000"
        (rec / "shots").mkdir(parents=True)
        ip = {"role": "AXStaticText", "text": "10.0.0.7", "near": "Private IP address"}
        steps = build_steps([
            {"kind": "app", "app": CHROME},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter"}, "text": "dev-2"},
            {"kind": "click", "app": CHROME, "target": ip},
            {"kind": "key", "app": CHROME, "combo": "cmd+c"},
            {"kind": "clipboard", "app": CHROME, "text": "10.0.0.7"},
            {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "near": "CLIENT_IP"}, "text": "10.0.0.7"},
            click(CHROME, "AXButton", "Build"),
        ])
        (rec / "recording.json").write_text(json.dumps({"task": "", "steps": steps}))
        hands = FakeHands()
        ctx = self.ctx(hands)
        saved = asyncio.run(TeachTool(self.store).run({"action": "save", "name": "Build env", "description": "Build an environment",
                                                       "params": [{"name": "env", "value": "dev-2"}, {"name": "client_ip", "value": "10.0.0.7"}]}, ctx))
        self.assertIn("inputs: env; it reads private_ip_address", saved.content)
        self.assertIn("client_ip", saved.content)
        self.assertEqual((rec / "saved.txt").read_text(), "build-env")
        self.assertIn("Values it reads from the screen while running: private_ip_address", self.store.get("build-env").body)

        async def describe_ax(method, _timeout=60, **p):
            if method == "ax.describe":
                return {"role": "text", "label": "", "value": "10.9.9.9"}
            return await FakeHands.call(hands, method, _timeout, **p)
        hands.call = describe_ax
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build-env", "params": {"env": "dev-5"}}, ctx))
        self.assertTrue(out.ok, out.content)
        self.assertIn("Values read: private_ip_address = 10.9.9.9", out.content)
        typed = [p["value"] for m, p in hands.calls if m == "ax.act" and p.get("op") == "set_value"]
        self.assertEqual(typed, ["dev-5", "10.9.9.9"])
        asked = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build-env", "params": {"env": "dev-5"}, "start_at": 4}, ctx))
        self.assertIn("private_ip_address: the value step 3 reads from the screen", asked.content)
        part = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build-env", "params": {"env": "dev-5"}, "end_at": 3}, ctx))
        self.assertIn("Stopped after step 3 as asked", part.content)
        self.assertIn("start_at=4 (params: the same inputs plus private_ip_address=10.9.9.9)", part.content)
        hands.calls.clear()
        resumed = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "build-env", "start_at": 4,
                                                         "params": {"env": "dev-5", "private_ip_address": "10.1.1.1"}}, ctx))
        self.assertTrue(resumed.ok)
        self.assertIn("Ran 2 recorded steps", resumed.content)
        self.assertEqual([p["value"] for m, p in hands.calls if m == "ax.act" and p.get("op") == "set_value"], ["10.1.1.1"])

    def test_skill_without_recording_and_no_screen(self):
        self.store.save("notes", "A written skill", "1. Do it")
        tool = SkillTool(self.store)
        out = asyncio.run(tool.run({"action": "run", "name": "notes"}, self.ctx(FakeHands())))
        self.assertIn("no recorded steps", out.content)
        self.save(FakeHands())
        ctx = self.ctx(FakeHands())
        ctx.no_screen = True
        self.assertFalse(asyncio.run(tool.run({"action": "run", "name": "deploy-client", "params": {"client": "a", "password": "b"}}, ctx)).ok)
        self.assertEqual(assess({"steps": [{"kind": "click", "target": {"label": "Open"}}]}).tier, REVERSIBLE)


if __name__ == "__main__":
    unittest.main()
