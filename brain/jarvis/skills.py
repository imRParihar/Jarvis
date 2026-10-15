from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .policy import DESTRUCTIVE, READ, REVERSIBLE, Assessment
from .tools.base import Prepared, Tool, ToolContext, ToolOutput

FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48].strip("-") or "skill"


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    meta: dict

    @property
    def uses(self) -> int:
        try:
            return int(self.meta.get("uses", 0))
        except ValueError:
            return 0


def parse(text: str) -> tuple[dict, str]:
    m = FRONT.match(text)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"')
    return meta, text[m.end():]


def render(meta: dict, body: str) -> str:
    head = "\n".join(f"{k}: {str(v).replace(chr(10), ' ')}" for k, v in meta.items() if v not in (None, ""))
    return f"---\n{head}\n---\n\n{body.strip()}\n"


class SkillStore:
    def __init__(self, home: Path):
        self.dir = home / "skills"

    def all(self) -> list[Skill]:
        out = []
        if not self.dir.exists():
            return out
        for f in sorted(self.dir.glob("*/SKILL.md")):
            try:
                meta, body = parse(f.read_text())
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            out.append(Skill(name=name, description=meta.get("description", ""), body=body, path=f, meta=meta))
        return out

    def get(self, name: str) -> Skill | None:
        key = slug(name)
        return next((s for s in self.all() if slug(s.name) == key or s.path.parent.name == key), None)

    def save(self, name: str, description: str, instructions: str) -> Skill:
        key = slug(name)
        folder = self.dir / key
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "SKILL.md"
        meta = {"name": key, "description": description.strip(), "created": date.today().isoformat(), "uses": "0"}
        if path.exists():
            old, _ = parse(path.read_text())
            meta["created"] = old.get("created", meta["created"])
            meta["uses"] = old.get("uses", "0")
            meta["updated"] = date.today().isoformat()
            shutil.copy(path, folder / "SKILL.md.bak")
        path.write_text(render(meta, instructions))
        return Skill(name=key, description=meta["description"], body=instructions, path=path, meta=meta)

    def record_use(self, skill: Skill) -> None:
        meta, body = parse(skill.path.read_text())
        meta["uses"] = str(skill.uses + 1)
        meta["last_used"] = date.today().isoformat()
        skill.path.write_text(render(meta, body))

    def set_variations(self, skill: Skill, lines: list[str]) -> None:
        meta, body = parse(skill.path.read_text())
        body = re.sub(r"\n*Variations learned:\n(?:- .*(?:\n|$))*", "\n", body).rstrip()
        if lines:
            body += "\n\nVariations learned:\n" + "\n".join(lines)
        skill.path.write_text(render(meta, body))
        skill.body = body

    def recorded(self, skill: Skill) -> bool:
        return (skill.path.parent / "replay.json").exists()

    def add_variation(self, skill: Skill, when: str, do: str, stage: int = 0) -> dict | None:
        from .procedure import variation_line
        when = " ".join(when.split())[:300].rstrip(".")
        do = " ".join(do.split())[:600]
        if when[:1].isupper() and not when[:2].isupper():
            when = when[0].lower() + when[1:]
        if when.lower().startswith("when "):
            when = when[5:]
        if not when or not do:
            return None
        entry = {"when": when, "do": do, "learned": date.today().isoformat()}
        if stage:
            entry["stage"] = stage
        f = skill.path.parent / "replay.json"
        spec = None
        if f.exists():
            try:
                spec = json.loads(f.read_text())
            except (OSError, ValueError):
                spec = None
        if spec is not None:
            spec["variations"] = ([v for v in spec.get("variations") or [] if str(v.get("when", "")).lower() != when.lower()] + [entry])[-20:]
            f.write_text(json.dumps(spec, indent=2))
            lines = [variation_line(v) for v in spec["variations"]]
        else:
            m = re.search(r"Variations learned:\n((?:- .*(?:\n|$))*)", skill.body)
            lines = [x for x in (m.group(1).splitlines() if m else []) if x.strip() and not x.lower().startswith(f"- when {when.lower()}:")]
            lines.append(variation_line(entry))
        self.set_variations(skill, lines)
        return entry

    def delete(self, name: str) -> bool:
        s = self.get(name)
        if not s:
            return False
        shutil.rmtree(s.path.parent, ignore_errors=True)
        return True

    def index(self) -> list[tuple[str, str]]:
        out = []
        for s in self.all():
            tag = ""
            f = s.path.parent / "replay.json"
            if f.exists():
                try:
                    spec = json.loads(f.read_text())
                    names = [p.get("name") for p in spec.get("params", []) if p.get("name")]
                    cases = [str(v.get("when", ""))[:70] for v in spec.get("variations") or [] if v.get("when")]
                except (OSError, ValueError, AttributeError):
                    names, cases = [], []
                known = f"; knows cases: {'; '.join(cases[-3:])}" if cases else ""
                tag = f" [recorded; inputs: {', '.join(names) or 'none'}{known}]"
            out.append((s.name, s.description + tag))
        return out


