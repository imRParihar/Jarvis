from __future__ import annotations

import json
import re
from urllib.parse import unquote, urlsplit

from .teach import BROWSERS, describe

TOKEN = re.compile(r"(<\*>|\{[a-z0-9_]+\})")
PLACE = re.compile(r"\{[a-z0-9_]+\}")
SEP = re.compile(r"([/#?&=;])")
CHECK_TYPES = {"page", "window", "value", "field", "exists"}
STATE_WORDS = {"edited", "locked", "modified", "saved", "unsaved", "read-only", "converted"}


def strip_query(url: str) -> str:
    base, sep, frag = url.partition("#")
    return base.split("?", 1)[0] + (sep + frag.split("?", 1)[0] if sep else "")


def url_template(url: str) -> str:
    url = strip_query(url).rstrip("/")
    m = re.match(r"([a-z][a-z0-9+.-]*://[^/#?]*)(.*)", url, re.I | re.S)
    head, rest = (m.group(1), m.group(2)) if m else ("", url)
    parts = SEP.split(rest)
    return head + "".join(p if SEP.fullmatch(p) or PLACE.search(p) or not (re.search(r"[\d\s%-]", p) or len(p) > 30) else "<*>"
                          for p in parts)


def url_matches(template: str, url: str, values: dict | None = None) -> bool:
    values = values or {}
    rx = []
    for p in TOKEN.split(template):
        if p == "<*>":
            rx.append(r"[^/#?]*")
        elif PLACE.fullmatch(p):
            v = values.get(p[1:-1])
            rx.append(re.escape(unquote(str(v))) if v else r"[^/#?]+")
        else:
            rx.append(re.escape(unquote(p)))
    return re.fullmatch("".join(rx), unquote(strip_query(url)).rstrip("/"), re.I | re.S) is not None


def value_pattern(example: str) -> str | None:
    ex = (example or "").strip()
    if not ex or len(ex) > 60 or PLACE.search(ex):
        return None
    if re.search(r"[A-Za-z]", ex):
        return None if re.search(r"\s", ex) else r"\S+"
    return "".join(r"\d+" if t[0].isdigit() else r"\s+" if t.isspace() else re.escape(t) for t in re.findall(r"\d+|\s+|.", ex))


def title_words(title: str) -> list[str]:
    words = []
    for w in re.findall(r"[^\s|·:,()\[\]—–]+", title or ""):
        w = w.strip("-.\"'“”")
        if PLACE.search(w) or (re.search(r"[^\W\d_]", w) and not re.search(r"\d", w) and w.lower() not in STATE_WORDS):
            if w not in words:
                words.append(w)
    return words[:8]


def domain(url: str) -> str:
    try:
        u = urlsplit(url)
    except ValueError:
        return url[:40]
    return u.netloc or u.path.rstrip("/").rsplit("/", 1)[-1] or url[:40]


def is_browser(step: dict) -> bool:
    return (step.get("app") or {}).get("bundle_id") in BROWSERS


FORM_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem",
              "AXMenuButton", "AXSlider", "AXIncrementor", "AXStaticText"}


def opens(step: dict) -> bool:
    if step["kind"] in ("open_url", "menu"):
        return True
    if step["kind"] == "key":
        return "cmd+" in step.get("combo", "")
    return step["kind"] == "click" and (step.get("target") or {}).get("role") not in FORM_ROLES and not step.get("marked")


def same_field(a: dict, b: dict) -> bool:
    if a.get("near") and b.get("near"):
        return a["near"] == b["near"]
    return bool(a.get("label")) and a.get("label") == b.get("label")


def same_app(a: dict, b: dict) -> bool:
    return (a.get("app") or {}).get("bundle_id") == (b.get("app") or {}).get("bundle_id")


def window_check(steps: list[dict], k: int, current: str | None) -> dict | None:
    s = steps[k]
    if is_browser(s) or s["kind"] not in ("click", "key", "menu") or k + 1 >= len(steps):
        return None
    nxt = steps[k + 1]
    title = (nxt.get("target") or {}).get("window")
    if not same_app(nxt, s) or nxt["kind"] not in ("click", "type", "read") or not title or title_words(title) == title_words(current or ""):
        return None
    words = title_words(title)
    return {"type": "window", "title": title, "words": words, "why": "the next step happens in this window"} if words else None


