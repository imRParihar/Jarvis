import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path

from jarvis.procedure import add_checks, apply_stages, auto_stages, mark_commit, title_words, upgrade, url_matches, url_template, value_pattern
from jarvis.replay import assess
from jarvis.policy import DESTRUCTIVE
from jarvis.replay import Replayer
from jarvis.skills import SkillStore, SkillTool
from jarvis.teach import TeachTool, build_steps, describe, placement_report, substitute

from test_teach import CHROME, FakeHands, ReplayTests, click

CLOUD = ("https://cloud.example.com/#@contoso.example/resource/subscriptions/3f2a-11/resourceGroups/X9DEV-15/providers/"
         "Example.Compute/virtualMachines/{vm_name}/overview?tab=1")


def demo_events():
    return [
        {"kind": "app", "app": CHROME},
        {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "portal/vms"},
        {"kind": "key", "app": CHROME, "combo": "return"},
        {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter"}, "text": "dev-2", "url": "https://portal/vms"},
        click(CHROME, "AXLink", "dev-2-vm", url="https://portal/vms"),
        {"kind": "click", "app": CHROME, "target": {"role": "AXStaticText", "text": "10.0.0.7", "near": "Private IP address"},
         "url": "https://portal/vm/dev-2-vm/overview"},
        {"kind": "key", "app": CHROME, "combo": "cmd+c"},
        {"kind": "clipboard", "app": CHROME, "text": "10.0.0.7"},
        {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Address and search bar"}, "text": "ci/job/deploy/42/rebuild"},
        {"kind": "key", "app": CHROME, "combo": "return"},
        {"kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "value", "near": "CLIENT_IP"}, "text": "10.0.0.7",
         "url": "https://ci/job/deploy/42/rebuild"},
        {"kind": "click", "app": CHROME, "target": {"role": "AXButton", "label": "Rebuild"}, "marked": True,
         "url": "https://ci/job/deploy/42/rebuild",
         "form": [{"role": "AXTextField", "label": "value", "near": "CLIENT_IP", "value": "10.0.0.7"},
                  {"role": "AXTextField", "label": "value", "near": "OTHER", "value": "keep"}]},
    ]


GOALS = [{"first": 1, "goal": "Find the server's address"}, {"first": 6, "goal": "Fill the rebuild form"}, {"first": 8, "goal": "Start the rebuild"}]


class TemplateTests(unittest.TestCase):
    def test_urls_keep_structure_and_inputs_but_not_ids(self):
        t = url_template(CLOUD)
        self.assertNotIn("3f2a", t)
        self.assertNotIn("tab=1", t)
        self.assertIn("/virtualMachines/{vm_name}/overview", t)
        other = CLOUD.replace("3f2a-11", "9999-22").replace("X9DEV-15", "X9DEV-16").replace("?tab=1", "")
        self.assertTrue(url_matches(t, other.replace("{vm_name}", "x9dev-16-vm"), {"vm_name": "x9dev-16-vm"}))
        self.assertFalse(url_matches(t, other.replace("{vm_name}", "x9dev-17-vm"), {"vm_name": "x9dev-16-vm"}))
        self.assertFalse(url_matches(t, "https://login.microsoftonline.com/common/oauth2", {"vm_name": "x9dev-16-vm"}))
        j = url_template("https://ci/job/deploy/42/rebuild/")
        self.assertEqual(j, "https://ci/job/deploy/<*>/rebuild")
        self.assertTrue(url_matches(j, "https://ci/job/deploy/43/rebuild?delay=0sec"))
        self.assertEqual(url_template("https://ci/view/web-app/job/DEV-ENV-RG/"), "https://ci/view/<*>/job/<*>")
        self.assertFalse(url_matches(j, "https://ci/job/deploy/43/console"))

    def test_value_shapes(self):
        ip = value_pattern("10.0.0.7")
        self.assertTrue(re.fullmatch(ip, "172.16.4.12"))
        self.assertFalse(re.fullmatch(ip, "Private IP address"))
        self.assertEqual(value_pattern("x9dev-15-vm"), r"\S+")
        self.assertIsNone(value_pattern("two words"))


class ProcedureTests(unittest.TestCase):
    def setUp(self):
        self.steps = build_steps(demo_events())

    def test_marked_step_keeps_the_form_it_showed(self):
        self.assertEqual([s["kind"] for s in self.steps], ["app", "open_url", "type", "click", "read", "open_url", "type", "click"])
        form = self.steps[7]["form"]
        self.assertEqual(form[0]["value"], "{private_ip_address}")
        self.assertEqual(form[1]["value"], "keep")

    def test_checks_and_stages_follow_the_demo(self):
        add_checks(self.steps)
        exp = {s["id"]: [(c["type"], c.get("url") or c.get("pattern") or c.get("equals")) for c in s.get("expect", [])] for s in self.steps}
        self.assertEqual(exp[2], [("page", "https://portal/vms")])
        self.assertEqual(exp[3], [])
        self.assertEqual(exp[4], [("page", "https://portal/vm/<*>/overview")])
        self.assertEqual(exp[5][0][0], "value")
        self.assertEqual(exp[6], [("page", "https://ci/job/deploy/<*>/rebuild")])
        self.assertEqual(exp[8], [("field", "{private_ip_address}")])
        self.assertEqual(self.steps[7]["expect"][0]["when"], "before")
        stages = auto_stages(self.steps)
        self.assertEqual([(s["from"], s["to"]) for s in stages], [(1, 5), (6, 7), (8, 8)])
        self.assertIn("{private_ip_address}", stages[0]["goal"])
        self.assertIn("Rebuild", stages[2]["goal"])

    def test_values_the_form_already_showed_are_checked_when_it_opens(self):
        add_checks(self.steps)
        self.assertEqual([c["type"] for c in self.steps[5]["expect"]], ["page"])
        events = [e for e in demo_events() if (e.get("target") or {}).get("near") != "CLIENT_IP" or e["kind"] != "type"]
        steps = build_steps(events)
        add_checks(steps)
        opener = steps[5]
        self.assertEqual(opener["kind"], "open_url")
        self.assertEqual([(c["type"], c.get("when"), c.get("equals")) for c in opener["expect"]],
                         [("page", None, None), ("field", None, "{private_ip_address}")])
        self.assertEqual(steps[6]["expect"][0]["when"], "before")
        add_checks(steps)
        self.assertEqual(len(steps[5]["expect"]), 2)

    def test_bad_stage_split_falls_back_to_automatic(self):
        stages = apply_stages(self.steps, [{"goal": "x", "from": 2, "to": 8}])
        self.assertEqual(stages[0]["from"], 1)
        self.assertEqual({s["stage"] for s in self.steps}, {1, 2, 3})

    def test_old_recordings_are_upgraded(self):
        spec = upgrade({"version": 2, "params": [], "steps": json.loads(json.dumps(self.steps))})
        self.assertEqual(len(spec["stages"]), 3)
        self.assertTrue(spec["steps"][1].get("expect"))
        self.assertEqual(spec["variations"], [])


class CheckedReplayTests(unittest.TestCase):
    ctx = ReplayTests.ctx

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)
        rec = self.home / "teach" / "20261009-100000"
        rec.mkdir(parents=True)
        (rec / "recording.json").write_text(json.dumps({"task": "rebuild", "steps": build_steps(demo_events())}))
        out = asyncio.run(TeachTool(self.store).run({"action": "save", "name": "Rebuild env", "description": "Rebuild an environment's job",
                                                     "params": [{"name": "vm", "value": "dev-2"}], "stages": GOALS},
                                                    self.ctx(FakeHands())))
        self.assertTrue(out.ok, out.content)
        self.saved = out.content
        self.wait = Replayer.PAGE_WAIT
        Replayer.PAGE_WAIT = 0.6

    def tearDown(self):
        Replayer.PAGE_WAIT = self.wait
        self.tmp.cleanup()

    def hands(self, reads=("10.9.9.9",), pages=None, typed=None):
        hands = FakeHands()
        hands.pages = {"dev-5-vm": "https://portal/vm/dev-5-vm/overview"} if pages is None else pages
        values = list(reads)
        base = hands.call

        async def call(method, _timeout=60, **p):
            if method == "ax.describe":
                hands.calls.append((method, p))
                return {"role": "AXStaticText", "label": "", "value": values.pop(0) if len(values) > 1 else values[0]}
            if method == "ax.act" and p.get("op") == "set_value" and typed:
                hands.calls.append((method, p))
                return {"ok": True, "via": "ax", "value": typed}
            return await base(method, _timeout, **p)
        hands.call = call
        return hands

    def run_skill(self, hands, **extra):
        return asyncio.run(SkillTool(self.store).run({"action": "run", "name": "rebuild-env", "params": {"vm": "dev-5"}, **extra}, self.ctx(hands)))

    @staticmethod
    def text(out):
        return out.content if isinstance(out.content, str) else out.content[0]["text"]

    def pressed(self, hands):
        return [hands.ids.get(p["id"]) for m, p in hands.calls if m == "ax.act" and p.get("op") == "press"]

    def test_save_says_where_inputs_went_and_can_be_redone(self):
        self.assertIn("Inputs placed: vm → step 3 (typed text), step 4 (name of the link", self.saved)
        self.assertIn("step 4 name of the link “dev-2-vm” → vm joined to other text", self.saved)
        self.assertIn("teach save edit=true", self.saved)
        again = asyncio.run(TeachTool(self.store).run({"action": "save", "name": "Rebuild env", "description": "Rebuild an environment's job",
                                                       "params": [{"name": "vm", "value": "dev-2"}, {"name": "vm_name", "value": "dev-2-vm"}],
                                                       "stages": GOALS}, self.ctx(FakeHands())))
        self.assertTrue(again.ok, again.content)
        self.assertNotIn("joined to other text", again.content)
        self.assertIn("vm_name → step 4 (name of the link)", again.content)
        spec = json.loads((self.store.get("rebuild-env").path.parent / "replay.json").read_text())
        self.assertEqual([p["name"] for p in spec["params"]], ["vm", "vm_name"])
        self.assertEqual(spec["steps"][3]["target"]["label"], "{vm_name}")

    def test_save_reports_stages_and_writes_them_down(self):
        self.assertIn("3 stages (1. Find the server's address (1–5); 2. Fill the rebuild form (6–7); 3. Start the rebuild (8–8))", self.saved)
        self.assertIn("5 checkpoints", self.saved)
        body = self.store.get("rebuild-env").body
        self.assertIn("1. Find the server's address (steps 1–5)", body)
        self.assertIn("check: page looks like https://portal/vm/{vm}-vm/overview", body)
        self.assertIn("check: before: field next to “CLIENT_IP” shows {private_ip_address}", body)
        spec = json.loads((self.store.get("rebuild-env").path.parent / "replay.json").read_text())
        self.assertEqual(spec["version"], 3)
        self.assertNotIn("form", spec["steps"][7])

    def test_a_clean_run_passes_every_check(self):
        hands = self.hands()
        out = self.run_skill(hands)
        self.assertTrue(out.ok, out.content)
        self.assertIn("5 checks passed", out.content)
        self.assertIn("✓ Stage 1: Find the server's address", out.content)
        self.assertIn("Values read: private_ip_address = 10.9.9.9", out.content)
        self.assertIn("Now showing: Google Chrome — Page (https://ci/job/deploy/42/rebuild)", out.content)
        self.assertEqual(self.pressed(hands), ["dev-5-vm", "Rebuild"])

    def test_wrong_page_hands_over_the_stage(self):
        hands = self.hands(pages={})
        out = self.run_skill(hands)
        self.assertFalse(out.ok)
        text = self.text(out)
        self.assertIn("stopped at step 4 of 8", text)
        self.assertIn("stage 1 of 3 “Find the server's address”", text)
        self.assertIn("expected a page like https://portal/vm/dev-5-vm/overview, but it's showing https://portal/vms", text)
        self.assertIn("start_at=5", text)
        self.assertIn("start_at=6, and params = the same inputs as before plus private_ip_address=<the value you found>", text)
        self.assertIn("Later stages:\n2. Fill the rebuild form (steps 6–7)", text)
        self.assertNotIn("Rebuild", self.pressed(hands))

    def test_a_value_that_looks_wrong_is_not_used(self):
        hands = self.hands(reads=("Private IP address",))
        out = self.run_skill(hands)
        text = self.text(out)
        self.assertIn("{private_ip_address} came out as “Private IP address”", text)
        self.assertIn("(10.0.0.7)", text)
        self.assertIn("Find the right private_ip_address", text)
        self.assertIn("start_at=6, and params = the same inputs as before plus private_ip_address=<the value you found>", text)
        self.assertFalse([p for m, p in hands.calls if m == "ax.act" and p.get("op") == "set_value" and p.get("value") == "Private IP address"])

    def test_the_marked_step_waits_for_the_form_to_show_this_runs_values(self):
        hands = self.hands(reads=("10.9.9.9", "1.1.1.1"))
        out = self.run_skill(hands)
        text = self.text(out)
        self.assertIn("step 8 was NOT done", text)
        self.assertIn("the field next to “CLIENT_IP” shows “1.1.1.1” but this run needs “10.9.9.9”", text)
        self.assertIn("start_at=8, and params = the same inputs as before plus private_ip_address=10.9.9.9", text)
        self.assertNotIn("Rebuild", self.pressed(hands))

    def test_a_field_that_rejects_the_value_stops_the_run(self):
        hands = self.hands(typed="something else")
        out = self.run_skill(hands)
        text = self.text(out)
        self.assertIn("stopped at step 3 of 8", text)
        self.assertIn("typed “dev-5” but the field shows “something else”", text)

    def test_learned_cases_are_kept_and_offered(self):
        tool = SkillTool(self.store)
        ctx = self.ctx(FakeHands())
        for do in ("open Build with Parameters on the job instead", "open Build with Parameters on the job page instead"):
            out = asyncio.run(tool.run({"action": "learn", "name": "rebuild-env", "when": "When the job has no previous build.", "do": do,
                                        "stage": 2}, ctx))
            self.assertTrue(out.ok, out.content)
        skill = self.store.get("rebuild-env")
        spec = json.loads((skill.path.parent / "replay.json").read_text())
        self.assertEqual([v["when"] for v in spec["variations"]], ["the job has no previous build"])
        self.assertEqual(skill.body.count("Variations learned:"), 1)
        self.assertIn("- (stage 2) When the job has no previous build: open Build with Parameters on the job page instead", skill.body)
        self.assertIn("knows cases: the job has no previous build", dict(self.store.index())["rebuild-env"])
        hands = self.hands()
        hands.missing = {"value"}
        out = self.run_skill(hands)
        text = self.text(out)
        self.assertIn("stage 2 of 3", text)
        self.assertIn("Known variations of this task:\n- (stage 2) When the job has no previous build", text)

    def test_written_skills_learn_too(self):
        self.store.save("notes", "A written skill", "1. Do it")
        tool = SkillTool(self.store)
        ctx = self.ctx(FakeHands())
        asyncio.run(tool.run({"action": "learn", "name": "notes", "when": "the list is empty", "do": "say so"}, ctx))
        asyncio.run(tool.run({"action": "learn", "name": "notes", "when": "it asks to sign in", "do": "ask the user"}, ctx))
        body = self.store.get("notes").body
        self.assertTrue(body.startswith("1. Do it\n\nVariations learned:\n- When the list is empty: say so\n- When it asks to sign in"))


class PlacementTests(unittest.TestCase):
    def place(self, step, params):
        found = []
        out = substitute(step, params, found)
        return out, placement_report([{**f, "step": step} for f in found])

    def test_values_are_swapped_only_where_they_stand_alone(self):
        step = {"id": 2, "kind": "click", "url": "https://git/tree/main", "target": {"role": "AXButton", "label": "Domain settings", "near": "origin/main"}}
        out, (rows, joined, left) = self.place(step, {"git_branch": "main"})
        self.assertEqual(out["target"]["label"], "Domain settings")
        self.assertEqual(out["target"]["near"], "origin/{git_branch}")
        self.assertEqual(out["url"], "https://git/tree/{git_branch}")
        self.assertEqual(rows, ["git_branch → step 2 (page address, text beside the button)"])
        self.assertEqual(left, ["step 2 always clicks the button “Domain settings”, whatever the inputs (it has git_branch's “main” inside a longer word)"])

    def test_joined_and_partial_values_are_reported(self):
        step = {"id": 4, "kind": "click", "target": {"role": "AXLink", "label": "x9dev-15-vm"}}
        out, (rows, joined, left) = self.place(step, {"vm": "x9dev-15"})
        self.assertEqual(out["target"]["label"], "{vm}-vm")
        self.assertEqual(joined, ["step 4 name of the link “x9dev-15-vm” → vm joined to other text"])
        out, (rows, joined, left) = self.place({"id": 4, "kind": "click", "target": {"role": "AXLink", "label": "x9dev-150"}}, {"vm_filter": "dev-15"})
        self.assertEqual(out["target"]["label"], "x9dev-150")
        self.assertEqual(rows, [])
        self.assertEqual(left, ["step 4 always clicks the link “x9dev-150”, whatever the inputs (it has vm_filter's “dev-15” inside a longer word)"])

    def test_id_like_values_follow_letter_digit_boundaries(self):
        step = {"id": 3, "kind": "click", "url": "https://portal/vms",
                "target": {"role": "AXLink", "label": "x9dev-2", "page": "https://portal/vm/x9dev-2/overview"}}
        out, (rows, joined, left) = self.place(step, {"vm_filter": "dev-2"})
        self.assertEqual(out["target"]["label"], "x9{vm_filter}")
        self.assertEqual(out["target"]["page"], "https://portal/vm/x9{vm_filter}/overview")
        self.assertEqual(joined, ["step 3 name of the link “x9dev-2” → vm_filter joined to other text"])
        self.assertEqual(substitute({"text": "Domain"}, {"b": "main"})["text"], "Domain")
        self.assertEqual(substitute({"text": "x9dev-25"}, {"f": "dev-2"})["text"], "x9dev-25")

    def test_report_snippets_show_where_the_value_is(self):
        long = "https://cloud.example.com/#@contoso.example/resource/subscriptions/a1b2c3d4/resourceGroups/RG/virtualMachines/x9dev-150/overview"
        out, (rows, joined, left) = self.place({"id": 5, "kind": "open_url", "url": long}, {"vm_filter": "dev-15"})
        self.assertIn("“…Groups/RG/virtualMachines/x9dev-150/overview”", left[0])

    def test_short_values_only_fill_whole_fields_or_web_addresses(self):
        step = {"id": 1, "kind": "type", "text": "qa", "url": "https://ci/env/qa/deploy", "target": {"role": "AXButton", "label": "Deploy qa"}}
        out, (rows, joined, left) = self.place(step, {"env": "qa"})
        self.assertEqual((out["text"], out["url"], out["target"]["label"]), ("{env}", "https://ci/env/{env}/deploy", "Deploy qa"))
        self.assertIn("too short", left[0])

    def test_existing_inputs_and_fixed_details_are_never_touched(self):
        step = {"id": 3, "kind": "type", "text": "{vm_name}_vm", "combo": "vm", "target": {"role": "vm", "label": "vm list", "frame": [1, 2, 3, 4]}}
        out = substitute(step, {"short": "vm", "app_name": "list"})
        self.assertEqual(out["text"], "{vm_name}_vm")
        self.assertEqual((out["combo"], out["target"]["role"]), ("vm", "vm"))
        self.assertEqual(out["target"]["label"], "vm {app_name}")


TEXTEDIT = {"name": "TextEdit", "bundle_id": "com.apple.TextEdit"}


def native_events():
    body = {"role": "AXTextArea", "window": "Untitled", "rel": [200, 200]}
    name = {"role": "AXTextField", "label": "Save As:", "window": "Untitled — Edited"}
    return [
        {"kind": "app", "app": TEXTEDIT},
        {"kind": "key", "app": TEXTEDIT, "combo": "cmd+n"},
        {"kind": "type", "app": TEXTEDIT, "target": body, "text": "Report for ACME"},
        {"kind": "key", "app": TEXTEDIT, "combo": "cmd+s"},
        {"kind": "type", "app": TEXTEDIT, "target": name, "text": "ACME report"},
        {"kind": "click", "app": TEXTEDIT, "target": {"role": "AXButton", "label": "Save", "window": "Untitled — Edited"}, "marked": True,
         "form": [{"role": "AXTextField", "label": "Save As:", "value": "ACME report"}, {"role": "AXTextArea", "value": "Report for ACME"}]},
    ]


class NativeAppTests(unittest.TestCase):
    ctx = ReplayTests.ctx

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)
        rec = self.home / "teach" / "20261009-120000"
        rec.mkdir(parents=True)
        (rec / "recording.json").write_text(json.dumps({"task": "report", "steps": build_steps(native_events())}))
        self.saved = asyncio.run(TeachTool(self.store).run({"action": "save", "name": "Client report", "description": "Start a client report",
                                                            "params": [{"name": "client", "value": "ACME"}]}, self.ctx(FakeHands())))
        self.wait = Replayer.PAGE_WAIT
        Replayer.PAGE_WAIT = 0.6

    def tearDown(self):
        Replayer.PAGE_WAIT = self.wait
        self.tmp.cleanup()

    def hands(self, window):
        hands = FakeHands()
        base = hands.call

        async def call(method, _timeout=60, **p):
            if method == "context.capture":
                hands.calls.append((method, p))
                return {"app": "TextEdit", "bundle_id": "com.apple.TextEdit", "window": window}
            if method == "ax.describe":
                return {"value": "Globex report"}
            return await base(method, _timeout, **p)
        hands.call = call
        return hands

    def test_titles_keep_words_not_counts_or_state(self):
        self.assertEqual(title_words("Untitled 2 — Edited"), ["Untitled"])
        self.assertEqual(title_words("Inbox – iCloud (12 messages)"), ["Inbox", "iCloud", "messages"])
        self.assertEqual(title_words("{client} report.rtf"), ["{client}", "report.rtf"])

    def test_native_steps_get_window_and_form_checks(self):
        self.assertTrue(self.saved.ok, self.saved.content)
        self.assertIn("client → step 3 (typed text), step 5 (typed text), step 6 (form field “Save As:”, form text area)", self.saved.content)
        spec = json.loads((self.store.get("client-report").path.parent / "replay.json").read_text())
        exp = {s["id"]: [(c["type"], c.get("title") or c.get("equals")) for c in s.get("expect", [])] for s in spec["steps"]}
        self.assertEqual(exp[2], [("window", "Untitled")])
        self.assertEqual(exp[4], [])
        self.assertEqual(exp[6], [("field", "{client} report")])

    def test_replay_checks_the_window_it_lands_in(self):
        hands = self.hands("Untitled 3")
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "client-report", "params": {"client": "Globex"}},
                                                    self.ctx(hands)))
        self.assertTrue(out.ok, out.content)
        typed = [p["value"] for m, p in hands.calls if m == "ax.act" and p.get("op") == "set_value"]
        self.assertEqual(typed, ["Report for Globex", "Globex report"])
        stopped = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "client-report", "params": {"client": "Globex"}},
                                                        self.ctx(self.hands("Open"))))
        text = stopped.content[0]["text"]
        self.assertIn("stopped at step 2 of 6", text)
        self.assertIn("expected a window like “Untitled”, but it's showing “Open” in TextEdit", text)


