import unittest

from jarvis.policy import DESTRUCTIVE, EXTERNAL, FORBIDDEN, READ, REVERSIBLE, assess_browser
from jarvis.tools.browser import BrowserTool, page_code


def info(**kw):
    base = {"role": "button", "name": "", "tag": "button", "type": "", "sensitive": "", "editable": False, "in_form": False,
            "form_has_password": False, "search": False, "host": "example.com"}
    base.update(kw)
    return base


class AssessBrowserTests(unittest.TestCase):
    def test_reading_is_free(self):
        for a in ("tabs", "read", "text", "find", "wait"):
            self.assertEqual(assess_browser(a, {}, {}).tier, READ)
        self.assertEqual(assess_browser("open", {"url": "https://x.com"}, {}).tier, REVERSIBLE)
        self.assertEqual(assess_browser("open", {"url": "javascript:alert(1)"}, {}).tier, FORBIDDEN)

    def test_clicks_by_label(self):
        self.assertEqual(assess_browser("click", {}, info(name="Next")).tier, REVERSIBLE)
        self.assertEqual(assess_browser("click", {}, info(name="Send")).tier, EXTERNAL)
        self.assertEqual(assess_browser("click", {}, info(name="Place your order")).tier, EXTERNAL)
        a = assess_browser("click", {}, info(name="Delete conversation"))
        self.assertEqual(a.tier, DESTRUCTIVE)
        self.assertTrue(a.always_key.startswith("browser-click:example.com"))

    def test_sign_in_needs_approval(self):
        a = assess_browser("click", {}, info(name="Sign in", submit_label="Sign in", in_form=True, form_has_password=True))
        self.assertEqual(a.tier, EXTERNAL)
        self.assertEqual(assess_browser("click", {}, info(role="link", name="Forgot password?", in_form=True, form_has_password=True,
                                                           submit_label="Sign in")).tier, REVERSIBLE)

    def test_typing(self):
        self.assertEqual(assess_browser("type", {"text": "x"}, info(role="textbox", sensitive="password")).tier, FORBIDDEN)
        self.assertEqual(assess_browser("type", {"text": "hi"}, info(role="textbox")).tier, REVERSIBLE)
        self.assertEqual(assess_browser("type", {"text": "q", "submit": True}, info(role="searchbox", search=True)).tier, REVERSIBLE)
        self.assertEqual(assess_browser("type", {"text": "hi", "submit": True}, info(role="textbox", editable=True)).tier, EXTERNAL)
        self.assertEqual(assess_browser("type", {"text": "hi", "submit": True}, info(role="textbox", tag="textarea")).tier, EXTERNAL)
        a = assess_browser("type", {"text": "x", "submit": True}, info(role="textbox", tag="input", in_form=True, submit_label="Save"))
        self.assertEqual(a.tier, DESTRUCTIVE)
        self.assertEqual(a.always_key, "browser-submit:example.com")
        self.assertEqual(assess_browser("type", {"text": "x", "submit": True},
                                        info(role="textbox", tag="input", in_form=True, submit_label="Buy now")).tier, EXTERNAL)

    def test_enter_key_uses_focused_element(self):
        self.assertEqual(assess_browser("key", {"key": "Enter"}, info(role="textbox", editable=True)).tier, EXTERNAL)
        self.assertEqual(assess_browser("key", {"key": "Enter"}, {"role": "page", "host": "x"}).tier, REVERSIBLE)


class PageCodeTests(unittest.TestCase):
    def test_args_embedded_once(self):
        code = page_code("click", ref=7)
        self.assertTrue(code.rstrip().endswith('({"act": "click", "ref": 7})'))
        self.assertNotIn("__ARGS__", code)

    def test_changes_diff(self):
        t = BrowserTool()
        head = "Page: A\nURL: https://a\nScroll: 0"
        t._remember("1:2", head + "\n---\n[1] button \"Open\"\ntext")
        out = t._changes("1:2", "https://a", {"url": "https://a", "snapshot": head + "\n---\n[1] button \"Open\"\ntext\n[2] menuitem \"Archive\""})
        self.assertIn("new or changed", out)
        self.assertIn("Archive", out)
        self.assertNotIn("\"Open\"", out)
        same = t._changes("1:2", "https://a", {"url": "https://a", "snapshot": head + "\n---\n[1] button \"Open\"\ntext\n[2] menuitem \"Archive\""})
        self.assertIn("no visible change", same)
        nav = t._changes("1:2", "https://a", {"url": "https://b", "snapshot": "Page: B\n---\nfresh"})
        self.assertEqual(nav, "Page: B\n---\nfresh")


if __name__ == "__main__":
    unittest.main()
