from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from .policy import DESTRUCTIVE, READ, REVERSIBLE, Assessment
from .skills import SkillStore, slug
from . import terminal
from .terminal import TERMINAL_BUNDLES, interactive, keep, tidy_cwd
from .tools.base import Prepared, Tool, ToolContext, ToolOutput

TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"}
BROWSERS = {"com.google.Chrome", "com.google.Chrome.canary", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser",
            "com.vivaldi.Vivaldi", "org.chromium.Chromium", "com.apple.Safari"}
ADDRESS_BAR = re.compile(r"address|smart search|search or enter", re.I)
SECRET_PARAM = "password"


def teach_dir(home: Path) -> Path:
    return home / "teach"


def latest_recording(home: Path) -> Path | None:
    root = teach_dir(home)
    found = sorted((p for p in root.glob("*/recording.json")), key=lambda p: p.parent.name) if root.exists() else []
    return found[-1].parent if found else None


def role_name(role: str) -> str:
    r = (role or "").removeprefix("AX")
    return {"StaticText": "text", "TextField": "field", "TextArea": "text area", "PopUpButton": "pop-up menu", "MenuButton": "menu button",
            "MenuItem": "menu item", "MenuBarItem": "menu", "CheckBox": "checkbox", "RadioButton": "option", "ComboBox": "combo box",
            "SearchField": "search field", "SecureTextField": "password field", "Cell": "item", "Row": "row"}.get(r, r.lower() or "element")


STRUCTURAL = {"AXGroup", "AXWebArea", "AXScrollArea", "AXUnknown", "AXSplitGroup", "AXLayoutArea", "AXGenericElement", "AXImage", ""}
IDENTITY = ("label", "id", "text", "near")
COPY_KEYS = {"cmd+c", "cmd+x", "cmd+a"}
PLAIN_TEXT = {"AXTextField", "AXTextArea", "AXSecureTextField", "AXSearchField"}
COUNTER = re.compile(r"#\d+|\b\d{1,2}:\d{2}\b|\b\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\b|\bago\b", re.I)


def target_name(t: dict) -> str:
    label = t.get("label") or t.get("text") or t.get("id") or ""
    role = role_name(t.get("role", ""))
    if label:
        return f"{role} “{label}”"
    if t.get("near"):
        return f"{role} next to “{t['near']}”"
    return f"the {role}" if t.get("role") else "a spot"


def identified(t: dict) -> bool:
    return any(t.get(k) for k in IDENTITY)


def same_target(a: dict, b: dict) -> bool:
    if not a or not b or a.get("role") != b.get("role"):
        return False
    if identified(a) or identified(b):
        return all(a.get(k) == b.get(k) for k in IDENTITY)
    return bool(a.get("frame")) and a.get("frame") == b.get("frame")


def var_name(t: dict, taken: dict) -> str:
    base = slug(t.get("near") or t.get("label") or "copied").replace("-", "_")[:32] or "copied"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def menu_path(t: dict) -> list[str]:
    path = []
    from_bar = False
    for seg in t.get("path") or []:
        role, _, label = seg.partition(":")
        if role == "AXMenuBarItem" and label:
            path.append(label)
            from_bar = True
        elif role == "AXMenuItem" and label:
            path.append(label)
    if not from_bar or not t.get("label"):
        return []
    return path + [t["label"]]


def is_address_bar(app: dict, t: dict) -> bool:
    return app.get("bundle_id") in BROWSERS and t.get("role") in ("AXTextField", "AXComboBox") and bool(ADDRESS_BAR.search(t.get("label", "")))


def copies(step: dict) -> bool:
    if step["kind"] == "key":
        return step.get("combo") in ("cmd+c", "cmd+x")
    if step["kind"] == "menu":
        return any(re.search(r"\bcopy\b", p, re.I) for p in step.get("path", []))
    t = step.get("target") or {}
    return bool(re.search(r"\bcopy\b", f"{t.get('label', '')} {t.get('text', '')}", re.I))


SELECTION = STRUCTURAL | {"AXStaticText", "AXCell", "AXRow"}


def read_source(steps: list[dict], value: str, taken: dict, source: dict, app: dict) -> str:
    while steps and steps[-1]["kind"] == "key" and steps[-1].get("combo") in COPY_KEYS:
        steps.pop()
    removed = 0
    while steps and removed < 3 and steps[-1]["kind"] == "click":
        t = steps[-1].get("target") or {}
        if t.get("role") in SELECTION or same_target(t, source) or copies(steps[-1]):
            app = steps[-1].get("app") or app
            steps.pop()
            removed += 1
        else:
            break
    name = var_name(source, taken)
    target = {k: v for k, v in source.items() if k not in ("text", "offset") and not (k == "label" and str(v).strip() == value)}
    step = {"kind": "read", "app": app, "target": target, "var": name, "example": value}
    if source.get("page"):
        step["url"] = source["page"]
    steps.append(step)
    return name


def read_from_copy(steps: list[dict], value: str, taken: dict) -> str | None:
    j = len(steps) - 1
    while j >= 0 and steps[j]["kind"] == "key" and steps[j].get("combo") in COPY_KEYS:
        j -= 1
    src = steps[j] if j >= 0 and steps[j]["kind"] == "click" else None
    st = (src or {}).get("target") or {}
    shown = (st.get("text") or st.get("label") or "").strip()
    from_field = st.get("role") in PLAIN_TEXT and st.get("subrole") != "AXSecureTextField"
    if src and (from_field or (shown and (shown == value or (len(value) >= 3 and value in shown)))):
        del steps[j + 1:]
        while len(steps) >= 2 and steps[-2]["kind"] == "click" and same_target(steps[-2].get("target") or {}, st):
            steps.pop(-2)
        name = var_name(st, taken)
        target = {k: v for k, v in st.items() if k != "text" and not (k == "label" and not from_field and str(v).strip() == shown)}
        step = {"kind": "read", "app": src["app"], "target": target, "var": name, "example": value}
        for k in ("url", "shot"):
            if src.get(k):
                step[k] = src[k]
        steps[-1] = step
        return name
    act = next((x for x in reversed(steps) if x["kind"] in ("click", "key", "menu")), None)
    if act is None or not copies(act):
        return None
    name = var_name({}, taken)
    act["capture"], act["example"] = name, value
    return name


