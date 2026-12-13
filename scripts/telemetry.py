from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from itertools import groupby, pairwise
from pathlib import Path

from session_trace import (
    AssistantText,
    Event,
    Marker,
    MarkerKind,
    Session,
    ToolCall,
    UserTurn,
    estimate_tokens,
)

READ_TOOLS = {"Read", "read_file", "view_file"}
SEARCH_TOOLS = {"Grep", "Glob", "grep_search", "find_by_name", "list_dir", "search_files"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "write_file", "edit_file", "replace_file_content"}
SHELL_TOOLS = {"Bash", "run_command", "RUN_COMMAND"}
REPEAT_THRESHOLD = 3
IDLE_GAP_MINUTES = 30
USAGE_LIMIT = re.compile(r"(?i)^you've hit your [\w-]+ limit")
CONNECTION_LOST = re.compile(
    r"(?i)ENOTFOUND|ECONN|StreamSuspended|can't reach the api|connection (?:lost|closed|dropped)"
)
PUSHBACK = re.compile(
    r"(?i)\b(?:no,|nope|wrong|not what i|i (?:said|told you|asked)|again|still (?:not|doesn|isn|the same)|"
    r"why (?:did|are|do|is|would) (?:you|it)|you (?:forgot|missed|didn)|doesn'?t work|don'?t like|undo|revert)\b"
)


def serialise(arguments: dict[str, object]) -> str:
    return json.dumps(arguments, ensure_ascii=False)


def first_argument(call: ToolCall, *names: str) -> str:
    return next((str(call.arguments[name]) for name in names if call.arguments.get(name)), "")


def file_target(call: ToolCall) -> str:
    return first_argument(call, "file_path", "Path", "AbsolutePath", "TargetFile", "path")


def shell_command(call: ToolCall) -> str:
    return " ".join(first_argument(call, "command", "CommandLine").split())


def repeated(items: list[str]) -> dict[str, int]:
    return {
        item: count for item, count in Counter(filter(None, items)).most_common() if count >= REPEAT_THRESHOLD
    }


def longest_error_streak(calls: list[ToolCall]) -> int:
    return max(
        (sum(1 for _ in run) for failed, run in groupby(calls, lambda call: call.is_error) if failed),
        default=0,
    )


def failed_command_retries(calls: list[ToolCall]) -> int:
    failed: set[str] = set()
    retries = 0
    for call in calls:
        command = shell_command(call)
        retries += command in failed
        if call.is_error and command:
            failed.add(command)
    return retries


def repeated_tool_sequences(calls: list[ToolCall]) -> dict[str, object]:
    reads = [call for call in calls if call.name in READ_TOOLS]
    edits = [call for call in calls if call.name in EDIT_TOOLS]
    searches = [call for call in calls if call.name in SEARCH_TOOLS]
    return {
        "files_read_3plus_times": {
            Path(p).name: n for p, n in repeated([file_target(c) for c in reads]).items()
        },
        "files_edited_3plus_times": {
            Path(p).name: n for p, n in repeated([file_target(c) for c in edits]).items()
        },
        "commands_run_3plus_times": {
            c[:160]: n for c, n in repeated([shell_command(c) for c in calls]).items()
        },
        "failed_commands_retried_verbatim": failed_command_retries(calls),
        "longest_error_streak": longest_error_streak(calls),
        "read_and_search_calls": len(reads) + len(searches),
        "edit_calls": len(edits),
    }


def event_chars(event: Event) -> int:
    if isinstance(event, ToolCall):
        return len(serialise(event.arguments)) + event.result_chars
    return len(event.text)


def active_minutes(stamps: list[datetime]) -> float:
    gaps = ((later - earlier).total_seconds() / 60 for earlier, later in pairwise(stamps))
    return round(sum(gap for gap in gaps if 0 < gap <= IDLE_GAP_MINUTES), 1)


def is_slash_command(event: Event) -> bool:
    return isinstance(event, UserTurn) and event.text.startswith("/")


def completion_signals(session: Session) -> dict[str, object]:
    markers = Counter(str(event.kind) for event in session.events if isinstance(event, Marker))
    api_errors = [e for e in session.events if isinstance(e, Marker) and e.kind is MarkerKind.API_ERROR]
    conversational = [e for e in session.events if not isinstance(e, Marker) and not is_slash_command(e)]
    notices = api_errors + [event for event in session.events if isinstance(event, AssistantText)]
    last = conversational[-1] if conversational else None
    has_replies = any(isinstance(event, AssistantText) for event in conversational)
    return {
        "unchecked_tasks": session.unchecked_tasks,
        "ended_on_tool_error": isinstance(last, ToolCall) and last.is_error,
        "ended_on_unanswered_prompt": has_replies and isinstance(last, UserTurn),
        "ended_mid_tool_call": isinstance(last, ToolCall) and not last.has_result,
        "user_interrupts": markers[MarkerKind.INTERRUPTED],
        "compactions": markers[MarkerKind.COMPACTED],
        "api_errors": len(api_errors),
        "connection_losses": sum(bool(CONNECTION_LOST.search(error.text)) for error in api_errors),
        "usage_limit_hits": sum(bool(USAGE_LIMIT.search(notice.text)) for notice in notices),
    }


def compute_telemetry(session: Session) -> dict[str, object]:
    stamps = sorted(event.at for event in session.events if event.at is not None)
    calls = session.tool_calls
    result_chars = sum(call.result_chars for call in calls)
    total_chars = sum(event_chars(event) for event in session.events)
    result_chars_by_tool: Counter[str] = Counter()
    for call in calls:
        result_chars_by_tool[call.name] += call.result_chars
    return {
        "session_uuid": session.uuid,
        "source": session.source,
        "is_subagent": session.is_subagent,
        "parent_uuid": session.parent_uuid,
        "agent_type": session.agent_type,
        "is_automated": session.is_automated,
        "entrypoint": session.entrypoint,
        "forked_from": session.forked_from,
        "title": session.title,
        "project_cwd": session.project_cwd,
        "log_path": session.log_path,
        "start_ts": stamps[0].isoformat() if stamps else None,
        "end_ts": stamps[-1].isoformat() if stamps else None,
        "duration_minutes": round((stamps[-1] - stamps[0]).total_seconds() / 60, 1) if stamps else 0,
        "active_minutes": active_minutes(stamps),
        "user_turn_count": len(session.user_turns),
        "user_pushback_turns": sum(bool(PUSHBACK.search(turn.text[:600])) for turn in session.user_turns),
        "assistant_turn_count": sum(isinstance(event, AssistantText) for event in session.events),
        "total_tool_calls": len(calls),
        "tool_calls_by_name": dict(Counter(call.name for call in calls).most_common()),
        "errors_by_tool": dict(Counter(call.name for call in calls if call.is_error).most_common()),
        "error_count": sum(call.is_error for call in calls),
        "repeated_tool_sequences": repeated_tool_sequences(calls),
        "estimated_total_tokens": estimate_tokens(total_chars),
        "tool_result_tokens": estimate_tokens(result_chars),
        "tool_result_token_share": round(result_chars / total_chars, 3) if total_chars else 0,
        "tool_result_tokens_by_name": {
            n: estimate_tokens(c) for n, c in result_chars_by_tool.most_common(12)
        },
        "api_usage_by_model": {model: asdict(usage) for model, usage in session.usage_by_model.items()},
        "completion_signals": completion_signals(session),
    }
