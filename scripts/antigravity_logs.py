from __future__ import annotations

import json
import re
import sqlite3
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlparse

from claude_logs import iter_records, strip_harness_text
from session_trace import (
    ApiUsage,
    AssistantText,
    Marker,
    MarkerKind,
    Session,
    Source,
    ToolCall,
    UserTurn,
    parse_timestamp,
)

GEMINI_DIR = Path.home() / ".gemini"
T3_ANTIGRAVITY_DIR = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
TASK_DOCUMENTS = ("task.md", "implementation_plan.md", "walkthrough.md", "proposal.md")

USER_REQUEST = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
STEP_TIMING = re.compile(r"^(?:(?:Created|Completed) At: \S+\s*)+")
FAILED_COMMAND = re.compile(r"Command exited with code [1-9]")


def app_data_roots() -> list[tuple[Source, Path]]:
    ide_roots = [GEMINI_DIR / name for name in ("antigravity", "antigravity-ide", "antigravity-backup")]
    t3_roots = sorted(T3_ANTIGRAVITY_DIR.glob("*/antigravity-acp"))
    return [
        (Source.ANTIGRAVITY_CLI, GEMINI_DIR / "antigravity-cli"),
        *((Source.ANTIGRAVITY_IDE, root) for root in ide_roots),
        *((Source.ANTIGRAVITY_T3, root) for root in t3_roots),
    ]


class Summary(NamedTuple):
    title: str = ""
    workspace: str = ""
    parent_uuid: str = ""


def summaries_by_conversation(root: Path) -> dict[str, Summary]:
    database = root / "conversation_summaries.db"
    if not database.exists():
        return {}
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
        rows = connection.execute(
            "select conversation_id, title, workspace_uris, parent_conversation_id from conversation_summaries"
        )
        return {
            uuid: Summary(title or "", first_workspace(uris), parent or "")
            for uuid, title, uris, parent in rows
        }


def first_workspace(raw_uris: str | None) -> str:
    match = re.search(r"file://[^\s\"',\]]+", raw_uris or "")
    return unquote(urlparse(match.group(0)).path) if match else ""


def feed_step(session: Session, pending: deque[ToolCall], step: dict[str, Any]) -> None:
    at = parse_timestamp(step.get("created_at"))
    content = str(step.get("content") or "")
    match step.get("type"):
        case "USER_INPUT":
            request = USER_REQUEST.search(content)
            session.events.append(UserTurn(at, strip_harness_text(request.group(1) if request else content)))
        case "PLANNER_RESPONSE":
            pending.clear()
            count_usage(session, step)
            if content.strip():
                session.events.append(AssistantText(at, content.strip()))
            for raw in step.get("tool_calls") or []:
                call = ToolCall(at, str(raw.get("name")), raw.get("args") or {})
                pending.append(call)
                session.events.append(call)
        case "CHECKPOINT":
            count_usage(session, step)
            session.events.append(Marker(at, MarkerKind.COMPACTED, "context compacted, summary carried over"))
        case "GENERIC" if pending:
            close_call(pending.popleft(), step, content)
        case _:
            session.events.append(Marker(at, MarkerKind.SYSTEM_MESSAGE, content))


def close_call(call: ToolCall, step: dict[str, Any], content: str) -> None:
    call.result = STEP_TIMING.sub("", content) or str(step.get("error") or "")
    call.result_chars = len(call.result)
    call.is_error = step.get("status") == "ERROR" or bool(FAILED_COMMAND.search(call.result[:400]))
    call.has_result = True


def count_usage(session: Session, step: dict[str, Any]) -> None:
    if "input_tokens" not in step:
        return
    session.usage_by_model.setdefault(str(step.get("model") or "gemini-unknown"), ApiUsage()).add(
        fresh=step["input_tokens"],
        cache_read=step.get("cache_read_tokens") or 0,
        cache_creation=0,
        output=step.get("output_tokens") or 0,
    )


def read_brain(source: Source, brain: Path, summary: Summary) -> Session | None:
    logs = brain / ".system_generated" / "logs"
    transcript = next(
        (p for p in (logs / "transcript_full.jsonl", logs / "transcript.jsonl") if p.exists()), None
    )
    documents = [brain / name for name in TASK_DOCUMENTS if (brain / name).exists()]
    if transcript is None and not documents:
        return None
    session = Session(
        brain.name,
        source,
        summary.workspace,
        str(transcript or brain),
        title=summary.title,
        parent_uuid=summary.parent_uuid,
    )
    if transcript is not None:
        pending: deque[ToolCall] = deque()
        for step in iter_records(transcript):
            feed_step(session, pending, step)
    for document in documents:
        text = document.read_text(encoding="utf-8")
        session.unchecked_tasks += text.count("- [ ]")
        session.events.append(AssistantText(None, f"[{document.name}]\n{text}"))
    session.project_cwd = session.project_cwd or workspace_from_arguments(session)
    return session


def workspace_from_arguments(session: Session) -> str:
    for call in session.tool_calls:
        match = re.search(r"/Users/[^/\s\"]+/Documents/[^\s\"]+", json.dumps(call.arguments))
        if match:
            return str(Path(match.group(0)).parent)
    return ""


def antigravity_sessions() -> Iterator[Session]:
    seen: set[str] = set()
    for source, root in app_data_roots():
        summaries = summaries_by_conversation(root)
        for brain in sorted((root / "brain").glob("*-*-*-*-*")):
            session = read_brain(source, brain, summaries.get(brain.name, Summary()))
            if session is not None and session.uuid not in seen:
                seen.add(session.uuid)
                yield session