class RecordingCleanupTests(unittest.TestCase):
    def test_clicks_on_bare_page_regions_are_dropped(self):
        page = "https://ci/view/apps/"
        crumb = {"role": "AXGroup", "label": "breadcrumb", "frame": [107, 124, 1223, 61], "page": page}
        panel = {"role": "AXGroup", "text": "Stage View", "frame": [366, 322, 1020, 660], "page": page}
        icon = {"role": "AXGroup", "label": "settings", "frame": [10, 10, 30, 30], "page": page}
        steps = build_steps([
            {"kind": "click", "app": CHROME, "target": crumb, "url": page},
            click(CHROME, "AXLink", "apps", url=page),
            {"kind": "click", "app": CHROME, "target": icon, "url": page},
            {"kind": "click", "app": CHROME, "target": crumb, "url": page},
            {"kind": "key", "app": CHROME, "combo": "cmd+f"},
            {"kind": "click", "app": CHROME, "target": panel, "url": page},
        ])
        self.assertEqual([(s["kind"], (s.get("target") or {}).get("label")) for s in steps],
                         [("app", None), ("open_url", None), ("click", "apps"), ("click", "settings"), ("click", "breadcrumb"), ("key", None)])

    def test_a_region_click_that_navigated_is_kept(self):
        card = {"role": "AXGroup", "text": "web-app pipeline", "frame": [0, 0, 900, 400], "page": "https://ci/"}
        steps = build_steps([
            {"kind": "click", "app": CHROME, "target": card, "url": "https://ci/"},
            click(CHROME, "AXLink", "Build", url="https://ci/job/web-app/"),
        ])
        self.assertIn("web-app pipeline", [(s.get("target") or {}).get("text") for s in steps])


