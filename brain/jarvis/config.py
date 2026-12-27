import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Config:
    home: Path = field(default_factory=lambda: Path(os.environ.get("JARVIS_HOME", Path.home() / "Library/Application Support/Jarvis")))
    # Sonnet 5: faster turns and 2.5x cheaper than Opus 5 ($2/$10 vs $5/$25 per MTok). Not Sonnet 5.5/5.6 yet:
    # they reject edited history (preserved thinking) and _prune_images edits old screenshots.
    model: str = "claude-sonnet-5"
    fast_model: str = "claude-haiku-5-5"
    fast_effort: str = "low"
    effort: str = "high"
    max_tokens: int = 32000
    max_steps: int = 80
    max_cost_usd: float = 3.0
    max_minutes: float = 25.0
    screenshot_max_edge: int = 1280
    screenshot_format: str = "jpeg"
    screenshots_max: int = 8
    screenshots_keep: int = 3
    fallbacks: bool = True
    context_editing: bool = True
    user_name: str = ""
    fast_path: bool = True
    instant_commands: bool = True
    stream_tools: bool = True
    web_tools: bool = True
    backend: str = "auto"
    cc_model: str = "sonnet"
    provider: str = "auto"
    models: dict = field(default_factory=dict)
    base_urls: dict = field(default_factory=dict)
    fast_max_words: int = 14
    browser: str = "auto"
    memory_learning: bool = True
    trace_llm: bool = True
    trace_keep_days: int = 14
    security_level: str = "standard"
    shell_sandbox: bool = False
    automations_paused: bool = False
    daily_spend_limit_usd: float = 0.0
    learn_idle_seconds: float = 120.0

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        path = cfg.home / "config.json"
        if path.exists():
            try:
                data = json.loads(path.read_text())
                names = {f.name for f in fields(cls)}
                for k, v in data.items():
                    if k in names and k != "home":
                        setattr(cfg, k, v)
            except (OSError, json.JSONDecodeError):
                pass
        for f in fields(cls):
            env = os.environ.get(f"JARVIS_{f.name.upper()}")
            if env is None or f.name == "home":
                continue
            cur = getattr(cfg, f.name)
            if isinstance(cur, bool):
                setattr(cfg, f.name, env.lower() in ("1", "true", "yes", "on"))
            elif isinstance(cur, dict):
                continue
            elif isinstance(cur, int):
                setattr(cfg, f.name, int(env))
            elif isinstance(cur, float):
                setattr(cfg, f.name, float(env))
            else:
                setattr(cfg, f.name, env)
        cfg.home.mkdir(parents=True, exist_ok=True)
        return cfg

    def save_value(self, key: str, value) -> None:
        path = self.home / "config.json"
        try:
            data = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        data[key] = value
        path.write_text(json.dumps(data, indent=2))
        setattr(self, key, value)

    def save_selection(self, provider: str, model: str | None, base_url: str | None) -> None:
        path = self.home / "config.json"
        try:
            data = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        data["provider"] = provider
        if model:
            data.setdefault("models", {})[provider] = model
        if base_url is not None:
            data.setdefault("base_urls", {})[provider] = base_url
        path.write_text(json.dumps(data, indent=2))
        self.provider = provider
        self.models = data.get("models", {})
        self.base_urls = data.get("base_urls", {})
