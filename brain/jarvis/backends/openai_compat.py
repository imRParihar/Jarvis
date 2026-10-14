from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import openai

from .. import prompts
from ..providers import Selection, list_models
from ..tools import ToolContext
from ..tools.computer import computer_spec

if TYPE_CHECKING:
    from ..agent import Agent, Session, TaskStats
    from ..ui import UI

log = logging.getLogger("jarvis.openai_compat")

OA_ADDENDUM = """

# Tools in this session
The screen tool is `computer` — pass an `action` (screenshot, zoom, left_click, type, key, scroll, …). There is no built-in web search: for current information use `shell` with curl or open the page in the browser with `apps` and read it on screen. Call tools through the function-calling interface only; never write a tool call as plain text."""

KEEP_IMAGES = 3


def _image_part(block: dict) -> dict:
    src = block.get("source", {})
    return {"type": "image_url", "image_url": {"url": f"data:{src.get('media_type', 'image/jpeg')};base64,{src.get('data', '')}"}}


def to_openai(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    image_budget = KEEP_IMAGES
    image_positions: list[tuple[int, int]] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if m["role"] == "assistant":
            texts, calls = [], []
            for b in content:
                t = b.get("type")
                if t == "text" and b.get("text"):
                    texts.append(b["text"])
                elif t == "tool_use":
                    name = b["name"]
                    args = dict(b.get("input") or {})
                    if b.get("toolset_name") == "computer":
                        args = {"action": name, **args}
                        name = "computer"
                    calls.append({"id": b["id"], "type": "function", "function": {"name": name, "arguments": json.dumps(args)}})
            msg: dict = {"role": "assistant", "content": "\n".join(texts) or None}
            if calls:
                msg["tool_calls"] = calls
            if msg["content"] or calls:
                out.append(msg)
            continue
        results = [b for b in content if b.get("type") == "tool_result"]
        others = [b for b in content if b.get("type") != "tool_result"]
        pending_images: list[dict] = []
        for r in results:
            parts = r.get("content")
            if isinstance(parts, str):
                parts = [{"type": "text", "text": parts}]
            texts = [p.get("text", "") for p in parts or [] if p.get("type") == "text"]
            imgs = [p for p in parts or [] if p.get("type") == "image"]
            pending_images.extend(imgs)
            body = "\n".join(t for t in texts if t) or ("[screenshot attached below]" if imgs else "(empty)")
            if r.get("is_error"):
                body = "ERROR: " + body
            out.append({"role": "tool", "tool_call_id": r["tool_use_id"], "content": body})
        user_parts: list[dict] = []
        if pending_images:
            user_parts.append({"type": "text", "text": "Screenshot(s) returned by the tool calls above:"})
            for img in pending_images:
                user_parts.append(_image_part(img))
        for b in others:
            if b.get("type") == "text" and b.get("text"):
                user_parts.append({"type": "text", "text": b["text"]})
            elif b.get("type") == "image":
                user_parts.append(_image_part(b))
        if user_parts:
            if all(p["type"] == "text" for p in user_parts):
                out.append({"role": "user", "content": "\n\n".join(p["text"] for p in user_parts)})
            else:
                out.append({"role": "user", "content": user_parts})
                for pi, p in enumerate(user_parts):
                    if p["type"] == "image_url":
                        image_positions.append((len(out) - 1, pi))
    for mi, pi in image_positions[:-image_budget] if len(image_positions) > image_budget else []:
        out[mi]["content"][pi] = {"type": "text", "text": "[older screenshot removed]"}
    return out


def _parse_args(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        try:
            return json.loads(raw[: raw.rfind("}") + 1])
        except (json.JSONDecodeError, ValueError):
            return {}


OLLAMA_CTX = 32768


async def ollama_ctx_variant(base_url: str, model: str) -> str:
    import httpx2 as httpx
    root = base_url.rstrip("/").removesuffix("/v1")
    if model.endswith("-jarvis") or model.split(":")[0].endswith("-jarvis"):
        return model
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            info = (await c.post(root + "/api/show", json={"model": model})).json()
            params = str(info.get("parameters", ""))
            for line in params.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == "num_ctx" and int(parts[1]) >= 16384:
                    return model
            variant = model.split(":")[0] + "-jarvis"
            r = await c.post(root + "/api/create", json={"model": variant, "from": model, "parameters": {"num_ctx": OLLAMA_CTX},
                                                       "stream": False}, timeout=120)
            if r.status_code == 200:
                log.info("created %s with num_ctx=%d", variant, OLLAMA_CTX)
                return variant
    except Exception:
        log.exception("could not create a large-context Ollama variant; using %s as is", model)
    return model


class OpenAICompatBackend:
    def __init__(self, agent: "Agent", sel: Selection):
        self.agent = agent
        self.sel = sel
        self.api_model: str | None = None
        self.client = openai.AsyncOpenAI(base_url=sel.base_url, api_key=sel.key or "not-needed", max_retries=2, timeout=300)

    def _tools(self, no_screen: bool = False) -> list[dict]:
        specs = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                 for t in self.agent.tools]
        if self.agent.use_computer and not no_screen:
            w, h = self.agent.computer.shot_size
            cs = computer_spec(w, h)
            specs.append({"type": "function", "function": {"name": "computer", "description": cs["description"], "parameters": cs["inputSchema"]}})
        return specs

    def _system(self) -> str:
        blocks = self.agent.system_blocks()
        text = blocks[0]["text"].replace("use `web_search` / `web_fetch` (fast, no screen needed)", "use `shell` with curl (fast, no screen needed)")
        return text + OA_ADDENDUM + ("\n\n" + blocks[1]["text"] if len(blocks) > 1 else "")

    async def run(self, task_id: str, session: "Session", text: str, context: dict | None, ui: "UI", cancel: asyncio.Event,
                  stats: "TaskStats", ctx: ToolContext) -> tuple[str, str]:
        agent = self.agent
        if not self.sel.model:
            models = await list_models(self.sel)
            if not models:
                return "failed", f"No model selected for {self.sel.provider.name}. Pick one in Settings."
            self.sel.model = models[0]
        if self.sel.provider.needs_key and not self.sel.key:
            return "failed", f"No API key for {self.sel.provider.name}. Add it in Settings → Model."
        if self.api_model is None:
            self.api_model = await ollama_ctx_variant(self.sel.base_url, self.sel.model) if self.sel.provider.id == "ollama" else self.sel.model
        agent._add_user_text(session, prompts.user_turn(text, context))
        system = self._system()
        tools = self._tools(ctx.no_screen)
        while True:
            if cancel.is_set():
                return "cancelled", agent.cancel_reasons.get(task_id, "Stopped.")
            elapsed = time.monotonic() - stats.started
            if stats.steps >= agent.cfg.max_steps or elapsed > agent.cfg.max_minutes * 60:
                return "stopped", "I paused because this task reached its budget. Tell me to continue if you want me to keep going."
            req = to_openai(system, session.messages)
            t0 = time.monotonic()
            try:
                resp = await agent._with_cancel(
                    self.client.chat.completions.create(model=self.api_model, messages=req, tools=tools, tool_choice="auto"), cancel)
            except openai.AuthenticationError:
                return "failed", f"{self.sel.provider.name} rejected the API key. Update it in Settings → Model."
            except openai.NotFoundError as e:
                return "failed", f"{self.sel.provider.name} doesn't know the model “{self.sel.model}”: {e.message[:200]}"
            except openai.APIConnectionError:
                return "failed", f"Couldn't reach {self.sel.provider.name} at {self.sel.base_url}."
            except openai.APIStatusError as e:
                return "failed", f"{self.sel.provider.name} error {e.status_code}: {str(e.message)[:300]}"
            stats.turns += 1
            if stats.trace.enabled:
                try:
                    ru = resp.usage
                    rd = getattr(ru, "prompt_tokens_details", None) if ru else None
                    rm = resp.choices[0].message if resp.choices else None
                    stats.trace.call(model=self.api_model, tools=tools, messages=req, params={"tool_choice": "auto"},
                                     response=rm.model_dump(exclude_none=True) if hasattr(rm, "model_dump") else vars(rm) if rm else None,
                                     usage={"input": ru.prompt_tokens or 0, "cache_read": getattr(rd, "cached_tokens", 0) or 0,
                                            "output": ru.completion_tokens or 0} if ru else {},
                                     ms=int((time.monotonic() - t0) * 1000), note="openai")
                except Exception:
                    log.warning("trace record failed", exc_info=True)
            if resp.usage:
                stats.input_tokens += resp.usage.prompt_tokens or 0
                details = getattr(resp.usage, "prompt_tokens_details", None)
                stats.add_usage(input=resp.usage.prompt_tokens, cache_read=getattr(details, "cached_tokens", 0) if details else 0,
                                output=resp.usage.completion_tokens, turns=1)
                stats.add_cost(getattr(resp.usage, "cost", None))
            else:
                stats.add_usage(turns=1)
            choice = resp.choices[0]
            msg = choice.message
            blocks: list[dict] = []
            content = (msg.content or "").strip()
            if content:
                blocks.append({"type": "text", "text": content})
            for tc in msg.tool_calls or []:
                name = tc.function.name
                args = _parse_args(tc.function.arguments)
                if name == "computer":
                    action = str(args.pop("action", "screenshot"))
                    blocks.append({"type": "tool_use", "id": tc.id, "name": action, "input": args, "toolset_name": "computer"})
                else:
                    blocks.append({"type": "tool_use", "id": tc.id, "name": name, "input": args})
            session.messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no reply)"}]})
            session.text_only = False
            uses = [SimpleNamespace(**b) if "toolset_name" in b else SimpleNamespace(toolset_name=None, **b)
                    for b in blocks if b["type"] == "tool_use"]
            if not uses:
                return "completed", content
            if content:
                await ui.emit("narration", text=content, delta=False)
            results = await agent._run_tools(uses, ctx, ui, cancel, stats)
            session.messages.append({"role": "user", "content": results})
