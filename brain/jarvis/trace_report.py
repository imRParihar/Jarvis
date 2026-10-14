from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .tools.computer import COMPUTER_ACTIONS

CATEGORIES = [
    ("system", "System prompt", "#7a8594"),
    ("tools", "Tool definitions", "#4d5b70"),
    ("recap", "Carried from earlier commands", "#e0565b"),
    ("context", "Context: time, app, page", "#6b8fd6"),
    ("request", "Your words", "#3d6fd6"),
    ("reply", "Model's earlier replies", "#8a5cd1"),
    ("calls", "Model's tool calls", "#b892e8"),
    ("browser", "Browser page control", "#1f9d63"),
    ("ui", "Accessibility (ui)", "#17a2a2"),
    ("computer", "Screen tool text", "#d9822b"),
    ("shell", "Shell", "#8b5a2b"),
    ("files", "Files", "#c9a227"),
    ("applescript", "AppleScript", "#d6559a"),
    ("apps", "Apps", "#7fa832"),
    ("web", "Web search and fetch", "#2aa7c9"),
    ("connector", "Connectors", "#5b5fd6"),
    ("jarvis", "Memory, skills, routines", "#8796ad"),
    ("other", "Other", "#a0a0a0"),
]
CAT = {k: (label, color) for k, label, color in CATEGORIES}
LOCAL_TOOLS = {"browser", "ui", "computer", "shell", "files", "applescript", "apps", "system", "memory", "skill", "routine", "confirm",
               "ask_user", "delegate_code", "connector", "escalate"}
RECAP_BLOCK = re.compile(r"<recent_conversation[^>]*>\n?(.*?)\n?</recent_conversation>\s*", re.S)
CONTEXT_BLOCK = re.compile(r"<context>\n?(.*?)\n?</context>\s*", re.S)


@dataclass
class Item:
    cat: str
    label: str
    chars: int
    text: str
    img: dict | None = None


def _n(v) -> str:
    return f"{int(v or 0):,}"


def tool_category(name: str) -> str:
    name = (name or "").removeprefix("mcp__jarvis__")
    if name in ("WebSearch", "WebFetch", "web_search", "web_fetch"):
        return "web"
    if name in COMPUTER_ACTIONS or name == "computer":
        return "computer"
    if name in ("memory", "skill", "routine", "confirm", "ask_user", "escalate"):
        return "jarvis"
    if name == "system":
        return "applescript"
    if name in CAT:
        return name
    if "__" in name or name not in LOCAL_TOOLS:
        return "connector"
    return "other"


def split_user_turn(text: str) -> list[tuple[str, str, str]]:
    parts = []
    m = RECAP_BLOCK.search(text)
    if m:
        parts.append(("recap", "Recap of earlier commands", m.group(1)))
        text = text[:m.start()] + text[m.end():]
    m = CONTEXT_BLOCK.search(text)
    if m:
        parts.append(("context", "Context", m.group(1)))
        text = text[:m.start()] + text[m.end():]
    if text.strip():
        parts.append(("request", "Your words", text.strip()))
    return parts


