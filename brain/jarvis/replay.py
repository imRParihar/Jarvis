from __future__ import annotations

import asyncio
import base64
import json
import re
import shlex
import time
from pathlib import Path

from .hands import HandsError
from .policy import DESTRUCTIVE, EXTERNAL, REVERSIBLE, TIER_NAMES, Assessment, assess_label, assess_shell, escalate_for_taint
from .procedure import NAV_ROLES, PLACE, describe_check, knowledge_lines, stage_of, upgrade, url_matches, variation_line, variations_for
from .teach import BROWSERS, TEXT_ROLES, describe, produced, target_name
from .tools.base import ToolContext, ToolOutput
from .tools.computer import MIN_CHANGED

PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
CONTAINERS = {"AXCell", "AXRow", "AXGroup", "AXStaticText", "AXImage", "AXWebArea", "AXUnknown", "AXLayoutArea", "AXScrollArea", ""}


class StepFailed(Exception):
    pass


class CheckFailed(StepFailed):
    pass


def load(folder: Path) -> dict | None:
    f = folder / "replay.json"
    try:
        return json.loads(f.read_text()) if f.exists() else None
    except (OSError, json.JSONDecodeError):
        return None


def fill(value, params: dict[str, str]):
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda m: str(params.get(m.group(1), m.group(0))), value)
    if isinstance(value, list):
        return [fill(v, params) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, params) for k, v in value.items()}
    return value


SAFE_WORD = re.compile(r"[A-Za-z0-9._/:@%+=,~-]+")


def shell_fill(command: str, params: dict[str, str]) -> str:
    def one(m: re.Match) -> str:
        if m.group(1) not in params:
            return m.group(0)
        v = str(params[m.group(1)])
        return v if SAFE_WORD.fullmatch(v) else shlex.quote(v)
    return PLACEHOLDER.sub(one, command)


def needed(spec: dict, start_at: int = 1, end_at: int | None = None) -> list[str]:
    steps = spec.get("steps", [])[max(1, start_at) - 1:end_at]
    names: set[str] = set()
    for s in steps:
        names |= set(PLACEHOLDER.findall(json.dumps({k: v for k, v in s.items() if k not in ("var", "capture", "example", "expect")}, ensure_ascii=False)))
    return sorted(names - set(produced(steps)))


def read_at(spec: dict, name: str) -> dict | None:
    return next((s for s in spec.get("steps", []) if name in (s.get("var"), s.get("capture"))), None)


def assess(spec: dict, name: str = "") -> Assessment:
    final = [s for s in spec.get("steps", []) if s.get("marked") or s.get("commit")]
    marked = [(s.get("target") or {}).get("label") or (s.get("target") or {}).get("text") or "a marked control" for s in final]
    labels = []
    for s in spec.get("steps", []):
        t = s.get("target") or {}
        if s.get("kind") == "click":
            labels.append(t.get("label") or t.get("text") or "")
        elif s.get("kind") == "menu":
            labels.append(" ".join(s.get("path") or []))
    worst = max((assess_label([l]) for l in labels if l), key=lambda a: a.tier, default=Assessment(REVERSIBLE))
    for s in spec.get("steps", []):
        if s.get("kind") == "shell" and not s.get("interactive"):
            a = assess_shell(str(s.get("command") or ""))
            if a.tier > worst.tier:
                worst = a
    if marked and worst.tier < DESTRUCTIVE:
        why = "the step marked in the demo" if final[-1].get("marked") else "which submitted the form in the demo"
        return Assessment(DESTRUCTIVE, f"ends by pressing “{marked[-1]}”, {why}",
                          always_key=f"skill:{name}:{marked[-1]}".lower() if name else None)
    return worst


