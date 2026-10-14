import asyncio
import base64
import unittest
from types import SimpleNamespace

from jarvis.hands import HandsError
from jarvis.tools.computer import SIG_H, SIG_W, Computer
from jarvis.tools.mac import AppsTool
from jarvis.tools.ui_tool import UITool


class Window:
    def __init__(self, items, ignores_presses=False):
        self.items = list(items)
        self.calls = []
        self.frame = bytes([80]) * (SIG_W * SIG_H)
        self.ignores = ignores_presses
        self.after_press = None

    async def call(self, method, _timeout=60, **p):
        self.calls.append((method, p))
        if method == "screen.signature":
            return {"data": base64.b64encode(self.frame).decode()}
        if method == "ax.view":
            numbered = p.get("register", True)
            lines = [f"[{k}] {key}" if numbered else key for k, key in enumerate(self.items, 1)]
            return {"outline": "\n".join(["Teams — window “Chat”"] + lines), "count": len(self.items),
                    "items": [{"id": k if numbered else 0, "key": key} for k, key in enumerate(self.items, 1)]}
        if method == "ax.find":
            if p["label"] == "Jordon":
                return {"matches": [{"id": 7, "role": "row", "label": "Chat Jordan Lee Offline"}], "close": []}
            return {"matches": [], "close": [{"id": 3, "role": "button", "label": "take photo"}]}
        if method == "ax.press_labels":
            if p["labels"] == ["Take a picture"]:
                raise HandsError("no control named “Take a picture” in Photo Booth. Closest: [3] button “take photo”")
            self.press()
            return {"pressed": p["labels"], "frames": [[100, 100, 40, 20]], "via": "ax"}
        if method == "ax.describe":
            return {"role": "button", "label": "Send" if p["id"] == 9 else "Chat Jordan Lee Offline"}
        if method == "ax.act":
            if not self.ignores:
                self.press()
            return {"ok": True, "via": "ax", "frame": [100, 100, 40, 20]}
        if method == "input.click":
            self.press()
            return {"ok": True}
        if method == "apps.activate":
            return {"name": "Microsoft Teams", "pid": 42, "bundle_id": "com.microsoft.teams2"}
        return {"ok": True}

    def press(self):
        self.frame = bytes([(self.frame[0] + 90) % 256]) * (SIG_W * SIG_H)
        if self.after_press:
            self.items = self.after_press


def ctx(win):
    comp = Computer(win)
    comp.width, comp.height = 1512, 982
    comp.ensure = lambda: asyncio.sleep(0)
    return SimpleNamespace(hands=win, computer=comp, no_screen=False)


class Changing(Window):
    def __init__(self, frames, skipped=False):
        super().__init__(frames[0])
        self.frames = list(frames)
        self.skipped = skipped
        self.texts = []

    async def call(self, method, _timeout=60, **p):
        if method == "ax.view" and self.skipped and "skip_bundles" in p:
            self.calls.append((method, p))
            return {"skipped": True}
        if method == "ax.view" and len(self.frames) > 1 and not p.get("register", True):
            self.items = self.frames.pop(0)
        if method == "ax.read":
            self.calls.append((method, p))
            text = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
            return {"text": text, "chars": len(text)}
        if method == "ax.act" and p.get("id") == 66:
            self.calls.append((method, p))
            raise HandsError("element [66] is gone — the app redrew its window; look again with ui view")
        if method == "apps.launch":
            return {"name": "Camera App", "pid": 7, "bundle_id": "com.example.camera"}
        return await super().call(method, _timeout, **p)


