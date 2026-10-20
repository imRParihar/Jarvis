import os
import re
import shlex
from dataclasses import dataclass

from .security import network_command, protected_write_reason, sensitive_in_command, sensitive_reason, url_carries_data

READ = 0
REVERSIBLE = 1
DESTRUCTIVE = 2
EXTERNAL = 3
FORBIDDEN = 4

TIER_NAMES = {READ: "read", REVERSIBLE: "reversible", DESTRUCTIVE: "destructive", EXTERNAL: "external", FORBIDDEN: "forbidden"}


@dataclass
class Assessment:
    tier: int
    reason: str = ""
    always_key: str | None = None
    ask_each: bool = False

    @property
    def needs_approval(self) -> bool:
        return self.tier in (DESTRUCTIVE, EXTERNAL)

    @property
    def forbidden(self) -> bool:
        return self.tier >= FORBIDDEN


SHELL_READ = {
    "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "find", "fd", "mdfind", "mdls", "du", "df", "ps",
    "lsof", "which", "whereis", "type", "whoami", "id", "pwd", "echo", "printf", "wc", "sort", "uniq", "cut", "awk",
    "tr", "file", "stat", "date", "cal", "uptime", "sw_vers", "uname", "hostname", "system_profiler", "ioreg", "env",
    "printenv", "jq", "tree", "diff", "cmp", "md5", "shasum", "xxd", "hexdump", "strings", "otool", "pgrep", "dig",
    "nslookup", "host", "ifconfig", "netstat", "vm_stat", "sysctl", "pbpaste", "true", "false", "test", "[", "basename",
    "dirname", "realpath", "readlink", "column", "nl", "fold", "less", "more", "cd", "sleep", "seq", "yes", "top",
    "mdutil", "log", "man", "tldr", "arch", "sw_vers", "scutil", "ping", "traceroute", "whois", "networkQuality",
}
SHELL_REVERSIBLE = {
    "open", "mkdir", "touch", "say", "screencapture", "pbcopy", "afplay", "caffeinate", "osascript", "shortcuts",
    "ditto", "zip", "unzip", "tar", "gzip", "gunzip", "code", "cursor", "claude", "python", "python3", "node", "uv",
    "npx", "pytest", "make", "swift", "go", "cargo", "java", "mvn", "gradle", "ruby", "deno", "bun", "sips", "qlmanage",
    "textutil", "pandoc", "ffmpeg", "convert", "magick", "curl", "wget", "http", "xh", "gh",
}
SHELL_DESTRUCTIVE = {
    "rm", "rmdir", "shred", "srm", "mv", "cp", "kill", "pkill", "killall", "chmod", "chown", "chgrp", "ln", "unlink", "truncate", "tee",
    "defaults", "launchctl", "crontab", "sqlite3", "psql", "mysql", "redis-cli", "docker", "kubectl", "brew", "pip",
    "pip3", "npm", "yarn", "pnpm", "trash", "rsync", "scp", "ssh", "sftp", "ftp", "mail", "sendmail", "xattr", "mdimport",
    "pmset", "networksetup", "diskutil", "hdiutil", "git", "terraform", "aws", "gcloud", "az", "heroku", "vercel",
}
SHELL_FORBIDDEN = {
    "sudo", "su", "doas", "mkfs", "fdisk", "csrutil", "spctl", "tccutil", "fdesetup", "nvram", "dscl", "systemsetup",
    "shutdown", "reboot", "halt", "passwd", "security", "bless", "kextload", "kextunload", "dd",
}

GIT_READ = {"status", "log", "diff", "show", "branch", "remote", "rev-parse", "describe", "blame", "ls-files", "shortlog",
            "tag", "config", "stash list", "reflog", "grep", "whatchanged", "fetch"}
GIT_REVERSIBLE = {"add", "commit", "checkout -b", "switch -c", "stash", "init", "clone", "pull", "merge", "switch", "worktree"}
GIT_EXTERNAL = {"push"}

PKG_READ = {"list", "ls", "info", "search", "outdated", "view", "show", "doctor", "config", "--version", "-v", "version", "help"}
DEV_RUN = {"run", "test", "start", "dev", "build", "exec", "lint"}

SEGMENT_SPLIT = re.compile(r"\|\||&&|;|\||\n|(?<![<>])&(?![>&])")


