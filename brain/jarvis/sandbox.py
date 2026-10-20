from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from .security import network_command, sensitive_in_command

CREDENTIAL_CLIS = {"git", "ssh", "scp", "sftp", "rsync", "gh", "aws", "gcloud", "az", "kubectl", "docker", "terraform", "heroku",
                   "vercel", "npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "brew", "gem", "cargo", "go"}

PROTECTED_WRITE_DIRS = [".ssh", ".gnupg", ".aws", ".azure", ".config/gcloud", ".kube", ".config/git", ".local/bin", "Library/Keychains",
                        "Library/LaunchAgents"]
PROTECTED_WRITE_FILES = [".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zlogout", ".bashrc", ".bash_profile", ".profile", ".netrc",
                         ".npmrc", ".pypirc", ".git-credentials", ".gitconfig", "Library/Preferences/ai.jarvis.app.plist"]
SECRET_READ_DIRS = [".ssh", ".gnupg", ".aws", ".azure", ".config/gcloud", ".kube", ".config/gh", "Library/Keychains", "Library/Cookies",
                    "Library/Containers/com.apple.Safari/Data/Library/Cookies"]
SECRET_READ_FILES = [".netrc", ".npmrc", ".pypirc", ".git-credentials"]
BROWSERS = r"(Google/Chrome|BraveSoftware/[^/]+|Microsoft Edge|Arc/User Data|Chromium|Vivaldi)"
PASSWORD_MANAGERS = r"[^/]*(1[Pp]assword|agilebits|[Bb]itwarden|[Dd]ashlane|[Ll]ast[Pp]ass|[Kk]ee[Pp]ass)[^/]*"


def _q(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rx(path: str) -> str:
    return re.sub(r"([.^$*+?{}\[\]\\|()])", r"\\\1", path)


def build_profile(jarvis_home: str, allow_secret_reads: bool, allow_network: bool, home: str | None = None,
                  allow_handoff: bool = True) -> str:
    h = os.path.realpath(home or str(Path.home()))
    jh = os.path.realpath(jarvis_home)
    rules = ["(version 1)", "(allow default)"]
    writes = [f"(subpath {_q(f'{h}/{d}')})" for d in PROTECTED_WRITE_DIRS]
    writes += [f"(literal {_q(f'{h}/{f}')})" for f in PROTECTED_WRITE_FILES]
    writes += [f"(subpath {_q(jh)})", '(subpath "/Library/LaunchAgents")', '(subpath "/Library/LaunchDaemons")']
    writes.append(f'(regex #"^{_rx(h)}/Library/Application Support/{BROWSERS}/")')
    writes.append(f'(regex #"^{_rx(h)}/Library/Application Support/Firefox/")')
    writes.append(f'(regex #"^{_rx(h)}/Library/(Group Containers|Application Support|Containers)/{PASSWORD_MANAGERS}/")')
    rules.append("(deny file-write* " + " ".join(writes) + ")")
    if not allow_secret_reads:
        reads = [f"(subpath {_q(f'{h}/{d}')})" for d in SECRET_READ_DIRS]
        reads += [f"(literal {_q(f'{h}/{f}')})" for f in SECRET_READ_FILES]
        reads += [f"(subpath {_q(f'{jh}/oauth')})", f"(subpath {_q(f'{jh}/traces')})", f"(literal {_q(f'{jh}/hands.token')})",
                  f"(literal {_q(f'{jh}/connectors.json')})"]
        reads.append(f'(regex #"^{_rx(h)}/Library/Application Support/{BROWSERS}/[^/]+/(Cookies|Login Data|Login Data For Account|Web Data)$")')
        reads.append(f'(regex #"^{_rx(h)}/Library/Application Support/Firefox/Profiles/[^/]+/(logins\\.json|key4\\.db|cookies\\.sqlite)$")')
        reads.append(f'(regex #"^{_rx(h)}/Library/(Group Containers|Application Support|Containers)/{PASSWORD_MANAGERS}/")')
        rules.append("(deny file-read* " + " ".join(reads) + ")")
    sockets = [f"(remote unix-socket (path-literal {_q(f'{jh}/{s}')}))" for s in ("hands.sock", "bridge.sock")]
    rules.append("(deny network-outbound " + " ".join(sockets) + ")")
    if not allow_network:
        rules.append("(deny network-outbound (remote ip))")
        rules.append('(deny network-outbound (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))')
    if not allow_handoff:
        rules.append("(deny appleevent-send)")
        rules.append("(deny lsopen)")
    return "\n".join(rules)


def uses_credential_cli(command: str) -> bool:
    for seg in re.split(r"\|\||&&|;|\||\n", command):
        try:
            toks = shlex.split(seg, comments=True)
        except ValueError:
            toks = seg.split()
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]
        if toks and os.path.basename(toks[0]) in CREDENTIAL_CLIS:
            return True
    return False


def plan(command: str, tainted: bool, network_flag: bool = False) -> tuple[bool, bool]:
    secrets_ok = bool(sensitive_in_command(command)) or uses_credential_cli(command)
    network_ok = (not tainted) or network_flag or network_command(command)
    return secrets_ok, network_ok


def wrap(argv: list[str], jarvis_home: str, command: str, tainted: bool, network_flag: bool = False) -> tuple[list[str], dict]:
    secrets_ok, network_ok = plan(command, tainted, network_flag)
    profile = build_profile(jarvis_home, secrets_ok, network_ok, allow_handoff=not tainted)
    return ["/usr/bin/sandbox-exec", "-p", profile, *argv], {"secrets": secrets_ok, "network": network_ok, "handoff": not tainted}


FILE_BLOCK = re.compile(r"not permitted|sandbox", re.I)
NET_BLOCK = re.compile(r"nodename nor servname|could not resolve|resolve host|name or service not known|name resolution|"
                       r"network is unreachable|no route to host|getaddrinfo|ENOTFOUND|EAI_AGAIN", re.I)
HANDOFF_BLOCK = re.compile(r"error -54\b|\(-600\)|\(-1743\)")


def explain_block(output: str, info: dict) -> str:
    file_hit = bool(FILE_BLOCK.search(output))
    net_hit = not info.get("network", True) and (file_hit or bool(NET_BLOCK.search(output)))
    handoff_hit = not info.get("handoff", True) and (file_hit or bool(HANDOFF_BLOCK.search(output)))
    if not (file_hit or net_hit or handoff_hit):
        return ""
    parts = ["Jarvis's sandbox blocked part of this command."]
    if file_hit:
        parts.append("Commands can't change shell startup files, login items, credential folders, browser profiles or Jarvis's own "
                     "data; to change one of those, use the files tool, which asks the user first.")
        if not info.get("secrets"):
            parts.append("Reading keys, cookies and password stores is blocked unless the command names them explicitly.")
    if net_hit:
        parts.append("Network access is off for this command because this task read untrusted content; if the command genuinely "
                     "needs the internet, run it again with network=true and the user will be asked to approve.")
    if handoff_hit:
        parts.append("Opening apps and sending Apple Events from the shell is also off for this task; use the apps or applescript "
                     "tool instead, which check each action.")
    return " ".join(parts)