def build_steps(events: list[dict]) -> list[dict]:
    steps: list[dict] = []
    current = None
    skip_return = False
    opened: set[str] = set()
    taken: dict[str, str] = {}
    said: list[dict] = []

    def ensure_app(app: dict) -> None:
        nonlocal current
        b = (app or {}).get("bundle_id")
        if b and b != (current or {}).get("bundle_id"):
            steps.append({"kind": "app", "app": app})
            current = app

    def open_page(app: dict, url: str | None) -> None:
        b = app.get("bundle_id")
        if b in BROWSERS and b not in opened and url:
            steps.append({"kind": "open_url", "app": app, "url": url})
            opened.add(b)

    for i, e in enumerate(events):
        for st in reversed(steps):
            if "t" in st:
                break
            st["t"] = float(events[i - 1].get("t") or 0) if i else 0.0
        kind = e.get("kind")
        app = e.get("app") or current or {}
        if kind == "say":
            if str(e.get("text") or "").strip():
                start = float(e.get("t") or 0)
                said.append({"t": (start + float(e.get("end") or start)) / 2, "text": str(e["text"]).strip()})
            continue
        if kind == "app":
            continue
        if kind == "shell":
            cmd = str(e.get("command") or "").strip()
            busy = interactive(cmd)
            if busy or keep(cmd, int(e.get("exit") or 0)):
                step = {"kind": "shell", "app": e.get("app") or {}, "command": cmd, "cwd": tidy_cwd(str(e.get("cwd") or ""))}
                if busy:
                    step["interactive"] = True
                steps.append(step)
            continue
        if kind == "clipboard":
            value = (e.get("text") or "").strip()
            if value and e.get("source"):
                name = read_source(steps, value, taken, e["source"], app)
            else:
                name = read_from_copy(steps, value, taken) if value else None
            if name:
                taken[name] = value
            continue
        t = e.get("target") or {}
        prev = steps[-1] if steps else None
        if kind == "click":
            role = t.get("role", "")
            path = menu_path(t) if role == "AXMenuItem" else []
            if path:
                while steps and steps[-1]["kind"] in ("click", "menu") and (
                        (steps[-1]["kind"] == "click" and steps[-1].get("target", {}).get("role") in ("AXMenuBarItem", "AXMenuItem"))
                        or (steps[-1]["kind"] == "menu" and path[:len(steps[-1]["path"])] == steps[-1]["path"])):
                    steps.pop()
                ensure_app(app)
                steps.append({"kind": "menu", "app": app, "path": path, "shot": e.get("shot")})
                continue
            if t and role in STRUCTURAL and not identified(t):
                continue
            if t.get("file") and int(e.get("count") or 1) >= 2 and app.get("bundle_id") == "com.apple.finder":
                if prev and prev["kind"] == "click" and same_target(prev.get("target") or {}, t):
                    steps.pop()
                if steps and steps[-1]["kind"] == "app" and (steps[-1].get("app") or {}).get("bundle_id") == app.get("bundle_id"):
                    steps.pop()
                    current = None
                steps.append({"kind": "open_file", "app": app, "path": tidy_cwd(t["file"])})
                continue

            if role in ("AXTextField", "AXComboBox") and is_address_bar(app, t):
                continue
            if prev and prev["kind"] in ("click", "type") and same_target(prev.get("target") or {}, t):
                if prev["kind"] == "click" and int(e.get("count") or 1) >= 2:
                    prev["count"] = int(e["count"])
                    continue
                if role in TEXT_ROLES or role in STRUCTURAL or role == "AXStaticText":
                    continue
            ensure_app(app)
            page = t.get("page") or e.get("url")
            open_page(app, page)
            if t.get("shape") is not None and COUNTER.search(f"{t.get('label', '')} {t.get('text', '')}"):
                t = {**t, "by": "position"}
            step = {"kind": "click", "app": app, "target": t}
            if e.get("marked"):
                step["marked"] = True
            for k in ("button", "count", "shot", "form"):
                if e.get(k):
                    step[k] = e[k]
            if page:
                step["url"] = page
            steps.append(step)
        elif kind == "type":
            ensure_app(app)
            if is_address_bar(app, t):
                later = next((x.get("url") for x in events[i + 1:] if x.get("url") and (x.get("app") or {}).get("bundle_id") == app.get("bundle_id")), None)
                steps.append({"kind": "open_url", "app": app, "url": later or e.get("text", "")})
                opened.add(app.get("bundle_id"))
                skip_return = True
                continue
            while steps and steps[-1]["kind"] in ("click", "type") and same_target(steps[-1].get("target") or {}, t):
                steps.pop()
            page = t.get("page") or e.get("url")
            open_page(app, page)
            text = e.get("text", "")
            after = next((x for x in events[i + 1:] if x.get("kind") not in ("app", "clipboard")), None)
            if after and after.get("kind") == "key" and after.get("combo") in ("return", "enter") and text.endswith("\n"):
                text = text[:-1]
            step = {"kind": "type", "app": app, "target": t, "text": text}
            if e.get("secret"):
                step.update(secret=True, text="")
            if e.get("shot"):
                step["shot"] = e["shot"]
            if page:
                step["url"] = page
            steps.append(step)
        elif kind == "key":
            combo = e.get("combo", "")
            if skip_return and combo in ("return", "enter"):
                skip_return = False
                continue
            skip_return = False
            ensure_app(app)
            step = {"kind": "key", "app": app, "combo": combo}
            if int(e.get("repeat") or 1) > 1:
                step["repeat"] = int(e["repeat"])
            steps.append(step)
    steps = [s for s in steps if not (s["kind"] == "click" and (s.get("target") or {}).get("role") in PLAIN_TEXT and not s.get("capture"))]
    steps = [s for k, s in enumerate(steps) if not (s["kind"] == "click" and (s.get("app") or {}).get("bundle_id") in BROWSERS
                                                     and re.fullmatch(r"new tab", (s.get("target") or {}).get("label", ""), re.I)
                                                     and k + 1 < len(steps) and steps[k + 1]["kind"] == "open_url")]
    steps = [s for k, s in enumerate(steps) if not (s["kind"] == "app" and k + 1 < len(steps) and steps[k + 1]["kind"] == "app")]
    steps = [s for k, s in enumerate(steps) if not (s["kind"] == "key" and s.get("combo") in COPY_KEYS and not s.get("capture")
                                                     and k > 0 and steps[k - 1]["kind"] == "read")]
    steps = [st for k, st in enumerate(steps) if not bare_region(steps, k) and not near_miss(steps, k)]
    steps = page_jumps(steps)
    steps = [s for k, s in enumerate(steps) if not (s["kind"] == "open_url" and k + 1 < len(steps) and steps[k + 1]["kind"] == "open_url"
                                                     and (s.get("app") or {}).get("bundle_id") == (steps[k + 1].get("app") or {}).get("bundle_id"))]
    while steps and steps[-1]["kind"] == "app":
        steps.pop()
    while steps and steps[-1]["kind"] == "key" and steps[-1].get("combo") in COPY_KEYS and not steps[-1].get("capture"):
        steps.pop()
    for idx, st in enumerate(steps):
        name = st.get("var") or st.get("capture")
        value = taken.get(name or "", "")
        if name and len(value) >= 3:
            for k in range(idx + 1, len(steps)):
                steps[k] = substitute(steps[k], {name: value})
    for st in reversed(steps):
        if "t" in st:
            break
        st["t"] = float(events[-1].get("t") or 0) if events else 0.0
    attach_said(steps, said)
    for n, st in enumerate(steps, 1):
        st.pop("t", None)
        st["id"] = n
    return steps