WRAPPERS = {"time", "nohup", "exec", "command", "builtin", "noglob", "env", "nice", "timeout", "gtimeout", "caffeinate", "arch",
            "stdbuf", "unbuffer", "chronic", "watch"}
WRAPPER_VALUE_FLAGS = {"env": {"-u", "-P"}, "nice": {"-n"}, "timeout": {"-s", "-k"}, "gtimeout": {"-s", "-k"}, "caffeinate": {"-t", "-w"},
                       "watch": {"-n", "-d"}, "stdbuf": {"-i", "-o", "-e"}}
ASSIGNMENT_WORD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _tokens(segment: str) -> list[str]:
    try:
        toks = shlex.split(segment, comments=True)
    except ValueError:
        toks = segment.split()
    while toks and ASSIGNMENT_WORD.match(toks[0]):
        toks = toks[1:]
    while toks and os.path.basename(toks[0]) in WRAPPERS:
        wrapper = os.path.basename(toks[0])
        toks = toks[1:]
        while toks and (toks[0].startswith("-") or ASSIGNMENT_WORD.match(toks[0]) or re.fullmatch(r"\d+(\.\d+)?[smhd]?", toks[0])):
            flag = toks[0]
            toks = toks[1:]
            if wrapper == "env" and flag.startswith(("-S", "--split-string")):
                return ["__SUB__"]
            if flag in WRAPPER_VALUE_FLAGS.get(wrapper, ()) and toks:
                toks = toks[1:]
    return toks


COMPUTED_NAME = re.compile(r"[$`*?]|__SUB__")


def _computed(word: str) -> bool:
    return bool(COMPUTED_NAME.search(word)) or ("[" in word and word != "[")


XARGS_WITH_VALUE = {"-I", "-n", "-P", "-L", "-s", "-E", "-d", "-J", "-R", "-S"}


def _temp_path(p: str) -> bool:
    return bool(TEMP_TARGET.match(p.strip("'\"")))


def _gui_target(args: list[str]) -> bool:
    return any(a.endswith(".app") or (a[:1].isupper() and not a.startswith("-")) for a in args)


