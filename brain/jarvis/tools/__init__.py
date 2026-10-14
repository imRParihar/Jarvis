from .agent_tools import AskUserTool, ConfirmTool, MemoryTool
from .base import Prepared, Tool, ToolContext, ToolOutput
from .browser import BrowserTool
from .computer import TOOLSET_NAME, Computer
from .files import FilesTool
from .history_tool import HistoryTool
from .mac import AppleScriptTool, AppsTool, SystemTool
from .shell import ShellTool
from .ui_tool import UITool

LADDER_PROFILES = {
    "auto": None,
    "vision": {"apps", "confirm", "ask_user"},
    "browser": {"browser", "apps", "confirm", "ask_user"},
    "ax": {"ui", "apps", "confirm", "ask_user"},
    "script": {"applescript", "apps", "system", "confirm", "ask_user"},
    "shell": {"shell", "files", "apps", "confirm", "ask_user"},
}


def optional_tools() -> list[Tool]:
    try:
        from .delegate import DelegateCodeTool
    except ImportError:
        return []
    return [DelegateCodeTool()]


def build_tools(profile: str = "auto") -> tuple[list[Tool], bool]:
    tools: list[Tool] = [
        ShellTool(), FilesTool(), AppsTool(), BrowserTool(), UITool(), AppleScriptTool(), SystemTool(), MemoryTool(), HistoryTool(),
        *optional_tools(), ConfirmTool(), AskUserTool(),
    ]
    allowed = LADDER_PROFILES.get(profile)
    if allowed is not None:
        tools = [t for t in tools if t.name in allowed]
    use_computer = profile in ("auto", "vision")
    return tools, use_computer


FAST_TOOLS = {"shell", "files", "apps", "applescript", "system", "memory", "ui", "confirm", "ask_user"}

ESCALATE_SPEC = {
    "name": "escalate",
    "description": "Hand this request to the full Jarvis agent (screen access, more tools, deeper reasoning). Call it immediately, "
                   "before any other tool, when the request needs seeing the screen, more than ~3 steps, browsing a website, "
                   "coding, or careful judgment.",
    "input_schema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
}

__all__ = ["FAST_TOOLS", "ESCALATE_SPEC", "Tool", "ToolContext", "ToolOutput", "Prepared", "Computer", "TOOLSET_NAME", "build_tools"]
