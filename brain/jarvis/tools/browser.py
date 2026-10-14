from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

from ..hands import HandsError
from ..policy import assess_browser
from .base import Prepared, Tool, ToolContext, ToolOutput, untrusted

PAGE_JS = (Path(__file__).parent / "page.js").read_text()

CHROMIUM = ["Google Chrome", "Brave Browser", "Microsoft Edge", "Arc", "Chromium", "Vivaldi", "Google Chrome Canary"]
BUNDLES = {"com.google.Chrome": "Google Chrome", "com.brave.Browser": "Brave Browser", "com.microsoft.edgemac": "Microsoft Edge",
           "company.thebrowser.Browser": "Arc", "org.chromium.Chromium": "Chromium", "com.vivaldi.Vivaldi": "Vivaldi",
           "com.google.Chrome.canary": "Google Chrome Canary"}

JS_OFF = ("{app}'s page-control switch is off. Tell the user to turn it on once: in {app}'s menu bar choose View → Developer → "
          "Allow JavaScript from Apple Events. Until then use the screen (screenshot/click) for this page.")

PRELUDE = r"""
const app = Application(__APP__);
function isIncognito(w) { try { return w.mode() === "incognito"; } catch (e) { return false; } }
function firstWindow() {
  for (const w of app.windows()) { if (!isIncognito(w)) return w; }
  return null;
}
function tabRef(spec) {
  if (!app.running()) throw new Error("NOT_RUNNING");
  if (spec) {
    const parts = String(spec).split(":");
    const w = app.windows.byId(Number(parts[0]));
    if (isIncognito(w)) throw new Error("INCOGNITO");
    const t = w.tabs.byId(Number(parts[1]));
    t.id();
    return [w, t];
  }
  const w = firstWindow();
  if (!w) throw new Error("NO_WINDOW");
  return [w, w.tabs.byId(w.activeTab().id())];
}
function waitLoad(t, secs) {
  const end = Date.now() + secs * 1000;
  delay(0.2);
  while (Date.now() < end) {
    let l = false;
    try { l = t.loading(); } catch (e) {}
    if (!l) return true;
    delay(0.25);
  }
  return false;
}
function waitNav(t, before, secs) {
  const end = Date.now() + 3000;
  while (Date.now() < end) {
    let l = false, u = before;
    try { l = t.loading(); u = t.url(); } catch (e) {}
    if (l || u !== before) break;
    delay(0.1);
  }
  return waitLoad(t, secs);
}
function js(t, code) { return t.execute({javascript: code}); }
function visibleTab(w, t) {
  try {
    return app.frontmost() && app.windows[0].id() === w.id() && w.activeTab().id() === t.id() && w.visible() && !w.minimized();
  } catch (e) { return false; }
}
function out(w, t, extra) {
  return JSON.stringify(Object.assign({tab: w.id() + ":" + t.id(), title: t.title(), url: t.url()}, extra || {}));
}
"""


NO_CHANGE = "(no visible change on the page)"
MEDIA_DONE = {"play": "Playing", "pause": "Paused", "toggle": "Toggled playback", "mute": "Muted", "unmute": "Unmuted",
              "volume": "Volume set", "seek": "Moved", "status": "Media status"}


def describe_media(st: dict) -> str:
    if not st:
        return "No video or audio found."
    fmt = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}" if isinstance(s, (int, float)) else "?"
    return (f"{'Paused' if st.get('paused') else 'Playing'} at {fmt(st.get('time'))}/{fmt(st.get('duration'))}"
            f"{', muted' if st.get('muted') else ''}{', ad showing' if st.get('ad') else ''}.")


class BrowserError(Exception):
    pass


def page_code(act: str, **args) -> str:
    return PAGE_JS.replace("__ARGS__", json.dumps({"act": act, **args}))


def lit(s: str) -> str:
    return json.dumps(s)


