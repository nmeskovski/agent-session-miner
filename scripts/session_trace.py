from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

MEASURED_CHARS_PER_TOKEN = 2.2
PACKING_ASCII_CHARS_PER_TOKEN = 2.0
PACKING_NON_ASCII_CHARS_PER_TOKEN = 1.2


def estimate_tokens(char_count: int) -> int:
    return math.ceil(char_count / MEASURED_CHARS_PER_TOKEN)


def packing_tokens(text: str) -> int:
    ascii_chars = len(text.encode("ascii", "ignore"))
    non_ascii_chars = len(text) - ascii_chars
    return math.ceil(
        ascii_chars / PACKING_ASCII_CHARS_PER_TOKEN + non_ascii_chars / PACKING_NON_ASCII_CHARS_PER_TOKEN
    )


class Source(StrEnum):
    CLAUDE_CODE = "claude_code"
    CLAUDE_CODE_T3_RECOVERED = "claude_code_t3_recovered"
    CLAUDE_CODE_PROMPTS_ONLY = "claude_code_prompts_only"
    CLAUDE_CODE_SUBAGENT = "claude_code_subagent"
    ANTIGRAVITY_IDE = "antigravity_ide"
    ANTIGRAVITY_CLI = "antigravity_cli"
    ANTIGRAVITY_T3 = "antigravity_t3"


class MarkerKind(StrEnum):
    INTERRUPTED = "user_interrupted"
    COMPACTED = "context_compacted"
    API_ERROR = "api_error"
    BACKGROUND_TASK = "background_task"
    SUBAGENT_REPORT = "subagent_report"
    SYSTEM_MESSAGE = "system_message"


@dataclass(frozen=True, slots=True)
class UserTurn:
    at: datetime | None
    text: str


@dataclass(frozen=True, slots=True)
class AssistantText:
    at: datetime | None
    text: str


@dataclass(slots=True)
class ToolCall:
    at: datetime | None
    name: str
    arguments: dict[str, object]
    result: str = ""
    result_chars: int = 0
    is_error: bool = False
    has_result: bool = False


@dataclass(frozen=True, slots=True)
class Marker:
    at: datetime | None
    kind: MarkerKind
    text: str


type Event = UserTurn | AssistantText | ToolCall | Marker


@dataclass(slots=True)
class ApiUsage:
    requests: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    peak_context_tokens: int = 0
    requests_over_100k: int = 0

    def add(self, fresh: int, cache_read: int, cache_creation: int, output: int) -> None:
        context = fresh + cache_read + cache_creation
        self.requests += 1
        self.input_tokens += fresh
        self.cache_read_tokens += cache_read
        self.cache_creation_tokens += cache_creation
        self.output_tokens += output
        self.peak_context_tokens = max(self.peak_context_tokens, context)
        self.requests_over_100k += context >= 100_000


@dataclass(slots=True)
class Session:
    uuid: str
    source: Source
    project_cwd: str
    log_path: str
    events: list[Event] = field(default_factory=list)
    usage_by_model: dict[str, ApiUsage] = field(default_factory=dict)
    title: str = ""
    entrypoint: str = ""
    parent_uuid: str = ""
    agent_type: str = ""
    forked_from: str = ""
    unchecked_tasks: int = 0

    @property
    def user_turns(self) -> list[UserTurn]:
        return [event for event in self.events if isinstance(event, UserTurn)]

    @property
    def tool_calls(self) -> list[ToolCall]:
        return [event for event in self.events if isinstance(event, ToolCall)]

    @property
    def is_subagent(self) -> bool:
        return bool(self.parent_uuid)

    @property
    def is_automated(self) -> bool:
        return self.entrypoint == "sdk-cli" or self.source is Source.ANTIGRAVITY_CLI


def parse_timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    return datetime.fromisoformat(raw)