def attach_said(steps: list[dict], said: list[dict]) -> None:
    times = []
    nxt = None
    for st in reversed(steps):
        if "t" in st:
            nxt = st["t"]
        times.append(nxt)
    times.reverse()
    for line in said:
        at = next((k for k, t in enumerate(times) if t is not None and t > line["t"]), None)
        if at is None and steps:
            steps[-1].setdefault("said_after", []).append(line["text"])
        elif at is not None:
            steps[at].setdefault("said", []).append(line["text"])


REGIONS = {"AXGroup", "AXLayoutArea", "AXGenericElement", "AXUnknown", "AXScrollArea", "AXSplitGroup", "AXWebArea", ""}


def bare_region(steps: list[dict], k: int) -> bool:
    s = steps[k]
    t = s.get("target") or {}
    if s["kind"] != "click" or t.get("role") not in REGIONS or t.get("id") or s.get("marked") or s.get("capture") or s.get("form"):
        return False
    f = t.get("frame") or []
    area = f[2] * f[3] if len(f) == 4 else 0
    if not (area >= 150000 or (area >= 20000 and not t.get("text"))):
        return False
    b = (s.get("app") or {}).get("bundle_id")
    nxt = next((x for x in steps[k + 1:] if (x.get("app") or {}).get("bundle_id") == b), None)
    if nxt is None:
        return True
    if nxt["kind"] == "key":
        return False
    here, there = s.get("url") or t.get("page"), nxt.get("url") or (nxt.get("target") or {}).get("page")
    if here and there and here.rstrip("/") != there.rstrip("/"):
        return False
    w1, w2 = t.get("window"), (nxt.get("target") or {}).get("window")
    return not (w1 and w2 and w1 != w2)


def fold(s: str) -> str:
    return " ".join(str(s or "").lower().split())


def inside(inner, outer) -> bool:
    if not (isinstance(inner, list) and isinstance(outer, list) and len(inner) == 4 and len(outer) == 4):
        return False
    return (inner[0] >= outer[0] - 2 and inner[1] >= outer[1] - 2 and inner[0] + inner[2] <= outer[0] + outer[2] + 2
            and inner[1] + inner[3] <= outer[1] + outer[3] + 2)


def near_miss(steps: list[dict], k: int) -> bool:
    s = steps[k]
    t = s.get("target") or {}
    if s["kind"] != "click" or t.get("role") not in ("AXCell", "AXRow", "AXGroup", "AXStaticText", "") or k + 1 >= len(steps):
        return False
    if s.get("marked") or s.get("form") or s.get("capture") or int(s.get("count") or 1) > 1:
        return False
    n = steps[k + 1]
    nt = n.get("target") or {}
    if n["kind"] != "click" or (n.get("app") or {}).get("bundle_id") != (s.get("app") or {}).get("bundle_id"):
        return False
    if (s.get("url") or t.get("page")) != (n.get("url") or nt.get("page")) or nt.get("role") in ("AXCell", "AXRow", "AXGroup", ""):
        return False
    a, b = fold(t.get("text") or t.get("label")), fold(nt.get("label") or nt.get("text"))
    return bool(a and b and (a == b or b in a)) or inside(nt.get("frame"), t.get("frame"))


def page_jumps(steps: list[dict]) -> list[dict]:
    out: list[dict] = []
    page: dict[str, str] = {}
    last: dict[str, str] = {}
    for s in steps:
        b = (s.get("app") or {}).get("bundle_id", "")
        if b in BROWSERS:
            if s["kind"] in ("click", "type", "read") and s.get("url"):
                if page.get(b) and page[b] != s["url"] and last.get(b) not in ("click", "key", "menu"):
                    out.append({"kind": "open_url", "app": s["app"], "url": s["url"]})
                page[b] = s["url"]
            elif s["kind"] == "open_url":
                page[b] = s.get("url", "")
            last[b] = s["kind"]
        out.append(s)
    return out


def produced(steps: list[dict]) -> list[str]:
    return [s.get("var") or s.get("capture") for s in steps if s.get("var") or s.get("capture")]


