from __future__ import annotations

import asyncio
import base64
import math
from typing import NamedTuple

from ..hands import Hands, HandsError
from ..policy import READ, REVERSIBLE, Assessment, assess_label
from . import window
from .base import untrusted

TOOLSET_NAME = "computer"
COMPUTER_ACTIONS = ["screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click", "triple_click",
                    "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up", "cursor_position", "type", "key",
                    "hold_key", "scroll", "wait"]


def computer_spec(w: int, h: int) -> dict:
    return {
        "name": "computer",
        "description": (
            f"See and operate the screen with mouse and keyboard (display {w}x{h}; coordinates are in the latest screenshot's pixels). "
            "Last resort when browser, ui and AppleScript can't do it. Actions: screenshot; zoom (region [x0,y0,x1,y1]); "
            "left/right/middle/double/triple_click (coordinate; text = modifiers like \"cmd\"); left_click_drag (start_coordinate → "
            "coordinate); mouse_move; left_mouse_down/up; cursor_position; type (text); key (e.g. \"Return\", \"cmd+c\"; repeat); "
            "hold_key; scroll (scroll_direction, scroll_amount, coordinate); wait (duration)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": COMPUTER_ACTIONS},
                "coordinate": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "start_coordinate": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                "text": {"type": "string"},
                "repeat": {"type": "integer"},
                "scroll_direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "scroll_amount": {"type": "integer"},
                "duration": {"type": "number"},
            },
            "required": ["action"],
        },
    }

SIG_W, SIG_H = 192, 120
LIVE_GAP = 0.15
MIN_CHANGED = 4
CHECK = "check with a screenshot before saying it worked"


class Change(NamedTuple):
    changed: int
    local: float | None
    moving: bool = False
    target_moving: bool = False


def describe_change(ch: Change, where: str = "the spot you clicked", retry: str = CHECK) -> str:
    if ch.target_moving:
        return (f"{where} is inside content that was already moving (a video or animation), so the screen can't show whether "
                f"it worked: {CHECK}.")
    if ch.local is not None and ch.local >= 0.01:
        return f"the screen changed at {where}."
    if ch.local is not None and ch.changed >= MIN_CHANGED:
        return f"nothing changed at {where}, though other parts of the screen did. It may have missed or been ignored: {retry}."
    if ch.changed < MIN_CHANGED:
        moving = ", apart from content that was already moving (a video or animation)" if ch.moving else ""
        return f"nothing visible on the screen changed{moving}. If it should have changed something, it was missed or ignored: {retry}."
    return "the screen changed."


def _dilate(mask: list[bool]) -> list[bool]:
    out = list(mask)
    for i, m in enumerate(mask):
        if not m:
            continue
        x, y = i % SIG_W, i // SIG_W
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                nx, ny = x + dx, y + dy
                if 0 <= nx < SIG_W and 0 <= ny < SIG_H:
                    out[ny * SIG_W + nx] = True
    return out


def _regions(mask: list[bool], gap: int = 12) -> list[bool]:
    grown = _dilate(_dilate(mask))
    seen = [False] * len(mask)
    boxes = []
    for start, on in enumerate(grown):
        if not on or seen[start]:
            continue
        seen[start] = True
        stack = [start]
        x0 = x1 = start % SIG_W
        y0 = y1 = start // SIG_W
        while stack:
            i = stack.pop()
            x, y = i % SIG_W, i // SIG_W
            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            for j in ((i - 1) if x > 0 else -1, (i + 1) if x < SIG_W - 1 else -1, i - SIG_W, i + SIG_W):
                if 0 <= j < len(grown) and grown[j] and not seen[j]:
                    seen[j] = True
                    stack.append(j)
        boxes.append([x0, y0, x1, y1])
    merged = True
    while merged:
        merged = False
        for a in range(len(boxes)):
            for b in range(a + 1, len(boxes)):
                p, q = boxes[a], boxes[b]
                if p[0] - gap <= q[2] and q[0] - gap <= p[2] and p[1] - gap <= q[3] and q[1] - gap <= p[3]:
                    boxes[a] = [min(p[0], q[0]), min(p[1], q[1]), max(p[2], q[2]), max(p[3], q[3])]
                    del boxes[b]
                    merged = True
                    break
            if merged:
                break
    out = [False] * len(mask)
    for x0, y0, x1, y1 in boxes:
        for y in range(y0, y1 + 1):
            out[y * SIG_W + x0:y * SIG_W + x1 + 1] = [True] * (x1 - x0 + 1)
    return out