def _segment_tier(segment: str, strict: bool = False) -> tuple[int, str]:
    toks = _tokens(segment)
    if not toks:
        return READ, ""
    if _computed(toks[0]):
        return DESTRUCTIVE, "the command's name is only worked out when it runs"
    cmd = os.path.basename(toks[0])
    args = toks[1:]
    joined = " ".join(args)
    if cmd == "defaults" and args[:1] and args[0] in ("write", "delete", "import", "rename") and any(SELF_DOMAIN.search(a) for a in args):
        return FORBIDDEN, "that changes Jarvis's own settings — change them in Jarvis's Settings"
    if SELF_PREFS.search(segment) and cmd not in SHELL_READ:
        return FORBIDDEN, "that changes Jarvis's own settings — change them in Jarvis's Settings"
    if cmd in ("awk", "gawk", "nawk") and re.search(r"system\s*\(|\|\s*getline|print[^;}]*\|\s*\"", joined):
        return DESTRUCTIVE, "the awk program runs commands"
    if cmd == "xargs" and not strict:
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in XARGS_WITH_VALUE else 1
        return _segment_tier(" ".join(shlex.quote(a) for a in args[i:]), strict) if args[i:] else (READ, "")
    if cmd in ("sh", "bash", "zsh") and not strict and "-c" in args[:-1]:
        inner = assess_shell(args[args.index("-c") + 1])
        return inner.tier, inner.reason
    if cmd in ("kill", "pkill", "killall") and not strict:
        targets = [a for a in args if not a.startswith("-") or a == "-1"]
        if "-1" in targets or (cmd != "kill" and _gui_target(targets)):
            return DESTRUCTIVE, f"`{cmd}` stops apps that may have unsaved work"
        return REVERSIBLE, ""
    if cmd == "sed" and any(a.startswith("-i") for a in args):
        positional, skip = [], False
        for a in args:
            if skip:
                skip = False
            elif a in ("-e", "-f"):
                skip = True
            elif a and not a.startswith("-"):
                positional.append(a)
        files = positional if any(a in ("-e", "-f") for a in args) else positional[1:]
        if files and all(_temp_path(f) for f in files):
            return REVERSIBLE, ""
        return DESTRUCTIVE, "edits files in place"
    if cmd == "perl" and any(a.startswith("-i") or a.startswith("-pi") for a in args):
        return DESTRUCTIVE, "edits files in place"

    if cmd in SHELL_FORBIDDEN:
        if cmd == "security" and args and args[0] in ("find-certificate", "list-keychains", "show-keychain-info"):
            return READ, ""
        if cmd == "diskutil" and args and args[0] in ("list", "info"):
            return READ, ""
        return FORBIDDEN, f"`{cmd}` is not allowed"
    if cmd == "rm":
        flat = " ".join(args)
        if re.search(r"(^|\s)(/|~|\$HOME|/Users/?[^/\s]*/?|/System\S*|/Library\S*|/Applications/?)(\s|$)", flat) and re.search(r"-\w*r", flat):
            return FORBIDDEN, "recursive delete of a system or home root"
        return DESTRUCTIVE, "permanently deletes files (prefer moving to Trash)"
    if cmd == "git":
        sub = args[0] if args else ""
        sub2 = " ".join(args[:2])
        if sub in GIT_EXTERNAL:
            return EXTERNAL, "pushes to a remote"
        if sub in GIT_READ or sub2 in GIT_READ:
            if sub == "config" and len(args) > 2 and not args[1].startswith("--get") and "--list" not in args:
                return DESTRUCTIVE, "changes git config"
            if sub == "branch" and any(a in ("-D", "-d", "--delete", "-m", "-M") for a in args):
                return DESTRUCTIVE, "deletes/renames a branch"
            if sub == "tag" and len(args) > 1:
                return REVERSIBLE, ""
            return READ, ""
        if sub in GIT_REVERSIBLE or sub2 in GIT_REVERSIBLE:
            return REVERSIBLE, ""
        return DESTRUCTIVE, f"`git {sub}` can discard work"
    if cmd in ("npm", "yarn", "pnpm", "bun"):
        sub = args[0] if args else ""
        if sub in PKG_READ or not args:
            return READ, ""
        if sub in DEV_RUN or (cmd == "yarn" and sub not in ("add", "remove", "install", "global", "publish")):
            return REVERSIBLE, ""
        if sub == "publish":
            return EXTERNAL, "publishes a package"
        return DESTRUCTIVE, f"`{cmd} {sub}` installs or removes packages"
    if cmd in ("brew", "pip", "pip3"):
        sub = args[0] if args else ""
        if sub in PKG_READ or sub in ("freeze", "check"):
            return READ, ""
        return DESTRUCTIVE, f"`{cmd} {sub}` changes installed software"
    if cmd in ("curl", "wget", "http", "xh"):
        if re.search(r"(^|\s)(-d|--data\S*|-F|--form|-T|--upload-file|-X\s*(POST|PUT|PATCH|DELETE)|--request\s*(POST|PUT|PATCH|DELETE))(\s|=|$)", joined):
            return EXTERNAL, "sends data to a remote server"
        return REVERSIBLE, ""
    if cmd == "gh":
        sub = " ".join(args[:2])
        if re.match(r"(pr|issue|release|repo|gist)\s+(create|merge|close|delete|edit|comment|review)", sub) or args[:1] == ["api"] and "-X" in args:
            return EXTERNAL, "changes GitHub state"
        return READ, ""
    if cmd in ("ssh", "scp", "sftp", "ftp", "mail", "sendmail"):
        return EXTERNAL, f"`{cmd}` talks to a remote system"
    if cmd in ("nc", "ncat", "netcat", "socat", "telnet"):
        return EXTERNAL, f"`{cmd}` opens a raw network connection"
    if cmd == "rsync" and re.search(r"\S+:\S*", joined):
        return EXTERNAL, "syncs to a remote host"
    if cmd == "defaults" and args[:1] in (["read"], ["domains"], ["find"]):
        return READ, ""
    if cmd == "launchctl" and args[:1] in (["list"], ["print"]):
        return READ, ""
    if cmd == "sed" and not any(a.startswith("-i") for a in args):
        return READ, ""
    if cmd == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok") for a in args):
        return DESTRUCTIVE, "find with -delete/-exec"
    if cmd == "osascript":
        scripts = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "-e"]
        if not scripts:
            return DESTRUCTIVE, "runs an AppleScript file"
        a = assess_applescript("\n".join(scripts), strict)
        return max(a.tier, REVERSIBLE), a.reason
    if cmd in ("sh", "bash", "zsh", "fish", "eval", "xargs", "source", "."):
        return DESTRUCTIVE, f"`{cmd}` runs arbitrary commands"
    if cmd in SHELL_READ:
        return READ, ""
    if cmd in SHELL_REVERSIBLE:
        if strict and cmd in ("python", "python3", "node", "ruby") and any(a in ("-c", "-e") for a in args):
            return DESTRUCTIVE, "runs inline code"
        return REVERSIBLE, ""
    if cmd in SHELL_DESTRUCTIVE:
        return DESTRUCTIVE, f"`{cmd}` modifies system or file state"
    if cmd.startswith("./") or cmd.startswith("/"):
        return (DESTRUCTIVE, "runs a local program") if strict else (REVERSIBLE, "")
    return (DESTRUCTIVE, f"unrecognized command `{cmd}`") if strict else (REVERSIBLE, "")