class Trace:
    def __init__(self, path: Path):
        self.path = path
        self.day = path.parent.name
        self.task: dict = {}
        self.end: dict = {}
        self.blobs: dict[str, dict] = {}
        self.msgs: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.events: list[dict] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = r.get("t")
            if t == "task":
                self.task = r
            elif t == "blob":
                self.blobs[r["id"]] = r
            elif t == "msg":
                self.msgs[r["id"]] = r["m"]
            elif t == "call":
                self.calls.append(r)
            elif t == "end":
                self.end = r
            else:
                self.events.append(r)
        self.names = self._tool_names()

    def text(self, v) -> str:
        if v is None:
            return ""
        if isinstance(v, str):
            return v
        if isinstance(v, dict) and "$ref" in v:
            return self.blobs.get(v["$ref"], {}).get("text", "")
        if isinstance(v, dict) and "$json" in v:
            return self.blobs.get(v["$json"], {}).get("text", "")
        return json.dumps(self.resolve(v), ensure_ascii=False, indent=1)

    def resolve(self, v):
        if isinstance(v, dict):
            if "$ref" in v or "$json" in v:
                return self.text(v)
            if "$img" in v:
                b = self.blobs.get(v["$img"], {})
                return f"[image {b.get('w')}×{b.get('h')}]"
            return {k: self.resolve(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.resolve(x) for x in v]
        return v

    def _tool_names(self) -> dict[str, str]:
        names: dict[str, str] = {}
        sources = list(self.msgs.values()) + [c.get("response") or {} for c in self.calls]
        for m in sources:
            if not isinstance(m, dict):
                continue
            for b in m.get("content") if isinstance(m.get("content"), list) else []:
                if isinstance(b, dict) and b.get("type") in ("tool_use", "server_tool_use") and b.get("id"):
                    name = b.get("name") or ""
                    if b.get("toolset_name") == "computer":
                        name = "computer"
                    inp = self.resolve(b.get("input")) if isinstance(b.get("input"), dict) else {}
                    action = inp.get("action") if isinstance(inp, dict) else None
                    names[b["id"]] = f"{name}|{action or (b.get('name') if name == 'computer' else '')}"
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(self.text(fn.get("arguments")) or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                names[tc.get("id", "")] = f"{fn.get('name', '')}|{args.get('action', '') if isinstance(args, dict) else ''}"
        return names

    def _label(self, tool_id: str) -> tuple[str, str]:
        name, _, action = self.names.get(tool_id, "tool|").partition("|")
        short = name.removeprefix("mcp__jarvis__")
        return tool_category(name), f"{short} · {action}" if action else short

    def items(self, m: dict) -> list[Item]:
        out: list[Item] = []
        role = m.get("role")
        content = m.get("content")

        def add_text(cat, label, v):
            t = self.text(v)
            if cat == "request" and role == "user":
                for c, lb, part in split_user_turn(t):
                    out.append(Item(c, lb, len(part), part))
                return
            out.append(Item(cat, label, len(t), t))

        def add_img(label, v):
            b = self.blobs.get(v.get("$img"), {})
            out.append(Item("image", f"{label} {b.get('w')}×{b.get('h')}", 0, "", b))

        if role == "system":
            add_text("system", "System prompt", content)
            return out
        if role == "tool":
            cat, label = self._label(m.get("tool_call_id", ""))
            for b in content if isinstance(content, list) else [content]:
                url = (b.get("image_url") or {}).get("url") if isinstance(b, dict) else None
                if isinstance(url, dict) and "$img" in url:
                    add_img(f"Image from {label}", url)
                else:
                    add_text(cat, f"Result · {label}", b.get("text") if isinstance(b, dict) and "text" in b else b)
            return out
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            add_text("calls", f"Call · {fn.get('name', '')}", fn.get("arguments"))
        if not isinstance(content, list):
            if content:
                add_text("request" if role == "user" else "reply", "Your words" if role == "user" else "Model text", content)
            return out
        for b in content:
            if not isinstance(b, dict):
                add_text("other", "Other", b)
                continue
            t = b.get("type")
            if t == "text":
                add_text("request" if role == "user" else "reply", "Your words" if role == "user" else "Model text", b.get("text"))
            elif t == "image" and "$img" in b:
                add_img("Image", b)
            elif t == "image_url":
                url = (b.get("image_url") or {}).get("url")
                if isinstance(url, dict) and "$img" in url:
                    add_img("Image", url)
            elif t in ("tool_use", "server_tool_use"):
                comp = b.get("toolset_name") == "computer"
                name = "computer · " + (b.get("name") or "") if comp else (b.get("name") or "").removeprefix("mcp__jarvis__")
                inp = self.resolve(b.get("input")) if isinstance(b.get("input"), dict) else b.get("input")
                if isinstance(inp, dict) and inp.get("action") and not comp:
                    name += f" · {inp['action']}"
                out.append(Item("calls", f"Call · {name}", len(json.dumps(inp, ensure_ascii=False)),
                                json.dumps(inp, ensure_ascii=False)))
            elif t == "tool_result":
                cat, label = self._label(b.get("tool_use_id", ""))
                inner = b.get("content")
                for c in inner if isinstance(inner, list) else [inner]:
                    if isinstance(c, dict) and c.get("type") == "image" and "$img" in c:
                        add_img(f"Screenshot from {label}", c)
                    else:
                        add_text(cat, f"Result · {label}", c.get("text") if isinstance(c, dict) and "text" in c else c)
            elif t in ("web_search_tool_result", "web_fetch_tool_result"):
                add_text("web", "Web results", json.dumps(self.resolve(b.get("content")), ensure_ascii=False))
            elif t in ("thinking", "redacted_thinking"):
                add_text("reply", "Model thinking", b.get("thinking") or b.get("data"))
            else:
                add_text("other", t or "block", json.dumps(self.resolve(b), ensure_ascii=False))
        return out

    def system_text(self, call: dict) -> str:
        s = call.get("system")
        if s is None:
            return ""
        if isinstance(s, list):
            return "\n\n".join(self.text(b.get("text")) if isinstance(b, dict) else self.text(b) for b in s)
        return self.text(s)

    def tools_chars(self, call: dict) -> int:
        return self.blobs.get((call.get("tools") or {}).get("$json"), {}).get("chars", 0) if call.get("tools") else 0

    def tool_names_of(self, call: dict) -> list[str]:
        if not call.get("tools"):
            return []
        try:
            tools = json.loads(self.text(call["tools"]))
        except json.JSONDecodeError:
            return []
        return [x.get("name") or (x.get("function") or {}).get("name") or x.get("type") or "?"
                for x in tools if isinstance(x, dict)] if isinstance(tools, list) else []

    def composition(self, call: dict) -> tuple[Counter, list[dict]]:
        comp: Counter = Counter()
        comp["system"] += len(self.system_text(call))
        comp["tools"] += self.tools_chars(call)
        images = []
        for mid in call.get("messages") or []:
            for it in self.items(self.msgs.get(mid, {})):
                if it.img is not None:
                    images.append(it.img)
                else:
                    comp[it.cat] += it.chars
        return comp, images

    def recap(self) -> str:
        if not self.calls:
            return ""
        for mid in self.calls[0].get("messages") or []:
            for it in self.items(self.msgs.get(mid, {})):
                if it.cat == "recap":
                    return it.text
        return ""


TOOL_OUTPUT = {"browser", "ui", "computer", "shell", "files", "applescript", "apps", "web", "connector", "jarvis", "other", "image"}
PREVIEW = 220


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def _img(tr: Trace, b: dict, rel_root: str) -> str:
    if not b.get("file"):
        return '<span class="muted">[image not saved]</span>'
    src = f"{rel_root}/{tr.day}/{b['file']}"
    return (f'<a href="{_e(src)}" target="_blank"><img class="shot" loading="lazy" src="{_e(src)}"></a>'
            f'<span class="muted small"> {b.get("w")}×{b.get("h")}</span>')


def _text(label: str, text: str, cls: str = "") -> str:
    head = f'<span class="lbl">{_e(label)}</span>'
    if len(text) <= PREVIEW:
        return f'<div class="line {cls}">{head} <span class="txt">{_e(text)}</span></div>'
    first = " ".join(text[:PREVIEW].split())
    return (f'<div class="line {cls}">{head} <span class="muted">{_n(len(text))} characters</span>'
            f'<details><summary>{_e(first)}…</summary><pre>{_e(text)}</pre></details></div>')


def _tokens(u: dict) -> str:
    write = f"to cache <b>{_n(u.get('cache_write'))}</b>"
    if u.get("cache_write_1h") or u.get("cache_write_5m"):
        write += f' <span class="muted">(1-hour {_n(u.get("cache_write_1h"))} · 5-minute {_n(u.get("cache_write_5m"))})</span>'
    return (f'<div class="tokens">Input: from cache <b>{_n(u.get("cache_read"))}</b> · {write} · uncached <b>{_n(u.get("input"))}</b>'
            f'<span class="sep">Output: <b>{_n(u.get("output"))}</b></span></div>')


def _reply(tr: Trace, c: dict) -> list[str]:
    resp = c.get("response") or {}
    out = []
    for it in tr.items({"role": "assistant", **resp}) if isinstance(resp, dict) else []:
        if it.cat == "calls":
            out.append(_text("→ " + it.label.removeprefix("Call · "), it.text, "call-out"))
        elif it.label == "Model thinking":
            if it.text.strip():
                out.append(_text("Thinking", it.text, "muted"))
        elif it.text.strip():
            out.append(_text("Said", it.text))
    return out or ['<div class="line muted">(no content)</div>']


def _fixed_parts(tr: Trace) -> tuple[str, str, list[str], int]:
    c = tr.calls[0]
    return tr.system_text(c), tr.text(c["tools"]) if c.get("tools") else "", tr.tool_names_of(c), tr.tools_chars(c)


def render_session(traces: list[Trace], rel_root: str = "..") -> str:
    traces = [t for t in traces if t.calls] or traces
    first = traces[0].task
    started = datetime.fromtimestamp(first.get("ts", 0)).strftime("%a %d %b %Y, %H:%M") if first.get("ts") else ""
    calls = sum(len(t.calls) for t in traces)
    cc = any(c.get("note") == "claude_code" for t in traces for c in t.calls)
    body = ['<p class="eyebrow">Jarvis · conversation trace</p>', f'<h1>{_e((first.get("text") or "")[:200])}</h1>',
            f'<p class="muted">{_e(started)} · {len(traces)} turn{"s" if len(traces) != 1 else ""} by you · {calls} model '
            f'call{"s" if calls != 1 else ""} · {_e(traces[-1].task.get("model") or "")}</p>']
    body.append('<div class="howto"><p><b>How to read this.</b> You type a turn; the model then works in a loop of calls. Each call '
                'receives the fixed part below plus everything shown above it in the same turn, and replies with a tool to run or its '
                'answer. A new turn starts fresh: only a short recap of earlier turns is carried over.</p>'
                '<p><b>Tokens</b> (numbers from the provider): <b>from cache</b> = sent before, billed at a fraction · <b>to cache</b> = '
                'new content, stored for the next call · <b>uncached</b> = billed in full · <b>output</b> = what the model wrote.</p>'
                + ('<p class="muted">Claude-login mode: Claude Code also adds its own instructions and built-in tools to every call. '
                   'They are counted in the tokens but not shown here.</p>' if cc else "") + '</div>')

    sys_text, tools_text, tool_names, tools_chars = _fixed_parts(traces[0]) if traces[0].calls else ("", "", [], 0)
    body.append(f'<details class="fixed"><summary><b>Fixed part, sent with every call</b> · system prompt {_n(len(sys_text))} characters'
                f' · {len(tool_names)} tool definitions {_n(tools_chars)} characters</summary>'
                f'<p class="small"><b>Tools:</b> {_e(", ".join(tool_names))}</p>'
                f'<details><summary>System prompt</summary><pre>{_e(sys_text)}</pre></details>'
                f'<details><summary>Tool definitions</summary><pre>{_e(tools_text)}</pre></details></details>')

    body.append('<div class="timeline">')
    prev_sys, prev_tools = sys_text, tools_text
    for k, tr in enumerate(traces, 1):
        when = datetime.fromtimestamp(tr.task.get("ts", 0)).strftime("%H:%M:%S") if tr.task.get("ts") else ""
        body.append(f'<div class="turn" id="t{k}"><div class="you"><div class="who">You · turn {k} · {when}</div>'
                    f'<div class="said">{_e(tr.task.get("text") or "")}</div>')
        if tr.calls:
            recap = tr.recap()
            body.append(_text("Carried from earlier turns", recap, "carry") if recap else
                        '<div class="line carry"><span class="lbl">Carried from earlier turns</span> <span class="muted">nothing</span></div>')
            ctx = next((it.text for mid in tr.calls[0].get("messages") or [] for it in tr.items(tr.msgs.get(mid, {}))
                        if it.cat == "context"), "")
            if ctx:
                body.append(_text("Context", ctx, "muted"))
            s, t, _, _ = _fixed_parts(tr)
            if k > 1 and s != prev_sys:
                body.append(_text("System prompt changed before this turn (memory, skills or connectors updated)", s, "warn"))
            if k > 1 and t != prev_tools:
                body.append('<div class="line warn">Tool definitions changed before this turn, so the cache started over.</div>')
            prev_sys, prev_tools = s, t
        body.append('</div>')
        prev: set[str] = set()
        for i, c in enumerate(tr.calls):
            ids = c.get("messages") or []
            new = [mid for mid in ids if mid not in prev]
            prev = set(ids)
            outputs = []
            for mid in new:
                m = tr.msgs.get(mid, {})
                if m.get("role") == "assistant":
                    continue
                for it in tr.items(m):
                    if it.img is not None:
                        outputs.append(f'<div class="line"><span class="lbl">{_e(it.label)}</span> {_img(tr, it.img, rel_root)}</div>')
                    elif it.cat in TOOL_OUTPUT or (i > 0 and it.cat == "request"):
                        outputs.append(_text(it.label, it.text))
            if outputs:
                body.append('<div class="tool"><div class="who">Tool results sent to the model</div>' + "".join(outputs) + '</div>')
            ts = datetime.fromtimestamp(c.get("ts", 0)).strftime("%H:%M:%S") if c.get("ts") else ""
            body.append(f'<div class="model"><div class="who">Model call {i + 1} · {ts}</div>{_tokens(c.get("usage") or {})}'
                        + "".join(_reply(tr, c)) + '</div>')
        u = tr.end.get("usage") or {}
        answer = tr.end.get("answer") or ""
        body.append(f'<div class="answer"><div class="who">Jarvis answered · turn {k}</div>'
                    f'<div class="said">{_e(answer) if answer else "<span class=muted>(no answer recorded)</span>"}</div>'
                    + (f'<div class="tokens small">Whole turn, as the provider reported it: from cache {_n(u.get("cache_read"))} · to cache '
                       f'{_n(u.get("cache_write"))} · uncached {_n(u.get("input"))} · output {_n(u.get("output"))}'
                       + (f' · cost ${tr.end["cost"]:.4f}' if isinstance(tr.end.get("cost"), (int, float)) else "") + '</div>' if u else "")
                    + '</div></div>')
    body.append('</div>')
    body.append(f'<p class="muted small">Saved from {len(traces)} trace file{"s" if len(traces) != 1 else ""} in '
                f'{_e(traces[0].path.parent.parent)}</p>')
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Jarvis conversation trace</title><style>{CSS}</style></head><body><main>' + "\n".join(body) + '</main></body></html>')


def build_session_report(paths: list[Path], root: Path, session_id: str) -> Path:
    out_dir = root / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    traces = sorted((Trace(p) for p in paths), key=lambda t: t.task.get("ts", 0))
    out = out_dir / f"conversation-{session_id}.html"
    out.write_text(render_session(traces, ".."), encoding="utf-8")
    return out


CSS = """
:root{--bg:#f6f7f9;--fg:#18212b;--muted:#5d6876;--line:#d9dee5;--card:#fff;--code:#eef1f5;--accent:#3446c9;--you:#3d6fd6;--model:#8a5cd1;--tool:#1f9d63;--answer:#c2410c;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#10151b;--fg:#e4e9ef;--muted:#98a3b0;--line:#2a3441;--card:#161d26;--code:#1b232d;--accent:#93a1ff;--you:#7ea2f0;--model:#b49af0;--tool:#4cc38a;--answer:#f08a5d;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 20px 80px}h1{font-size:1.5rem;line-height:1.25;margin:4px 0 4px}
.eyebrow{font:500 .75rem ui-monospace,Menlo,monospace;letter-spacing:.08em;text-transform:uppercase;color:var(--accent);margin:0}
.muted{color:var(--muted)}.small{font-size:.82rem}a{color:var(--accent)}
.howto{background:var(--code);border-radius:10px;padding:10px 14px;margin:14px 0;font-size:.9rem}.howto p{margin:4px 0}
.fixed{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:14px 0}
details summary{cursor:pointer}details details{margin-top:6px}
.timeline{margin-top:18px}.turn{margin-bottom:26px}
.you,.model,.tool,.answer{background:var(--card);border:1px solid var(--line);border-left:4px solid;border-radius:8px;padding:9px 13px;margin:8px 0}
.you{border-left-color:var(--you)}.model{border-left-color:var(--model);margin-left:28px}.tool{border-left-color:var(--tool);margin-left:28px}
.answer{border-left-color:var(--answer)}
.who{font:600 .74rem ui-monospace,Menlo,monospace;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:4px}
.said{white-space:pre-wrap;margin-bottom:4px}
.line{margin:3px 0;font-size:.9rem}.lbl{font-weight:600;margin-right:4px}.call-out .lbl{color:var(--model)}
.carry .lbl{color:var(--answer)}.warn{color:var(--answer)}
.tokens{font-size:.84rem;color:var(--muted);margin-bottom:4px;font-variant-numeric:tabular-nums}.tokens b{color:var(--fg)}.sep{margin-left:14px}
pre{background:var(--code);border:1px solid var(--line);border-radius:8px;padding:10px 12px;overflow:auto;max-height:380px;white-space:pre-wrap;word-break:break-word;font:12.5px/1.5 ui-monospace,Menlo,monospace}
details>summary{color:var(--accent);font-size:.85rem}.shot{max-width:320px;border:1px solid var(--line);border-radius:6px;vertical-align:top;margin-top:4px}
"""