class CommitTests(unittest.TestCase):
    def steps(self, marked=False):
        events = [e for e in demo_events()]
        last = dict(events[-1])
        if not marked:
            last.pop("marked")
        events[-1] = last
        return build_steps(events)

    def test_the_final_form_button_is_checked_and_confirmed(self):
        steps = self.steps()
        mark_commit(steps)
        add_checks(steps)
        self.assertTrue(steps[-1].get("commit"))
        self.assertEqual([(c["type"], c.get("when")) for c in steps[-1]["expect"]], [("field", "before")])
        self.assertIn("(submits the form — checked before pressing)", describe(steps[-1]))
        a = assess({"steps": steps}, "rebuild")
        self.assertEqual(a.tier, DESTRUCTIVE)
        self.assertIn("which submitted the form in the demo", a.reason)
        self.assertEqual([(s["from"], s["to"]) for s in auto_stages(steps)][-1], (8, 8))

    def test_a_marked_step_stays_the_one_that_asks(self):
        steps = self.steps(marked=True)
        mark_commit(steps)
        self.assertFalse(any(s.get("commit") for s in steps))

    def test_buttons_without_this_runs_values_are_not_commits(self):
        steps = self.steps()
        steps[-1]["form"] = [{"role": "AXTextField", "near": "OTHER", "value": "keep"}]
        mark_commit(steps)
        self.assertFalse(steps[-1].get("commit"))