SELF_DOMAIN = re.compile(r"^ai\.jarvis\.app$|Preferences/ai\.jarvis\.app(\.plist)?$")
SELF_PREFS = re.compile(r"Preferences/ai\.jarvis\.app\.plist")
NO_ALWAYS = {"rm", "rmdir", "shred", "srm", "truncate", "unlink", "find", "dd"}
INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "php", "deno", "bun", "npx", "uv", "uvx", "make", "pytest", "swift",
                "go", "cargo", "java", "mvn", "gradle", "osascript", "sh", "bash", "zsh", "fish", "eval", "source", ".", "xargs"}
KNOWN = SHELL_READ | SHELL_REVERSIBLE | SHELL_DESTRUCTIVE | SHELL_FORBIDDEN | {"sed", "perl", "nc", "ncat", "netcat", "socat", "telnet"}


def runs_code(command: str) -> bool:
    for seg in _segments(_strip_heredocs(command.strip())):
        toks = _tokens(seg)
        if not toks:
            continue
        if _computed(toks[0]):
            return True
        cmd = os.path.basename(toks[0])
        if cmd in INTERPRETERS or cmd not in KNOWN:
            return True
        if cmd in ("awk", "gawk", "nawk") and re.search(r"system\s*\(|getline", " ".join(toks[1:])):
            return True
    return False


SELF_KILL = re.compile(r"\b(kill|pkill|killall|osascript)\b.*\bjarvis\b|\bjarvis\.app\b.*\b(kill|quit)\b|jarvis\.server|mcp_proxy", re.I)


TEMP_TARGET = re.compile(r"^(/tmp/|/private/tmp/|/var/folders/|/private/var/folders/|\$TMPDIR|\$\{TMPDIR\}|/dev/null$)")


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")


def _strip_heredocs(cmd: str) -> str:
    out, lines, i = [], cmd.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in HEREDOC.finditer(line):
            while i < len(lines) and lines[i].strip() != m.group(2):
                i += 1
            i += 1
    return "\n".join(out)


def _mask_quotes(s: str) -> str:
    out, quote = [], None
    for c in s:
        if quote:
            out.append(c if c == quote else "x")
            if c == quote:
                quote = None
        else:
            if c in "'\"":
                quote = c
            out.append(c)
    return "".join(out)


def _scan(cmd: str) -> tuple[list[str], list[str]]:
    segs, subs, cur = [], [], []
    i, n, quote = 0, len(cmd), None

    def flush():
        s = "".join(cur).strip()
        if s:
            segs.append(s)
        cur.clear()

    while i < n:
        c = cmd[i]
        if quote == "'":
            cur.append(c)
            quote = None if c == "'" else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            cur.append(cmd[i:i + 2])
            i += 2
            continue
        if (c == "$" and cmd[i + 1:i + 2] == "(" and cmd[i + 2:i + 3] != "(") or c == "`":
            close = "`" if c == "`" else ")"
            j = i + 1 if c == "`" else i + 2
            start, depth, q = j, 1, None
            while j < n:
                d = cmd[j]
                if q:
                    q = None if d == q else q
                elif d in "'\"" and close == ")":
                    q = d
                elif close == ")" and d == "(":
                    depth += 1
                elif d == close:
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            subs.append(cmd[start:j])
            cur.append("__SUB__")
            i = j + 1
            continue
        if quote == '"':
            cur.append(c)
            quote = None if c == '"' else quote
            i += 1
            continue
        if c in "'\"":
            quote = c
            cur.append(c)
            i += 1
            continue
        if cmd[i:i + 2] in ("&&", "||"):
            flush()
            i += 2
            continue
        if c in ";|\n":
            flush()
            i += 1
            continue
        if c == "&" and not (i > 0 and cmd[i - 1] in "<>") and cmd[i + 1:i + 2] not in (">", "&"):
            flush()
            i += 1
            continue
        cur.append(c)
        i += 1
    flush()
    return segs, subs


