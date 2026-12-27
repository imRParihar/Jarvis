"""Instant commands: a small grammar matched before any model call.

Short, unambiguous requests ("scroll down", "next tab", "zoom in", "press cmd+t",
"type hello", "open Safari", "open example.com", "mute") become ordinary tool
calls that run through the same pipeline as a model's calls (`Agent.execute_one`:
risk tier, approval, journal, timeline). Nothing here calls a model or the network,
so they finish in milliseconds instead of a model round trip.

Anything that only looks like one of these ("open the settings and turn on dark
mode", "type a reply to Anna", "scroll down to the comments") returns None and goes
to the model as before. When an instant step fails (an app name that isn't an app),
the agent hands the request to the model too.

Deliberately left to the model: Return/Enter (sends messages in chat apps), quitting
or closing anything, deleting, and any key chord that isn't on the safe list below.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

REPEAT_WINDOW_S = 15.0
DEFAULT_SCROLL = 5
MAX_SCROLL = 30
PAGE_SCROLL = 15
MAX_TYPE_CHARS = 200
MAX_NAME_CHARS = 60

BROWSERS = {
    "com.google.chrome", "com.google.chrome.canary", "com.brave.browser", "com.microsoft.edgemac", "company.thebrowser.browser",
    "com.apple.safari", "org.mozilla.firefox", "com.vivaldi.vivaldi", "com.operasoftware.opera",
}

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if|all|every|my|me|it|its)\b|[,;:!?]",
    re.I,
)
_POLITE = re.compile(r"^(?:please\s+|(?:hey|ok|okay)\s+jarvis[,\s]+|jarvis[,\s]+|can you\s+|could you\s+|would you\s+)+", re.I)
_PLEASE_END = re.compile(r"[\s,]+please$", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down|left|right)(?:\s+(?:by\s+)?(\d{1,2})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_PAGE = re.compile(r"^(?:page\s+(up|down)|(?:scroll|go)\s+(up|down)\s+(?:a|one)\s+(?:full\s+)?(?:page|screen))$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev|last)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there))?$", re.I)
_PRESS = re.compile(r"^(?:press|hit)\s+(.+)$", re.I)
_TYPE = re.compile(r"^type\s+(.+)$", re.I)
_OPEN = re.compile(r"^(?:open|launch|start|switch\s+to|go\s+to)\s+(?:the\s+)?(.+?)(?:\s+app)?$", re.I)
_AGAIN = re.compile(r"^(?:again|once more|one more time|a little more|a bit more|more)$", re.I)
_URL = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:/[^\s]*)?$", re.I)
_APP_NAME = re.compile(r"^[\w][\w .'&+-]*$")

_BROWSER_PHRASES = {
    "new tab": "cmd+t", "open a new tab": "cmd+t", "reload": "cmd+r", "refresh": "cmd+r", "reload the page": "cmd+r",
    "refresh the page": "cmd+r", "go back": "cmd+[", "back": "cmd+[", "go forward": "cmd+]", "forward": "cmd+]",
    "find": "cmd+f", "find on page": "cmd+f", "open the find bar": "cmd+f",
}
_ANY_APP_PHRASES = {"undo": "cmd+z", "redo": "cmd+shift+z", "copy": "cmd+c", "paste": "cmd+v", "select all": "cmd+a"}
_SYSTEM_PHRASES = {"mute": "mute", "unmute": "unmute", "mute the sound": "mute", "unmute the sound": "unmute"}

_NAMED_KEYS = {
    "escape", "esc", "tab", "space", "delete", "backspace", "forwarddelete", "up", "down", "left", "right", "home", "end",
    "pageup", "pagedown", "page_up", "page_down", "=", "-", "[", "]", ",", ".", "/", ";", "'", "`", "\\",
} | {f"f{i}" for i in range(1, 13)}
# Chords that close, quit, hide, delete or force-quit (and any chord containing one): the model's and policy's call.
_UNSAFE_CHORDS = [
    {"cmd", "q"}, {"cmd", "w"}, {"cmd", "delete"}, {"cmd", "option", "escape"}, {"cmd", "h"}, {"cmd", "m"},
    {"ctrl", "cmd", "q"}, {"ctrl", "cmd", "f"},
]
_MODS = {"cmd", "shift", "ctrl", "option", "fn"}
_ALIASES = {"command": "cmd", "control": "ctrl", "alt": "option", "opt": "option", "esc": "escape",
            "page_up": "pageup", "page_down": "pagedown", "backspace": "delete"}


@dataclass
class Step:
    tool: str  # "computer" for the screen toolset, else a tool name
    input: dict
    is_comp: bool = False
    done_text: str = ""


@dataclass
class InstantState:
    """Per-agent memory for "again" / "a little more"."""
    last: list[Step] = field(default_factory=list)
    last_at: float = 0.0
    last_kind: str = ""


def _clean(text: str) -> str:
    t = " ".join(text.strip().split())
    t = t.rstrip(".!")
    prev = None
    while prev != t:
        prev = t
        t = _POLITE.sub("", t).strip()
        t = _PLEASE_END.sub("", t).strip()
    return t


def chord(spec: str) -> str | None:
    """A safe key chord in Hands' format ("cmd+t"), or None to leave it to the model."""
    raw = spec.strip().lower().replace(" plus ", "+")
    raw = re.sub(r"\s*\+\s*", "+", raw)
    parts = [p for p in re.split(r"\+|\s+", raw) if p]
    if not parts or len(parts) > 4:
        return None
    keys = [_ALIASES.get(p, p) for p in parts]
    *mods, key = keys
    if any(m not in _MODS for m in mods) or len(set(mods)) != len(mods):
        return None
    if key in ("return", "enter", "kp_enter"):
        return None  # Return sends messages and submits forms: the model and policy decide
    if key not in _NAMED_KEYS and not (len(key) == 1 and key.isalnum()):
        return None
    norm = set(mods) | {key}
    if any(bad <= norm for bad in _UNSAFE_CHORDS):
        return None
    return "+".join(mods + [key])