class Browser:
    def __init__(self, hands, cfg):
        self.hands = hands
        self.cfg = cfg

    async def pick(self) -> str:
        pref = getattr(self.cfg, "browser", "auto") or "auto"
        if pref != "auto":
            return pref
        try:
            r = await self.hands.call("apps.list")
        except HandsError:
            return "Google Chrome"
        front = (r.get("frontmost") or {})
        if front.get("name") in CHROMIUM:
            return front["name"]
        if BUNDLES.get(front.get("bundle_id", "")):
            return BUNDLES[front["bundle_id"]]
        running = {a.get("name") for a in r.get("running", [])}
        return next((b for b in CHROMIUM if b in running), "Google Chrome")

    async def run(self, body: str, timeout: float = 30, app: str | None = None) -> dict:
        app = app or await self.pick()
        src = PRELUDE.replace("__APP__", lit(app)) + body
        r = await self.hands.call("script.run", _timeout=timeout + 5, source=src, language="javascript", timeout=timeout, max_output=200_000,
                                  drives=False)
        if r.get("timed_out"):
            raise BrowserError(f"{app} didn't respond in time.")
        if r.get("status") != 0:
            err = r.get("stderr") or "unknown error"
            if "Apple Events" in err and "JavaScript" in err:
                raise BrowserError(JS_OFF.format(app=app))
            if "-1743" in err or "Not authorized" in err:
                raise BrowserError(f"macOS hasn't allowed Jarvis to control {app}. The user can allow it in System Settings → "
                                   "Privacy & Security → Automation → Jarvis.")
            if "NOT_RUNNING" in err:
                raise BrowserError(f"{app} isn't open. Use action `open` with a URL to start it.")
            if "NO_WINDOW" in err:
                raise BrowserError(f"{app} has no open window. Use action `open` with a URL.")
            if "INCOGNITO" in err:
                raise BrowserError("That's a private (incognito) window — Jarvis doesn't read or control private windows.")
            if "Can't get object" in err or "Invalid index" in err:
                raise BrowserError("That tab no longer exists. Use action `tabs` to list open tabs.")
            raise BrowserError(err.strip()[:400])
        out = (r.get("stdout") or "").strip()
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            raise BrowserError(f"unexpected reply from {app}: {out[:200]}")
        data["app"] = app
        return data


