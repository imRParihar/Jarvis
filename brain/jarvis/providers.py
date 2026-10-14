from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from dataclasses import dataclass, field

import httpx2 as httpx

from .config import Config
from .llm import api_key as anthropic_key


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    kind: str
    base_url: str = ""
    needs_key: bool = True
    models: tuple[str, ...] = ()
    note: str = ""
    key_url: str = ""


CLAUDE_CODE = importlib.util.find_spec("jarvis.backends.claude_code") is not None

PROVIDERS: list[Provider] = ([
    Provider("claude_code", "Claude Code login (no key)", "claude_code", needs_key=False, models=("sonnet", "opus", "haiku"),
             note="Uses your logged-in `claude` CLI and its plan. Personal use only."),
] if CLAUDE_CODE else []) + [
    Provider("anthropic", "Anthropic API", "anthropic", models=("claude-opus-5", "claude-sonnet-5", "claude-haiku-4-5", "claude-opus-5-5"),
             note="Best screen control (native computer-use tools).", key_url="https://console.anthropic.com/settings/keys"),
    Provider("openai", "OpenAI", "openai", "https://api.openai.com/v1", key_url="https://platform.openai.com/api-keys"),
    Provider("gemini", "Google Gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai/",
             key_url="https://aistudio.google.com/apikey"),
    Provider("xai", "xAI Grok", "openai", "https://api.x.ai/v1", key_url="https://console.x.ai"),
    Provider("qwen", "Alibaba Qwen (DashScope)", "openai", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
             key_url="https://dashscope.console.aliyun.com"),
    Provider("deepseek", "DeepSeek", "openai", "https://api.deepseek.com/v1", models=("deepseek-chat", "deepseek-reasoner"),
             key_url="https://platform.deepseek.com/api_keys"),
    Provider("groq", "Groq", "openai", "https://api.groq.com/openai/v1", key_url="https://console.groq.com/keys"),
    Provider("openrouter", "OpenRouter (hundreds of models)", "openai", "https://openrouter.ai/api/v1", key_url="https://openrouter.ai/keys"),
    Provider("ollama", "Ollama (local, free)", "openai", "http://localhost:11434/v1", needs_key=False, note="Runs models on this Mac."),
    Provider("lmstudio", "LM Studio (local)", "openai", "http://localhost:1234/v1", needs_key=False),
    Provider("custom", "Custom OpenAI-compatible", "openai", "", needs_key=False, note="Any server that speaks the OpenAI API."),
]
BY_ID = {p.id: p for p in PROVIDERS}


def keychain_service(provider_id: str) -> str:
    return "jarvis-anthropic-api-key" if provider_id == "anthropic" else f"jarvis-{provider_id}-api-key"


def get_key(provider_id: str) -> str | None:
    if provider_id == "anthropic":
        return anthropic_key()
    env = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "xai": "XAI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
           "groq": "GROQ_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "qwen": "DASHSCOPE_API_KEY"}.get(provider_id)
    if env and os.environ.get(env):
        return os.environ[env]
    try:
        out = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", keychain_service(provider_id), "-w"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def set_key(provider_id: str, key: str) -> bool:
    svc = keychain_service(provider_id)
    if not key.strip():
        subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", svc], capture_output=True, timeout=5)
        return True
    out = subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-a", os.environ.get("USER", "jarvis"), "-s", svc,
                          "-w", key.strip()], capture_output=True, timeout=5)
    return out.returncode == 0


@dataclass
class Selection:
    provider: Provider
    model: str
    base_url: str
    key: str | None = field(repr=False, default=None)

    @property
    def kind(self) -> str:
        return self.provider.kind

    def describe(self) -> str:
        if self.provider.id == "claude_code":
            return f"Claude Code login · {self.model}"
        return f"{self.provider.name} · {self.model}"


def resolve(cfg: Config) -> Selection:
    pid = cfg.provider
    if pid == "auto":
        if cfg.backend == "claude_code" and CLAUDE_CODE:
            pid = "claude_code"
        elif cfg.backend == "api" or anthropic_key() or not CLAUDE_CODE:
            pid = "anthropic"
        else:
            pid = "claude_code"
    p = BY_ID.get(pid) or BY_ID["anthropic"]
    model = (cfg.models or {}).get(p.id) or ""
    if not model:
        if p.id == "claude_code":
            model = cfg.cc_model
        elif p.id == "anthropic":
            model = cfg.model
        elif p.models:
            model = p.models[0]
    base = (cfg.base_urls or {}).get(p.id) or p.base_url
    return Selection(provider=p, model=model, base_url=base, key=get_key(p.id) if p.needs_key or p.id == "custom" else None)


async def list_models(sel: Selection) -> list[str]:
    if sel.provider.id == "claude_code" or sel.provider.id == "anthropic":
        return list(sel.provider.models)
    if not sel.base_url:
        return list(sel.provider.models)
    headers = {"Authorization": f"Bearer {sel.key}"} if sel.key else {}
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(sel.base_url.rstrip("/") + "/models", headers=headers)
            r.raise_for_status()
            data = r.json().get("data", [])
            ids = sorted({str(m.get("id", "")).removeprefix("models/") for m in data if m.get("id")})
            return ids or list(sel.provider.models)
    except (httpx.HTTPError, ValueError, json.JSONDecodeError):
        return list(sel.provider.models)


def public_list(cfg: Config) -> list[dict]:
    current = resolve(cfg)
    out = []
    for p in PROVIDERS:
        out.append({
            "id": p.id, "name": p.name, "kind": p.kind, "needs_key": p.needs_key, "has_key": bool(get_key(p.id)) if p.needs_key else True,
            "base_url": (cfg.base_urls or {}).get(p.id) or p.base_url, "models": list(p.models), "note": p.note, "key_url": p.key_url,
            "model": (cfg.models or {}).get(p.id) or (current.model if p.id == current.provider.id else ""),
            "selected": p.id == current.provider.id,
        })
    return out