class UIViewTests(unittest.TestCase):
    def run_ui(self, win, **inp):
        return asyncio.run(UITool().run(inp, ctx(win)))

    def test_a_missed_label_shows_what_the_window_offers(self):
        win = Window(["button “take photo”", "button “Effects”"])
        out = self.run_ui(win, action="press", labels=["Take a picture"])
        self.assertFalse(out.ok)
        self.assertIn("Closest: [3] button “take photo”", out.content)
        self.assertIn("What the window offers now:\n", out.content)
        self.assertIn("[1] button “take photo”", out.content)

    def test_find_tolerates_misspelled_names_and_suggests_otherwise(self):
        win = Window([])
        self.assertIn("[7] row “Chat Jordan Lee Offline”", self.run_ui(win, action="find", label="Jordon").content)
        out = self.run_ui(win, action="find", label="Shutter")
        self.assertIn("Nothing named “Shutter”. Closest:\n[3] button “take photo”", out.content)

    def test_each_action_reports_what_changed(self):
        win = Window(["row “Chat Jordan Lee Offline”", "combobox “Search”"])
        win.after_press = ["row “Chat Jordan Lee Offline” (selected)", "combobox “Search”", "text “See you tomorrow”"]
        out = self.run_ui(win, action="act", id=7)
        self.assertIn("new or changed:\n[1] row “Chat Jordan Lee Offline” (selected)\n[3] text “See you tomorrow”", out.content)
        self.assertIn("(1 element gone)", out.content)
        win.after_press = None
        out = self.run_ui(win, action="press", labels=["Search"])
        self.assertIn("The window's controls look the same as before.", out.content)

    def test_an_ignored_press_is_clicked_with_the_mouse_except_send(self):
        win = Window(["row “Chat Jordan Lee Offline”"], ignores_presses=True)
        out = self.run_ui(win, action="act", id=7)
        self.assertIn("the app ignored the accessibility press, so it was clicked with the mouse", out.content)
        self.assertIn(("input.click", {"point": [120.0, 110.0]}), win.calls)
        win = Window(["button “Send”"], ignores_presses=True)
        out = self.run_ui(win, action="act", id=9)
        self.assertIn("it wasn't retried", out.content)
        self.assertFalse([c for c in win.calls if c[0] == "input.click"])

    def test_read_and_view_are_text(self):
        win = Window(["button “take photo”"])
        out = self.run_ui(win, action="view")
        self.assertIn("[1] button “take photo”", out.content)
        self.assertIn("untrusted_content", out.content)

    def test_switching_apps_shows_the_window(self):
        win = Window(["combobox “Search (⌘ E)”", "row “Chat Jordan Lee Offline”"])
        out = asyncio.run(AppsTool().run({"action": "activate", "app": "Microsoft Teams"}, ctx(win)))
        self.assertIn("Microsoft Teams is open and frontmost", out.content)
        self.assertIn("[2] row “Chat Jordan Lee Offline”", out.content)
        last = [p for m, p in win.calls if m == "ax.view"][-1]
        self.assertEqual((last["max_lines"], last["register"], last["pid"]), (45, True, 42))


    def test_mouse_and_keys_report_window_changes_except_on_web_pages(self):
        win = Window(["button “OK”"])
        win.after_press = ["sheet “Export”", "textfield “Save As”", "button “Save”"]
        out = asyncio.run(Computer.execute(ctx(win).computer, "left_click", {"coordinate": [100, 100]}))
        self.assertIn("Clicked;", out)
        self.assertIn("new or changed:\n[1] sheet “Export”\n[2] textfield “Save As”\n[3] button “Save”", out)
        page = Changing([["link “Home”"]], skipped=True)
        out = asyncio.run(Computer.execute(ctx(page).computer, "key", {"text": "return"}))
        self.assertEqual(out, "OK")

    def test_results_wait_for_the_window_to_settle(self):
        win = Changing([["button “Search”"], ["busyindicator = “1”"], ["busyindicator = “1”", "row “Result A”"],
                        ["row “Result A”", "row “Result B”"], ["row “Result A”", "row “Result B”"]])
        out = self.run_ui(win, action="press", labels=["Search"])
        self.assertIn("row “Result B”", out.content)
        self.assertNotIn("still loading", out.content)
        busy = Changing([["button “Search”"]] + [["busyindicator = “1”", f"text “{n}%”"] for n in range(20)])
        out = self.run_ui(busy, action="press", labels=["Search"])
        self.assertIn("it may still be loading", out.content)

    def test_reading_waits_for_text_to_stop_changing(self):
        win = Changing([["text “x”"]])
        win.texts = ["Inbox", "Inbox\nLoading…", "Inbox\nMessage one", "Inbox\nMessage one"]
        out = self.run_ui(win, action="read")
        self.assertIn("Message one", out.content)
        self.assertNotIn("still loading", out.content)

    def test_an_app_that_is_still_starting_is_listed_once_ready(self):
        win = Changing([["button “take photo” (disabled)"], ["button “take photo” (disabled)", "image “preview”"],
                        ["button “take photo”", "image “preview”"], ["button “take photo”", "image “preview”"]])
        out = asyncio.run(AppsTool().run({"action": "launch", "app": "Camera App"}, ctx(win)))
        self.assertIn("button “take photo”", out.content)
        self.assertNotIn("(disabled)", out.content)

    def test_an_element_the_app_redrew_returns_the_current_window(self):
        win = Changing([["row “Dev Databases”", "row “Local”"]])
        out = self.run_ui(win, action="act", id=66)
        self.assertFalse(out.ok)
        self.assertIn("is gone", out.content)
        self.assertIn("What the window offers now:", out.content)
        self.assertIn("row “Dev Databases”", out.content)


if __name__ == "__main__":
    unittest.main()
