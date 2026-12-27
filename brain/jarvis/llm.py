import os
import subprocess

import anthropic

KEYCHAIN_SERVICE = "jarvis-anthropic-api-key"

PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-fable-5-1": (10.0, 50.0),
}


def api_key() -> str | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    try:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def make_client() -> anthropic.AsyncAnthropic | None:
    key = api_key()
    if key:
        return anthropic.AsyncAnthropic(api_key=key, max_retries=3)
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return anthropic.AsyncAnthropic(max_retries=3)
    return None


def usage_cost(model: str, usage) -> float:
    base = model
    for k in PRICES:
        if model.startswith(k):
            base = k
            break
    inp, out = PRICES.get(base, (5.0, 25.0))
    u = usage
    fresh = getattr(u, "input_tokens", 0) or 0
    write = getattr(u, "cache_creation_input_tokens", 0) or 0
    read = getattr(u, "cache_read_input_tokens", 0) or 0
    output = getattr(u, "output_tokens", 0) or 0
    return (fresh * inp + write * inp * 1.25 + read * inp * 0.1 + output * out) / 1_000_000
