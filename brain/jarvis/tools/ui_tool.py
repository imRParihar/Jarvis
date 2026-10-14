from __future__ import annotations

import asyncio

from ..hands import HandsError
from ..policy import DESTRUCTIVE, READ, REVERSIBLE, Assessment, assess_label
from .base import Prepared, Tool, ToolContext, ToolOutput, untrusted
from . import window
from .computer import MIN_CHANGED, describe_change


class UITool(Tool):
    name = "ui"
    description = (
        "Native app UI through the Accessibility tree, without moving the mouse. Look first, then act by id: `view` lists what the "
        "front window offers right now — visible controls as `[id] role “label”` lines (buttons, fields, rows, tabs) plus headings and "
        "short text, with long lists shortened (`root` to open one part, `max_lines` for more). Switching apps and every press or act "
        "also return what's there or what changed, so you rarely need to ask. `act`: `op` on `id` (press, double_click, right_click, "
        "focus, set_value with `value`, select, pick, confirm, cancel, increment, decrement, scroll_into_view), or `ids` to press several "
        "in order. `press`: press by visible label when you know it, e.g. [\"7\",\"Multiply\",\"Equals\"] — matching ignores case, word "
        "order and small typos, and a miss lists the closest controls. `find`: elements by label (tolerates misspelled names, e.g. from "
        "speech). `read`: the window's text in reading order (messages, a document, a dialog) — use it instead of a screenshot to read. "
        "`menu`: run a menu command by `path` (list=true lists items). `snapshot`: the full raw tree, rarely needed. `find_text`: OCR "
        "the screen → coordinates, for things with no accessibility label. Use `browser` for web pages."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["view", "read", "act", "press", "find", "menu", "snapshot", "find_text"]},
            "labels": {"type": "array", "items": {"type": "string"}, "description": "press: labels in order."},
            "label": {"type": "string", "description": "find: label to look for."},
            "role": {"type": "string", "description": "press/find: e.g. button, menuitem, cell."},
            "app": {"type": "string", "description": "Default: frontmost app."},
            "id": {"type": "integer", "description": "act: element id from the latest snapshot."},
            "ids": {"type": "array", "items": {"type": "integer"}, "description": "act: ids to press in order."},
            "op": {"type": "string", "enum": ["press", "double_click", "right_click", "focus", "set_value", "select", "raise", "pick",
                                               "confirm", "cancel", "increment", "decrement", "scroll_into_view"]},
            "value": {"type": "string", "description": "Text for set_value."},
            "root": {"type": "integer", "description": "view/read/snapshot: only this element's part of the window."},
            "max_lines": {"type": "integer", "description": "view: line budget (80)."},
            "all": {"type": "boolean", "description": "read: include text scrolled out of view."},
            "max_nodes": {"type": "integer", "description": "snapshot: node budget (300)."},
            "path": {"type": "array", "items": {"type": "string"}, "description": "menu: titles from the menu bar down."},
            "list": {"type": "boolean", "description": "menu: list items instead of pressing."},
            "query": {"type": "string", "description": "find_text: text to look for (omit to OCR everything)."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        app = inp.get("app") or ""
        if a in ("snapshot", "view"):
            return Prepared(title=f"Look at {app or 'the window'}", detail=f"part [{inp['root']}]" if inp.get("root") else "",
                            icon="list.bullet.indent", assessment=Assessment(READ))
        if a == "read":
            return Prepared(title=f"Read {app or 'the window'}", detail=f"part [{inp['root']}]" if inp.get("root") else "",
                            icon="text.alignleft", assessment=Assessment(READ))
        if a == "find_text":
            return Prepared(title="Find text on screen", detail=inp.get("query", ""), icon="text.viewfinder", assessment=Assessment(READ))
        if a == "menu":
            path = " › ".join(inp.get("path") or [])
            if inp.get("list"):
                return Prepared(title=f"Look at {app or 'app'} menus", detail=path, icon="menubar.rectangle", assessment=Assessment(READ))
            a_ = assess_label([(inp.get("path") or [""])[-1]])
            return Prepared(title=f"Menu: {path}", detail=app, icon="menubar.rectangle", assessment=a_,
                            approval_title=f"Choose menu command “{path}”?")
        if a == "press":
            labels = [str(l) for l in (inp.get("labels") or [])]
            worst = max((assess_label([l]) for l in labels), key=lambda x: x.tier, default=Assessment(REVERSIBLE))
            return Prepared(title=f"Press {' → '.join(labels)[:120]}" + (f" in {app}" if app else ""), icon="hand.tap",
                            assessment=worst, approval_title=f"Press {' → '.join(labels)[:80]}?")
        if a == "find":
            return Prepared(title=f"Find “{inp.get('label', '')}”", detail=app, icon="scope", assessment=Assessment(READ))
        if a == "act" and inp.get("ids"):
            labels = []
            for i in inp["ids"][:40]:
                try:
                    d = await ctx.hands.call("ax.describe", id=int(i), _timeout=3)
                    labels.append(d.get("label") or d.get("value") or f"[{i}]")
                except HandsError:
                    labels.append(f"[{i}]")
            worst = max((assess_label([l]) for l in labels), key=lambda x: x.tier, default=Assessment(REVERSIBLE))
            return Prepared(title=f"Press {len(labels)} elements", detail=" → ".join(labels)[:300], icon="hand.tap",
                            assessment=worst, approval_title=f"Press {' → '.join(labels)[:80]}?")
        if a == "act":
            op = inp.get("op", "press")
            label, role = "", ""
            try:
                d = await ctx.hands.call("ax.describe", id=int(inp.get("id", 0)), _timeout=3)
                label, role = d.get("label", "") or d.get("value", ""), d.get("role", "")
            except HandsError:
                pass
            target = f"{role} “{label}”" if label else f"element [{inp.get('id')}]"
            title = {"press": f"Press {target}", "set_value": f"Fill {target}", "focus": f"Focus {target}"}.get(op, f"{op} {target}")
            detail = inp.get("value", "")[:200] if op == "set_value" else ""
            assessment = assess_label([label]) if op in ("press", "double_click", "confirm", "pick") and role in (
                "button", "menuitem", "link", "menubutton", "cell", "checkbox", "radiobutton", "image", "") else Assessment(REVERSIBLE)
            return Prepared(title=title, detail=detail, icon="hand.tap", assessment=assessment, approval_title=f"{title}?")
        return Prepared(title=f"ui {a}", assessment=Assessment(REVERSIBLE))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        h = ctx.hands
        a = inp.get("action")
        app = inp.get("app")
        where = {"app": app} if app else {}
        if a == "view":
            args = {"max_lines": int(inp.get("max_lines") or 80)}
            args.update({"root": int(inp["root"])} if inp.get("root") else where)
            r = await h.call("ax.view", _timeout=25, **args)
            return ToolOutput(untrusted(r["outline"], "app window"), f"{r.get('count', 0)} elements")
        if a == "read":
            args = {"all": bool(inp.get("all"))}
            args.update({"root": int(inp["root"])} if inp.get("root") else where)
            r, steady = await window.read(h, args)
            more = "\n(more text was cut; use root=<id> from ui view to read one part)" if r.get("truncated") else ""
            return ToolOutput(untrusted(r["text"] + more + ("" if steady else window.LOADING), "app window text"),
                              f"{r.get('chars', 0)} characters")
        if a == "snapshot":
            args = {"max_nodes": int(inp.get("max_nodes") or 300)}
            args.update({"root": int(inp["root"])} if inp.get("root") else where)
            r = await h.call("ax.snapshot", _timeout=25, **args)
            return ToolOutput(untrusted(r["outline"], "accessibility tree"), f"{r.get('nodes', 0)} elements")
        if a == "press":
            labels = [str(l) for l in (inp.get("labels") or [])]
            args = {"labels": labels, **where}
            if inp.get("role"):
                args["role"] = inp["role"]
            before = await window.before(h, where)
            base = await ctx.computer.baseline()
            try:
                r = await h.call("ax.press_labels", _timeout=30, **args)
            except HandsError as e:
                if "no control named" not in str(e):
                    raise
                offer = await self.outline(h, where, 50)
                return ToolOutput(untrusted(f"{e}\n\nWhat the window offers now:\n{offer}", "app window"), "no such control", ok=False)
            frames = r.get("frames") or []
            note = await self.effect(ctx, base, frames[-1] if frames else None, r.get("via") != "click", labels[-1] if labels else "")
            changed = await window.changes(h, where, before)
            return ToolOutput(untrusted(f"pressed {' → '.join(r.get('pressed', []))}{note}{changed}", "app window"),
                              f"{len(r.get('pressed', []))} pressed")
        if a == "find":
            args = {"label": inp.get("label", ""), **where}
            if inp.get("role"):
                args["role"] = inp["role"]
            r = await h.call("ax.find", _timeout=15, **args)
            row = lambda m: f"[{m['id']}] {m['role']} “{m['label']}”" + (f" = “{m['value']}”" if m.get("value") else "")
            rows = [row(m) for m in r.get("matches", [])]
            if rows:
                return ToolOutput(untrusted("\n".join(rows), "app window"), f"{len(rows)} match(es)")
            close = [row(m) for m in r.get("close", [])]
            text = f"Nothing named “{inp.get('label', '')}”."
            if close:
                text += " Closest:\n" + "\n".join(close)
            else:
                text += "\nWhat the window offers now:\n" + await self.outline(h, where, 50)
            return ToolOutput(untrusted(text, "app window"), "0 match(es)")
        if a == "act" and inp.get("ids"):
            before = await window.before(h, where)
            done = []
            for i in inp["ids"][:40]:
                try:
                    await h.call("ax.act", _timeout=20, id=int(i), op=inp.get("op", "press"))
                except HandsError as e:
                    return await self.lost(h, where, e, f"pressed {len(done)} of {len(inp['ids'])} before that")
                done.append(str(i))
            changed = await window.changes(h, where, before)
            return ToolOutput(untrusted(f"pressed {len(done)} elements in order{changed}", "app window"), f"{len(done)} pressed")
        if a == "act":
            args = {"id": int(inp.get("id", 0)), "op": inp.get("op", "press")}
            if "value" in inp:
                args["value"] = inp["value"]
            pressing = args["op"] in ("press", "double_click", "right_click", "pick", "confirm")
            label = ""
            if pressing:
                try:
                    d = await h.call("ax.describe", id=args["id"], _timeout=3)
                    label = d.get("label") or d.get("value") or ""
                except HandsError:
                    pass
            before = await window.before(h, where) if args["op"] not in ("focus", "scroll_into_view") else None
            base = await ctx.computer.baseline() if pressing else None
            try:
                r = await h.call("ax.act", _timeout=20, **args)
            except HandsError as e:
                return await self.lost(h, where, e)
            note = await self.effect(ctx, base, r.get("frame"), r.get("via") == "ax", label) if pressing else ""
            bits = [f"ok via {r.get('via')}" + note]
            if "value" in r:
                bits.append(f"value now: {r['value']!r}")
            changed = await window.changes(h, where, before) if before is not None else ""
            return ToolOutput(untrusted("; ".join(bits) + changed, "app window"), bits[0][:120])
        if a == "menu":
            args = {"path": inp.get("path") or [], "list": bool(inp.get("list")), **where}
            seen = None if args["list"] else await window.before(h, where)
            r = await h.call("ax.menu", _timeout=15, **args)
            if "items" in r:
                return ToolOutput(f"{' › '.join(r.get('path', [])) or 'menu bar'}:\n" + "\n".join(r["items"]), f"{len(r['items'])} items")
            changed = await window.changes(h, where, seen)
            return ToolOutput(untrusted(f"pressed {' › '.join(r.get('pressed', []))}{changed}", "app window"), "pressed")
        if a == "find_text":
            args = {"query": inp["query"]} if inp.get("query") else {}
            r = await h.call("screen.find_text", _timeout=20, **args)
            await ctx.computer.ensure()
            rows = []
            for it in r.get("items", [])[:80]:
                cx, cy = ctx.computer.to_model(it["center"])
                rows.append(f"\"{it['text']}\" at ({cx}, {cy})")
            return ToolOutput(untrusted("\n".join(rows), "screen text") if rows else "no matching text on screen", f"{len(rows)} matches")
        return ToolOutput(f"unknown action {a}", ok=False)

    @staticmethod
    async def outline(h, where: dict, lines: int) -> str:
        r = await window.look(h, where, numbered=True, max_lines=lines)
        return r.get("outline", "") if r else "(the window can't be read)"

    async def lost(self, h, where: dict, e: HandsError, done: str = "") -> ToolOutput:
        if not any(w in str(e) for w in ("is gone", "unknown or stale", "-25202", "no frame")):
            raise e
        text = f"{e}" + (f" ({done})" if done else "") + "\n\nWhat the window offers now:\n" + await self.outline(h, where, 50)
        return ToolOutput(untrusted(text, "app window"), "element gone", ok=False)

    @staticmethod
    async def effect(ctx: ToolContext, base: tuple | None, frame: list | None, by_ax: bool, label: str) -> str:
        if not base:
            return ""
        await asyncio.sleep(0.6)
        after = await ctx.computer.signature()
        if not after:
            return ""
        await ctx.computer.ensure()
        ch = ctx.computer.change(base[0], after, live=base[1])
        if ch.changed >= MIN_CHANGED or ch.target_moving or not (by_ax and frame and len(frame) == 4):
            return "; " + describe_change(ch, "the element you pressed", "look at the window again (ui view) before saying it worked")
        x, y = ctx.computer.to_model([frame[0] + frame[2] / 2, frame[1] + frame[3] / 2])
        if assess_label([label]).tier >= DESTRUCTIVE:
            return (f"; nothing visible changed. This app may ignore accessibility presses on this control; because “{label}” can "
                    f"change or send something, it wasn't retried — click it with the mouse yourself if it should have worked "
                    f"(computer left_click at ({x}, {y})).")
        await ctx.hands.call("input.click", point=[frame[0] + frame[2] / 2, frame[1] + frame[3] / 2])
        await asyncio.sleep(0.6)
        again = await ctx.computer.signature()
        ch2 = ctx.computer.change(base[0], again, live=base[1]) if again else ch
        return ("; the app ignored the accessibility press, so it was clicked with the mouse at its position: "
                + describe_change(ch2, "the element", "look at the window again (ui view)"))
