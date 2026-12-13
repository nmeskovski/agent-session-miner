from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterator
from datetime import UTC, datetime
from pathlib import Path

from claude_logs import iter_records, user_event
from paths import ARCHIVE
from session_trace import AssistantText, Session, Source, UserTurn, parse_timestamp

T3_DATABASE = Path.home() / ".t3" / "userdata" / "statev2.sqlite"
PROMPT_HISTORY = ARCHIVE / "history.jsonl"
PASTE_CACHE = ARCHIVE / "paste-cache"

THREADS_QUERY = """
    select json_extract(p.payload_json, '$.nativeThreadRef.nativeId'), p.thread_id, t.title, j.workspace_root
    from orchestration_v2_projection_provider_threads p
    join orchestration_v2_projection_threads t using (thread_id)
    left join projection_projects j using (project_id)
    where p.driver = 'claudeAgent'
"""
MESSAGES_QUERY = """
    select type, json_extract(payload_json, '$.text'), json_extract(payload_json, '$.startedAt')
    from orchestration_v2_projection_turn_items
    where thread_id = ? and type in ('user_message', 'assistant_message')
    order by ordinal
"""


def t3_sessions(already_found: Collection[str]) -> Iterator[Session]:
    if not T3_DATABASE.exists():
        return
    with sqlite3.connect(f"file:{T3_DATABASE}?mode=ro", uri=True) as connection:
        for uuid, thread_id, title, workspace in connection.execute(THREADS_QUERY).fetchall():
            if not uuid or uuid in already_found:
                continue
            log_path = f"{T3_DATABASE}#{thread_id}"
            session = Session(
                uuid, Source.CLAUDE_CODE_T3_RECOVERED, workspace or "", log_path, title=title or ""
            )
            for item_type, text, at_raw in connection.execute(MESSAGES_QUERY, (thread_id,)):
                if not (text or "").strip():
                    continue
                if item_type == "assistant_message":
                    session.events.append(AssistantText(parse_timestamp(at_raw), text.strip()))
                elif event := user_event(text, at_raw):
                    session.events.append(event)
            yield session


def pasted_text(pasted: dict[str, object]) -> str:
    if isinstance(pasted.get("content"), str):
        return str(pasted["content"])
    cached = PASTE_CACHE / f"{pasted.get('contentHash')}.txt"
    return cached.read_text(encoding="utf-8", errors="replace") if cached.exists() else ""


def prompt_history_sessions(already_found: Collection[str]) -> Iterator[Session]:
    sessions: dict[str, Session] = {}
    for row in iter_records(PROMPT_HISTORY):
        uuid = str(row.get("sessionId"))
        if uuid in already_found:
            continue
        session = sessions.setdefault(
            uuid, Session(uuid, Source.CLAUDE_CODE_PROMPTS_ONLY, str(row["project"]), str(PROMPT_HISTORY))
        )
        pasted = [pasted_text(value) for value in (row.get("pastedContents") or {}).values()]
        text = "\n".join([str(row["display"]), *filter(None, pasted)]).strip()
        if text:
            session.events.append(UserTurn(datetime.fromtimestamp(row["timestamp"] / 1000, UTC), text))
    yield from sessions.values()
