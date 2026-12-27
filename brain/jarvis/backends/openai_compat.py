from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING
from urllib.parse import urlparse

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

def _image_part(block: dict) -> dict:
    src = block.get("source", {})
    return {"type": "image_url", "image_url": {"url": f"data:{src.get('media_type', 'image/jpeg')};base64,{src.get('data', '')}"}}


def to_openai(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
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
                    call = {"id": b["id"], "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                    if b.get("_extra"):
                        call["extra_content"] = b["_extra"]
                    calls.append(call)
            msg: dict = {"role": "assistant", "content": "\n".join(texts) or None}
            if calls:
                msg["tool_calls"] = calls
            if m.get("_items"):
                msg["_items"] = m["_items"]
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
    return out


def uses_responses(base_url: str) -> bool:
    """OpenAI's own API gets /v1/responses: from GPT-5.4 on, Chat Completions refuses function tools unless reasoning is off.
    Every other OpenAI-compatible server stays on Chat Completions."""
    host = (urlparse(base_url or "").hostname or "").lower()
    return host == "api.openai.com" or host.endswith(".api.openai.com")


def to_responses(messages: list[dict]) -> tuple[str, list[dict]]:
    """Turn `to_openai` messages into (instructions, input items). Assistant turns that carry `_items` are replayed exactly as the
    model returned them, so its encrypted reasoning survives across tool calls with store=False."""
    instructions, items = "", []
    for m in messages:
        role, content = m["role"], m.get("content")
        if role == "system":
            instructions = content
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": content})
        elif role == "assistant":
            if m.get("_items"):
                items.extend(m["_items"])
                continue
            if content:
                items.append({"role": "assistant", "content": content})
            for c in m.get("tool_calls") or []:
                items.append({"type": "function_call", "call_id": c["id"], "name": c["function"]["name"],
                              "arguments": c["function"]["arguments"]})
        elif isinstance(content, str):
            items.append({"role": "user", "content": content})
        else:
            items.append({"role": "user", "content": [
                {"type": "input_text", "text": p["text"]} if p["type"] == "text"
                else {"type": "input_image", "image_url": p["image_url"]["url"], "detail": "auto"} for p in content]})
    return instructions, items


def responses_tools(tools: list[dict]) -> list[dict]:
    # strict=False matches Chat Completions; Responses would otherwise try to make every optional argument required.
    return [{"type": "function", **t["function"], "strict": False} for t in tools]


@dataclass
class Call:
    id: str
    name: str = ""
    args: str = ""
    extra: dict | None = None  # Gemini's thought signature, which has to be sent back with the call
    raw_id: str = ""

    def block(self) -> dict:
        args = _parse_args(self.args)
        b = {"type": "tool_use", "id": self.id, "name": self.name, "input": args, "toolset_name": None}
        if self.name == "computer":
            b.update(name=str(args.pop("action", "screenshot")), toolset_name="computer")
        if self.extra:
            b["_extra"] = self.extra
        return b


@dataclass
class Reply:
    """One model reply, the same shape whichever OpenAI API it came from and whether or not it was streamed."""
    text: str = ""
    calls: list[Call] = field(default_factory=list)
    usage: object = None
    items: list[dict] = field(default_factory=list)
    problem: str = ""
    streamed: bool = False
    ttft: float | None = None

    def tokens(self) -> dict:
        u = self.usage
        if not u:
            return {}
        details = getattr(u, "input_tokens_details", None) or getattr(u, "prompt_tokens_details", None)
        return {"input": getattr(u, "input_tokens", None) or getattr(u, "prompt_tokens", None) or 0,
                "cache_read": getattr(details, "cached_tokens", 0) or 0,
                "output": getattr(u, "output_tokens", None) or getattr(u, "completion_tokens", None) or 0}

    def message(self) -> dict:
        calls = [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.args}} for c in self.calls]
        return {"role": "assistant", "content": self.text or None, **({"tool_calls": calls} if calls else {})}


def from_response(resp, output=None) -> Reply:
    r = Reply(usage=resp.usage)
    texts, refusals = [], []
    for it in output or resp.output or []:
        r.items.append(it.to_dict(mode="json", exclude_none=True))
        if it.type == "message":
            for part in it.content:
                if part.type == "output_text":
                    texts.append(part.text)
                elif part.type == "refusal":
                    refusals.append(part.refusal)
        elif it.type == "function_call":
            r.calls.append(Call(it.call_id, it.name, it.arguments))
    r.text = "\n".join(texts or refusals)
    if resp.status == "incomplete":
        r.problem = f"The reply was cut off ({getattr(resp.incomplete_details, 'reason', None) or 'unknown reason'})."
    elif resp.status not in (None, "completed"):
        r.problem = getattr(resp.error, "message", None) or f"The reply ended as {resp.status}."
    return r