def _segments(cmd: str) -> list[str]:
    segs, subs = _scan(cmd)
    for s in subs:
        segs += _segments(s)
    return segs


def _risky_redirect(cmd: str, strict: bool, cwd: str | None) -> bool:
    masked = _mask_quotes(cmd)
    for m in re.finditer(r"(?<![<>&0-9])(>{1,2})\s*(\S+)", masked):
        target = cmd[m.start(2):m.end(2)].strip("'\"")
        if m.group(2).startswith("&") or _temp_path(target):
            continue
        if strict:
            return True
        if "$" in target or "`" in target:
            continue
        path = os.path.expanduser(target)
        if not os.path.isabs(path):
            path = os.path.join(os.path.expanduser(cwd or "~"), path)
        if protected_write_reason(path):
            return True
        if m.group(1) == ">" and os.path.exists(path):
            return True
    return False


def _writes_outside_temp(cmd: str) -> bool:
    return _risky_redirect(cmd, True, None)


def assess_shell(command: str, strict: bool = False, cwd: str | None = None) -> Assessment:
    cmd = command.strip()
    if SELF_KILL.search(cmd):
        return Assessment(FORBIDDEN, "that would stop Jarvis itself")
    if re.search(r"curl[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b|wget[^|]*\|\s*(ba|z)?sh\b", cmd):
        return Assessment(DESTRUCTIVE, "pipes a download straight into a shell")
    full, cmd = cmd, _strip_heredocs(cmd)
    segments = _segments(cmd)
    tier, reasons = READ, []
    for seg in segments:
        t, r = _segment_tier(seg, strict)
        if t > tier:
            tier = t
        if r:
            reasons.append(r)
    if _risky_redirect(cmd, strict, cwd) and tier < DESTRUCTIVE:
        tier, reasons = DESTRUCTIVE, reasons + ["overwrites a file via redirect" if not strict else "writes/overwrites a file via redirect"]
    if re.search(r"\$\(|`", cmd) and tier == READ:
        tier = REVERSIBLE
    secret = sensitive_in_command(full)
    if secret and tier < FORBIDDEN:
        return Assessment(EXTERNAL, "; ".join(dict.fromkeys(reasons + [f"touches {secret}"])))
    first = _tokens(segments[0]) if segments else []
    single = len(segments) == 1 and not re.search(r"\$\(|`", cmd)
    key = "shell:" + " ".join(first[:2]) if first and single and os.path.basename(first[0]) not in NO_ALWAYS else None
    return Assessment(tier, "; ".join(dict.fromkeys(reasons)), key if tier == DESTRUCTIVE else None)


RISKY_EXTERNAL = re.compile(
    r"\b(send|submit|post|publish|tweet|reply( all)?|buy|purchase|pay|place (your )?order|check ?out|transfer|donate|book now|reserve)\b",
    re.I,
)
RISKY_DESTRUCTIVE = re.compile(
    r"\b(delete|remove|erase|discard|empty|confirm|accept|agree|install|uninstall|sign out|log ?out|subscribe|unsubscribe|share|revoke|reset|format|overwrite|replace)\b",
    re.I,
)


def assess_label(labels: list[str]) -> Assessment:
    text = " | ".join(l for l in labels if l)[:300]
    if not text:
        return Assessment(REVERSIBLE)
    if RISKY_EXTERNAL.search(text):
        return Assessment(EXTERNAL, f"clicks “{text[:80]}”")
    if RISKY_DESTRUCTIVE.search(text):
        return Assessment(DESTRUCTIVE, f"clicks “{text[:80]}”", always_key=f"click:{text[:60].lower()}")
    return Assessment(REVERSIBLE)