def add_checks(steps: list[dict]) -> None:
    page: dict[str, str] = {}
    window: dict[str, str] = {}
    for k, s in enumerate(steps):
        b = (s.get("app") or {}).get("bundle_id", "")
        checks = [c for c in s.get("expect", []) if c.get("source") == "author"]
        w = window_check(steps, k, (s.get("target") or {}).get("window") or window.get(b))
        if w:
            checks.append(w)
        if (s.get("target") or {}).get("window"):
            window[b] = s["target"]["window"]
        if s["kind"] == "read":
            p = value_pattern(str(s.get("example", "")))
            if p:
                checks.append({"type": "value", "name": s["var"], "pattern": p, "why": f"{{{s['var']}}} has the same shape as in the demo"})
        if is_browser(s):
            here = s.get("url") or page.get(b)
            if s["kind"] == "open_url" and s.get("url"):
                checks.append({"type": "page", "url": url_template(s["url"]), "why": "the page opened"})
            elif s["kind"] in ("click", "key", "menu"):
                nxt = next((x for x in steps[k + 1:] if is_browser(x) and same_app(x, s) and (x.get("url") or x["kind"] == "open_url")), None)
                if nxt and nxt["kind"] != "open_url" and here and strip_query(nxt["url"]).rstrip("/") != strip_query(here).rstrip("/"):
                    checks.append({"type": "page", "url": url_template(nxt["url"]), "why": "lands on the kind of page the demo went to"})
            if s.get("url"):
                page[b] = s["url"]
        if s.get("form"):
            opener = next((j for j in range(k - 1, -1, -1) if same_app(steps[j], s) and opens(steps[j])), None)
            typed = [x.get("target") or {} for x in steps[(opener if opener is not None else -1) + 1:k] if x["kind"] == "type"]
            for f in s.get("form") or []:
                value = str(f.get("value", ""))
                if PLACE.search(value) and "\n" not in value and len(value) <= 120:
                    target = {"role": f.get("role", "AXTextField")}
                    for key in ("near", "label"):
                        if f.get(key):
                            target[key] = f[key]
                    if len(target) > 1:
                        names = ", ".join(PLACE.findall(value))
                        checks.append({"type": "field", "when": "before", "target": target, "equals": value,
                                       "why": f"the form shows this run's {names}"})
                        if opener is not None and not any(same_field(t, target) for t in typed):
                            steps[opener].setdefault("expect", []).append({"type": "field", "target": target, "equals": value,
                                                                            "why": f"the form that opened is the one for this run's {names}"})
        if checks:
            s["expect"] = checks
        else:
            s.pop("expect", None)


NAV_ROLES = {"AXLink", "AXCell", "AXStaticText", "AXGroup", "AXRow", "AXImage", "AXHeading", ""}
SECRET_QUERY = re.compile(r"[?&#;](code|token|access_token|id_token|state|session|sid|sig|signature|auth|nonce|key|password)=", re.I)


def navigational(s: dict) -> bool:
    if s["kind"] == "open_url":
        return True
    t = s.get("target") or {}
    if s["kind"] != "click" or t.get("role") not in NAV_ROLES or t.get("by") == "position" or s.get("button") == "right":
        return False
    if s.get("marked") or s.get("commit") or s.get("form") or s.get("capture") or s.get("optional") is False:
        return False
    return not PLACE.search(json.dumps({k: t.get(k) for k in ("label", "text", "near", "id")}, ensure_ascii=False))


def direct_jumps(steps: list[dict]) -> tuple[list[dict], list[str]]:
    out, notes, k = [], [], 0
    while k < len(steps):
        s = steps[k]
        if is_browser(s) and s["kind"] == "open_url" and not PLACE.search(s.get("url") or ""):
            m = k
            while m + 1 < len(steps) and same_app(steps[m + 1], s) and navigational(steps[m + 1]) and steps[m + 1]["kind"] != "open_url":
                m += 1
            run = steps[k:m + 1]
            nxt = steps[m + 1] if m + 1 < len(steps) else None
            landing = (nxt.get("url") or (nxt.get("target") or {}).get("page")) if nxt and same_app(nxt, s) else None
            clicks = [x for x in run if x["kind"] == "click"]
            here = run[-1].get("url") or (run[-1].get("target") or {}).get("page") or ""
            if (clicks and landing and nxt["kind"] != "open_url" and not PLACE.search(landing) and not SECRET_QUERY.search(landing)
                    and strip_query(landing).rstrip("/") != strip_query(here).rstrip("/")):
                jump = {"kind": "open_url", "app": s.get("app") or {}, "url": landing, "id": s.get("id"), "jumps": [describe(x) for x in run]}
                shot = next((x.get("shot") for x in reversed(clicks) if x.get("shot")), None)
                if shot:
                    jump["shot"] = shot
                notes.append(f"steps {run[0].get('id')}–{run[-1].get('id')} ({'; '.join(jump['jumps'])}) became one jump to {landing}")
                out.append(jump)
                k = m + 1
                continue
        out.append(s)
        k += 1
    return out, notes


