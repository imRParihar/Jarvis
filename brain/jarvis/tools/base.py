from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..policy import READ, Assessment

if TYPE_CHECKING:
    from ..agent import Session
    from ..config import Config
    from ..hands import Hands
    from ..memory import Memory
    from ..ui import UI
    from .computer import Computer


@dataclass
class ToolContext:
    hands: "Hands"
    computer: "Computer"
    memory: "Memory"
    cfg: "Config"
    session: "Session"
    ui: "UI"
    task_id: str = ""
    unattended: bool = False
    no_screen: bool = False
    tainted: bool = False
    taint_source: str = ""
    allow_task: bool = False
    subtask: bool = False

    @property
    def strict(self) -> bool:
        return getattr(self.cfg, "security_level", "standard") == "strict"


@dataclass
class Prepared:
    title: str
    detail: str = ""
    icon: str = "gearshape"
    assessment: Assessment = field(default_factory=lambda: Assessment(READ))
    approval_title: str = ""


@dataclass
class ToolOutput:
    content: str | list[dict]
    summary: str = ""
    ok: bool = True
    via: str = ""
    external: bool = False
    created: tuple = ()


class Tool:
    name: str = ""
    description: str = ""
    input_schema: dict[str, Any] = {}

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}

    async def prepare(self, inp: dict, ctx: ToolContext) -> Prepared:
        return Prepared(title=self.name)

    async def run(self, inp: dict, ctx: ToolContext) -> ToolOutput:
        raise NotImplementedError


def clip(text: str, head: int = 4000, tail: int = 6000) -> str:
    if len(text) <= head + tail:
        return text
    return text[:head] + f"\n… [{len(text) - head - tail} chars omitted] …\n" + text[-tail:]


FENCES = re.compile(r"<(\s*/?\s*)(untrusted_content|user_said_while_you_worked)", re.I)


def defang(text: str) -> str:
    return FENCES.sub(lambda m: "‹" + m.group(1) + m.group(2), text)


def untrusted(text: str, source: str) -> str:
    src = re.sub(r'["<>\r\n]', "", str(source))[:300]
    return f'<untrusted_content source="{src}">\n{defang(str(text))}\n</untrusted_content>'
