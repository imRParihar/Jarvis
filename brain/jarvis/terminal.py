from __future__ import annotations

import base64
import os
import re
import shutil
from pathlib import Path

TERMINALS = {
    "Apple_Terminal": {"name": "Terminal", "bundle_id": "com.apple.Terminal"},
    "iTerm.app": {"name": "iTerm2", "bundle_id": "com.googlecode.iterm2"},
    "vscode": {"name": "Visual Studio Code", "bundle_id": "com.microsoft.VSCode"},
    "WarpTerminal": {"name": "Warp", "bundle_id": "dev.warp.Warp-Stable"},
    "ghostty": {"name": "Ghostty", "bundle_id": "com.mitchellh.ghostty"},
}
TERMINAL_BUNDLES = {"com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty", "net.kovidgoyal.kitty",
                    "io.alacritty", "com.github.wez.wezterm"}
ALWAYS_INTERACTIVE = {"ssh", "mosh", "vim", "vi", "nvim", "nano", "emacs", "less", "more", "top", "htop", "btop", "man", "tmux", "screen",
                      "watch", "fzf", "sudo", "su", "passwd"}
REPLS = {"python", "python3", "node", "irb", "psql", "mysql", "redis-cli", "sqlite3", "mongosh", "bash", "zsh", "sh", "ipython"}
NOISE = {"clear", "history", "pwd", "ls", "ll", "la", "exit", "reset"}


def flag_path(home: Path) -> Path:
    return home / "teach" / ".watching"


def hook_path(home: Path) -> Path:
    return home / "shell" / "jarvis-hook.zsh"


def zshrc() -> Path:
    return Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc"


def hook_source(home: Path) -> str:
    flag = str(flag_path(home)).replace('"', '\\"')
    return f'''zmodload zsh/datetime 2>/dev/null
autoload -Uz add-zsh-hook
_jarvis_flag="{flag}"
_jarvis_preexec() {{
  [[ -f "$_jarvis_flag" ]] || return
  _jarvis_cmd="$1"
  _jarvis_pwd="$PWD"
  _jarvis_t0=$EPOCHREALTIME
}}
_jarvis_precmd() {{
  local rc=$?
  if [[ -n "$_jarvis_cmd" && -f "$_jarvis_flag" ]]; then
    local dir="$(<"$_jarvis_flag")"
    if [[ -d "$dir" ]]; then
      print -r -- "$_jarvis_t0	$EPOCHREALTIME	$rc	${{TERM_PROGRAM:-}}	$(print -rn -- "$_jarvis_pwd" | base64 | tr -d '\\n')	$(print -rn -- "$_jarvis_cmd" | base64 | tr -d '\\n')" >> "$dir/shell.tsv"
    fi
  fi
  _jarvis_cmd=""
}}
add-zsh-hook preexec _jarvis_preexec
add-zsh-hook precmd _jarvis_precmd
'''


def source_line(home: Path) -> str:
    h = str(hook_path(home)).replace('"', '\\"')
    return f'[[ -f "{h}" ]] && source "{h}"'


def installed(home: Path) -> bool:
    rc = zshrc()
    try:
        return hook_path(home).exists() and str(hook_path(home)) in rc.read_text()
    except OSError:
        return False


def install(home: Path) -> str:
    hook = hook_path(home)
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(hook_source(home))
    rc = zshrc()
    text = rc.read_text() if rc.exists() else ""
    if str(hook) in text:
        return "already set up"
    backup = rc.with_name(rc.name + ".jarvis-backup")
    if rc.exists() and not backup.exists():
        shutil.copy(rc, backup)
    with rc.open("a") as f:
        f.write(("" if not text or text.endswith("\n") else "\n") + source_line(home) + "\n")
    return f"added one line to {rc}" + (f" (backup: {backup})" if backup.exists() else "")


def uninstall(home: Path) -> str:
    rc = zshrc()
    if rc.exists():
        lines = rc.read_text().splitlines(keepends=True)
        kept = [l for l in lines if str(hook_path(home)) not in l]
        if len(kept) != len(lines):
            rc.write_text("".join(kept))
    hook_path(home).unlink(missing_ok=True)
    return f"removed the line from {rc}"


def begin(home: Path, folder: Path) -> None:
    flag = flag_path(home)
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(str(folder))


def end(home: Path) -> None:
    flag_path(home).unlink(missing_ok=True)


def b64(s: str) -> str:
    try:
        return base64.b64decode(s).decode(errors="replace")
    except (ValueError, TypeError):
        return ""


def interactive(cmd: str) -> bool:
    words = cmd.strip().split()
    if not words:
        return False
    first = words[0].rsplit("/", 1)[-1]
    if first in ALWAYS_INTERACTIVE:
        return True
    if first in REPLS and len(words) == 1:
        return True
    return bool(re.search(r"\b(exec|run)\b.*\s-(it|ti)\b", cmd))


def events(folder: Path, started: float) -> list[dict]:
    f = folder / "shell.tsv"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) < 6:
            continue
        try:
            t0, rc = float(parts[0]), int(parts[2])
        except ValueError:
            continue
        cmd = b64(parts[5]).strip()
        if not cmd:
            continue
        out.append({"kind": "shell", "t": round(t0 - started, 2), "command": cmd, "cwd": b64(parts[4]), "exit": rc,
                    "app": TERMINALS.get(parts[3], TERMINALS["Apple_Terminal"])})
    return out


def merge(gui: list[dict], shell: list[dict]) -> list[dict]:
    if not shell:
        return gui
    out, k = [], 0
    for e in gui:
        while k < len(shell) and shell[k]["t"] <= float(e.get("t") or 0):
            out.append(shell[k])
            k += 1
        out.append(e)
    return out + shell[k:]


def keep(cmd: str, rc: int) -> bool:
    words = cmd.strip().split()
    if not words or rc != 0:
        return False
    if words[0] == "cd" and not re.search(r"&&|;|\|", cmd):
        return False
    return words[0] not in NOISE


def tidy_cwd(cwd: str) -> str:
    home = str(Path.home())
    return "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + "/") else cwd