def test_end(steps: list[dict]) -> tuple[int, dict | None]:
    from .policy import DESTRUCTIVE, REVERSIBLE, assess_label, assess_shell
    typed = False
    for k, s in enumerate(steps, 1):
        t = s.get("target") or {}
        risky = s.get("marked") or s.get("commit")
        if s["kind"] in ("click", "menu"):
            label = " ".join(s.get("path") or []) if s["kind"] == "menu" else (t.get("label") or t.get("text") or "")
            risky = risky or assess_label([label]).tier >= DESTRUCTIVE
        if s["kind"] == "shell":
            cmd = str(s.get("command") or "")
            writes = re.search(r"(?<![0-9&])>(?!&)|\btee\b", re.sub(r"\d?>\s*/dev/null|2>&1", "", cmd))
            risky = risky or s.get("interactive") or writes or assess_shell(cmd).tier >= REVERSIBLE
        if s["kind"] == "key" and typed and s.get("combo") in ("return", "enter", "cmd+return", "cmd+enter"):
            risky = True
        if risky:
            return k - 1, s
        typed = s["kind"] == "type"
    return len(steps), None


def mark_commit(steps: list[dict]) -> None:
    for s in steps:
        s.pop("commit", None)
    if any(s.get("marked") for s in steps):
        return
    for s in reversed(steps):
        if s["kind"] == "click" and (s.get("target") or {}).get("role") == "AXButton" and any(
                PLACE.search(str(f.get("value", ""))) and "\n" not in str(f.get("value", "")) for f in s.get("form") or []):
            s["commit"] = True
            return


def plain(step: dict) -> str:
    return describe({k: v for k, v in step.items() if k not in ("marked", "commit")})


def auto_stages(steps: list[dict]) -> list[dict]:
    starts = []
    for k, s in enumerate(steps):
        prev = steps[k - 1] if k else None
        if k == 0:
            starts.append(k)
        elif s["kind"] == "open_url" and not (prev and prev["kind"] in ("app", "open_url")):
            starts.append(k)
        elif s["kind"] == "app" and (prev or {}).get("kind") != "app":
            starts.append(k)
        elif prev and prev["kind"] == "read":
            starts.append(k)
        elif s.get("marked") or s.get("commit"):
            starts.append(k)
    stages = []
    for n, a in enumerate(starts):
        b = (starts[n + 1] if n + 1 < len(starts) else len(steps)) - 1
        chunk = steps[a:b + 1]
        url = next((x.get("url") for x in chunk if x.get("url")), "")
        app = next(((x.get("app") or {}).get("name") for x in chunk if (x.get("app") or {}).get("name")), "")
        if chunk[-1].get("marked") or chunk[-1].get("commit"):
            goal = plain(chunk[-1])
        elif chunk[-1]["kind"] == "read":
            goal = f"Find and read {{{chunk[-1]['var']}}}"
        else:
            goal = f"Steps {a + 1}–{b + 1} in {domain(url) if url else app}"
        stages.append({"goal": goal, "from": a + 1, "to": b + 1})
    return stages


def apply_stages(steps: list[dict], stages: list[dict]) -> list[dict]:
    clean = []
    for st in stages:
        a, b = int(st.get("from", 0)), int(st.get("to", 0))
        if 1 <= a <= b <= len(steps) and (not clean or a == clean[-1]["to"] + 1):
            clean.append({"goal": str(st.get("goal") or f"Steps {a}–{b}")[:200], "from": a, "to": b})
    if not clean or clean[0]["from"] != 1 or clean[-1]["to"] != len(steps):
        clean = auto_stages(steps)
    for n, st in enumerate(clean, 1):
        for s in steps[st["from"] - 1:st["to"]]:
            s["stage"] = n
    return clean


def authored(goals: list, steps: list[dict]) -> list[dict]:
    firsts = sorted({int(g.get("first") or 0) for g in goals if isinstance(g, dict)})
    if not firsts or firsts[0] != 1 or firsts[-1] > len(steps):
        return []
    by_first = {int(g["first"]): str(g.get("goal") or "") for g in goals if isinstance(g, dict) and g.get("first")}
    out = []
    for n, a in enumerate(firsts):
        b = (firsts[n + 1] - 1) if n + 1 < len(firsts) else len(steps)
        out.append({"goal": by_first.get(a) or f"Steps {a}–{b}", "from": a, "to": b})
    return out


def author_checks(extra: list, steps: list[dict]) -> None:
    for c in extra or []:
        if not isinstance(c, dict) or c.get("type") not in CHECK_TYPES:
            continue
        k = int(c.get("step") or 0)
        if not 1 <= k <= len(steps):
            continue
        check = {key: c[key] for key in ("type", "url", "title", "name", "pattern", "target", "equals", "when", "why") if key in c}
        if check["type"] == "window":
            check["words"] = title_words(str(check.get("title") or ""))
            if not check["words"]:
                continue
        if check["type"] in ("field", "exists") and not isinstance(check.get("target"), dict):
            continue
        if check["type"] == "page" and not check.get("url"):
            continue
        if check["type"] == "value" and not (check.get("name") and check.get("pattern")):
            continue
        check["source"] = "author"
        steps[k - 1].setdefault("expect", []).append(check)


