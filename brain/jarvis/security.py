from __future__ import annotations

import glob
import itertools
import os
import re
import shlex
import subprocess
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

HOME = str(Path.home())
REAL_HOME = os.path.realpath(HOME)

SENSITIVE_PLACES = [
    (".ssh", "SSH keys"),
    (".gnupg", "GPG keys"),
    (".aws", "AWS credentials"),
    (".azure", "Azure credentials"),
    (".config/gcloud", "Google Cloud credentials"),
    (".kube", "Kubernetes credentials"),
    (".docker/config.json", "Docker credentials"),
    (".netrc", "saved logins"),
    (".npmrc", "npm tokens"),
    (".pypirc", "PyPI tokens"),
    (".git-credentials", "Git credentials"),
    (".config/gh", "GitHub CLI tokens"),
    (".claude.json", "Claude Code's settings and connector sign-ins"),
    ("Library/Keychains", "the Keychain"),
    ("Library/Cookies", "browser cookies"),
    ("Library/Containers/com.apple.Safari/Data/Library/Cookies", "Safari cookies"),
    ("Library/Application Support/Jarvis/oauth", "Jarvis's connector sign-ins"),
    ("Library/Application Support/Jarvis/connectors.json", "Jarvis's connector settings"),
    ("Library/Application Support/Jarvis/hands.token", "Jarvis's control token"),
]
BROWSER_SECRET_FILES = {"Cookies", "Login Data", "Login Data For Account", "Web Data", "logins.json", "key4.db", "cookies.sqlite",
                        "Local State"}
BROWSER_DIRS = re.compile(r"Google/Chrome|BraveSoftware|Microsoft Edge|company\.thebrowser|Chromium|Vivaldi|Firefox/Profiles", re.I)
PASSWORD_MANAGERS = re.compile(r"1password|agilebits|bitwarden|dashlane|lastpass|keepass|enpass", re.I)
SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.(?!example$|sample$|template$|dist$)[\w.-]+)?|id_(rsa|dsa|ecdsa|ed25519)|[^/]+\.(pem|key|p12|pfx|keystore|jks|ppk)"
    r"|credentials(\.json)?|application_default_credentials\.json|secrets?\.(json|ya?ml|toml|env))$", re.I)
NAMES_ONLY = {"ls", "stat", "file", "du", "test", "[", "basename", "dirname", "realpath", "readlink", "mdls"}


def _expand(path: str) -> str:
    p = path.strip().strip("'\"").replace("${HOME}", HOME).replace("$HOME", HOME)
    p = os.path.expanduser(p)
    return os.path.normpath(p) if p else p


def _forms(path: str) -> list[str]:
    p = _expand(path)
    out = [p]
    try:
        real = os.path.realpath(p)
    except (OSError, ValueError):
        real = p
    if real != p:
        out.append(real)
    if any(c in p for c in "*?["):
        out += [os.path.realpath(g) for g in itertools.islice(glob.iglob(p), 50)]
    return out


def _home_rel(p: str) -> str | None:
    for h in (HOME, REAL_HOME):
        if p == h:
            return ""
        if p.startswith(h + "/"):
            return p[len(h) + 1:]
    return None


def sensitive_reason(path: str) -> str | None:
    if not path or not path.strip():
        return None
    for p in _forms(path):
        why = _sensitive(p)
        if why:
            return why
    return None


def _sensitive(p: str) -> str | None:
    rel = _home_rel(p)
    if rel is not None:
        for prefix, what in SENSITIVE_PLACES:
            if rel == prefix or rel.startswith(prefix + "/"):
                return what
    if PASSWORD_MANAGERS.search(p) and "/Library/" in p:
        return "a password manager's data"
    if os.path.basename(p) in BROWSER_SECRET_FILES and BROWSER_DIRS.search(p):
        return "the browser's saved logins or cookies"
    if SECRET_FILE.search(p) and not p.endswith(".pub"):
        return "a secrets file"
    return None


def _segments(command: str) -> list[list[str]]:
    out = []
    for seg in re.split(r"\|\||&&|;|\||\n", command):
        try:
            toks = shlex.split(seg, comments=True)
        except ValueError:
            toks = seg.split()
        if toks:
            out.append(toks)
    return out


def sensitive_in_command(command: str) -> str | None:
    for toks in _segments(command):
        if os.path.basename(toks[0]) in NAMES_ONLY:
            continue
        for t in toks[1:]:
            for piece in re.split(r"[=,]", t):
                why = sensitive_reason(piece) if ("/" in piece or piece.startswith((".", "~"))) else None
                if why:
                    return why
    return None


NETWORK_CMDS = {"curl", "wget", "http", "https", "xh", "nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "ftp", "mail",
                "sendmail", "gh", "aws", "gcloud", "az", "dig", "nslookup", "host", "ping", "traceroute", "whois"}