class BrowserTool(Tool):
    name = "browser"
    description = (
        "The user's own browser (Chrome/Brave/Edge/Arc, with their logins) without screenshots or the mouse; works in "
        "background tabs. `open` a URL in a new tab or `navigate` the current one → returns the page; `read` the visible page "
        "as lines with [ref] controls (all=true: whole page); `text` for readable text; `find` text → refs; `click`, `type` "
        "(submit=true presses Enter, clear=false appends), `select`, `check` by ref; `media` (op) controls the page's "
        "video/audio: play, pause, next, previous, skip_ad, mute, volume, seek, status; `key`; `scroll`; `wait` (seconds, or "
        "until `text` appears); `back`/`forward`/`reload`; `tabs`; `activate` (show it to the user); `close`. Actions return "
        "what changed. `tab` targets a tab by id from earlier results (default: the active tab). Refs come from the latest "
        "read."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["tabs", "open", "navigate", "read", "text", "find", "click", "type", "select", "check",
                                                   "key", "scroll", "wait", "back", "forward", "reload", "activate", "close", "media"]},
            "op": {"type": "string", "enum": ["play", "pause", "toggle", "next", "previous", "skip_ad", "mute", "unmute", "volume", "seek",
                                               "status"], "description": "media: what to do with the page's video/audio."},
            "tab": {"type": "string", "description": "Tab id like \"12345:67890\" from a previous result."},
            "url": {"type": "string"},
            "ref": {"type": "integer"},
            "text": {"type": "string", "description": "type: text to enter · find/wait: text to look for."},
            "clear": {"type": "boolean"},
            "submit": {"type": "boolean"},
            "value": {"type": ["string", "number"], "description": "select: option · media volume: 0-100 · media seek: seconds."},
            "checked": {"type": "boolean"},
            "key": {"type": "string"},
            "direction": {"type": "string", "enum": ["up", "down", "top", "bottom"]},
            "all": {"type": "boolean"},
            "seconds": {"type": "number"},
            "background": {"type": "boolean", "description": "open: keep the user's current tab in front."},
            "real": {"type": "boolean", "description": "click with the real mouse (brings the tab to the front)."},
        },
        "required": ["action"],
    }

    def __init__(self):
        self.browsers: dict[int, Browser] = {}
        self.pages: OrderedDict[str, str] = OrderedDict()

    def _b(self, ctx: ToolContext) -> Browser:
        key = id(ctx.hands)
        if key not in self.browsers:
            self.browsers[key] = Browser(ctx.hands, ctx.cfg)
        return self.browsers[key]

    def _remember(self, key: str, snap: str) -> None:
        self.pages[key] = snap
        self.pages.move_to_end(key)
        while len(self.pages) > 40:
            self.pages.popitem(last=False)

    def _changes(self, key: str, before_url: str, data: dict) -> str:
        snap = data.get("snapshot") or ""
        old = self.pages.get(key)
        self._remember(key, snap)
        if not old or data.get("url") != before_url:
            return snap
        old_lines = set(old.splitlines())
        new = [l for l in snap.split("\n---\n", 1)[-1].splitlines() if l not in old_lines]
        head = snap.split("\n---\n", 1)[0]
        if not new:
            return head + "\n---\n(no visible change on the page)"
        body = "\n".join(new)
        if len(body) > 2500:
            body = body[:2500] + "\n…"
        return head + "\n--- new or changed on the page:\n" + body

    async def _info(self, ctx: ToolContext, tab: str | None, ref: int | None, focused: bool = False) -> dict:
        code = page_code("focused_info") if focused else page_code("info", ref=ref)
        try:
            d = await self._b(ctx).run(f"const [w, t] = tabRef({lit(tab or '')}); out(w, t, {{info: js(t, {lit(code)})}})", timeout=15)
            info = json.loads(d.get("info") or "{}")
            info.setdefault("host", urlparse(d.get("url", "")).netloc)
            return info
        except (BrowserError, HandsError, json.JSONDecodeError):
            return {}

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        tab = inp.get("tab")
        ref = inp.get("ref")
        info: dict = {}
        if a in ("click", "type") and ref is not None:
            info = await self._info(ctx, tab, ref)
        elif a == "key" and (inp.get("key") or "Enter") == "Enter":
            info = await self._info(ctx, tab, ref, focused=ref is None)
        target = f"“{info.get('name')}”" if info.get("name") else (f"[{ref}]" if ref is not None else "")
        host = info.get("host") or ""
        titles = {
            "tabs": "List browser tabs", "open": "Open web page", "navigate": "Go to page", "read": "Read the page",
            "text": "Read the page text", "find": f"Find “{inp.get('text', '')}” on the page", "click": f"Click {target}",
            "type": f"Type into {target}", "select": f"Choose “{inp.get('value', '')}”", "check": f"Tick {target}",
            "key": f"Press {inp.get('key') or 'Enter'}", "scroll": f"Scroll {inp.get('direction') or 'to element'}",
            "wait": "Wait for the page", "back": "Go back", "forward": "Go forward", "reload": "Reload the page",
            "activate": "Show the tab", "close": "Close the tab",
            "media": {"play": "Play", "pause": "Pause", "toggle": "Play/pause", "next": "Next track", "previous": "Previous track",
                      "skip_ad": "Skip the ad", "mute": "Mute", "unmute": "Unmute", "volume": f"Volume {inp.get('value', '')}",
                      "seek": f"Jump to {inp.get('value', '')}s", "status": "Check what's playing"}.get(inp.get("op") or "status", "Media"),
        }
        detail = inp.get("url") or ""
        if a == "type":
            detail = f"“{str(inp.get('text', ''))[:120]}”" + (" and press Enter" if inp.get("submit") else "")
        elif host:
            detail = host
        assessment = assess_browser(a, inp, info)
        where = f" on {host}" if host else ""
        approval = {"click": f"Click {target}{where}?", "type": f"Type and press Enter{where}?", "key": f"Press Enter{where}?"}.get(a, "")
        return Prepared(title=titles.get(a, a), detail=detail, icon="safari", assessment=assessment, approval_title=approval)

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        try:
            out = await self._run(inp, ctx)
        except BrowserError as e:
            return ToolOutput(str(e), str(e)[:140], ok=False)
        self._note(ctx, inp, out)
        return out

    @staticmethod
    def _note(ctx: ToolContext, inp: dict, out: ToolOutput) -> None:
        tabs = getattr(getattr(ctx, "session", None), "tabs", None)
        if tabs is None or not isinstance(out.content, str):
            return
        text = out.content
        if inp.get("action") == "close":
            m = re.search(r"\(tab (\d+:\d+)\)", text)
            if m:
                tabs.pop(m.group(1), None)
            return
        m = re.search(r"Tab (\d+:\d+)", text)
        if not m:
            return
        title = re.search(r"^Page: (.*)$", text, re.M)
        url = re.search(r"^URL: (.*)$", text, re.M)
        tabs.pop(m.group(1), None)
        tabs[m.group(1)] = ((title.group(1) if title else "").strip(), (url.group(1) if url else "").strip())
        while len(tabs) > 6:
            tabs.pop(next(iter(tabs)))

    async def _run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        b = self._b(ctx)
        a = inp.get("action")
        tab = lit(inp.get("tab") or "")
        snap = lit(page_code("snapshot", all=bool(inp.get("all"))))
        if a == "tabs":
            d = await b.run("""
const res = [];
if (app.running()) for (const w of app.windows()) {
  if (isIncognito(w)) continue;
  const wid = w.id(), ids = w.tabs.id(), titles = w.tabs.title(), urls = w.tabs.url(), ai = w.activeTabIndex();
  ids.forEach((id, i) => res.push({tab: wid + ":" + id, title: titles[i], url: urls[i], active: i + 1 === ai}));
}
JSON.stringify({tabs: res})""")
            rows = [f"{'* ' if t['active'] else '  '}{t['tab']}  {t['title'][:80]}  <{t['url'][:120]}>" for t in d.get("tabs", [])]
            return ToolOutput(untrusted("\n".join(rows) or "no tabs open", f"{d['app']} tabs"), f"{len(rows)} tabs in {d['app']}", external=True)
        if a in ("open", "navigate"):
            url = str(inp.get("url") or "").strip()
            if not url:
                return ToolOutput("url is required", ok=False)
            if "://" not in url and not url.startswith(("about:", "chrome:")):
                url = "https://" + url
            if a == "open":
                bg = inp.get("background")
                if bg is None:
                    bg = bool(getattr(ctx, "unattended", False))
                body = f"""
if (!app.running()) {{ app.launch(); delay(1.5); }}
let w = firstWindow();
if (!w) {{ app.Window().make(); delay(0.6); w = firstWindow(); }}
const prev = w.activeTabIndex();
w.tabs.push(app.Tab({{url: {lit(url)}}}));
const all = w.tabs();
const t = w.tabs.byId(all[all.length - 1].id());
if ({'true' if bg else 'false'}) w.activeTabIndex = prev;
waitLoad(t, 15);
out(w, t, {{snapshot: js(t, {snap})}})"""
            else:
                body = f"""
const [w, t] = tabRef({tab});
t.url = {lit(url)};
waitLoad(t, 15);
out(w, t, {{snapshot: js(t, {snap})}})"""
            d = await b.run(body, timeout=40)
            self._remember(d["tab"], d.get("snapshot", ""))
            return self._page(d, d.get("snapshot", ""))
        if a in ("read", "scroll", "back", "forward", "reload", "text", "find", "wait"):
            pre = ""
            code = snap
            if a == "scroll":
                pre = f"js(t, {lit(page_code('scroll', ref=inp.get('ref'), direction=inp.get('direction') or 'down'))}); delay(0.35);"
            elif a == "back":
                pre = "const before = t.url(); js(t, 'history.back(); 0'); waitNav(t, before, 12);"
            elif a == "forward":
                pre = "const before = t.url(); js(t, 'history.forward(); 0'); waitNav(t, before, 12);"
            elif a == "reload":
                pre = "t.reload(); delay(0.3); waitLoad(t, 15);"
            elif a == "text":
                code = lit(page_code("text"))
            elif a == "find":
                code = lit(page_code("find", text=str(inp.get("text") or "")))
            elif a == "wait":
                secs = max(0.5, min(float(inp.get("seconds") or 3), 20))
                probe = str(inp.get("text") or "")
                if probe:
                    pre = (f"const end = Date.now() + {secs * 1000}; while (Date.now() < end) {{ if (js(t, "
                           f"{lit('document.body && document.body.innerText.includes(' + json.dumps(probe) + ')')})) break; delay(0.4); }}")
                else:
                    pre = f"delay({secs}); waitLoad(t, 10);"
            d = await b.run(f"const [w, t] = tabRef({tab}); {pre} out(w, t, {{snapshot: js(t, {code})}})", timeout=45)
            body = d.get("snapshot") or ""
            if a in ("read", "scroll", "back", "forward", "reload", "wait"):
                self._remember(d["tab"], body)
            if a == "find":
                return ToolOutput(untrusted(f"Tab {d['tab']} · {d.get('url', '')[:200]}\n{body}", d.get("url", "")), body.splitlines()[0][:140], external=True)
            return self._page(d, body)
        if a == "activate":
            d = await b.run(f"""
const [w, t] = tabRef({tab});
const ids = w.tabs.id();
w.activeTabIndex = ids.indexOf(t.id()) + 1;
w.index = 1;
app.activate();
out(w, t)""")
            return ToolOutput(f"Showing “{d.get('title', '')[:80]}” in {d['app']}.", d.get("title", "")[:100])
        if a == "close":
            d = await b.run(f"const [w, t] = tabRef({tab}); const info = out(w, t); t.close(); info")
            return ToolOutput(f"Closed “{d.get('title', '')[:80]}” (tab {d['tab']}).", d.get("title", "")[:100])
        if a == "media":
            return await self._media(ctx, b, inp)
        if a in ("click", "type", "select", "check", "key"):
            ref = inp.get("ref")
            if ref is None and a != "key":
                return ToolOutput("ref is required — read the page first to get [ref] numbers.", ok=False)
            if a == "click" and inp.get("real"):
                return await self._real_click(ctx, b, inp.get("tab") or "", ref, activate=True)
            args = {"ref": ref}
            if a == "type":
                args.update(text=str(inp.get("text") or ""), clear=inp.get("clear", True), submit=bool(inp.get("submit")))
            elif a == "select":
                args["value"] = str(inp.get("value") or "")
            elif a == "check":
                args["checked"] = inp.get("checked", True)
            elif a == "key":
                args["key"] = inp.get("key") or "Enter"
            return await self._act(ctx, b, a, inp.get("tab") or "", args)
        return ToolOutput(f"unknown action {a}", ok=False)

    async def _act(self, ctx: ToolContext, b: Browser, a: str, tab: str, args: dict) -> ToolOutput:
        snap = lit(page_code("snapshot"))
        d = await b.run(f"""
const [w, t] = tabRef({lit(tab)});
const before = t.url();
const r = js(t, {lit(page_code(a, **args))});
delay(0.45);
waitLoad(t, 12);
out(w, t, {{result: r, before: before, snapshot: js(t, {snap}), visible: visibleTab(w, t)}})""", timeout=45)
        result = json.loads(d.get("result") or "{}")
        if not result.get("ok"):
            return ToolOutput(result.get("error") or "failed", (result.get("error") or "failed")[:140], ok=False)
        changes = self._changes(d["tab"], d.get("before", ""), d)
        if a == "click" and NO_CHANGE in changes and not getattr(ctx, "unattended", False):
            if d.get("visible"):
                real = await self._real_click(ctx, b, d["tab"], args["ref"], activate=False)
                if real.ok:
                    lead = (f"Clicked {result.get('clicked', '')} — the page ignored the scripted click, so Jarvis clicked it with "
                            "the mouse.")
                    return ToolOutput(real.content.replace("Clicked with the mouse.", lead, 1), lead[:140], via="page+mouse")
            else:
                result["hint"] = ("The page didn't react. Some sites ignore scripted clicks; retry with real=true (brings the tab to "
                                  "the front and uses the mouse) if it matters.")
        lead = {"click": f"Clicked {result.get('clicked', '')}.", "type": f"Typed; field now “{result.get('value', '')}”"
                + (" and pressed Enter." if result.get("submitted") else "."), "select": f"Selected “{result.get('selected', '')}”.",
                "check": f"Now {'checked' if result.get('checked') else 'unchecked'}.", "key": f"Pressed {args.get('key')}."}[a]
        if result.get("covered"):
            lead += f" Warning: something covers it on screen (“{result['covered']}”) — a popup may need closing first."
        if result.get("hint"):
            lead += " " + result["hint"]
        return ToolOutput(untrusted(f"{lead}\nTab {d['tab']}\n{changes}", d.get("url", "")), lead[:140], external=True)

    async def _media(self, ctx: ToolContext, b: Browser, inp: dict) -> ToolOutput:
        op = inp.get("op") or "status"
        tab = inp.get("tab") or ""
        d = await b.run(f"""
const [w, t] = tabRef({lit(tab)});
const r = js(t, {lit(page_code("media", op=op, value=inp.get("value")))});
delay(0.6);
out(w, t, {{result: r, status: js(t, {lit(page_code("media", op="status"))}), visible: visibleTab(w, t)}})""", timeout=30)
        result = json.loads(d.get("result") or "{}")
        state = (json.loads(d.get("status") or "{}") or {}).get("state") or {}
        where = f"Tab {d['tab']} · {d.get('title', '')[:80]}"
        if not result.get("ok"):
            return ToolOutput(f"{result.get('error', 'failed')}\n{where}", str(result.get("error", "failed"))[:140], ok=False)
        if op in ("skip_ad", "next", "previous"):
            if op == "skip_ad" and d.get("visible") and not getattr(ctx, "unattended", False):
                out = await self._real_click(ctx, b, d["tab"], result["ref"], activate=False)
            else:
                out = await self._act(ctx, b, "click", d["tab"], {"ref": result["ref"]})
            label = {"skip_ad": "Skipped the ad", "next": "Went to the next track", "previous": "Went back a track"}[op]
            return ToolOutput(f"{label} (“{result.get('name', '')}”).\n{where}" if out.ok else out.content, label if out.ok else out.summary,
                              ok=out.ok, via=out.via or "page")
        if op == "play" and state.get("paused"):
            if d.get("visible") and result.get("ref") and not getattr(ctx, "unattended", False):
                await self._real_click(ctx, b, d["tab"], result["ref"], activate=False)
                st = json.loads((await b.run(f"const [w, t] = tabRef({lit(d['tab'])}); delay(0.5); "
                                             f"out(w, t, {{status: js(t, {lit(page_code('media', op='status'))})}})")).get("status") or "{}")
                state = st.get("state") or state
            if state.get("paused"):
                return ToolOutput(f"The browser blocked playback (it needs a click on the page). Tell the user, or use activate + a real "
                                  f"click on the player.\n{where}", "playback blocked", ok=False)
        desc = describe_media(state)
        return ToolOutput(f"{MEDIA_DONE.get(op, 'Done')}. {desc}\n{where}", f"{MEDIA_DONE.get(op, op)} · {desc}"[:140])

    async def _real_click(self, ctx: ToolContext, b: Browser, tab: str, ref, activate: bool) -> ToolOutput:
        front = """
const ids = w.tabs.id();
w.activeTabIndex = ids.indexOf(t.id()) + 1;
w.index = 1;
app.activate();
delay(0.5);""" if activate else ""
        d = await b.run(f"""
const [w, t] = tabRef({lit(tab)});
{front}
out(w, t, {{rect: js(t, {lit(page_code('rect', ref=ref))}), before: t.url()}})""")
        rect = json.loads(d.get("rect") or "{}")
        if "x" not in rect:
            return ToolOutput("That element is gone — read the page again.", ok=False)
        await ctx.hands.call("input.click", point=[rect["x"], rect["y"]])
        d2 = await b.run(f"const [w, t] = tabRef({lit(d['tab'])}); delay(0.5); waitLoad(t, 12); out(w, t, {{snapshot: js(t, {lit(page_code('snapshot'))})}})")
        changes = self._changes(d["tab"], d.get("before", ""), d2)
        return ToolOutput(untrusted(f"Clicked with the mouse.\nTab {d['tab']}\n{changes}", d2.get("url", "")), "clicked with the mouse",
                          via="page+mouse", external=True)

    def _page(self, d: dict, body: str) -> ToolOutput:
        return ToolOutput(untrusted(f"Tab {d['tab']} in {d['app']}\n{body}", d.get("url", "")[:200]),
                          (d.get("title") or d.get("url") or "")[:140], external=True)