class Replayer:
    PAGE_WAIT = 8.0
    FIELD_WAIT = 2.0

    def __init__(self, ctx: ToolContext, folder: Path, name: str):
        self.ctx = ctx
        self.h = ctx.hands
        self.folder = folder
        self.name = name
        self.current = ""
        self.own_tab = False
        self.typed_at = 0.0
        self.healed: list[int] = []

    async def progress(self, text: str) -> None:
        await self.ctx.ui.emit("plan", plan_id=f"replay-{self.ctx.task_id}", text=text)

    async def run(self, spec: dict, params: dict[str, str], start_at: int = 1, end_at: int | None = None) -> ToolOutput:
        spec = upgrade(spec)
        raw = spec.get("steps", [])
        stages = spec.get("stages") or []
        n = len(raw)
        start = min(max(1, start_at), n) if n else 1
        last = min(max(start, end_at or n), n)
        values = dict(params)
        self.values = values
        done: list[str] = []
        notes: list[str] = []
        passed = 0
        t0 = time.monotonic()
        for i in range(start, last + 1):
            step = fill(raw[i - 1], values)
            if raw[i - 1].get("kind") == "shell":
                step["template"] = str(raw[i - 1].get("command") or "")
                step["command"] = shell_fill(step["template"], values)
            s_no, stage = stage_of(spec, i)
            label = f"stage {s_no}/{len(stages)} “{stage['goal']}” — " if stage else ""
            await self.progress(f"Running skill “{self.name}” — {label}step {i} of {n}: {describe(step)}")
            t_step = time.monotonic()
            before_checks = [c for c in step.get("expect") or [] if c.get("when") == "before"]
            after_checks = [c for c in step.get("expect") or [] if c.get("when") != "before"]
            try:
                for c in before_checks:
                    await self.check(step, c, values)
                    passed += 1
            except (HandsError, StepFailed) as e:
                await self.progress(f"Skill “{self.name}” stopped before step {i} of {n}: a check failed")
                return self.failed(i, spec, values, done, str(e), "before")
            try:
                before = (await self.h.call("clipboard.get")).get("text") if step.get("capture") else None
                note = await self.do(step, values)
                if step.get("capture"):
                    note += await self.capture(step["capture"], before, values)
            except (HandsError, StepFailed) as e:
                if await self.heal(step, raw, i, values):
                    self.healed.append(i)
                    done.append(f"↷ {i}. {describe(step)} — skipped: its result was already on screen")
                    notes.append(f"{i}. {describe(step)} — skipped, its result was already on screen"
                                 + ("" if step.get("optional") else "; marked optional so later runs don't wait for it"))
                    if not step.get("optional"):
                        self.mark_optional(spec, i)
                    continue
                await self.progress(f"Skill “{self.name}” stopped at step {i} of {n}: {describe(step)}")
                return self.failed(i, spec, values, done, str(e), "step")
            try:
                try:
                    for c in after_checks:
                        await self.check(step, c, values)
                except (HandsError, StepFailed):
                    if step.get("kind") != "open_url":
                        raise
                    await self.goto(step.get("app") or {}, step.get("url", ""))
                    await self.settle()
                    for c in after_checks:
                        await self.check(step, c, values)
                    note += " (opened again: the first try landed on another page)"
                passed += len(after_checks)
            except (HandsError, StepFailed) as e:
                await self.progress(f"Skill “{self.name}” stopped after step {i} of {n}: the result didn't match the demo")
                return self.failed(i, spec, values, done, str(e), "after")
            done.append(f"✓ {i}. {describe(step)}{note} · {time.monotonic() - t_step:.1f} s")
            if note and not note.startswith(" → "):
                notes.append(f"{i}. {describe(step)}{note}")
            await asyncio.sleep(0.25)
        secs = time.monotonic() - t0
        whole = start == 1 and last == n
        await self.progress(f"Ran skill “{self.name}”: all {n} steps in {secs:.0f} s" if whole else
                            f"Ran skill “{self.name}”: steps {start}–{last} of {n} in {secs:.0f} s")
        return await self.report(spec, start, last, values, params, notes, passed, secs)

    async def heal(self, step: dict, raw: list[dict], i: int, values: dict) -> bool:
        t = step.get("target") or {}
        if step.get("kind") != "click" or t.get("role") not in NAV_ROLES or step.get("marked") or step.get("commit") or step.get("form"):
            return False
        if step.get("optional"):
            return True
        lands = [c for c in step.get("expect") or [] if c.get("type") in ("page", "window") and c.get("when") != "before"]
        if lands:
            wait = self.PAGE_WAIT
            self.PAGE_WAIT = 1.5
            try:
                for c in lands:
                    await self.check(step, c, values)
                return True
            except (HandsError, StepFailed):
                return False
            finally:
                self.PAGE_WAIT = wait
        nxt = fill(raw[i], values) if i < len(raw) else None
        if not nxt or nxt.get("kind") not in ("click", "type", "read") or (nxt.get("app") or {}).get("bundle_id") != (step.get("app") or {}).get("bundle_id"):
            return False
        nt = nxt.get("target") or {}
        here, there = step.get("url") or t.get("page"), nxt.get("url") or nt.get("page")
        same = (here and there and here == there) or (not here and not there and t.get("window") and t.get("window") == nt.get("window"))
        if not same:
            return False
        app = nxt.get("app") or {}
        try:
            await self.h.call("ax.locate", bundle_id=app.get("bundle_id", ""), app=app.get("name", ""), target=nxt.get("target") or {}, timeout=1.5,
                              _timeout=15)
            return True
        except HandsError:
            return False

    def mark_optional(self, spec: dict, i: int) -> None:
        spec["steps"][i - 1]["optional"] = True
        f = self.folder / "replay.json"
        try:
            saved = json.loads(f.read_text())
            if 0 < i <= len(saved.get("steps", [])):
                saved["steps"][i - 1]["optional"] = True
                f.write_text(json.dumps(saved, indent=2))
        except (OSError, ValueError):
            pass

    async def report(self, spec: dict, start: int, last: int, values: dict, params: dict, notes: list[str], passed: int, secs: float) -> ToolOutput:
        raw = spec.get("steps", [])
        n = len(raw)
        whole = start == 1 and last == n
        lines = [f"Ran {'all ' if whole else ''}{last - start + 1} recorded steps of “{self.name}” (steps {start}–{last} of {n}) in {secs:.0f} s; "
                 f"{passed} check{'s' if passed != 1 else ''} passed."]
        for k, st in enumerate(spec.get("stages") or [], 1):
            if st["to"] >= start and st["from"] <= last:
                part = "" if st["from"] >= start and st["to"] <= last else " (partly)"
                lines.append(f"✓ Stage {k}: {st['goal']}{part}")
        read = [(r, values[r]) for r in produced(raw[start - 1:last]) if r in values]
        if read:
            lines.append("Values read: " + ", ".join(f"{r} = {v[:80]}" for r, v in read))
        if notes:
            lines.append("Worth checking:\n" + "\n".join(notes))
        try:
            ctx = await self.h.call("context.capture", _timeout=5)
            where = " — ".join(x for x in (ctx.get("app"), ctx.get("page_title") or ctx.get("window")) if x)
            if where:
                lines.append(f"Now showing: {where}" + (f" ({ctx['url']})" if ctx.get("url") else ""))
        except HandsError:
            pass
        if last == n:
            lines.append("Confirm from what's showing that the user's goal was reached before saying it's done.")
        else:
            carry = [k for k in produced(raw[:last]) if k in values and k not in params]
            lines.append(f"Stopped after step {last} as asked. Do your part, then continue with skill run start_at={last + 1}"
                         + (f" (params: the same inputs plus {', '.join(f'{k}={values[k]}' for k in carry)})" if carry else "") + ".")
        return ToolOutput("\n".join(lines), f"{last - start + 1}/{n} steps")

    async def check(self, step: dict, c: dict, values: dict) -> None:
        t = c.get("type")
        if t == "value":
            name = c.get("name", "")
            v = str(values.get(name, "")).strip()
            if not re.fullmatch(c.get("pattern") or ".+", v, re.S):
                ex = step.get("example")
                raise CheckFailed(f"{{{name}}} came out as “{v[:80]}”, which doesn't look like the demo's value"
                                  + (f" ({ex})" if ex and "{" not in str(ex) else ""))
            return
        if t == "page":
            want = c.get("url", "")
            got, ctx = "", {}
            t0 = time.monotonic()
            while time.monotonic() - t0 < self.PAGE_WAIT:
                ctx = await self.h.call("context.capture", _timeout=5)
                got = ctx.get("url") or ""
                if got and url_matches(want, got, values):
                    return
                await asyncio.sleep(0.5)
            shown = got or f"{ctx.get('app') or 'another app'}" + (f" — {ctx['window']}" if ctx.get("window") else "")
            title = f" (“{ctx['page_title']}”)" if ctx.get("page_title") else ""
            raise CheckFailed(f"expected a page like {want}, but it's showing {shown}{title}")
        if t == "window":
            app = step.get("app") or {}
            words = [w for w in c.get("words") or [] if not PLACE.search(w)]
            title, ctx = "", {}
            t0 = time.monotonic()
            while time.monotonic() - t0 < self.PAGE_WAIT:
                ctx = await self.h.call("context.capture", _timeout=5)
                title = ctx.get("window") or ""
                here = not app.get("bundle_id") or ctx.get("bundle_id") == app.get("bundle_id")
                if here and title and all(w.lower() in title.lower() for w in words):
                    return
                await asyncio.sleep(0.5)
            shown = f"“{title}” in {ctx.get('app') or 'another app'}" if title else f"no window of {app.get('name') or 'the app'} in front"
            raise CheckFailed(f"expected a window like “{c.get('title', '')}”, but it's showing {shown}")
        if t in ("field", "exists"):
            tg = c.get("target") or {}
            if t == "field" and PLACE.search(str(c.get("equals", ""))):
                return
            app = step.get("app") or {}
            what = tg.get("near") or tg.get("label") or tg.get("text") or "the control"
            want = str(c.get("equals", "")).strip()
            v = ""
            t0 = time.monotonic()
            while True:
                try:
                    loc = await self.h.call("ax.locate", bundle_id=app.get("bundle_id", ""), app=app.get("name", ""), target=tg, timeout=3, _timeout=20)
                except HandsError:
                    raise CheckFailed(f"couldn't find “{what}” on the screen")
                if t == "exists":
                    return
                if "id" not in loc:
                    raise CheckFailed(f"couldn't read the field next to “{what}”")
                v = str((await self.h.call("ax.describe", id=loc["id"])).get("value") or "").strip()
                if v == want:
                    return
                if time.monotonic() - t0 > self.FIELD_WAIT:
                    raise CheckFailed(f"the field next to “{what}” shows “{v[:80]}” but this run needs “{want[:80]}”")
                await asyncio.sleep(0.5)
        raise CheckFailed(f"unknown check {t}")

    async def capture(self, name: str, before, values: dict) -> str:
        for _ in range(8):
            text = ((await self.h.call("clipboard.get")).get("text") or "").strip()
            if text and text != (before or "").strip():
                values[name] = text
                return f" → {{{name}}} = {text[:80]}"
            await asyncio.sleep(0.25)
        raise StepFailed("nothing new was copied to the clipboard")

    def failed(self, i: int, spec: dict, values: dict, done: list[str], err: str, phase: str) -> ToolOutput:
        steps = [fill(s, values) for s in spec.get("steps", [])]
        n = len(steps)
        step = steps[i - 1]
        s_no, stage = stage_of(spec, i)
        stages = spec.get("stages") or []
        var = step.get("var") or step.get("capture")

        def resume(at: int) -> str:
            if at > n:
                return ""
            made = produced(steps[:at - 1])
            have = [r for r in made if r in values and r != var]
            need = [r for r in made if r not in have]
            return (f"skill run with name=“{self.name}”, start_at={at}, and params = the same inputs as before"
                    + (f" plus {', '.join(f'{r}={values[r]}' for r in have)}" if have else "")
                    + (f" plus {', '.join(f'{r}=<the value you found>' for r in need)}" if need else ""))

        where = f", in stage {s_no} of {len(stages)} “{stage['goal']}” (steps {stage['from']}–{stage['to']})" if stage else ""
        what = {"step": "that step couldn't be done the recorded way",
                "after": "the step ran, but a check on the result failed",
                "before": f"step {i} was NOT done, because a check before it failed"}[phase]
        text = [f"The skill “{self.name}” stopped at step {i} of {n} ({describe(step)}){where}: {what} — {err}"]
        if done:
            text.append("Done so far:\n" + "\n".join(done))
        first_left = i + 1 if phase == "after" else i
        if stage and first_left <= stage["to"]:
            text.append("Left in this stage:\n" + "\n".join(f"{s['id']}. {describe(s)}" for s in steps[first_left - 1:stage["to"]]))
        later = [(k, st) for k, st in enumerate(stages, 1) if st["from"] > (stage["to"] if stage else i)]
        if later:
            text.append("Later stages:\n" + "\n".join(f"{k}. {st['goal']} (steps {st['from']}–{st['to']})" for k, st in later))
        elif not stage and i < n:
            text.append("Still to do:\n" + "\n".join(f"{s['id']}. {describe(s)}" for s in steps[i:]))
        lo, hi = (stage["from"], stage["to"]) if stage else (1, n)
        notes = [f"- step {x['id']}: {note}" for x in steps[lo - 1:hi] for note in x.get("notes") or []]
        if notes:
            text.append("What the user said or noted in this part of the demo:\n" + "\n".join(notes))
        known = knowledge_lines(spec.get("knowledge"))
        if known:
            text.append("From the demo:\n" + "\n".join(known).strip())
        known_vars = variations_for(spec, s_no)
        if known_vars:
            text.append("Known variations of this task:\n" + "\n".join(variation_line(v) for v in known_vars))
        goal = f"this stage's goal (“{stage['goal']}”)" if stage else "what the remaining steps were for"
        nxt = stage["to"] + 1 if stage else n + 1
        after_stage = f"continue with {resume(nxt)}" if nxt <= n else "finish the task"
        if phase == "before":
            guide = (f"Look at the screen and fix that (for a field, set it to the value this run needs), then continue with {resume(i)} — "
                     f"it checks again before doing step {i}. Don't do step {i} yourself.")
        elif phase == "after" and step.get("kind") == "read":
            guide = (f"Find the right {var} on the screen yourself (the picture shows where it was in the demo), then continue with "
                     f"{resume(i + 1) or 'the rest yourself'}.")
        elif phase == "after" and i + 1 >= nxt:
            guide = f"Look at the screen and work out what's different, reach {goal} your own way, then {after_stage}."
        elif phase == "after":
            guide = (f"Look at the screen and work out what's different. If you can get to where step {i} should have led, do that and "
                     f"continue with {resume(i + 1) or 'the rest yourself'}; otherwise reach {goal} your own way and {after_stage}.")
        else:
            guide = (f"Do step {i} yourself with the usual tools (the picture shows it when it was recorded)"
                     f"{', and note the value it reads' if var else ''}, then continue with {resume(i + 1) or 'the rest yourself'}. "
                     f"If the screen doesn't fit this stage's remaining steps, reach {goal} your own way and {after_stage}.")
        final = next((s for s in steps[i:] if s.get("marked") or s.get("commit")), None)
        if final and phase != "before":
            guide += (f" Whatever route you take, don't press step {final['id']} ({target_name(final.get('target') or {})}) yourself: once the "
                      f"screen is ready for the next recorded step, continue the replay with start_at so it checks the form and presses it — "
                      f"the user already approved this run, so it won't ask again.")
        text.append(guide + " Check the end result either way. If you had to handle a case the recording doesn't cover and it will come "
                    "up again, record what you did with skill learn (name, when, do, stage) so the next run handles it.")
        blocks: list[dict] = [{"type": "text", "text": "\n\n".join(text)}]
        shot = self.folder / step["shot"] if step.get("shot") else None
        if shot and shot.exists():
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                       "data": base64.b64encode(shot.read_bytes()).decode()}})
        return ToolOutput(blocks, f"stopped at step {i}/{n}", ok=False)

    async def activate(self, app: dict) -> None:
        await self.h.call("apps.activate", name=app.get("name") or app.get("bundle_id", ""), bundle_id=app.get("bundle_id", ""), _timeout=20)
        self.current = app.get("bundle_id", "")
        await asyncio.sleep(0.6)

    async def goto(self, app: dict, url: str) -> None:
        b = app.get("bundle_id", "")
        if self.own_tab and b in BROWSERS:
            safe = url.replace("\\", "\\\\").replace('"', '\\"')
            doc = "active tab of front window" if b != "com.apple.Safari" else "front document"
            await self.h.call("script.run", source=f'tell application id "{b}" to set URL of {doc} to "{safe}"', _timeout=20)
        else:
            await self.h.call("apps.open_url", url=url, app=app.get("name", ""), _timeout=20)
            self.own_tab = b in BROWSERS
        self.current = b
        await asyncio.sleep(1.5)

    async def locate(self, step: dict) -> dict:
        if (step.get("target") or {}).get("by") != "position":
            return await self.find(step)
        wait = 1.5 - (time.monotonic() - self.typed_at)
        if wait > 0:
            await asyncio.sleep(wait)
        loc = await self.find(step)
        for _ in range(5):
            await asyncio.sleep(0.8)
            again = await self.find(step)
            if again.get("label") == loc.get("label"):
                return again
            loc = again
        return loc

    async def find(self, step: dict) -> dict:
        app = step.get("app") or {}
        t = step.get("target") or {}
        if not any(t.get(k) for k in ("label", "text", "id", "near", "rel", "shape")):
            raise StepFailed("the recording has nothing to identify this control by")
        args = dict(bundle_id=app.get("bundle_id", ""), app=app.get("name", ""), target=t, _timeout=30)
        try:
            return await self.h.call("ax.locate", timeout=1.5 if step.get("optional") else 3.5, **args)
        except HandsError as first:
            if step.get("optional"):
                raise
            points = await self.scroll_points(t)
            for point in points:
                for _ in range(4 if len(points) > 1 else 8):
                    await self.h.call("input.scroll", direction="down", amount=5, point=point)
                    await asyncio.sleep(0.5)
                    try:
                        loc = await self.h.call("ax.locate", timeout=1, **args)
                        loc["scrolled"] = True
                        return loc
                    except HandsError:
                        continue
            raise first

    async def scroll_points(self, t: dict) -> list:
        out = []
        own = self.scroll_point(t)
        if own:
            out.append(own)
        await self.ctx.computer.ensure()
        w, h = self.ctx.computer.width, self.ctx.computer.height
        wf = t.get("window_frame")
        if isinstance(wf, list) and len(wf) == 4 and wf[2] > 0:
            x, y, ww, wh = wf
        elif w:
            x, y, ww, wh = 0, 0, w, h
        else:
            return out
        for fx in (0.5, 0.75, 0.25):
            pt = [x + ww * fx, y + wh * 0.6]
            if all(abs(pt[0] - o[0]) > 80 or abs(pt[1] - o[1]) > 80 for o in out):
                out.append(pt)
        return out

    async def settle(self, limit: float = 3.0) -> None:
        comp = self.ctx.computer
        prev = await comp.signature()
        t0 = time.monotonic()
        while prev and time.monotonic() - t0 < limit:
            await asyncio.sleep(0.35)
            cur = await comp.signature()
            if not cur or comp.change(prev, cur).changed < MIN_CHANGED:
                return
            prev = cur

    async def on_element(self, step: dict, fn):
        for attempt in range(3):
            loc = await self.locate(step)
            f = loc.get("frame")
            if "id" in loc and isinstance(f, list) and len(f) == 4 and (f[2] < 1 or f[3] < 1):
                try:
                    await self.h.call("ax.act", id=loc["id"], op="scroll_into_view", _timeout=10)
                    await asyncio.sleep(0.5)
                    loc = await self.locate(step)
                except HandsError:
                    pass
            try:
                return await fn(loc)
            except HandsError as e:
                if attempt == 2 or not re.search(r"-25202|no frame|stale|unknown", str(e)):
                    raise
                await asyncio.sleep(0.8)

    @staticmethod
    def scroll_point(t: dict) -> list | None:
        for key in ("frame", "window_frame"):
            f = t.get(key)
            if isinstance(f, list) and len(f) == 4 and f[2] > 0 and f[3] > 0:
                return [f[0] + f[2] / 2, f[1] + f[3] / 2]
        return None

    @staticmethod
    def how(loc: dict) -> str:
        if loc.get("by") == "position":
            return f" (“{loc.get('label', '')}”, picked by its place in the list)"
        if loc.get("by") == "similar role":
            return f" (only a {loc.get('role', 'control')} named “{loc.get('label', '')}” was there, not the recorded kind — check it did the right thing)"
        return ""

    async def vet(self, cmd: str, template: str, cwd: str | None) -> None:
        ctx = self.ctx
        a = assess_shell(cmd, ctx.strict, cwd)
        if ctx.tainted:
            a = escalate_for_taint("shell", {"command": cmd}, a, ctx.taint_source, ctx.strict)
        if a.forbidden:
            raise StepFailed(f"Jarvis policy blocks this command: {a.reason}")
        if not a.needs_approval or a.tier <= assess_shell(template, ctx.strict, cwd).tier:
            return
        decision = await ctx.ui.approve(f"Run “{cmd[:80]}”?", f"{cmd}\n\nWhy approval: {a.reason}".strip(), TIER_NAMES.get(a.tier, ""),
                                        False, touch_id=ctx.strict and a.tier >= EXTERNAL, allow_task=False)
        if decision != "approve":
            raise StepFailed("the user didn't approve this command")

    async def do(self, step: dict, values: dict) -> str:
        kind = step.get("kind")
        app = step.get("app") or {}
        if kind == "shell":
            if step.get("interactive"):
                raise StepFailed("it's an interactive command — it needs someone at the keyboard")
            cmd = str(step.get("command") or "")
            if PLACEHOLDER.search(cmd):
                raise StepFailed("an input in this command has no value")
            await self.vet(cmd, str(step.get("template") or cmd), step.get("cwd"))
            from .tools.shell import ShellTool
            out = await ShellTool().run({"command": cmd, "cwd": step.get("cwd") or "~", "timeout": 900}, self.ctx)
            text = out.content if isinstance(out.content, str) else ""
            lines = [l for l in text.splitlines() if l.strip()]
            last = lines[-1] if len(lines) > 1 else ""
            if not out.ok:
                raise StepFailed(f"the command failed ({lines[0] if lines else 'no output'}): {last[:300]}")
            return f" → {last[:100]}" if last else ""
        if kind == "open_file":
            path = str(step.get("path") or "")
            if PLACEHOLDER.search(path):
                raise StepFailed("an input in this file path has no value")
            await self.h.call("apps.open_file", path=path, _timeout=30)
            self.current = ""
            await asyncio.sleep(1.0)
            await self.settle()
            return ""
        if kind == "read":
            async def read(loc):
                if "point" in loc:
                    raise StepFailed("the value can only be found by its position, so it can't be read")
                d = await self.h.call("ax.describe", id=loc["id"])
                value = (d.get("value") or d.get("label") or "").strip()
                if not value:
                    raise StepFailed("the value there is empty")
                values[step["var"]] = value
                return f" → {{{step['var']}}} = {value[:80]}"
            return await self.on_element(step, read)
        if kind == "app":
            await self.activate(app)
            return ""
        if kind == "open_url":
            await self.goto(app, step.get("url", ""))
            await self.settle()
            return ""
        if kind == "menu":
            await self.h.call("ax.menu", bundle_id=app.get("bundle_id", ""), app=app.get("name", ""), path=step.get("path", []), _timeout=20)
            await self.settle()
            return ""
        if kind == "key":
            if app.get("bundle_id") and app.get("bundle_id") != self.current:
                await self.activate(app)
            await self.h.call("input.key", combo=step.get("combo", ""), repeat=int(step.get("repeat") or 1))
            await self.settle()
            return ""
        if kind == "type":
            text = step.get("text", "")
            if not text or PLACEHOLDER.fullmatch(text):
                raise StepFailed("there's no value to type here")

            async def type_into(loc):
                if "point" in loc:
                    await self.h.call("input.click", point=loc["point"])
                    await self.h.call("input.key", combo="cmd+a")
                    await self.h.call("input.type", text=text)
                    return " (found by position)"
                r = await self.h.call("ax.act", id=loc["id"], op="set_value", value=text, _timeout=20)
                got = r.get("value")
                if not step.get("secret") and isinstance(got, str) and got.strip() != text.strip():
                    a, b = " ".join(got.split()).lower(), " ".join(text.split()).lower()
                    if a and b not in a and a not in b:
                        raise StepFailed(f"typed “{text[:60]}” but the field shows “{got[:60]}”")
                    return f" (the field shows “{got[:60]}”)"
                return ""
            note = await self.on_element(step, type_into)
            self.typed_at = time.monotonic()
            await self.settle()
            return note
        if kind == "click":
            button = "right" if step.get("button") == "right" else "left"
            count = int(step.get("count") or 1)
            role = (step.get("target") or {}).get("role", "")

            async def click(loc):
                if "point" in loc:
                    await self.h.call("input.click", point=loc["point"], button=button, count=count)
                    return " (found by position)"
                f = loc.get("frame")
                if role in CONTAINERS and isinstance(f, list) and len(f) == 4 and f[2] > 0 and f[3] > 0:
                    off = (step.get("target") or {}).get("offset") or [f[2] / 2, f[3] / 2]
                    x = f[0] + min(max(off[0], 2), f[2] - 2)
                    y = f[1] + min(max(off[1], 2), f[3] - 2)
                    await self.h.call("input.click", point=[x, y], button=button, count=count)
                    return self.how(loc) + " (clicked with the mouse where it was clicked in the demo)"
                if role in TEXT_ROLES:
                    await self.h.call("ax.act", id=loc["id"], op="focus", _timeout=20)
                    return self.how(loc)
                op = "right_click" if button == "right" else "double_click" if count >= 2 else "press"
                base = await self.ctx.computer.baseline() if op == "press" else None
                r = await self.h.call("ax.act", id=loc["id"], op=op, _timeout=20)
                if base and r.get("via") == "ax" and (step.get("app") or {}).get("bundle_id") not in BROWSERS:
                    changed = False
                    for _ in range(6):
                        await asyncio.sleep(0.45)
                        after = await self.ctx.computer.signature()
                        if after and self.ctx.computer.change(base[0], after, live=base[1]).changed >= MIN_CHANGED:
                            changed = True
                            break
                    f = loc.get("frame")
                    if not changed and isinstance(f, list) and len(f) == 4 and f[2] > 0 and f[3] > 0:
                        await self.h.call("input.click", point=[f[0] + f[2] / 2, f[1] + f[3] / 2])
                        return self.how(loc) + " (the app ignored the accessibility press, so it was clicked with the mouse)"
                return self.how(loc)
            note = await self.on_element(step, click)
            await self.settle()
            return note
        raise StepFailed(f"unknown step type {kind}")