WATCHED = {"left_click", "right_click", "middle_click", "double_click", "triple_click", "left_click_drag", "type", "key", "scroll"}
MUTATING = {"left_click", "right_click", "middle_click", "double_click", "triple_click", "left_click_drag",
            "left_mouse_down", "left_mouse_up", "type", "key", "hold_key", "scroll"}
ICONS = {
    "screenshot": "camera.viewfinder", "zoom": "plus.magnifyingglass", "left_click": "cursorarrow.click",
    "right_click": "cursorarrow.click.2", "middle_click": "cursorarrow.click", "double_click": "cursorarrow.click.2",
    "triple_click": "cursorarrow.click.2", "left_click_drag": "hand.draw", "mouse_move": "cursorarrow.motionlines",
    "left_mouse_down": "cursorarrow.click", "left_mouse_up": "cursorarrow", "cursor_position": "location",
    "type": "keyboard", "key": "command", "hold_key": "command", "scroll": "scroll", "wait": "hourglass",
}


class Computer:
    MAX_LONG_EDGE = 2576
    MAX_VISUAL_TOKENS = 4784

    def __init__(self, hands: Hands, max_edge: int = 1512, fmt: str = "jpeg"):
        self.hands = hands
        self.max_edge = max_edge
        self.fmt = fmt
        self.width = 1512
        self.height = 982
        self.scale = 1.0
        self._ready = False

    async def refresh(self) -> None:
        info = await self.hands.call("screen.info")
        self.width, self.height = int(info["width"]), int(info["height"])
        w, h = self.width, self.height
        tokens = math.ceil(w / 28) * math.ceil(h / 28)
        self.scale = min(1.0, self.max_edge / max(w, h), self.MAX_LONG_EDGE / max(w, h), math.sqrt(self.MAX_VISUAL_TOKENS / tokens))
        self._ready = True

    async def ensure(self) -> None:
        if not self._ready:
            await self.refresh()

    @property
    def shot_size(self) -> tuple[int, int]:
        return round(self.width * self.scale), round(self.height * self.scale)

    def to_screen(self, xy) -> list[float]:
        x, y = float(xy[0]), float(xy[1])
        return [round(x / self.scale, 1), round(y / self.scale, 1)]

    def to_model(self, xy) -> list[int]:
        return [round(float(xy[0]) * self.scale), round(float(xy[1]) * self.scale)]

    async def screenshot_block(self) -> dict:
        await self.ensure()
        w, h = self.shot_size
        r = await self.hands.call("screen.capture", width=w, height=h, format=self.fmt, _timeout=20)
        return {"type": "image", "source": {"type": "base64", "media_type": r["media_type"], "data": r["data"]}}

    async def zoom_block(self, region) -> dict:
        await self.ensure()
        x0, y0 = self.to_screen(region[:2])
        x1, y1 = self.to_screen(region[2:4])
        rx, ry = min(x0, x1), min(y0, y1)
        rw, rh = max(4.0, abs(x1 - x0)), max(4.0, abs(y1 - y0))
        z = min(2.0, 1920 / max(rw, rh))
        out_w, out_h = rw * z, rh * z
        tokens = math.ceil(out_w / 28) * math.ceil(out_h / 28)
        if tokens > self.MAX_VISUAL_TOKENS:
            f = math.sqrt(self.MAX_VISUAL_TOKENS / tokens)
            out_w, out_h = out_w * f, out_h * f
        r = await self.hands.call("screen.capture", region=[rx, ry, rw, rh], width=max(1, int(out_w)), height=max(1, int(out_h)),
                                  format="png", _timeout=20)
        return {"type": "image", "source": {"type": "base64", "media_type": r["media_type"], "data": r["data"]}}

    def describe(self, name: str, inp: dict) -> tuple[str, str]:
        c = inp.get("coordinate")
        where = f" at {c[0]},{c[1]}" if c else ""
        mods = f" with {inp['text']}" if inp.get("text") and name.endswith("click") else ""
        match name:
            case "screenshot":
                return "Look at the screen", ""
            case "zoom":
                return "Zoom in", str(inp.get("region", ""))
            case "type":
                t = inp.get("text", "")
                return "Type text", (t[:120] + "…") if len(t) > 120 else t
            case "key":
                rep = f" ×{inp['repeat']}" if inp.get("repeat", 1) > 1 else ""
                return f"Press {inp.get('text', '')}{rep}", ""
            case "hold_key":
                return f"Hold {inp.get('text', '')} {inp.get('duration', '')}s", ""
            case "scroll":
                return f"Scroll {inp.get('scroll_direction', 'down')} {inp.get('scroll_amount', 3)}{where}", ""
            case "wait":
                return f"Wait {inp.get('duration', 1)}s", ""
            case "left_click_drag":
                return f"Drag {inp.get('start_coordinate')} → {inp.get('coordinate')}", ""
            case "mouse_move":
                return f"Move pointer{where}", ""
            case "cursor_position":
                return "Check pointer position", ""
            case _:
                return f"{name.replace('_', ' ').capitalize()}{where}{mods}", ""

    async def assess(self, name: str, inp: dict) -> tuple[Assessment, str]:
        if name not in ("left_click", "double_click", "triple_click") or not inp.get("coordinate"):
            return Assessment(REVERSIBLE if name in MUTATING else READ), ""
        await self.ensure()
        pt = self.to_screen(inp["coordinate"])
        try:
            hit = await self.hands.call("ax.element_at", point=pt, _timeout=3)
        except HandsError:
            return Assessment(REVERSIBLE), ""
        if not hit.get("found"):
            return Assessment(REVERSIBLE), ""
        labels = []
        for el in hit.get("chain", [])[:3]:
            if el.get("role") in ("button", "menuitem", "link", "menubutton", "checkbox", "radiobutton", "cell", "text", "image"):
                labels.append(el.get("label") or el.get("value") or "")
        a = assess_label([l for l in labels if l][:2])
        target = next((l for l in labels if l), "")
        return a, f"{target} in {hit.get('app', '')}".strip()

    async def signature(self) -> bytes | None:
        try:
            r = await self.hands.call("screen.signature", _timeout=8, width=SIG_W, height=SIG_H)
            data = base64.b64decode(r.get("data") or "")
        except Exception:
            return None
        return data if len(data) == SIG_W * SIG_H else None

    async def baseline(self) -> tuple[bytes, list[bool]] | None:
        last = await self.signature()
        if not last:
            return None
        motion = [False] * len(last)
        for n in range(3):
            await asyncio.sleep(LIVE_GAP if n == 0 else 0.2)
            nxt = await self.signature()
            if not nxt:
                break
            motion = [m or abs(a - b) > 3 for m, a, b in zip(motion, last, nxt)]
            last = nxt
            if not any(motion):
                break
        return last, _regions(motion) if any(motion) else motion

    def change(self, before: bytes, after: bytes, pt: list | None = None, live: list[bool] | None = None) -> Change:
        live = live or [False] * len(before)
        diff = [abs(a - b) > 12 and not live[i] for i, (a, b) in enumerate(zip(before, after))]
        changed = sum(diff)
        moving = any(live)
        local = None
        if pt and self.width and self.height:
            cx, cy = int(pt[0] / self.width * SIG_W), int(pt[1] / self.height * SIG_H)
            rx, ry = SIG_W // 16, SIG_H // 15
            cells = [y * SIG_W + x for y in range(max(0, cy - ry), min(SIG_H, cy + ry + 1))
                     for x in range(max(0, cx - rx), min(SIG_W, cx + rx + 1))]
            calm = [i for i in cells if not live[i]]
            if cells and len(calm) < len(cells) / 2:
                return Change(changed, None, moving, True)
            local = sum(diff[i] for i in calm) / max(1, len(calm))
        return Change(changed, local, moving)

    async def execute(self, name: str, inp: dict, watch: bool = True) -> list[dict] | str:
        watch = watch and name in WATCHED
        seen = await window.before(self.hands, pages=False) if watch else None
        out = await self.act(name, inp)
        if watch and isinstance(out, str):
            changed = await window.changes(self.hands, None, seen, pages=False, show=20)
            if changed:
                out = ("Done." if out == "OK" else out) + "\n" + untrusted(changed.strip("\n"), "app window")
        return out

    async def act(self, name: str, inp: dict) -> list[dict] | str:
        await self.ensure()
        h = self.hands
        c = inp.get("coordinate")
        pt = self.to_screen(c) if c else None
        mods = inp.get("text") if name.endswith("click") or name == "scroll" or name == "left_click_drag" else None
        match name:
            case "screenshot":
                return [await self.screenshot_block()]
            case "zoom":
                region = inp.get("region")
                if not region or len(region) != 4:
                    raise HandsError("zoom needs region [x0, y0, x1, y1]")
                return [await self.zoom_block(region)]
            case "left_click" | "right_click" | "middle_click" | "double_click" | "triple_click":
                button = {"right_click": "right", "middle_click": "middle"}.get(name, "left")
                count = {"double_click": 2, "triple_click": 3}.get(name, 1)
                args = {"button": button, "count": count}
                if pt:
                    args["point"] = pt
                if mods:
                    args["modifiers"] = mods
                base = await self.baseline()
                await h.call("input.click", **args)
                await asyncio.sleep(0.6)
                after = await self.signature()
                if base and after:
                    return "Clicked; " + describe_change(self.change(base[0], after, pt, base[1]))
            case "left_click_drag":
                start = inp.get("start_coordinate")
                if not start or not c:
                    raise HandsError("left_click_drag needs start_coordinate and coordinate")
                await h.call("input.drag", **{"from": self.to_screen(start), "to": pt, "modifiers": mods})
            case "mouse_move":
                if not pt:
                    raise HandsError("mouse_move needs coordinate")
                await h.call("input.move", point=pt)
            case "left_mouse_down" | "left_mouse_up":
                await h.call("input.mouse", state="down" if name.endswith("down") else "up")
            case "cursor_position":
                r = await h.call("input.cursor")
                x, y = self.to_model([r["x"], r["y"]])
                return f"X={x}, Y={y}"
            case "type":
                await h.call("input.type", text=inp.get("text", ""), _timeout=120)
            case "key":
                await h.call("input.key", combo=inp.get("text", ""), repeat=int(inp.get("repeat", 1) or 1))
            case "hold_key":
                await h.call("input.hold_key", combo=inp.get("text", ""), seconds=float(inp.get("duration", 1)), _timeout=40)
            case "scroll":
                args = {"direction": inp.get("scroll_direction", "down"), "amount": int(inp.get("scroll_amount", 3) or 3)}
                if pt:
                    args["point"] = pt
                if mods:
                    args["modifiers"] = mods
                await h.call("input.scroll", **args)
            case "wait":
                await asyncio.sleep(min(float(inp.get("duration", 1) or 1), 30))
            case _:
                raise HandsError(f"unsupported computer action {name}")
        if name in MUTATING:
            await asyncio.sleep(0.25 if name != "type" else 0.1)
        return "OK"