GIT_NETWORK = {"push", "pull", "fetch", "clone", "ls-remote", "submodule", "remote"}
PKG_NETWORK = {"install", "i", "add", "ci", "update", "upgrade", "sync", "publish", "get", "download"}
PKG_CMDS = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "brew", "gem", "cargo", "go", "npx"}


def network_command(command: str) -> bool:
    for toks in _segments(command):
        cmd = os.path.basename(toks[0])
        rest = " ".join(toks[1:])
        if cmd in NETWORK_CMDS:
            return True
        if cmd == "git" and len(toks) > 1 and toks[1] in GIT_NETWORK:
            return True
        if cmd in PKG_CMDS and (cmd == "npx" or any(t in PKG_NETWORK for t in toks[1:3])):
            return True
        if cmd == "rsync" and re.search(r"\S+:\S*", rest):
            return True
        if cmd == "open" and re.search(r"\bhttps?://", rest):
            return True
        if cmd in ("python", "python3", "node", "ruby", "perl", "deno", "bun") and re.search(r"https?://|urllib|requests\.|fetch\(|socket", rest):
            return True
        if cmd == "osascript" and re.search(r"open location|do shell script", rest, re.I):
            return True
    return False


PROTECTED_WRITES = [
    ("Library/LaunchAgents", "login items (programs that start automatically)"),
    (".zshrc", "a shell startup file"), (".zprofile", "a shell startup file"), (".zshenv", "a shell startup file"),
    (".zlogin", "a shell startup file"), (".bashrc", "a shell startup file"), (".bash_profile", "a shell startup file"),
    (".profile", "a shell startup file"), (".gitconfig", "Git settings"), (".config/git", "Git settings"),
    (".local/bin", "programs on your PATH"), ("Library/Preferences/ai.jarvis.app.plist", "Jarvis's settings"),
    ("Library/Application Support/Jarvis", "Jarvis's own data"),
]


def protected_write_reason(path: str) -> str | None:
    if not path or not path.strip():
        return None
    for p in _forms(path):
        if p.startswith(("/Library/LaunchAgents", "/Library/LaunchDaemons")):
            return "system login items"
        rel = _home_rel(p)
        if rel:
            for prefix, what in PROTECTED_WRITES:
                if rel == prefix or rel.startswith(prefix + "/"):
                    return what
    return sensitive_reason(path)


def url_carries_data(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return True
    if len(u.query) + len(u.fragment) > 80:
        return True
    return any(len(v) > 40 for _, v in parse_qsl(u.query, keep_blank_values=True))


HIDDEN = "[hidden by Jarvis: looks like a secret]"
PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{24,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxai-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bpypi-[A-Za-z0-9_-]{40,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"(?<=://)[^/\s:@]{1,64}:[^/\s@]{3,}(?=@)"),
]
ASSIGNMENT = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:secret|token|passw(?:or)?d|pwd|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret)[A-Za-z0-9_.-]*)"
    r"([\"']?\s*[=:]\s*)([\"']?)([^\s\"'<>,}]{8,})")


CODE_LIKE = re.compile(r"[()\[\]{}$]")
CODE_PREFIXES = ("os.", "process.", "env.", "settings.", "config.", "self.", "this.", "http://", "https://", "<", "%")


def redact(text: str) -> tuple[str, int]:
    if not text:
        return text, 0
    n = 0
    for pat in PATTERNS:
        text, k = pat.subn(HIDDEN, text)
        n += k

    hits = [0]

    def _assign(m: re.Match) -> str:
        value = m.group(4)
        if HIDDEN in value or CODE_LIKE.search(value) or value.startswith(CODE_PREFIXES) or re.fullmatch(r"[A-Za-z_]+", value):
            return m.group(0)
        hits[0] += 1
        return f"{m.group(1)}{m.group(2)}{m.group(3)}{HIDDEN}"

    text = ASSIGNMENT.sub(_assign, text)
    return text, n + hits[0]


def redact_content(content):
    if isinstance(content, str):
        return redact(content)
    if isinstance(content, list):
        total = 0
        out = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                t, k = redact(block.get("text", ""))
                total += k
                out.append({**block, "text": t})
            else:
                out.append(block)
        return out, total
    return content, 0


def has_untrusted(content) -> bool:
    if isinstance(content, str):
        return "<untrusted_content" in content
    if isinstance(content, list):
        return any(isinstance(b, dict) and "<untrusted_content" in str(b.get("text", "")) for b in content)
    return False


def _kc(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def keychain_set(service: str, secret: str) -> bool:
    secret = secret.strip()
    if not secret or "\n" in secret or "\r" in secret:
        return False
    line = f"add-generic-password -U -a {_kc(os.environ.get('USER', 'jarvis'))} -s {_kc(service)} -w {_kc(secret)}\n"
    try:
        out = subprocess.run(["/usr/bin/security", "-i"], input=line, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and not out.stderr.strip()