def describe(step: dict) -> str:
    app = (step.get("app") or {}).get("name", "")
    k = step.get("kind")
    if k == "shell":
        where = f" in {step['cwd']}" if step.get("cwd") else ""
        return f"Run `{step.get('command', '')}`{where}" + (" (interactive — needs someone at the keyboard)" if step.get("interactive") else "")
    if k == "open_file":
        return f"Open {step.get('path', '')}"
    keep = f", keeping what it copies as {{{step['capture']}}}" if step.get("capture") else ""
    if k == "app":
        return f"Open {app}"
    if k == "open_url":
        return f"Go to {step.get('url', '')}"
    if k == "menu":
        return f"Choose {' › '.join(step.get('path', []))} in {app}{keep}"
    if k == "key":
        rep = f" ×{step['repeat']}" if step.get("repeat") else ""
        return f"Press {step.get('combo', '')}{rep}{keep}"
    t = step.get("target") or {}
    if k == "read":
        where = f"the value next to “{t['near']}”" if t.get("near") else target_name(t)
        demo = f" ({step['example']} in the demo)" if step.get("example") and "{" not in str(step.get("example")) else ""
        return f"Read {where}{demo} in {app} into {{{step.get('var', '')}}}"
    if k == "type":
        if step.get("secret"):
            return f"Type the {step.get('param') or SECRET_PARAM} into {target_name(t)}"
        text = " ⏎ ".join(step.get("text", "").splitlines())
        shown = text if len(text) <= 80 else text[:77] + "…"
        return f"Type “{shown}” into {target_name(t)}"
    verb = {"right": "Right-click"}.get(step.get("button", ""), "Double-click" if int(step.get("count") or 1) >= 2 else "Click")
    where = f" in {app}" if app else ""
    place = " (or whatever is in that place in the list)" if t.get("shape") else ""
    marked = " (marked in the demo, not pressed then)" if step.get("marked") else " (submits the form — checked before pressing)" if step.get("commit") else ""
    return f"{verb} {target_name(t)}{where}{place}{keep}{marked}"


def render_steps(steps: list[dict]) -> str:
    out = []
    for s in steps:
        out += [f"   — you said: “{t}”" for t in s.get("said") or []]
        out.append(f"{s['id']}. {describe(s)}")
        out += [f"   — you said: “{t}”" for t in s.get("said_after") or []]
    return "\n".join(out)


SWAP_KEYS = {"target", "form", "text", "url", "page", "path", "label", "near", "window", "value", "id", "command", "cwd"}
QUIET_KEYS = {"window", "path", "page"}
URL_SEPS = set("/?#&=")
SLOT = re.compile(r"(\{[a-z0-9_]+\})")


def edge(ch: str, end: str, short: bool, idlike: bool = False) -> str:
    if not ch or not (end.isalnum() or end == "_"):
        return "alone"
    if idlike and not short and ch.isalnum() and ch.isdigit() != end.isdigit():
        return "joined"
    if ch.isalnum() or (short and ch == "_"):
        return "inside"
    if short:
        return "alone" if ch in URL_SEPS else "short"
    if ch in "-._":
        return "joined"
    return "alone"


def spots(text: str, value: str, whole: bool = True) -> list[tuple[int, int, str]]:
    if not value:
        return []
    if whole and text.strip() == value:
        i = text.index(value)
        return [(i, i + len(value), "whole")]
    short = len(value) <= 2
    idlike = bool(re.search(r"\d", value)) and bool(re.search(r"[^\W\d_]", value)) or bool(re.search(r"[^\w\s]", value))
    out, i = [], text.find(value)
    while i >= 0:
        j = i + len(value)
        sides = (edge(text[i - 1] if i else "", value[0], short, idlike), edge(text[j] if j < len(text) else "", value[-1], short, idlike))
        out.append((i, j, next((k for k in ("inside", "short", "joined") if k in sides), "alone")))
        i = text.find(value, j)
    return out


def place(text: str, name: str, value: str, found: list | None, where: tuple) -> str:
    out = []
    parts = SLOT.split(text)
    for part in parts:
        if SLOT.fullmatch(part):
            out.append(part)
            continue
        pos, pieces = 0, []
        for i, j, kind in spots(part, value, len(parts) == 1):
            if found is not None:
                found.append({"name": name, "value": value, "where": where, "kind": kind, "text": text})
            if kind in ("inside", "short"):
                continue
            pieces.append(part[pos:i] + "{" + name + "}")
            pos = j
        out.append("".join(pieces) + part[pos:])
    return "".join(out)


def substitute(value, params: dict[str, str], found: list | None = None, where: tuple = ()):
    if isinstance(value, str):
        for name, original in sorted(params.items(), key=lambda kv: -len(kv[1])):
            if original:
                value = place(value, name, original, found, where)
        return value
    if isinstance(value, list):
        return [substitute(v, params, found, where + (n,)) for n, v in enumerate(value)]
    if isinstance(value, dict):
        return {k: (substitute(v, params, found, where + (k,)) if k in SWAP_KEYS else v) for k, v in value.items()}
    return value


def spot_name(step: dict, where: tuple) -> str:
    keys = [w for w in where if isinstance(w, str)]
    if not keys:
        return ""
    top, last = keys[0], keys[-1]
    if top == "text":
        return "typed text"
    if top == "command":
        return "command"
    if top == "cwd":
        return "folder"
    if top == "path" and step.get("kind") == "open_file":
        return "file"
    if top == "url" or last == "page":
        return "page address"
    if top == "path":
        return "menu item"
    if top == "form":
        f = (step.get("form") or [{}])[where[1]] if len(where) > 1 and isinstance(where[1], int) else {}
        name = f.get("near") or f.get("label")
        return f"form field “{name}”" if name else f"form {role_name(f.get('role', ''))}"
    role = role_name((step.get("target") or {}).get("role", ""))
    return {"label": f"name of the {role}", "text": f"text of the {role}", "near": f"text beside the {role}", "id": f"identifier of the {role}"}.get(
        last, "window title")


def snippet(text: str, value: str, room: int = 28) -> str:
    i = text.find(value)
    if i >= 0 and len(text) > len(value) + 2 * room:
        a, b = max(0, i - room), min(len(text), i + len(value) + room)
        text = ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")
    return " ⏎ ".join(x.strip() for x in text.splitlines() if x.strip()) if "\n" in text else text


def placement_report(found: list[dict], ids: dict | None = None) -> tuple[list[str], list[str], list[str]]:
    placed: dict[str, dict[int, list[str]]] = {}
    joined, left = [], []
    for f in found:
        keys = [w for w in f["where"] if isinstance(w, str)]
        if keys[:1] == ["target"] and keys[-1] in QUIET_KEYS or keys[:1] == ["path"] and f["step"].get("kind") == "menu" \
                or keys[:1] == ["form"] and ("\n" in f["text"] or len(f["text"]) > 120):
            continue
        spot = spot_name(f["step"], f["where"])
        sid = (ids or {}).get(f["step"].get("id"), f["step"].get("id"))
        shown = snippet(f["text"], f["value"])
        if f["kind"] in ("inside", "short"):
            why = "inside a longer word" if f["kind"] == "inside" else "too short to swap outside a whole field or web address"
            clicked = f["step"].get("kind") == "click" and keys[:1] == ["target"] and keys[-1] in ("label", "text")
            row = (f"step {sid} always clicks the {role_name((f['step'].get('target') or {}).get('role', ''))} “{shown}”, whatever the "
                   f"inputs (it has {f['name']}'s “{f['value']}” {why})") if clicked else \
                f"step {sid} {spot} “{shown}” has {f['name']}'s “{f['value']}” ({why})"
            if row not in left:
                left.append(row)
            continue
        names = placed.setdefault(f["name"], {}).setdefault(sid, [])
        if spot not in names:
            names.append(spot)
        if f["kind"] == "joined":
            row = f"step {sid} {spot} “{shown}” → {f['name']} joined to other text"
            if row not in joined:
                joined.append(row)
    rows = [f"{n} → " + ", ".join(f"step {sid} ({', '.join(sp)})" for sid, sp in by.items()) for n, by in placed.items()]
    return rows, joined, left