def _scroll(direction: str, amount: int) -> Step:
    amount = max(1, min(MAX_SCROLL, amount))
    return Step("scroll", {"action": "scroll", "scroll_direction": direction, "scroll_amount": amount}, True,
                f"Scrolled {direction}.")


def _key(combo: str, done: str) -> Step:
    return Step("key", {"action": "key", "text": combo}, True, done)


def match(text: str, context: dict | None = None, state: InstantState | None = None, now: float | None = None) -> list[Step] | None:
    """The tool calls for an instant command, or None when the request needs the model."""
    if not text or "\n" in text.strip() or len(text) > 240:
        return None
    t = _clean(text)
    if not t:
        return None
    low = t.lower()
    ctx = context or {}
    bundle = str(ctx.get("bundle_id") or "").lower()
    in_browser = bundle in BROWSERS
    now = time.monotonic() if now is None else now

    if state and _AGAIN.match(low) and state.last and now - state.last_at <= REPEAT_WINDOW_S and state.last_kind == "scroll":
        steps = [Step(s.tool, dict(s.input), s.is_comp, s.done_text) for s in state.last]
        if "little" in low or "bit" in low:
            for s in steps:
                s.input["scroll_amount"] = max(1, int(s.input.get("scroll_amount", DEFAULT_SCROLL)) // 2)
        return steps

    if m := _SCROLL.match(low):
        direction, n, word = m.group(1), m.group(2), (m.group(3) or "")
        amount = int(n) if n else DEFAULT_SCROLL
        if "bit" in word or "little" in word:
            amount = 2
        elif "lot" in word:
            amount = PAGE_SCROLL * 2
        return [_scroll(direction, amount)]
    if m := _PAGE.match(low):
        return [_scroll(m.group(1) or m.group(2), PAGE_SCROLL)]
    if m := _TAB.match(low):
        prev = m.group(1) in ("previous", "prev", "last")
        return [_key("ctrl+shift+tab" if prev else "ctrl+tab", "Switched to the previous tab." if prev else "Switched to the next tab.")]
    if m := _ZOOM.match(low):
        return [_key("cmd+=" if m.group(1) == "in" else "cmd+-", f"Zoomed {m.group(1)}.")]
    if low in _BROWSER_PHRASES and in_browser:
        return [_key(_BROWSER_PHRASES[low], "Done.")]
    if low in _ANY_APP_PHRASES:
        return [_key(_ANY_APP_PHRASES[low], "Done.")]
    if low in _SYSTEM_PHRASES:
        action = _SYSTEM_PHRASES[low]
        return [Step("system", {"action": action}, False, "Muted." if action == "mute" else "Unmuted.")]
    if m := _CLICK.match(low):
        kind = {"double": "double_click", "right": "right_click"}.get((m.group(1) or "").lower(), "left_click")
        # The agent fills in the pointer position so the policy can check what is under it.
        return [Step(kind, {"action": kind, "at_pointer": True}, True, "Clicked.")]
    if m := _PRESS.match(t):
        combo = chord(m.group(1))
        if combo:
            return [_key(combo, f"Pressed {combo}.")]
        return None
    if m := _TYPE.match(t):
        body = m.group(1).strip()
        quoted = len(body) >= 2 and body[0] == body[-1] and body[0] in "\"'“”"
        if body[:1] in "“" and body[-1:] in "”":
            quoted = True
        if quoted:
            body = body[1:-1]
        elif _TASKY.search(body) or len(body.split()) > 6:
            return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body:
            return None
        return [Step("type", {"action": "type", "text": body}, True, "Typed it.")]
    if m := _OPEN.match(t):
        name = m.group(1).strip().strip("\"'“”")
        if not name or len(name) > MAX_NAME_CHARS:
            return None
        if _URL.match(name) and "." in name:
            url = name if re.match(r"^https?://", name, re.I) else "https://" + name
            return [Step("apps", {"action": "open_url", "url": url}, False, f"Opened {name}.")]
        if _TASKY.search(name) or not _APP_NAME.match(name) or len(name.split()) > 3:
            return None
        return [Step("apps", {"action": "launch", "app": name}, False, f"Opened {name}.")]
    return None


def remember(state: InstantState, steps: list[Step], now: float | None = None) -> None:
    state.last = steps
    state.last_at = time.monotonic() if now is None else now
    state.last_kind = "scroll" if steps and all(s.tool == "scroll" for s in steps) else (steps[0].tool if steps else "")