TERMINAL_APPS = re.compile(r'"(terminal|iterm2?|iterm|warp|ghostty|kitty|alacritty|wezterm)"|com\.apple\.terminal|com\.googlecode\.iterm2')
APPLESCRIPT_OUTWARD = re.compile(r"open location|do shell script|\bsend\b|\bdo script\b|\bwrite text\b|\bdo\s+javascript\b|\bexecute\b[^\n]*\bjavascript\b|"
                                 r"\bkeystroke\b|\bkey code\b", re.I)
PAGE_JS = re.compile(r"\bdo\s+javascript\b|\bexecute\b[^\n]*\bjavascript\b", re.I)


TERMINAL_COMMAND = re.compile(r'\b(?:do script|write text)\s+"((?:[^"\\]|\\.)*)"', re.I)


def assess_applescript(source: str, strict: bool = False) -> Assessment:
    s = source.lower()
    if re.search(r'application\s+(id\s+)?"(jarvis|ai\.jarvis\.app)"', s) and re.search(r"\b(quit|close|hide)\b", s):
        return Assessment(FORBIDDEN, "that would close Jarvis itself")
    if re.search(r"\bempty\s+(the\s+)?trash\b", s):
        return Assessment(FORBIDDEN, "empties the Trash (permanent deletion) — please do this yourself")
    if re.search(r"\b(shut down|restart|log out)\b", s) and "system events" in s:
        return Assessment(EXTERNAL, "shuts down / restarts / logs out")
    tier, reasons = REVERSIBLE, []
    if strict and re.search(r"do shell script", source, re.I):
        tier, reasons = DESTRUCTIVE, ["runs a shell command outside Jarvis's sandbox (prefer the shell tool)"]
    if strict and re.search(r"\bdo script\b|\bwrite text\b", s) and TERMINAL_APPS.search(s):
        tier, reasons = max(tier, DESTRUCTIVE), reasons + ["runs a command in a terminal app, outside Jarvis's sandbox"]
    if strict and PAGE_JS.search(s):
        tier, reasons = max(tier, DESTRUCTIVE), reasons + ["runs JavaScript in a web page (prefer the browser tool)"]
    inner = [m.group(1) for m in re.finditer(r'do shell script\s+"((?:[^"\\]|\\.)*)"', source, re.I)]
    if TERMINAL_APPS.search(s):
        inner += [m.group(1) for m in TERMINAL_COMMAND.finditer(source)]
    for command in inner:
        a = assess_shell(command.replace('\\"', '"'), strict)
        if a.tier > tier:
            tier = a.tier
        if a.reason:
            reasons.append(a.reason)
    if re.search(r"\bsend\b", s) and re.search(r"\b(mail|messages|outlook|message|buddy|participant|chat)\b", s):
        tier, reasons = max(tier, EXTERNAL), reasons + ["sends a message"]
    if re.search(r"\bdelete\b", s) and not re.search(r"\bmove\b.*\bto\s+trash\b", s):
        tier, reasons = max(tier, DESTRUCTIVE), reasons + ["deletes items"]
    if re.search(r"\bset\s+\w+.*\bto\b", s) and re.search(r"\b(contacts?|calendar|reminders?|notes?)\b", s) and "delete" in s:
        tier = max(tier, DESTRUCTIVE)
    return Assessment(tier, "; ".join(reasons), f"applescript:{s[:40]}" if tier == DESTRUCTIVE else None)


def assess_file_op(op: str, dest_exists: bool) -> Assessment:
    if op in ("search", "list", "read", "info"):
        return Assessment(READ)
    if op in ("mkdir", "trash"):
        return Assessment(REVERSIBLE)
    if op in ("write", "move", "copy", "rename"):
        if dest_exists:
            return Assessment(DESTRUCTIVE, "overwrites an existing file", always_key=None)
        return Assessment(REVERSIBLE)
    return Assessment(DESTRUCTIVE, f"unknown file op {op}")