def from_chat(resp) -> Reply:
    if not resp.choices:
        return Reply(usage=resp.usage, problem="The reply was empty.")
    msg = resp.choices[0].message
    r = Reply(text=msg.content or "", usage=resp.usage)
    for tc in msg.tool_calls or []:
        _add_call(r.calls, tc)
    return r


def _add_call(calls: list[Call], tc) -> Call:
    # Some servers leave the id out or repeat one; results are matched to calls by id, so each needs its own.
    taken = {c.id for c in calls}
    call = Call(tc.id if tc.id and tc.id not in taken else f"call_{uuid.uuid4().hex[:12]}", raw_id=tc.id or "")
    calls.append(call)
    _grow_call(call, tc)
    return call


def _grow_call(call: Call, tc) -> None:
    fn = tc.function
    if fn is not None:
        call.name = call.name or fn.name or ""
        call.args += fn.arguments or ""
    call.extra = getattr(tc, "extra_content", None) or call.extra


def _whole(raw: str) -> bool:
    try:
        return isinstance(json.loads(raw), dict)
    except (json.JSONDecodeError, TypeError):
        return False


class _Narrator:
    def __init__(self, ui: "UI"):
        self.ui, self.talking, self.first = ui, False, None

    def seen(self) -> None:
        if self.first is None:
            self.first = time.monotonic()

    async def say(self, text: str) -> None:
        self.seen()
        self.talking = True
        await self.ui.emit("narration", text=text, delta=True)

    async def end(self) -> None:
        if self.talking:
            self.talking = False
            await self.ui.emit("narration.end")


async def read_responses(stream, ui: "UI", on_tool) -> Reply:
    n, done, final = _Narrator(ui), {}, None
    async for ev in stream:
        if ev.type == "response.output_text.delta":
            await n.say(ev.delta)
        elif ev.type == "response.output_text.done":
            await n.end()
        elif ev.type == "response.output_item.done":
            n.seen()
            it = done[ev.output_index] = ev.item
            if it.type == "function_call" and on_tool and getattr(it, "status", None) in (None, "completed"):
                on_tool(SimpleNamespace(**Call(it.call_id, it.name, it.arguments).block()))
        elif ev.type in ("response.completed", "response.incomplete", "response.failed"):
            final = ev.response
        elif ev.type == "error":
            return Reply(problem=getattr(ev, "message", "") or "The reply failed.", streamed=True, ttft=n.first)
    await n.end()
    if final is None:
        return Reply(problem="The connection closed before the reply was finished.", streamed=True, ttft=n.first)
    r = from_response(final, [done[i] for i in sorted(done)])
    r.streamed, r.ttft = True, n.first
    return r