class RoundFourTests(unittest.TestCase):
    ctx = ReplayTests.ctx

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = SkillStore(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_positional_pick_waits_for_the_list_to_settle(self):
        self.store.save("pick", "Pick the newest build", "1. Filter 2. Pick")
        folder = self.store.get("pick").path.parent
        (folder / "replay.json").write_text(json.dumps({"version": 3, "params": [], "steps": [
            {"id": 1, "kind": "type", "app": CHROME, "target": {"role": "AXTextField", "label": "Filter"}, "text": "10.1.1.1"},
            {"id": 2, "kind": "click", "app": CHROME, "target": {"role": "AXLink", "label": "#2931 9:44 AM", "by": "position",
                                                               "shape": "#0 0:0 am", "nth": 0}}]}))
        hands = FakeHands()
        shown = ["#2931 9:44 AM", "#2930 9:10 AM", "#2930 9:10 AM"]
        base = hands.call

        async def call(method, _timeout=60, **p):
            if method == "ax.locate" and p["target"].get("by") == "position":
                hands.calls.append((method, p))
                label = shown.pop(0) if len(shown) > 1 else shown[0]
                i = len(hands.ids) + 1
                hands.ids[i] = label
                return {"id": i, "frame": [100, 100, 40, 20], "label": label, "by": "position"}
            return await base(method, _timeout, **p)
        hands.call = call
        out = asyncio.run(SkillTool(self.store).run({"action": "run", "name": "pick"}, self.ctx(hands)))
        self.assertTrue(out.ok, out.content)
        pressed = [hands.ids[p["id"]] for m, p in hands.calls if m == "ax.act" and p.get("op") == "press"]
        self.assertEqual(pressed, ["#2930 9:10 AM"])

    def test_long_or_multi_line_fields_are_not_checked(self):
        steps = build_steps(demo_events())
        steps[-1]["form"].append({"role": "AXTextArea", "near": "APP_PROP", "value": "enabled=true\nname=x9{private_ip_address}\nmode=x"})
        add_checks(steps)
        self.assertEqual([c["target"]["near"] for c in steps[-1]["expect"]], ["CLIENT_IP"])
        from jarvis.teach import snippet
        self.assertEqual(snippet("a=1\nb=dev-2\nc=3", "dev-2"), "a=1 ⏎ b=dev-2 ⏎ c=3")

    def test_skill_names_never_end_with_a_dash(self):
        from jarvis.skills import slug
        self.assertEqual(slug("Rebuild web-app deploy on CI server for a cloud VM"), "rebuild-web-app-deploy-on-ci-server-for-a-cloud")


class ResumeApprovalTests(CheckedReplayTests):
    def test_resuming_an_approved_run_does_not_ask_again(self):
        tool = SkillTool(self.store)
        ctx = self.ctx(self.hands(reads=("10.9.9.9", "1.1.1.1")))
        first = asyncio.run(tool.prepare({"action": "run", "name": "rebuild-env", "params": {"vm": "dev-5"}}, ctx))
        self.assertEqual(first.assessment.tier, DESTRUCTIVE)
        out = asyncio.run(tool.run({"action": "run", "name": "rebuild-env", "params": {"vm": "dev-5"}}, ctx))
        self.assertIn("Don't do step 8 yourself", self.text(out))
        again = {"action": "run", "name": "rebuild-env", "start_at": 8, "params": {"vm": "dev-5", "private_ip_address": "10.9.9.9"}}
        self.assertLess(asyncio.run(tool.prepare(again, ctx)).assessment.tier, DESTRUCTIVE)
        other = {**again, "params": {"vm": "dev-9", "private_ip_address": "10.9.9.9"}}
        self.assertEqual(asyncio.run(tool.prepare(other, ctx)).assessment.tier, DESTRUCTIVE)
        ctx.task_id = "t2"
        self.assertEqual(asyncio.run(tool.prepare(again, ctx)).assessment.tier, DESTRUCTIVE)

    def test_an_address_that_redirects_once_is_opened_again(self):
        hands = self.hands()
        base = hands.call
        opened = []

        async def call(method, _timeout=60, **p):
            if method == "script.run" and "set URL of" in p.get("source", "") and "ci/job" in p["source"] and not opened:
                opened.append(1)
                hands.calls.append((method, p))
                hands.url = "https://ci/"
                return {"ok": True}
            return await base(method, _timeout, **p)
        hands.call = call
        out = self.run_skill(hands)
        self.assertTrue(out.ok, out.content)
        self.assertIn("6. Go to https://ci/job/deploy/42/rebuild (opened again: the first try landed on another page)", out.content)

    def test_hand_offs_say_not_to_press_the_final_step(self):
        out = self.run_skill(self.hands(pages={}))
        self.assertIn("don't press step 8 (button “Rebuild”) yourself", self.text(out))


if __name__ == "__main__":
    unittest.main()
