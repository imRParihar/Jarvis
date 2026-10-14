from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from ..policy import DESTRUCTIVE, EXTERNAL, Assessment, assess_file_op, assess_file_paths
from .base import Prepared, Tool, ToolContext, ToolOutput, clip, untrusted

KINDS = {
    "pdf": "com.adobe.pdf", "image": "public.image", "photo": "public.image", "folder": "public.folder",
    "audio": "public.audio", "music": "public.audio", "video": "public.movie", "movie": "public.movie",
    "presentation": "public.presentation", "spreadsheet": "public.spreadsheet", "text": "public.text",
    "code": "public.source-code", "app": "com.apple.application-bundle", "archive": "public.archive",
    "document": "public.content", "email": "com.apple.mail.emlx", "screenshot": "public.image",
}
TEXT_CONVERTIBLE = {".rtf", ".doc", ".docx", ".html", ".htm", ".odt", ".webarchive", ".rtfd"}


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(p)).resolve()


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def _mdls(path: str, name: str) -> str:
    try:
        out = subprocess.run(["/usr/bin/mdls", "-raw", "-name", name, path], capture_output=True, text=True, timeout=3)
        v = out.stdout.strip()
        return "" if v in ("(null)", "") else v
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _where_from(path: str) -> str:
    raw = _mdls(path, "kMDItemWhereFroms")
    urls = [l.strip().strip('",') for l in raw.splitlines() if "http" in l]
    return urls[0] if urls else ""


