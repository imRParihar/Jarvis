from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import struct
import time
from datetime import datetime, timedelta
from pathlib import Path

INLINE = 240
JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def image_size(raw: bytes) -> tuple[int, int] | None:
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
        return struct.unpack(">II", raw[16:24])
    if raw[:2] == b"\xff\xd8":
        i, n = 2, len(raw)
        while i + 4 <= n:
            if raw[i] != 0xFF:
                return None
            marker = raw[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if marker in JPEG_SOF and i + 9 <= n:
                h, w = struct.unpack(">HH", raw[i + 5:i + 9])
                return w, h
            if marker == 0x01 or 0xD0 <= marker <= 0xD9:
                i += 2
                continue
            i += 2 + struct.unpack(">H", raw[i + 2:i + 4])[0]
    return None


class NullTrace:
    enabled = False

    def call(self, **_) -> None:
        pass

    def event(self, kind: str, **_) -> None:
        pass

    def close(self, **_) -> None:
        pass


class TaskTrace:
    enabled = True

    def __init__(self, day_dir: Path, task_id: str, header: dict):
        self.dir = day_dir
        (day_dir / "img").mkdir(parents=True, exist_ok=True)
        self.path = day_dir / f"{task_id}.jsonl"
        self.f = open(self.path, "a", encoding="utf-8")
        os.chmod(self.path, 0o600)
        self.blobs: set[str] = set()
        self.msgs: set[str] = set()
        self.n = 0
        self._write({"t": "task", "id": task_id, "ts": time.time(), **header})

    def _write(self, rec: dict) -> None:
        if self.f.closed:
            return
        try:
            self.f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self.f.flush()
        except (OSError, ValueError, TypeError):
            pass

    def _blob(self, kind: str, text: str) -> str:
        h = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        if h not in self.blobs:
            self.blobs.add(h)
            self._write({"t": "blob", "id": h, "kind": kind, "chars": len(text), "text": text})
        return h

    def _image(self, data: str, media_type: str) -> dict:
        try:
            raw = base64.b64decode(data or "")
        except (ValueError, TypeError):
            raw = b""
        h = hashlib.sha256(raw).hexdigest()[:16]
        if h not in self.blobs:
            self.blobs.add(h)
            ext = {"image/png": "png", "image/gif": "gif", "image/webp": "webp"}.get(media_type, "jpg")
            name = f"img/{h}.{ext}"
            try:
                (self.dir / name).write_bytes(raw)
            except OSError:
                name = ""
            size = image_size(raw)
            self._write({"t": "blob", "id": h, "kind": "image", "file": name, "media_type": media_type, "bytes": len(raw),
                         "w": size[0] if size else None, "h": size[1] if size else None})
        return {"type": "image", "$img": h}

    def pack(self, obj):
        if isinstance(obj, str):
            if obj.startswith("data:image/") and ";base64," in obj[:48]:
                head, data = obj.split(",", 1)
                return self._image(data, head[5:].split(";")[0])
            return {"$ref": self._blob("text", obj)} if len(obj) > INLINE else obj
        if isinstance(obj, dict):
            src = obj.get("source")
            if obj.get("type") == "image" and isinstance(src, dict) and src.get("type") == "base64":
                return self._image(src.get("data") or "", src.get("media_type") or "image/jpeg")
            return {k: self.pack(v) for k, v in obj.items() if not str(k).startswith("_")}
        if isinstance(obj, (list, tuple)):
            return [self.pack(v) for v in obj]
        return obj

    def _json(self, obj) -> dict:
        text = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
        return {"$json": self._blob("json", text), "count": len(obj) if isinstance(obj, list) else None}

    def _msg(self, m: dict) -> str:
        packed = self.pack(m)
        h = hashlib.sha256(json.dumps(packed, sort_keys=True, default=str).encode()).hexdigest()[:16]
        if h not in self.msgs:
            self.msgs.add(h)
            self._write({"t": "msg", "id": h, "m": packed})
        return h

    def call(self, *, model: str = "", system=None, tools=None, messages=None, params=None, response=None, usage=None,
             ms: int | None = None, note: str = "", ttft_ms: int | None = None) -> None:
        try:
            self.n += 1
            self._write({"t": "call", "n": self.n, "ts": time.time(), "ms": ms, "ttft_ms": ttft_ms, "model": model, "note": note,
                         "usage": usage or {},
                         "system": self.pack(system) if system is not None else None,
                         "tools": self._json(tools) if tools is not None else None,
                         "messages": [self._msg(m) for m in (messages or []) if isinstance(m, dict)],
                         "params": self.pack(params or {}), "response": self.pack(response)})
        except Exception:
            pass

    def event(self, kind: str, **data) -> None:
        try:
            self._write({"t": kind, "ts": time.time(), **self.pack(data)})
        except Exception:
            pass

    def close(self, **data) -> None:
        self.event("end", **data)
        try:
            self.f.close()
        except OSError:
            pass


class CCTraceBuilder:
    def __init__(self, trace, system: str, prompt: str, model: str):
        self.trace = trace
        self.system = system
        self.model = model
        self.tools = None
        self.conv: list[dict] = [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
        self.pending: dict | None = None

    def set_tools(self, tools: list) -> None:
        self.tools = tools

    def feed(self, ev: dict) -> None:
        if not self.trace.enabled:
            return
        t = ev.get("type")
        if t == "stream_event":
            e = ev.get("event") or {}
            et = e.get("type")
            if et == "message_start":
                self.finish()
                m = e.get("message") or {}
                self.pending = {"id": m.get("id"), "model": m.get("model") or self.model, "messages": list(self.conv),
                                "usage": dict(m.get("usage") or {})}
            elif et == "message_delta" and self.pending:
                for k, v in (e.get("usage") or {}).items():
                    if v is not None:
                        self.pending["usage"][k] = v
                self.pending["stop_reason"] = (e.get("delta") or {}).get("stop_reason")
        elif t == "assistant":
            m = ev.get("message") or {}
            blocks = [b for b in (m.get("content") or []) if isinstance(b, dict)]
            last = self.conv[-1] if self.conv else None
            if last and last.get("role") == "assistant" and last.get("_id") == m.get("id"):
                last["content"].extend(blocks)
            else:
                self.conv.append({"role": "assistant", "content": blocks, "_id": m.get("id")})
        elif t == "user":
            self.finish()
            content = (ev.get("message") or {}).get("content")
            self.conv.append({"role": "user", "content": content if isinstance(content, list) else [{"type": "text", "text": str(content)}]})
        elif t == "result":
            self.finish()
            self.trace.event("cc_result", usage=ev.get("usage"), cost=ev.get("total_cost_usd"), turns=ev.get("num_turns"),
                             duration_ms=ev.get("duration_ms"))
        elif t == "system" and ev.get("subtype") == "init":
            self.trace.event("cc_init", tools=ev.get("tools"), model=ev.get("model"))

    def finish(self) -> None:
        p, self.pending = self.pending, None
        if not p:
            return
        resp = next((m for m in reversed(self.conv) if m.get("role") == "assistant" and m.get("_id") == p["id"]), None)
        u = p["usage"]
        usage = {"input": u.get("input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0,
                 "cache_read": u.get("cache_read_input_tokens") or 0, "output": u.get("output_tokens") or 0}
        split = u.get("cache_creation") or {}
        if isinstance(split, dict) and split:
            usage["cache_write_1h"] = split.get("ephemeral_1h_input_tokens") or 0
            usage["cache_write_5m"] = split.get("ephemeral_5m_input_tokens") or 0
        self.trace.call(model=p["model"], system=[{"type": "text", "text": self.system}], tools=self.tools, messages=p["messages"],
                        response={"content": resp["content"] if resp else [], "stop_reason": p.get("stop_reason")}, usage=usage,
                        note="claude_code")


class Tracer:
    def __init__(self, home: Path, cfg):
        self.root = home / "traces"
        self.cfg = cfg

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "trace_llm", True))

    def start(self, task_id: str, **header):
        if not self.enabled:
            return NullTrace()
        try:
            self.root.mkdir(mode=0o700, exist_ok=True)
            return TaskTrace(self.root / datetime.now().strftime("%Y-%m-%d"), task_id, header)
        except OSError:
            return NullTrace()

    def find(self, task_id: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", task_id or ""):
            return None
        hits = sorted(self.root.glob(f"*/{task_id}.jsonl"))
        return hits[-1] if hits else None

    @staticmethod
    def header(path: Path) -> dict:
        try:
            with open(path, encoding="utf-8") as f:
                head = json.loads(f.readline() or "{}")
        except (OSError, json.JSONDecodeError):
            return {}
        return head if head.get("t") == "task" else {}

    def find_session(self, session_id: str) -> list[Path]:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", session_id or "") or not self.root.exists():
            return []
        return [p for p in self.root.glob("*/*.jsonl") if self.header(p).get("session_id") == session_id]

    def cleanup(self, keep_days: int) -> int:
        if not self.root.exists():
            return 0
        cutoff = (datetime.now() - timedelta(days=max(1, int(keep_days)))).strftime("%Y-%m-%d")
        removed = 0
        for d in self.root.iterdir():
            if d.is_dir() and DAY.match(d.name) and d.name < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        reports = self.root / "reports"
        if reports.exists():
            limit = time.time() - max(1, int(keep_days)) * 86400
            for f in reports.glob("*.html"):
                if f.stat().st_mtime < limit:
                    f.unlink(missing_ok=True)
        return removed

    def clear(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def info(self) -> dict:
        total, count = 0, 0
        if self.root.exists():
            for p in self.root.rglob("*"):
                if p.is_file():
                    total += p.stat().st_size
                    count += p.suffix == ".jsonl"
        return {"enabled": self.enabled, "keep_days": int(getattr(self.cfg, "trace_keep_days", 14)), "bytes": total, "traces": count,
                "folder": str(self.root)}
