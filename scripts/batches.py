from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from redaction import scrub
from session_trace import (
    AssistantText,
    Event,
    Marker,
    Session,
    ToolCall,
    UserTurn,
    estimate_tokens,
    packing_tokens,
)
from telemetry import serialise

PAYLOAD_LIMIT_CHARS = 1_500
SUCCESSFUL_RESULT_LIMIT_CHARS = 600
MARKER_LIMIT_CHARS = 300
BATCH_LIMIT_TOKENS = 38_000
PART_LIMIT_TOKENS = 36_000
PAGES_PER_BATCH = 5
HEADER_ALLOWANCE_TOKENS = 2_000
SINGLE_EVENT_LIMIT_TOKENS = 12_000
OVERLAP_USER_TURNS = 2
OVERLAP_LIMIT_CHARS = 4_000
VAULT = os.environ.get("SESSION_ANALYSIS_VAULT", "")
BLANK_RUN = re.compile(r"[ \t]{2,}|-{6,}|={6,}|─{4,}")
NEWLINES = re.compile(r"\s*\n\s*")


def cap_payload(text: str, limit: int = PAYLOAD_LIMIT_CHARS) -> str:
    if len(text) <= limit:
        return text
    notice = f" ...[TRUNCATED: original_chars={len(text)}, est_tokens={estimate_tokens(len(text))}]... "
    head = limit * 2 // 3
    return f"{text[:head]}{notice}{text[-(limit - head) :]}"


def flatten(text: str) -> str:
    return NEWLINES.sub(" ⏎ ", BLANK_RUN.sub(" ", text)).strip()


def scrub_trace(text: str) -> str:
    cleaned = scrub(text)
    return cleaned.replace(VAULT, "$VAULT") if VAULT else cleaned


def cap_arguments(arguments: dict[str, object]) -> dict[str, object]:
    return {
        name: cap_payload(value) if isinstance(value, str) else cap_payload(serialise({name: value}))
        for name, value in arguments.items()
    }


def render_event(event: Event) -> str:
    match event:
        case UserTurn(at, text):
            return scrub(f"[USER {at:%m-%d %H:%M}] {text}" if at else f"[USER] {text}")
        case AssistantText(_, text):
            return scrub_trace(f"[AGENT] {flatten(text)}")
        case Marker(_, kind, text):
            return scrub_trace(f"[EVENT {kind}] {flatten(cap_payload(text, MARKER_LIMIT_CHARS))}")
        case ToolCall():
            outcome = "ERROR" if event.is_error else "ok" if event.has_result else "NO_RESULT"
            arguments = scrub_trace(flatten(serialise(cap_arguments(event.arguments))))
            limit = PAYLOAD_LIMIT_CHARS if event.is_error else SUCCESSFUL_RESULT_LIMIT_CHARS
            result = scrub_trace(flatten(cap_payload(event.result, limit)))
            return f"[CALL {event.name}] {arguments}\n[{outcome} chars={event.result_chars}] {result}"


@dataclass(frozen=True, slots=True)
class SessionPart:
    session: Session
    number: int
    total: int
    text: str

    @property
    def tokens(self) -> int:
        return packing_tokens(self.text)


@dataclass(slots=True)
class Batch:
    parts: list[SessionPart] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return sum(part.tokens for part in self.parts)


def telemetry_line(record: dict[str, Any]) -> str:
    repeats = {name: value for name, value in record["repeated_tool_sequences"].items() if value}
    signals = {name: value for name, value in record["completion_signals"].items() if value}
    keys = (
        "duration_minutes",
        "active_minutes",
        "user_turn_count",
        "user_pushback_turns",
        "total_tool_calls",
    )
    totals = ("error_count", "errors_by_tool", "estimated_total_tokens", "tool_result_token_share")
    summary = {key: record[key] for key in (*keys, "tool_calls_by_name", *totals) if record[key]}
    return scrub_trace(cap_payload(serialise({**summary, "repeats": repeats, "signals": signals}), 2_500))