async def read_chat(stream, ui: "UI", on_tool) -> Reply:
    """A chat stream has no "this call is finished" event: a call is finished once the next one starts. The last call is left
    to the end of the reply, which is right behind it."""
    n, r, finish = _Narrator(ui), Reply(streamed=True), None
    by_index: dict[int, Call] = {}
    fired = 0

    def fire() -> None:
        nonlocal fired
        while on_tool and fired < len(r.calls) - 1 and _whole(r.calls[fired].args):
            on_tool(SimpleNamespace(**r.calls[fired].block()))
            fired += 1

    async for chunk in stream:
        r.usage = getattr(chunk, "usage", None) or r.usage
        for choice in (chunk.choices or [])[:1]:
            finish = choice.finish_reason or finish
            d = choice.delta
            if d is None:
                continue
            if d.content:
                r.text += d.content
                await n.say(d.content)
            for tc in d.tool_calls or []:
                n.seen()
                await n.end()
                idx = getattr(tc, "index", None)  # Gemini leaves it out
                call = by_index.get(idx) if idx is not None else (r.calls[-1] if r.calls else None)
                named = bool(tc.function and tc.function.name)
                if call is None or (named and ((tc.id and tc.id != call.raw_id) or (idx is None and _whole(call.args)))):
                    call = _add_call(r.calls, tc)
                    if idx is not None:
                        by_index[idx] = call
                    fire()
                else:
                    _grow_call(call, tc)
    await n.end()
    r.ttft = n.first
    if finish is None and (not (r.text or r.calls) or any(c.args and not _whole(c.args) for c in r.calls)):
        r.problem = "The connection closed before the reply was finished."
    return r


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
        self.responses = uses_responses(sel.base_url)
        self.stream = True
        self.stream_usage = True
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

    async def _create(self, req: list[dict], tools: list[dict], ui: "UI", on_tool=None) -> Reply:
        if self.responses:
            instructions, items = to_responses(req)
            create, read, whole = self.client.responses.create, read_responses, from_response
            kwargs = dict(instructions=instructions, input=items, tools=responses_tools(tools), store=False)
        else:
            create, read, whole = self.client.chat.completions.create, read_chat, from_chat
            kwargs = dict(messages=req, tools=tools)
        while True:
            extra: dict = {"stream": True} if self.stream else {}
            if self.stream and self.stream_usage and not self.responses:
                extra["stream_options"] = {"include_usage": True}
            try:
                got = await create(model=self.api_model, tool_choice="auto", **kwargs, **extra)
            except (openai.BadRequestError, openai.UnprocessableEntityError) as e:
                # Not every server or account can stream. Nothing has run yet, so ask again with less and remember it.
                said = str(e).lower()
                if "stream_options" in extra and ("stream_options" in said or "include_usage" in said):
                    self.stream_usage = False
                elif self.stream and re.search(r"\bstream(ing|ed)?\b", said):
                    self.stream = False
                else:
                    raise
                log.warning("%s: asking again without %s: %s", self.sel.provider.id, "streaming" if not self.stream else "stream_options", e)
                continue
            if not self.stream:
                return whole(got)
            async with got:
                return await read(got, ui, on_tool)

    async def ping(self, model: str, prompt: str) -> str:
        if self.responses:
            # No token cap: reasoning counts towards it and could leave no room for the reply.
            r = from_response(await self.client.responses.create(model=model, input=prompt, store=False))
        else:
            r = from_chat(await self.client.chat.completions.create(model=model, messages=[{"role": "user", "content": prompt}],
                                                                   max_tokens=10))
        if r.problem:
            raise RuntimeError(r.problem)
        return r.text.strip()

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
                reply, early = await agent.model_turn(
                    lambda on_tool: agent._with_cancel(self._create(req, tools, ui, on_tool), cancel), ctx, ui, cancel, stats)
            except openai.AuthenticationError:
                return "failed", f"{self.sel.provider.name} rejected the API key. Update it in Settings → Model."
            except openai.NotFoundError as e:
                return "failed", f"{self.sel.provider.name} doesn't know the model “{self.sel.model}”: {e.message[:200]}"
            except openai.APIConnectionError:
                return "failed", f"Couldn't reach {self.sel.provider.name} at {self.sel.base_url}."
            except openai.APIStatusError as e:
                return "failed", f"{self.sel.provider.name} error {e.status_code}: {str(e.message)[:300]}"
            except openai.APIError as e:
                return "failed", f"{self.sel.provider.name} error: {str(e.message)[:300]}"
            ms = int((time.monotonic() - t0) * 1000)
            ttft = int((reply.ttft - t0) * 1000) if reply.ttft is not None else None
            tokens = reply.tokens()
            stats.turns += 1
            stats.calls_timing.append({"ttft_ms": ttft, "ms": ms, "fast": False})
            stats.input_tokens += tokens.get("input", 0)
            stats.add_usage(**tokens, turns=1)
            stats.add_cost(getattr(reply.usage, "cost", None))
            if stats.trace.enabled:
                stats.trace.call(model=self.api_model, tools=tools, messages=req, params={"tool_choice": "auto", "stream": reply.streamed},
                                 response=reply.message(), usage=tokens, ms=ms, ttft_ms=ttft, note="openai")
            if reply.problem:
                if early:
                    await early.abort()
                return "failed", f"{self.sel.provider.name}: {reply.problem[:300]}"
            content = reply.text.strip()
            blocks = [c.block() for c in reply.calls]
            turn = {"role": "assistant", "content": ([{"type": "text", "text": content}] if content else []) + blocks
                    or [{"type": "text", "text": "(no reply)"}]}
            if reply.items:
                turn["_items"] = reply.items
            session.messages.append(turn)
            session.text_only = False
            if not blocks:
                return "completed", content
            if content and not reply.streamed:
                await ui.emit("narration", text=content, delta=False)
            await agent.tool_turn(session, [SimpleNamespace(**b) for b in blocks], early, ctx, ui, cancel, stats,
                                  self.sel.provider.max_images)