def merged_edit(skill, source: Path, inp: dict) -> dict:
    try:
        prev = json.loads((source / "save.json").read_text())
    except (OSError, ValueError):
        prev = {}
    try:
        cur = json.loads((skill.path.parent / "replay.json").read_text())
    except (OSError, ValueError):
        cur = {}
    src_of = {int(s["id"]): int(s.get("src") or s["id"]) for s in cur.get("steps", [])}
    if not src_of:
        try:
            src_of = {int(s["id"]): int(s["id"]) for s in json.loads((source / "recording.json").read_text()).get("steps", [])}
        except (OSError, ValueError):
            src_of = {}
    params = {p["name"]: p for p in prev.get("params") or [] if p.get("name")}
    for p in inp.get("params") or []:
        if p.get("name"):
            params[p["name"]] = {**params.get(p["name"], {}), **p}
    out = {**prev, "name": skill.name, "params": list(params.values()),
           "description": str(inp.get("description") or prev.get("description") or skill.description),
           "drop": sorted(set(prev.get("drop") or []) | {src_of[int(x)] for x in inp.get("drop") or [] if int(x) in src_of})}
    if inp.get("stages"):
        out["stages"] = [{**g, "first": src_of.get(int(g.get("first") or 0), 0)} for g in inp["stages"] if isinstance(g, dict)]
    if inp.get("checks"):
        out["checks"] = (prev.get("checks") or []) + [{**c, "step": src_of.get(int(c.get("step") or 0), 0)} for c in inp["checks"]
                                                      if isinstance(c, dict)]
    if inp.get("notes"):
        out["notes"] = (prev.get("notes") or []) + [{**n, "step": src_of.get(int(n.get("step") or 0), 0)} for n in inp["notes"]
                                                    if isinstance(n, dict)]
    for key in ("tried", "lessons", "replay"):
        if key in inp:
            out[key] = inp[key]
    return out


def saved_knowledge(inp: dict) -> dict:
    return {k: inp[k] for k in ("notes", "tried", "lessons", "replay") if k in inp}


def step_span(value) -> str:
    if isinstance(value, list):
        nums = sorted(int(x) for x in value if str(x).strip().lstrip("-").isdigit())
        return f"{nums[0]}–{nums[-1]}" if len(nums) > 1 else str(nums[0]) if nums else ""
    return str(value or "").replace("-", "–").strip()


def knowledge_of(inp: dict, steps: list[dict], drop: set[int]) -> dict:
    tried = []
    for t in inp.get("tried") or []:
        if not isinstance(t, dict) or not str(t.get("what") or "").strip():
            continue
        tried.append({"steps": step_span(t.get("steps")), "what": str(t["what"]).strip(), "result": str(t.get("result") or "").strip()})
    lessons = [str(x).strip() for x in inp.get("lessons") or [] if str(x).strip()]
    elsewhere = [f"(around step {s['id']}) {line}" for s in steps if s.get("id") in drop
                 for line in (s.get("said") or []) + (s.get("said_after") or [])]
    elsewhere += [f"(around dropped step {n.get('step')}) {str(n['text']).strip()}" for n in inp.get("notes") or []
                  if isinstance(n, dict) and int(n.get("step") or 0) in drop and str(n.get("text") or "").strip()]
    out = {}
    if tried:
        out["tried"] = tried
    if lessons:
        out["lessons"] = lessons
    if elsewhere:
        out["also_said"] = elsewhere
    return out