class SkillTool(Tool):
    name = "skill"
    description = (
        "Saved procedures for the user's recurring tasks. `read` (name) before following one; `run` (name, params) replays a "
        "[recorded] skill's steps directly, fast and without reasoning per step, and stops at the first step that fails (do that step "
        "yourself, then continue with `run` start_at the next step; `end_at` stops early so you can do something the skill doesn't cover, "
        "like changing a field it never touches; it checks each stage reached what the demo reached and hands you the stage's goal "
        "when something differs); `learn` (name, when, do, stage) records a case the recording doesn't cover and how you handled it, "
        "so later runs know it; `test` (name, optional params) dry-runs a [recorded] skill up to its submitting step with the demo's "
        "values — nothing is submitted — only when the user asks to test it; `save` (name; "
        "description = what it does + when to use it; instructions = the general steps that worked, inputs, checks, pitfalls); "
        "`list`; `delete`."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "read", "run", "test", "save", "learn", "delete"]},
            "params": {"type": "object", "additionalProperties": {"type": "string"}, "description": "run: values for the skill's inputs."},
            "start_at": {"type": "integer", "description": "run: continue a replay from this step after doing an earlier step yourself."},
            "end_at": {"type": "integer", "description": "run: stop after this step, to do something the skill doesn't cover before continuing."},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "instructions": {"type": "string", "description": "Markdown body of the skill."},
            "when": {"type": "string", "description": "learn: the situation, as it can be recognised next time (e.g. “the job has no previous build”)."},
            "do": {"type": "string", "description": "learn: what to do instead, generally (no one-off values)."},
            "stage": {"type": "integer", "description": "learn: the stage it applies to, if one."},
        },
        "required": ["action"],
    }

    def __init__(self, store: SkillStore):
        self.store = store
        self.approved: dict[tuple[str, str], dict] = {}

    async def test(self, name: str, inp: dict, ctx: ToolContext) -> ToolOutput:
        from .procedure import describe_check, test_end, upgrade
        from .replay import Replayer, fill, load, needed
        from .teach import describe
        s = self.store.get(name)
        spec = load(s.path.parent) if s else None
        if not spec:
            return ToolOutput(f"“{name}” isn't a recorded skill, so there's nothing to test.", ok=False)
        if ctx.no_screen:
            return ToolOutput("Testing a recorded skill uses the screen, which is off here.", ok=False)
        spec = upgrade(spec)
        params = {p["name"]: str(p.get("example") or "") for p in spec.get("params", []) if not p.get("secret")}
        params.update({str(k): str(v) for k, v in (inp.get("params") or {}).items()})
        if any(p.get("secret") and not params.get(p["name"]) for p in spec.get("params", [])):
            return ToolOutput("This skill needs a password while it runs, so it can't be tested unattended; it will ask when it really runs.",
                              "not tested")
        end, stop = test_end(spec.get("steps", []))
        if end < 1:
            return ToolOutput(f"Nothing to test: the first step ({describe(stop)}) already changes something.", "not tested")
        missing = [m for m in needed(spec, 1, end) if not params.get(m)]
        if missing:
            return ToolOutput(f"Can't test without values for {', '.join(missing)}; pass them as params.", "needs inputs", ok=False)
        rp = Replayer(ctx, s.path.parent, s.name)
        r = await rp.run(spec, params, 1, end)
        used = ", ".join(f"{k}={v}" for k, v in params.items() if v) or "no inputs"
        if not r.ok:
            blocks = r.content if isinstance(r.content, list) else [{"type": "text", "text": str(r.content)}]
            head = (f"Test of “{s.name}” with the demo's values ({used}) did not replay cleanly. Nothing was submitted. Fix the recording "
                    "before the user relies on it: drop a step that was noise or make a value an input with teach save edit=true (the "
                    "skill's own step numbers), or tell the user what you found.\n\n")
            return ToolOutput([{**blocks[0], "text": head + blocks[0]["text"]}] + blocks[1:], "test failed", ok=False)
        body = [l for l in str(r.content).splitlines() if not l.startswith(("Stopped after step", "Confirm from what"))]
        bad = []
        if stop:
            st = fill(stop, rp.values)
            for c in [c for c in st.get("expect") or [] if c.get("when") == "before"]:
                try:
                    await rp.check(st, c, rp.values)
                    body.append(f"✓ before step {stop['id']}: {describe_check(c)}")
                except Exception as e:
                    bad.append(f"✗ before step {stop['id']}: {e}")
            body += bad
            body.append(f"Stopped before step {stop['id']} ({describe(stop)}) — not done; the screen is left there and nothing was submitted.")
        verdict = "found a problem before the final step" if bad else "replays cleanly"
        return ToolOutput(f"Test of “{s.name}” with the demo's values ({used}): {verdict}.\n" + "\n".join(body),
                          f"test: {verdict}", ok=not bad)

    def inputs(self, spec: dict, inp: dict) -> dict:
        names = {p.get("name") for p in spec.get("params", [])}
        return {k: str(v) for k, v in (inp.get("params") or {}).items() if k in names}

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        a = inp.get("action", "")
        name = inp.get("name") or ""
        if a == "save":
            exists = self.store.get(name) is not None
            return Prepared(title=f"{'Update' if exists else 'Save'} skill “{slug(name)}”", detail=inp.get("description", ""),
                            icon="wand.and.stars", assessment=Assessment(REVERSIBLE))
        if a == "run":
            from .replay import assess, load
            s = self.store.get(name)
            spec = load(s.path.parent) if s else None
            if not spec:
                return Prepared(title=f"Run skill “{name}”", icon="play.circle", assessment=Assessment(READ))
            from .teach import describe
            start = max(1, int(inp.get("start_at") or 1))
            end = int(inp["end_at"]) if inp.get("end_at") else None
            steps = spec.get("steps", [])[start - 1:end]
            detail = "\n".join(f"{x['id']}. {describe(x)}" for x in steps[:12]) + ("\n…" if len(steps) > 12 else "")
            title = f"Run skill “{s.name}” ({len(steps)} steps)" if start == 1 else f"Continue skill “{s.name}” from step {start}"
            risk = assess({"steps": steps}, s.name)
            if start > 1 and self.approved.get((getattr(ctx, "task_id", ""), s.name)) == self.inputs(spec, inp):
                risk = Assessment(REVERSIBLE, "continues a run the user already approved in this task")
            return Prepared(title=title, detail=detail, icon="play.circle", assessment=risk, approval_title=f"Run the skill “{s.name}”?")
        if a == "test":
            from .procedure import test_end
            from .replay import load
            s = self.store.get(name)
            spec = load(s.path.parent) if s else None
            end, stop = test_end(spec.get("steps", [])) if spec else (0, None)
            what = f" (stops before step {stop['id']})" if stop else ""
            return Prepared(title=f"Test skill “{s.name if s else name}”{what}", icon="checkmark.circle", assessment=Assessment(REVERSIBLE),
                            detail="Replays the recording with the demo's values; nothing is submitted.")
        if a == "learn":
            return Prepared(title=f"Teach skill “{slug(name)}” a new case", detail=f"When {inp.get('when', '')}: {inp.get('do', '')}",
                            icon="wand.and.stars", assessment=Assessment(REVERSIBLE))
        if a == "delete":
            return Prepared(title=f"Delete skill “{name}”", icon="wand.and.stars", assessment=Assessment(DESTRUCTIVE, "deletes a saved skill"),
                            approval_title=f"Delete the skill “{name}”?")
        return Prepared(title="List skills" if a == "list" else f"Open skill “{name}”", icon="wand.and.stars", assessment=Assessment(READ))

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        a = inp.get("action")
        name = str(inp.get("name") or "")
        if a == "list":
            rows = [f"- {s.name}: {s.description} (used {s.uses}×)" for s in self.store.all()]
            return ToolOutput("\n".join(rows) or "No skills saved yet.", f"{len(rows)} skills")
        if a == "read":
            s = self.store.get(name)
            if not s:
                return ToolOutput(f"No skill named “{name}”. Skills: {', '.join(n for n, _ in self.store.index()) or 'none'}", ok=False)
            self.store.record_use(s)
            return ToolOutput(f"# Skill: {s.name}\n{s.description}\n\n{s.body}", s.description[:140])
        if a == "run":
            from .replay import Replayer, load, needed
            s = self.store.get(name)
            if not s:
                return ToolOutput(f"No skill named “{name}”. Skills: {', '.join(n for n, _ in self.store.index()) or 'none'}", ok=False)
            spec = load(s.path.parent)
            if not spec:
                return ToolOutput(f"“{s.name}” has no recorded steps to replay; read it and follow its instructions instead.", ok=False)
            if ctx.no_screen:
                return ToolOutput("Replaying a recorded skill uses the screen, which is off here.", ok=False)
            params = {str(k): str(v) for k, v in (inp.get("params") or {}).items()}
            start = max(1, int(inp.get("start_at") or 1))
            if start > len(spec.get("steps", [])):
                return ToolOutput(f"“{s.name}” has only {len(spec.get('steps', []))} steps.", ok=False)
            end = int(inp["end_at"]) if inp.get("end_at") else None
            missing = [p for p in needed(spec, start, end) if not params.get(p)]
            if missing:
                from .replay import read_at
                info = {p.get("name"): p for p in spec.get("params", [])}
                rows = []
                for m in missing:
                    src = read_at(spec, m)
                    if src:
                        rows.append(f"- {m}: the value step {src['id']} reads from the screen (it was {src.get('example', '')} in the demo)")
                    else:
                        rows.append(f"- {m}: {info.get(m, {}).get('description') or ''}"
                                    + (f" (example: {info[m]['example']})" if info.get(m, {}).get("example") and not info[m].get("secret") else ""))
                return ToolOutput("The skill needs these inputs; get them (from the request, or ask the user — never guess a password), then "
                                  "run it again with params:\n" + "\n".join(rows), "needs inputs", ok=False)
            if start == 1:
                self.store.record_use(s)
            self.approved[(getattr(ctx, "task_id", ""), s.name)] = self.inputs(spec, inp)
            return await Replayer(ctx, s.path.parent, s.name).run(spec, params, start, end)
        if a == "save":
            desc = str(inp.get("description") or "").strip()
            body = str(inp.get("instructions") or "").strip()
            if not name or not desc or not body:
                return ToolOutput("save needs name, description and instructions", ok=False)
            s = self.store.save(name, desc, body)
            return ToolOutput(f"Saved skill “{s.name}” ({s.path}). The user can see and edit it in Settings → Skills.", s.name,
                              created=(str(s.path),))
        if a == "test":
            return await self.test(name, inp, ctx)
        if a == "learn":
            s = self.store.get(name)
            if not s:
                return ToolOutput(f"No skill named “{name}”. Skills: {', '.join(n for n, _ in self.store.index()) or 'none'}", ok=False)
            entry = self.store.add_variation(s, str(inp.get("when") or ""), str(inp.get("do") or ""), int(inp.get("stage") or 0))
            if not entry:
                return ToolOutput("learn needs when (the situation) and do (how to handle it)", ok=False)
            return ToolOutput(f"Learned for “{s.name}”: when {entry['when']} → {entry['do']}", "learned")
        if a == "delete":
            ok = self.store.delete(name)
            return ToolOutput("deleted" if ok else f"no skill named {name}", ok=ok)
        return ToolOutput(f"unknown action {a}", ok=False)