def header(session: Session, number: int, total: int, record: dict[str, Any]) -> str:
    automated = " | automated run, USER text is a script's prompt" if session.is_automated else ""
    return (
        f"\n######## SESSION {session.uuid} | part {number}/{total} | {session.source} | "
        f"project {Path(session.project_cwd).name or 'unknown'} | {record['start_ts']}{automated}\n"
        f"[WHOLE-SESSION TELEMETRY] {telemetry_line(record)}\n"
    )


def split_oversized(rendered: str) -> list[str]:
    if packing_tokens(rendered) <= SINGLE_EVENT_LIMIT_TOKENS:
        return [rendered]
    step = SINGLE_EVENT_LIMIT_TOKENS
    return [rendered[start : start + step] for start in range(0, len(rendered), step)]


def overlap_header(previous: list[tuple[Event, str]]) -> str:
    turns = [text for event, text in previous if isinstance(event, UserTurn)][-OVERLAP_USER_TURNS:]
    if not turns:
        return ""
    carried = "\n".join(cap_payload(text, OVERLAP_LIMIT_CHARS // OVERLAP_USER_TURNS) for text in turns)
    return f"[OVERLAP: last user turns of the previous part]\n{carried}\n[END OVERLAP]\n"


def chunk_events(session: Session) -> Iterator[str]:
    limit_tokens = PART_LIMIT_TOKENS - HEADER_ALLOWANCE_TOKENS
    current: list[tuple[Event, str]] = []
    seen: list[tuple[Event, str]] = []
    prefix = ""
    size = 0
    for event in session.events:
        for rendered in split_oversized(render_event(event)):
            rendered_tokens = packing_tokens(rendered) + 1
            if current and size + rendered_tokens > limit_tokens:
                yield prefix + "\n".join(text for _, text in current)
                seen.extend(current)
                prefix = overlap_header(seen)
                current, size = [], packing_tokens(prefix)
            current.append((event, rendered))
            size += rendered_tokens
    if current:
        yield prefix + "\n".join(text for _, text in current)


def session_parts(session: Session, record: dict[str, Any]) -> list[SessionPart]:
    chunks = list(chunk_events(session))
    total = len(chunks)
    return [
        SessionPart(session, number, total, header(session, number, total, record) + chunk)
        for number, chunk in enumerate(chunks, 1)
    ]


def pack(parts: Iterable[SessionPart]) -> list[Batch]:
    batches: list[Batch] = []
    for part in parts:
        home = next((batch for batch in batches if batch.tokens + part.tokens <= BATCH_LIMIT_TOKENS), None)
        if home is None:
            home = Batch()
            batches.append(home)
        home.parts.append(part)
    return batches


def paginate(batch: Batch) -> list[str]:
    lines = [f"{line}\n" for part in batch.parts for line in part.text.split("\n")]
    page_size = sum(map(len, lines)) / PAGES_PER_BATCH
    pages = [""] * PAGES_PER_BATCH
    written = 0
    for line in lines:
        pages[min(int(written / page_size), PAGES_PER_BATCH - 1)] += line
        written += len(line)
    return [page or "(empty page)\n" for page in pages]


def user_text_by_session(batch: Batch) -> dict[str, str]:
    return {
        part.session.uuid: "\n".join(scrub(turn.text) for turn in part.session.user_turns)
        for part in batch.parts
    }


def manifest_entry(batch_id: str, batch: Batch) -> dict[str, object]:
    return {
        "batch_id": batch_id,
        "estimated_tokens": batch.tokens,
        "session_count": len({part.session.uuid for part in batch.parts}),
        "sources": dict(Counter(str(part.session.source) for part in batch.parts)),
        "parts": [
            {
                "session_uuid": part.session.uuid,
                "part": part.number,
                "of": part.total,
                "source": part.session.source,
                "project": Path(part.session.project_cwd).name or "unknown",
                "estimated_tokens": part.tokens,
            }
            for part in batch.parts
        ],
    }