class TeachTool(Tool):
    name = "teach"
    description = (
        "Learn a task by watching the user do it once. `start` (task: what they'll show) begins recording their clicks, typing (final "
        "field values; password fields are never recorded), shortcuts and app switches while they work; it keeps going after your reply. "
        "`stop` ends it and returns the steps and proposed stages. `save` turns the latest recording into a skill: name, description, "
        "params (values from the demo that will change next time: [{name, value, description}]), drop (step numbers that were noise), "
        "stages ([{first, goal}]: the step number each stage of the task starts at and what it achieves, in the user's terms), checks "
        "(optional extra checkpoints: [{step, type: page|value|field|exists, url|name+pattern|target+equals, when: before|after, why}]). "
        "What the user says out loud while you watch is kept on the timeline (shown as “you said” at stop) and becomes notes on the "
        "steps; `note` (text, while watching) adds something they typed or asked you to note. More `save` fields, for any kind of "
        "task: notes ([{step, text}] — extra things to keep in mind at a step), tried ([{steps, what, result}] — other ways the user "
        "tried in the demo and what happened; drop those steps from the replay), lessons (general takeaways: what worked, how to "
        "tell it worked), replay (false when the demo has no single path worth replaying — the path depends on what turns up — so "
        "the skill is saved as guidance instead). "
        "`mark` (while watching) records the control under the user's pointer as a step without pressing it — for a final "
        "Submit/Send/Pay they don't want to trigger during the demo. `save` with edit=true and an existing skill's name changes it later "
        "from its stored recording (drop uses the skill's own step numbers; params/stages/description override). `terminal` (setting: "
        "on|off|status) records zsh commands as steps while watching — it adds one line to ~/.zshrc, so only when the user wants it. `status`."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["start", "stop", "save", "mark", "note", "status", "terminal"]},
            "text": {"type": "string"},
            "notes": {"type": "array", "items": {"type": "object", "properties": {
                "step": {"type": "integer"}, "text": {"type": "string"}}, "required": ["step", "text"]}},
            "tried": {"type": "array", "items": {"type": "object", "properties": {
                "steps": {"type": "string"}, "what": {"type": "string"}, "result": {"type": "string"}}, "required": ["what"]}},
            "lessons": {"type": "array", "items": {"type": "string"}},
            "replay": {"type": "boolean"},
            "edit": {"type": "boolean"},
            "setting": {"type": "string", "enum": ["on", "off", "status"]},
            "task": {"type": "string"},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "params": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "value": {"type": "string"}, "description": {"type": "string"}}, "required": ["name"]}},
            "drop": {"type": "array", "items": {"type": "integer"}},
            "stages": {"type": "array", "items": {"type": "object", "properties": {
                "first": {"type": "integer"}, "goal": {"type": "string"}}, "required": ["first", "goal"]}},
            "checks": {"type": "array", "items": {"type": "object"}},
        },
        "required": ["action"],
    }

    def __init__(self, store: SkillStore):
        self.store = store

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action")
        if a == "terminal" and inp.get("setting") == "on":
            return Prepared(title="Record terminal commands while watching", icon="terminal",
                            detail=f"Adds this line to {terminal.zshrc()}:\n{terminal.source_line(ctx.cfg.home)}",
                            assessment=Assessment(DESTRUCTIVE, "changes your shell startup file (~/.zshrc)"),
                            approval_title="Let Jarvis record terminal commands while it watches you?")
        titles = {"start": "Start watching your steps", "stop": "Stop watching", "save": f"Save skill “{slug(inp.get('name') or 'skill')}”",
                  "status": "Check the recording", "mark": "Mark the control under your pointer", "terminal": "Terminal recording",
                  "note": "Add a note to the recording"}
        if a == "save" and inp.get("edit"):
            titles["save"] = f"Update skill “{slug(inp.get('name') or 'skill')}”"
        tier = READ if a == "status" or (a == "terminal" and inp.get("setting") != "off") else REVERSIBLE
        return Prepared(title=titles.get(a, "Teach"), detail=str(inp.get("task") or inp.get("description") or ""), icon="record.circle",
                        assessment=Assessment(tier))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        home = ctx.cfg.home
        if a == "start":
            if ctx.no_screen or getattr(ctx, "subtask", False):
                return ToolOutput("Watching needs the user's screen; it can't run from a background helper or routine.", ok=False)
            root = teach_dir(home)
            if root.exists():
                for old in root.iterdir():
                    if old.is_dir() and time.time() - old.stat().st_mtime > 86400:
                        shutil.rmtree(old, ignore_errors=True)
            folder = root / time.strftime("%Y%m%d-%H%M%S")
            await ctx.hands.call("watch.start", dir=str(folder))
            (folder / "task.txt").write_text(str(inp.get("task") or ""))
            (folder / "started.txt").write_text(str(time.time()))
            terminal.begin(home, folder)
            return ToolOutput("Watching now. Tell the user to do the task the way they normally would, and to say “stop watching” (or use "
                              "the red menu-bar icon) when done. Recording continues after this reply.", "watching")
        if a == "terminal":
            setting = str(inp.get("setting") or "status")
            if setting == "on":
                return ToolOutput(f"Terminal recording is on: {terminal.install(home)}. Commands in new terminal windows (zsh) are recorded "
                                  "while Jarvis watches — command, folder and exit code — and replayed as steps that must succeed. Already "
                                  "open windows need `source ~/.zshrc` or a new window.", "terminal on")
            if setting == "off":
                return ToolOutput(f"Terminal recording is off: {terminal.uninstall(home)}.", "terminal off")
            return ToolOutput(f"Terminal recording is {'on' if terminal.installed(home) else 'off'}.", "status")
        if a == "mark":
            r = await ctx.hands.call("watch.mark")
            t = r.get("target") or {}
            return ToolOutput(f"Marked {target_name(t)} in {(r.get('app') or {}).get('name', 'the app')} as a step (not pressed). It runs for real "
                              "when the skill is replayed. Watching continues.", "marked")
        if a == "note":
            text = str(inp.get("text") or "").strip()
            if not text:
                return ToolOutput("note needs the text to keep", ok=False)
            await ctx.hands.call("watch.note", text=text)
            return ToolOutput(f"Noted on the recording: “{text}”. Watching continues.", "noted")
        if a == "status":
            s = await ctx.hands.call("watch.status")
            return ToolOutput(f"{'Watching' if s.get('active') else 'Not watching'}: {s.get('count', 0)} events so far.", "status")
        if a == "stop":
            terminal.end(home)
            r = await ctx.hands.call("watch.stop", _timeout=20)
            folder = Path(r.get("dir") or "")
            if not r.get("dir") or not folder.exists():
                return ToolOutput("There's no recording to stop. Start one with teach start.", ok=False)
            try:
                started = float((folder / "started.txt").read_text())
            except (OSError, ValueError):
                started = time.time() - float(r.get("seconds") or 0)
            shell = terminal.events(folder, started)
            raw = sorted(r.get("events") or [], key=lambda e: float(e.get("t") or 0))
            steps = build_steps(terminal.merge(raw, shell))
            used_terminal = any((e.get("app") or {}).get("bundle_id") in TERMINAL_BUNDLES for e in raw)
            failed = sum(1 for e in shell if int(e.get("exit") or 0) != 0 and not interactive(e.get("command", "")))
            task = (folder / "task.txt").read_text() if (folder / "task.txt").exists() else ""
            (folder / "recording.json").write_text(json.dumps({"task": task, "seconds": r.get("seconds"), "steps": steps}, indent=2))
            if not steps:
                return ToolOutput("The recording has no steps (nothing was clicked or typed outside Jarvis).", "empty", ok=False)
            from .procedure import auto_stages
            reads = produced(steps)
            read_note = (f"\n\nValues the skill reads from the screen while it runs (copied in the demo) — these are NOT inputs: "
                         f"{', '.join('{' + v + '}' for v in reads)}.") if reads else ""
            proposed = "\n".join(f"- first {st['from']}: {st['goal']}" for st in auto_stages(steps))
            if used_terminal and not shell:
                read_note += ("\n\nThe user worked in a terminal, but terminal commands weren't recorded" + (
                    " (the terminal hook is set up, so the commands were probably typed in a window opened before it — a new window "
                    "picks it up)." if terminal.installed(home) else ". If they want commands recorded as steps, offer teach "
                    "terminal setting=on (adds one line to ~/.zshrc; they approve it)."))
            if failed:
                read_note += f"\n\n{failed} terminal command{'s' if failed != 1 else ''} that failed in the demo were left out."
            spoken = sum(len(s.get("said") or []) + len(s.get("said_after") or []) for s in steps)
            if spoken:
                read_note += (f"\n\nThe user spoke {spoken} time{'s' if spoken != 1 else ''} while working (“you said” lines). Use it: "
                              "reasons and intentions shape stage goals; things to keep in mind stay as notes on their steps (they're kept "
                              "automatically); remarks like “that didn't work” or “this is the one” tell you which tries failed.")
            return ToolOutput(f"Recorded {len(steps)} steps in {r.get('seconds', 0):.0f} s:\n{render_steps(steps)}{read_note}\n\n"
                              f"Proposed stages:\n{proposed}\n\nFirst look at the shape of the demo. If the user went one way, save it as below. "
                              "If they tried several ways before one worked (or went back and redid parts), keep only the way that worked as the "
                              "replay: drop the other tries' steps and describe each in tried (what, result), and put what was learned in "
                              "lessons. If there's no single path worth replaying because each time depends on what turns up, save with "
                              "replay=false: it keeps what worked, what didn't and the user's words as guidance.\n\nNext: teach save "
                              "with a clear name and description; list as params only the values the user chooses each time (typed or "
                              "picked, like a branch or environment name — the tool turns them into inputs everywhere they appear), and "
                              "drop steps that were noise. Give stages: keep or adjust the split above and write each goal as what that part "
                              "of the task achieves (e.g. “Find the server's address”), so a later run that hits something new can reach the "
                              "goal its own way. Checkpoints (the page or window each step lands on, the shape of values read, the form showing "
                              "this run's values before a marked step) are added automatically. Password fields become a secret input that is "
                              "asked for at run time. If the demo ended by cancelling instead of submitting (to avoid a real run), drop the "
                              "cancel steps and tell the user that next time they can hover over the real button and say “mark this” while "
                              "you watch.",
                              f"{len(steps)} steps")
        if a == "save":
            from .procedure import (add_checks, apply_stages, author_checks, authored, describe_check, direct_jumps, mark_commit,
                                    render_body)
            name = str(inp.get("name") or "").strip()
            edit = bool(inp.get("edit"))
            if edit:
                existing = self.store.get(name)
                folder = existing.path.parent / "source" if existing else None
                if not folder or not (folder / "recording.json").exists():
                    return ToolOutput(f"“{name}” has no stored recording to edit; record it again with teach start.", ok=False)
                inp = merged_edit(existing, folder, inp)
                name = existing.name
            else:
                folder = latest_recording(home)
                if not folder:
                    return ToolOutput("There's no finished recording to save; use teach start and stop first.", ok=False)
            desc = str(inp.get("description") or "").strip()
            if not name or not desc:
                return ToolOutput("save needs a name and a description", ok=False)
            data = json.loads((folder / "recording.json").read_text())
            drop = {int(x) for x in inp.get("drop") or []}
            authored_notes = [n for n in inp.get("notes") or [] if isinstance(n, dict) and str(n.get("text") or "").strip()]
            knowledge = knowledge_of(inp, data.get("steps", []), drop)
            steps = [s for s in data.get("steps", []) if s.get("id") not in drop]
            for st in steps:
                said = (st.pop("said", None) or []) + (st.pop("said_after", None) or [])
                mine = [str(n["text"]).strip() for n in authored_notes if int(n.get("step") or 0) == st.get("id")]
                if said or mine:
                    st["notes"] = said + mine
            replay = inp.get("replay") is not False
            if not replay:
                return self.save_guide(name, desc, steps, knowledge, folder, data, inp, drop, edit, home)
            raw_params = [p for p in inp.get("params") or [] if p.get("name") and not p.get("secret")]
            params = list(raw_params)
            reads = set(produced(steps))
            params = [p for p in params if slug(p["name"]).replace("-", "_") not in reads]
            mapping = {slug(p["name"]).replace("-", "_"): str(p.get("value") or "") for p in params}
            found: list[dict] = []
            placed_steps = []
            for st in steps:
                mine: list[dict] = []
                placed_steps.append(substitute(st, mapping, mine))
                found += [{**f, "step": st} for f in mine]
            steps = placed_steps
            for st in steps:
                tg = st.get("target") or {}
                if "{" in f"{tg.get('label', '')}{tg.get('text', '')}":
                    tg.pop("shape", None)
                    tg.pop("nth", None)
            steps, jumps = direct_jumps(steps)
            for st in steps:
                st["src"] = int(st.get("id") or 0)
            old_ids = [st["src"] for st in steps]
            text = json.dumps(steps, ensure_ascii=False)
            unused = [p["name"] for p in params if "{" + slug(p["name"]).replace("-", "_") + "}" not in text]
            params = [p for p in params if p["name"] not in unused]
            secrets = [s for s in steps if s.get("secret")]
            if secrets and SECRET_PARAM not in mapping:
                params.append({"name": SECRET_PARAM, "description": "asked for when the skill runs; never saved", "secret": True})
            for n, s in enumerate(steps, 1):
                s["id"] = n
                if s.get("secret"):
                    s["text"] = "{" + SECRET_PARAM + "}"

            def renumber(old: int, exact: bool) -> int:
                return next((k for k, o in enumerate(old_ids, 1) if (o == old if exact else o >= old)), 0)

            author_checks([{**c, "step": renumber(int(c.get("step") or 0), True)} for c in inp.get("checks") or [] if isinstance(c, dict)], steps)
            mark_commit(steps)
            add_checks(steps)
            for s in steps:
                s.pop("form", None)
            goals = [{**g, "first": renumber(int(g.get("first") or 0), False)} for g in inp.get("stages") or [] if isinstance(g, dict)]
            stages = apply_stages(steps, authored(goals, steps))
            inputs = [{"name": slug(p["name"]).replace("-", "_"), "description": p.get("description", ""), "example": p.get("value", ""),
                       **({"secret": True} if p.get("secret") else {})} for p in params]
            variations = []
            old_spec = self.store.dir / slug(name) / "replay.json"
            if old_spec.exists():
                try:
                    old = json.loads(old_spec.read_text()).get("variations") or []
                    variations = old if edit else [{k: v for k, v in x.items() if k != "stage"} for x in old]
                except (OSError, ValueError, AttributeError):
                    variations = []
            reads = produced(steps)
            skill = self.store.save(name, desc, render_body(desc, inputs, steps, stages, variations, knowledge))
            out = skill.path.parent
            shots = out / "shots"
            shutil.rmtree(shots, ignore_errors=True)
            for s in steps:
                src = folder / s["shot"] if s.get("shot") else None
                if src and src.exists():
                    shots.mkdir(exist_ok=True)
                    shutil.copy(src, shots / src.name)
                    s["shot"] = f"shots/{src.name}"
                else:
                    s.pop("shot", None)
            (out / "replay.json").write_text(json.dumps({"version": 3, "recorded": data.get("recorded") or folder.name, "goal": desc,
                                                         "params": inputs, "stages": stages, "variations": variations,
                                                         **({"knowledge": knowledge} if knowledge else {}), "steps": steps}, indent=2))
            keep_source(out, folder, data, inp, desc, raw_params, drop, edit, home, skill.name)
            checks = [f"{s['id']}: {describe_check(c)}" for s in steps for c in s.get("expect") or []]
            rows, joined, left = placement_report(found, {o: k for k, o in enumerate(old_ids, 1)})
            names = ", ".join(i["name"] for i in inputs) or "none"
            extra = f"; it reads {', '.join(reads)} from the screen itself" if reads else ""
            skipped = f" Not made inputs (they're read during the task or don't appear in it): {', '.join(unused)}." if unused else ""
            staged = "; ".join(f"{k}. {st['goal']} ({st['from']}–{st['to']})" for k, st in enumerate(stages, 1))
            report = ""
            if rows:
                report += "\nInputs placed: " + "; ".join(rows) + "."
            if jumps:
                report += "\nShortened: " + "; ".join(jumps) + "."
            if joined:
                report += ("\nJoined to other text (fine if that text changes along with the input; otherwise save again with the whole "
                           "value as its own input): " + "; ".join(joined[:8]) + ".")
            if left:
                report += ("\nNeeds a decision — left as recorded: " + "; ".join(left[:8]) + ". Unless that really is the same every "
                           "time, save again now with the whole value (e.g. the full item name) as its own input; don't leave it.")
            commit = next((s for s in steps if s.get("commit")), None)
            if commit:
                before = [describe_check(c) for c in commit.get("expect") or [] if c.get("when") == "before"]
                report += (f"\nStep {commit['id']} ({target_name(commit.get('target') or {})}) submitted the form in the demo, so each run "
                           + (f"checks it first ({'; '.join(before)}) and " if before else "") + "asks before pressing it, unless the user "
                           "chooses to always allow it.")
            tail = AFTER_SAVE
            return ToolOutput(f"{'Updated' if edit else 'Saved'} skill “{skill.name}” with {len(steps)} recorded steps in {len(stages)} stages "
                              f"({staged}) and {len(checks)} checkpoints (inputs: {names}{extra}).{skipped}{report}{learned_line(knowledge)}\n{tail}",
                              skill.name, created=(str(skill.path),))
        return ToolOutput(f"unknown action {a}", ok=False)

    def save_guide(self, name: str, desc: str, steps: list[dict], knowledge: dict, folder: Path, data: dict, inp: dict,
                   drop: set[int], edit: bool, home: Path) -> ToolOutput:
        from .procedure import render_guide
        skill = self.store.save(name, desc, render_guide(desc, steps, knowledge))
        out = skill.path.parent
        (out / "replay.json").unlink(missing_ok=True)
        shutil.rmtree(out / "shots", ignore_errors=True)
        raw_params = [p for p in inp.get("params") or [] if p.get("name") and not p.get("secret")]
        keep_source(out, folder, data, inp, desc, raw_params, drop, edit, home, skill.name)
        return ToolOutput(f"{'Updated' if edit else 'Saved'} “{skill.name}” as guidance, not a replay: {len(steps)} reference steps"
                          f"{learned_line(knowledge)}\n{AFTER_SAVE}", skill.name, created=(str(skill.path),))