def describe_check(c: dict) -> str:
    t = c.get("type")
    if t == "page":
        return f"page looks like {c.get('url', '')}"
    if t == "window":
        return f"window looks like “{c.get('title', '')}”"
    if t == "value":
        return f"{{{c.get('name')}}} looks like {c.get('pattern')}"
    if t == "field":
        tg = c.get("target") or {}
        when = "before: " if c.get("when") == "before" else ""
        return f"{when}field next to “{tg.get('near') or tg.get('label')}” shows {c.get('equals')}"
    if t == "exists":
        tg = c.get("target") or {}
        return f"{tg.get('label') or tg.get('near') or tg.get('text') or 'element'} is there"
    return t or ""


def stage_of(spec: dict, step_no: int) -> tuple[int, dict | None]:
    for n, st in enumerate(spec.get("stages") or [], 1):
        if st["from"] <= step_no <= st["to"]:
            return n, st
    return 0, None


def upgrade(spec: dict) -> dict:
    steps = spec.get("steps", [])
    if not spec.get("stages"):
        spec["stages"] = apply_stages(steps, [])
        if not any(s.get("expect") for s in steps):
            add_checks(steps)
    spec.setdefault("variations", [])
    return spec


def variation_line(v: dict) -> str:
    where = f"(stage {v['stage']}) " if v.get("stage") else ""
    return f"- {where}When {v.get('when', '')}: {v.get('do', '')}"


def variations_for(spec: dict, stage: int) -> list[dict]:
    return [v for v in spec.get("variations") or [] if not v.get("stage") or v.get("stage") == stage]


def knowledge_lines(k: dict | None) -> list[str]:
    k = k or {}
    out: list[str] = []
    if k.get("lessons"):
        out += ["Learned:"] + [f"- {x}" for x in k["lessons"]] + [""]
    if k.get("tried"):
        out.append("Also tried in the demo:")
        for t in k["tried"]:
            where = f" (demo steps {t['steps']})" if t.get("steps") else ""
            out.append(f"- {t['what']}{where}" + (f" → {t['result']}" if t.get("result") else ""))
        out.append("")
    if k.get("also_said"):
        out += ["Also said during the demo:"] + [f"- {x}" for x in k["also_said"]] + [""]
    return out


def render_guide(desc: str, steps: list[dict], knowledge: dict) -> str:
    lines = [desc, "", "Learned from a demonstration whose path depends on what turns up, so it isn't replayed step by step. Use it as "
             "guidance: start from what worked, skip what didn't, and check the result the way the user did.", ""]
    lines += knowledge_lines(knowledge)
    if steps:
        lines.append("What the user did (demo step numbers, for reference):")
        for st in steps:
            lines.append(f"{st['id']}. {describe(st)}")
            lines += [f"   note: {n}" for n in st.get("notes") or []]
    return "\n".join(lines).rstrip()


def render_body(desc: str, inputs: list[dict], steps: list[dict], stages: list[dict], variations: list[dict],
                knowledge: dict | None = None) -> str:
    lines = [desc, "", "Recorded from a demonstration. `skill run` replays the steps directly and checks as it goes that each stage "
             "reaches what it reached in the demo. If a step or a check fails, it stops and hands that stage to you: reach the stage's "
             "goal your own way, then continue with `skill run` start_at as it says.", ""]
    if inputs:
        lines.append("Inputs:")
        for i in inputs:
            ex = f" (example: {i['example']})" if i.get("example") and not i.get("secret") else ""
            lines.append(f"- {i['name']}: {i.get('description') or ''}{ex}".rstrip())
        lines.append("")
    reads = [s.get("var") or s.get("capture") for s in steps if s.get("var") or s.get("capture")]
    if reads:
        lines += ["Values it reads from the screen while running: " + ", ".join(reads), ""]
    lines.append("Stages:")
    for n, st in enumerate(stages, 1):
        lines.append(f"{n}. {st['goal']} (steps {st['from']}–{st['to']})")
        for s in steps[st["from"] - 1:st["to"]]:
            lines.append(f"   {s['id']}. {describe(s)}")
            for c in s.get("expect") or []:
                lines.append(f"      check: {describe_check(c)}")
            lines += [f"      note: {n}" for n in s.get("notes") or []]
    extra = knowledge_lines(knowledge)
    if extra:
        lines += [""] + extra[:-1]
    if variations:
        lines += ["", "Variations learned:"] + [variation_line(v) for v in variations]
    return "\n".join(lines)