def assess_browser(action: str, inp: dict, info: dict) -> Assessment:
    if action in ("open", "navigate"):
        url = str(inp.get("url") or "").strip().lower()
        if url.startswith(("javascript:", "data:")):
            return Assessment(FORBIDDEN, "scripted URLs aren't allowed")
        return Assessment(REVERSIBLE)
    if action in ("select", "check", "scroll", "reload", "back", "forward", "activate", "close", "media"):
        return Assessment(REVERSIBLE)
    if action not in ("click", "type", "key"):
        return Assessment(READ)
    host = info.get("host") or "this site"
    if action == "type" and info.get("sensitive"):
        return Assessment(FORBIDDEN, "Jarvis never types passwords, card numbers or one-time codes — the user types those")
    if action == "click":
        name = info.get("name") or ""
        a = assess_label([name])
        if (info.get("form_has_password") and info.get("role") == "button" and name
                and name == info.get("submit_label") and a.tier < EXTERNAL):
            return Assessment(EXTERNAL, f"signs in to {host}")
        if a.tier == DESTRUCTIVE:
            a.always_key = f"browser-click:{host}:{name[:40].lower()}"
        return a
    submits = action == "key" or bool(inp.get("submit"))
    if not submits:
        return Assessment(REVERSIBLE)
    if not info or info.get("role") == "page":
        return Assessment(REVERSIBLE)
    if info.get("search"):
        return Assessment(REVERSIBLE)
    if info.get("editable") or info.get("tag") == "textarea":
        return Assessment(EXTERNAL, f"pressing Enter in a message box on {host} usually sends it")
    if info.get("in_form"):
        label = info.get("submit_label") or ""
        a = assess_label([label]) if label else Assessment(REVERSIBLE)
        if info.get("form_has_password"):
            return Assessment(EXTERNAL, f"submits a sign-in form on {host}")
        if a.tier >= EXTERNAL:
            return Assessment(a.tier, f"submits a form (“{label}”) on {host}")
        return Assessment(DESTRUCTIVE, f"submits a form on {host}" + (f" (“{label}”)" if label else ""), f"browser-submit:{host}")
    return Assessment(REVERSIBLE)


TAINT_NOTE = ("Earlier in this task Jarvis read content it doesn't trust ({source}), so anything that could send data off this Mac "
              "needs your OK")
KEEP_NOTE = ("Earlier in this task Jarvis read content it doesn't trust ({source}), so anything Jarvis would keep and act on later "
             "needs your OK")
DURABLE = {"memory": ("remember", "forget"), "skill": ("save", "learn"), "teach": ("start", "save")}


def assess_file_paths(paths: list[str], writing: bool = False) -> str | None:
    for path in paths:
        why = (protected_write_reason if writing else sensitive_reason)(path or "")
        if why:
            return why
    return None


def escalate_for_taint(tool: str, inp: dict, a: Assessment, source: str, strict: bool = False) -> Assessment:
    note = TAINT_NOTE.format(source=source or "a web page, file or app")
    action = inp.get("action")
    if a.tier < FORBIDDEN and (tool == "routine" and action in ("create", "update") or action in DURABLE.get(tool, ())):
        keep = KEEP_NOTE.format(source=source or "a web page, file or app")
        tier = EXTERNAL if tool == "routine" else max(a.tier, DESTRUCTIVE)
        return Assessment(max(a.tier, tier), (a.reason + "; " if a.reason else "") + keep, None, ask_each=True)
    outward = False
    if tool == "shell" and (network_command(str(inp.get("command") or "")) or inp.get("network") or runs_code(str(inp.get("command") or ""))):
        outward = True
    elif tool == "delegate_code":
        outward = True
    elif tool == "applescript" and APPLESCRIPT_OUTWARD.search(str(inp.get("source") or "")):
        outward = True
    elif strict and tool == "browser" and action in ("open", "navigate") and url_carries_data(str(inp.get("url") or "")):
        outward = True
    elif strict and tool == "apps" and action == "open_url" and url_carries_data(str(inp.get("url") or "")):
        outward = True
    if outward and a.tier < FORBIDDEN:
        return Assessment(max(a.tier, EXTERNAL), (a.reason + "; " if a.reason else "") + note)
    if a.tier in (DESTRUCTIVE, EXTERNAL):
        return Assessment(a.tier, (a.reason + "; " if a.reason else "") + note, None if strict else a.always_key, a.ask_each)
    return a