def learned_line(knowledge: dict) -> str:
    parts = []
    if knowledge.get("lessons"):
        parts.append(f"{len(knowledge['lessons'])} lesson{'s' if len(knowledge['lessons']) != 1 else ''}")
    if knowledge.get("tried"):
        parts.append(f"{len(knowledge['tried'])} other way{'s' if len(knowledge['tried']) != 1 else ''} tried")
    if knowledge.get("also_said"):
        parts.append(f"{len(knowledge['also_said'])} remark{'s' if len(knowledge['also_said']) != 1 else ''} from dropped steps")
    return f"\nAlso kept: {', '.join(parts)}." if parts else ""


def keep_source(out: Path, folder: Path, data: dict, inp: dict, desc: str, raw_params: list, drop: set[int], edit: bool, home: Path,
                skill_name: str) -> None:
    source = out / "source"
    if not edit:
        shutil.rmtree(source, ignore_errors=True)
        source.mkdir()
        (source / "recording.json").write_text(json.dumps({**data, "recorded": folder.name}, indent=2))
        if (folder / "shots").exists():
            shutil.copytree(folder / "shots", source / "shots")
        (folder / "saved.txt").write_text(skill_name)
        for other in teach_dir(home).iterdir():
            if other.is_dir() and other != folder and (other / "recording.json").exists():
                shutil.rmtree(other, ignore_errors=True)
    (source / "save.json").write_text(json.dumps({"description": desc, "params": raw_params, "drop": sorted(drop),
                                                  "stages": [g for g in inp.get("stages") or [] if isinstance(g, dict)],
                                                  "checks": [c for c in inp.get("checks") or [] if isinstance(c, dict)],
                                                  **saved_knowledge(inp)}, indent=2))


AFTER_SAVE = ("Next: tell the user in 2–4 lines what was learned (stages, inputs, anything shortened or cleaned up) and that they "
              "can correct it in words (e.g. “drop step 5”, “the server name changes too”, “stage 2 is …”) — apply that with teach "
              "save edit=true and the same name, using the skill's own step numbers. Don't run or test the skill now: the task may "
              "not be repeatable yet, so it runs only when the user asks for it.")