def _unique(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suf = dest.stem, dest.suffix
    for i in range(2, 1000):
        cand = dest.with_name(f"{stem} {i}{suf}")
        if not cand.exists():
            return cand
    return dest


def downloaded(p: Path) -> bool:
    try:
        return subprocess.run(["/usr/bin/xattr", "-p", "com.apple.quarantine", str(p)], capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class FilesTool(Tool):
    name = "files"
    description = (
        "Find and manage files: `search` (Spotlight by name, text, kind, folder, recency, download URL), `list`, `read` (text; "
        "docx/rtf/html converted), `info`, `write`, `move`/`copy`/`rename`, `mkdir`, `trash` (reversible — never delete "
        "permanently). Paths may use ~."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["search", "list", "read", "info", "write", "move", "copy", "rename", "mkdir", "trash"]},
            "path": {"type": "string", "description": "list/read/info/write/mkdir/rename."},
            "paths": {"type": "array", "items": {"type": "string"}, "description": "move/copy/trash sources."},
            "dest": {"type": "string", "description": "move/copy: folder · rename: new name."},
            "content": {"type": "string", "description": "Text to write (write)."},
            "overwrite": {"type": "boolean", "description": "Allow replacing a file."},
            "name": {"type": "string", "description": "search: filename contains (case-insensitive)."},
            "text": {"type": "string", "description": "search: words in the file name or content."},
            "kind": {"type": "string", "description": "search: " + ", ".join(sorted(KINDS))},
            "folder": {"type": "string", "description": "search: only inside this folder."},
            "modified_within_days": {"type": "number", "description": "search: modified in the last N days."},
            "added_within_days": {"type": "number", "description": "search: added/downloaded in the last N days."},
            "downloaded_from": {"type": "string", "description": "search: download source URL contains (e.g. a domain)."},
            "limit": {"type": "integer", "description": "Max results (default 25)."},
            "max_chars": {"type": "integer", "description": "read: max characters (default 20000)."},
        },
        "required": ["action"],
    }

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        op = inp.get("action", "")
        dest_exists = False
        detail = inp.get("path") or ", ".join(inp.get("paths") or [])[:300]
        if op == "write" and inp.get("path"):
            dest_exists = _expand(inp["path"]).exists()
        elif op in ("move", "copy") and inp.get("dest"):
            d = _expand(inp["dest"])
            dest_exists = bool(inp.get("overwrite")) and any((d / Path(p).name).exists() for p in inp.get("paths") or [])
            detail = f"{detail} → {inp['dest']}"
        elif op == "rename" and inp.get("dest"):
            detail = f"{inp.get('path')} → {inp['dest']}"
        elif op == "search":
            bits = [f"{k}={inp[k]}" for k in ("name", "text", "kind", "folder", "modified_within_days", "added_within_days", "downloaded_from") if inp.get(k)]
            detail = " ".join(bits)
        titles = {"search": "Search files", "list": "List folder", "read": "Read file", "info": "File info", "write": "Write file",
                  "move": "Move files", "copy": "Copy files", "rename": "Rename", "mkdir": "Create folder", "trash": "Move to Trash"}
        icons = {"search": "magnifyingglass", "list": "folder", "read": "doc.text", "info": "info.circle", "write": "square.and.pencil",
                 "move": "arrow.right.doc.on.clipboard", "copy": "doc.on.doc", "rename": "character.cursor.ibeam", "mkdir": "folder.badge.plus",
                 "trash": "trash"}
        detail = detail.replace(str(Path.home()), "~")
        assessment = assess_file_op(op, dest_exists)
        approval = "Overwrite existing file(s)?"
        if op in ("read", "info", "copy", "move", "rename", "write"):
            secret = assess_file_paths([inp.get("path") or "", inp.get("dest") or "", *(inp.get("paths") or [])])
            if secret:
                assessment = Assessment(EXTERNAL, f"touches {secret}")
                approval = f"Let Jarvis {titles.get(op, op).lower()} {secret}?"
        if op in ("write", "move", "copy", "rename", "mkdir", "trash"):
            targets = [inp.get("dest") or "", inp.get("path") or ""] + (list(inp.get("paths") or []) if op in ("move", "trash", "rename") else [])
            protected = assess_file_paths(targets, writing=True)
            if protected:
                assessment = Assessment(EXTERNAL if ctx.strict else DESTRUCTIVE, f"changes {protected}")
                approval = f"Let Jarvis {titles.get(op, op).lower()} in {protected}?"
        return Prepared(title=titles.get(op, op), detail=detail, icon=icons.get(op, "doc"), assessment=assessment,
                        approval_title=approval)

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        try:
            return await asyncio.to_thread(self._run, inp, ctx)
        except PermissionError as e:
            where = getattr(e, "filename", "") or ""
            return ToolOutput(
                f"macOS blocked access to {where}. Jarvis needs file access: the user can click Allow on the macOS prompt, "
                "or grant Jarvis Full Disk Access (menu bar → Permissions…). Tell the user this.",
                "blocked by macOS privacy", ok=False,
            )

    def _run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        op = inp.get("action")
        if op == "search":
            return self._search(inp)
        if op == "list":
            p = _expand(inp.get("path") or "~")
            if not p.is_dir():
                return ToolOutput(f"not a folder: {p}", ok=False)
            entries = []
            for e in sorted(p.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
                if e.name.startswith("."):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                kind = "dir" if e.is_dir() else _human(st.st_size)
                entries.append(f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}  {kind:>8}  {e.name}{'/' if e.is_dir() else ''}")
            limit = int(inp.get("limit") or 200)
            more = f"\n… {len(entries) - limit} more" if len(entries) > limit else ""
            return ToolOutput(f"{p} ({len(entries)} items, newest first)\n" + "\n".join(entries[:limit]) + more, f"{len(entries)} items")
        if op == "read":
            p = _expand(inp.get("path", ""))
            if not p.is_file():
                return ToolOutput(f"not a file: {p}", ok=False)
            limit = int(inp.get("max_chars") or 20000)
            if p.suffix.lower() in TEXT_CONVERTIBLE:
                out = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", str(p)], capture_output=True, text=True, timeout=20)
                text = out.stdout
            elif p.suffix.lower() == ".pdf":
                return ToolOutput("PDF text extraction: use `apps` open_file to view it, or `shell` with `mdimport -t -d2` / other tools.",
                                  "pdf not supported yet", ok=False)
            else:
                raw = p.read_bytes()[: limit * 4]
                if b"\x00" in raw[:4096]:
                    return ToolOutput(f"{p.name} looks binary ({_human(p.stat().st_size)}).", "binary file", ok=False)
                text = raw.decode(errors="replace")
            body = text[:limit] + (f"\n… [truncated, {len(text) - limit} more chars]" if len(text) > limit else "")
            return ToolOutput(untrusted(body, str(p)), f"{len(text)} chars", external=downloaded(p))
        if op == "info":
            p = _expand(inp.get("path", ""))
            if not p.exists():
                return ToolOutput(f"no such path: {p}", ok=False)
            st = p.stat()
            lines = [f"path: {p}", f"size: {_human(st.st_size)}", f"modified: {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}",
                     f"kind: {_mdls(str(p), 'kMDItemKind')}"]
            wf = _where_from(str(p))
            if wf:
                lines.append(f"downloaded from: {wf}")
            added = _mdls(str(p), "kMDItemDateAdded")
            if added:
                lines.append(f"added: {added}")
            return ToolOutput("\n".join(lines), p.name)
        if op == "write":
            p = _expand(inp.get("path", ""))
            if p.exists() and not inp.get("overwrite"):
                return ToolOutput(f"{p} exists; pass overwrite=true to replace it", ok=False)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(inp.get("content", ""))
            return ToolOutput(f"wrote {len(inp.get('content', ''))} chars to {p}", f"wrote {p.name}", created=(str(p),))
        if op == "mkdir":
            p = _expand(inp.get("path", ""))
            p.mkdir(parents=True, exist_ok=True)
            return ToolOutput(f"created {p}", p.name)
        if op in ("move", "copy"):
            dest = _expand(inp.get("dest", ""))
            dest.mkdir(parents=True, exist_ok=True)
            done, errors = [], []
            for src in inp.get("paths") or []:
                s = _expand(src)
                if not s.exists():
                    errors.append(f"missing: {s}")
                    continue
                target = dest / s.name
                if target.exists():
                    if inp.get("overwrite"):
                        if target.is_dir():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    else:
                        target = _unique(target)
                try:
                    if op == "move":
                        shutil.move(str(s), str(target))
                    elif s.is_dir():
                        shutil.copytree(s, target)
                    else:
                        shutil.copy2(s, target)
                    done.append(f"{s} → {target}")
                    ctx.session.undo.append((op, str(s), str(target)))
                except OSError as e:
                    errors.append(f"{s}: {e}")
            txt = "\n".join(done + [f"ERROR {e}" for e in errors]) or "nothing to do"
            return ToolOutput(txt, f"{op}d {len(done)} item(s)" + (f", {len(errors)} error(s)" if errors else ""), ok=not errors)
        if op == "rename":
            s = _expand(inp.get("path", ""))
            new = inp.get("dest", "")
            if "/" in new:
                return ToolOutput("rename dest must be a new name, not a path (use move)", ok=False)
            target = s.with_name(new)
            if target.exists():
                return ToolOutput(f"{target} already exists", ok=False)
            s.rename(target)
            ctx.session.undo.append(("move", str(s), str(target)))
            return ToolOutput(f"renamed to {target}", target.name)
        if op == "trash":
            trash = Path.home() / ".Trash"
            done, errors = [], []
            for src in inp.get("paths") or ([inp["path"]] if inp.get("path") else []):
                s = _expand(src)
                if not s.exists():
                    errors.append(f"missing: {s}")
                    continue
                if s == Path.home() or str(s) in ("/", str(Path.home() / "Desktop"), str(Path.home() / "Documents")):
                    errors.append(f"refusing to trash {s}")
                    continue
                target = _unique(trash / s.name)
                try:
                    shutil.move(str(s), str(target))
                    done.append(str(s))
                    ctx.session.undo.append(("move", str(s), str(target)))
                except OSError as e:
                    errors.append(f"{s}: {e}")
            return ToolOutput("\n".join([f"trashed {d}" for d in done] + errors) or "nothing", f"trashed {len(done)}", ok=not errors)
        return ToolOutput(f"unknown action {op}", ok=False)

    def _search(self, inp: dict) -> ToolOutput:
        clauses = []
        if inp.get("name"):
            n = inp["name"].replace('"', "")
            clauses.append(f'kMDItemFSName == "*{n}*"cd')
        if inp.get("kind"):
            k = KINDS.get(inp["kind"].lower().rstrip("s"), KINDS.get(inp["kind"].lower()))
            if k:
                clauses.append(f'kMDItemContentTypeTree == "{k}"')
            if inp["kind"].lower() == "screenshot":
                clauses.append("kMDItemIsScreenCapture == 1")
        if inp.get("modified_within_days"):
            clauses.append(f"kMDItemFSContentChangeDate >= $time.today(-{int(float(inp['modified_within_days']))})")
        if inp.get("added_within_days"):
            clauses.append(f"kMDItemDateAdded >= $time.today(-{int(float(inp['added_within_days']))})")
        if inp.get("downloaded_from"):
            d = inp["downloaded_from"].replace('"', "")
            clauses.append(f'kMDItemWhereFroms == "*{d}*"cd')
        text = (inp.get("text") or "").replace('"', "")
        args = ["/usr/bin/mdfind"]
        if inp.get("folder"):
            args += ["-onlyin", str(_expand(inp["folder"]))]
        if clauses:
            q = " && ".join(clauses)
            if text:
                q = f'({q}) && (kMDItemTextContent == "*{text}*"cd || kMDItemFSName == "*{text}*"cd || kMDItemDisplayName == "*{text}*"cd)'
            args.append(q)
        elif text:
            args.append(text)
        else:
            return ToolOutput("search needs at least one of name/text/kind/recency/downloaded_from", ok=False)
        t0 = time.monotonic()
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            return ToolOutput("Spotlight search timed out", ok=False)
        paths = [p for p in out.stdout.splitlines() if p]
        home = str(Path.home())
        folder = inp.get("folder") and str(_expand(inp["folder"]))
        noise = ("/Library/", "/.Trash/", ".app/Contents/", "/node_modules/", "/.git/", "/Caches/", "/.venv/", "/site-packages/")
        paths = [p for p in paths if (folder and "/Library/" in folder) or not any(n in p for n in noise)]
        items = []
        for p in paths:
            try:
                st = os.stat(p)
            except OSError:
                continue
            items.append((st.st_mtime, st.st_size, p))
        items.sort(reverse=True)
        limit = int(inp.get("limit") or 25)
        lines = []
        for mtime, size, p in items[:limit]:
            extra = ""
            if inp.get("downloaded_from") or len(lines) < 5 and inp.get("added_within_days"):
                wf = _where_from(p)
                extra = f"  ⇠ {wf[:90]}" if wf else ""
            lines.append(f"{datetime.fromtimestamp(mtime):%Y-%m-%d %H:%M}  {_human(size):>8}  {p.replace(home, '~')}{extra}")
        secs = time.monotonic() - t0
        if not lines:
            return ToolOutput("no matches", f"0 matches · {secs:.1f}s")
        more = f"\n… {len(items) - limit} more (narrow the search or raise limit)" if len(items) > limit else ""
        return ToolOutput(f"{len(items)} match(es), newest first:\n" + "\n".join(lines) + more, f"{len(items)} match(es) · {secs:.1f}s")
