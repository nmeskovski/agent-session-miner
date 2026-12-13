from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from paths import ARCHIVE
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

PROJECTS_DIR = ARCHIVE / "projects"

HARNESS_BLOCKS = re.compile(
    r"<(system-reminder|t3_code_instructions|runtime_info|assistant_citations)>.*?</\1>", re.DOTALL
)
HARNESS_WRAPPERS = re.compile(r"</?user_request>")
COMMAND_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
TASK_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.DOTALL)
FAILED_EXIT = re.compile(r"^(?:Error: )?Exit code [1-9]")
HUMAN_ORIGINS = (None, "human")


def iter_records(path: Path) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def content_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block.get("text", "") if block.get("type") == "text" else f"<{block.get('type')}>"
        for block in content
        if isinstance(block, dict)
    )


def origin_kind(record: dict[str, Any]) -> str | None:
    origin = record.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else None


def strip_harness_text(text: str) -> str:
    return HARNESS_WRAPPERS.sub("", HARNESS_BLOCKS.sub("", text)).strip()


def user_event(text: str, at_raw: object) -> UserTurn | Marker | None:
    at = parse_timestamp(at_raw)
    text = strip_harness_text(text)
    if text.startswith("[Request interrupted"):
        return Marker(at, MarkerKind.INTERRUPTED, text)
    if text.startswith("<task-notification>"):
        summary = TASK_SUMMARY.search(text)
        return Marker(at, MarkerKind.BACKGROUND_TASK, summary.group(1) if summary else text)
    if command := COMMAND_NAME.search(text):
        arguments = COMMAND_ARGS.search(text)
        text = f"{command.group(1).strip()} {arguments.group(1).strip() if arguments else ''}".strip()
        if not text.startswith("/"):
            text = f"/{text}"
    if not text or text.startswith(("<local-command", "<bash-std")):
        return None
    return UserTurn(at, text)


class TranscriptReader:
    def __init__(self, session: Session) -> None:
        self.session = session
        self._open_calls: dict[str, ToolCall] = {}
        self._seen_requests: set[str] = set()
        self._seen_prompts: set[str] = set()

    def feed(self, record: dict[str, Any]) -> None:
        if record.get("forkedFrom"):
            self.session.forked_from = str(record["forkedFrom"].get("sessionId", ""))
            return
        match record.get("type"):
            case "user":
                self._feed_user(record)
            case "assistant":
                self._feed_assistant(record)
            case "attachment":
                self._feed_attachment(record)
            case "system":
                self._feed_system(record)
            case "ai-title" | "custom-title":
                self.session.title = str(
                    record.get("customTitle") or record.get("aiTitle") or self.session.title
                )

    def _remember_context(self, record: dict[str, Any]) -> None:
        self.session.project_cwd = self.session.project_cwd or str(record.get("cwd") or "")
        self.session.entrypoint = self.session.entrypoint or str(record.get("entrypoint") or "")

    def _feed_user(self, record: dict[str, Any]) -> None:
        self._remember_context(record)
        content = record["message"].get("content")
        results = [b for b in content if b.get("type") == "tool_result"] if isinstance(content, list) else []
        if results:
            for block in results:
                self._close_call(block)
            return
        at = parse_timestamp(record.get("timestamp"))
        text = content_text(content)
        if record.get("isCompactSummary"):
            self.session.events.append(
                Marker(at, MarkerKind.COMPACTED, "context compacted, summary carried over")
            )
        elif origin_kind(record) == "peer":
            self.session.events.append(Marker(at, MarkerKind.SUBAGENT_REPORT, text))
        elif not record.get("isMeta"):
            self._seen_prompts.add(str(record.get("uuid")))
            self._append_prompt(text, record.get("timestamp"))

    def _append_prompt(self, text: str, at_raw: object) -> None:
        event = user_event(text, at_raw)
        if event is not None:
            self.session.events.append(event)

    def _close_call(self, block: dict[str, Any]) -> None:
        call = self._open_calls.pop(str(block.get("tool_use_id")), None)
        if call is None:
            return
        call.result = content_text(block.get("content"))
        call.result_chars = len(call.result)
        call.is_error = bool(block.get("is_error")) or bool(FAILED_EXIT.match(call.result))
        call.has_result = True

    def _feed_assistant(self, record: dict[str, Any]) -> None:
        self._remember_context(record)
        message = record["message"]
        at = parse_timestamp(record.get("timestamp"))
        if record.get("isApiErrorMessage"):
            self.session.events.append(Marker(at, MarkerKind.API_ERROR, content_text(message.get("content"))))
            return
        self._count_usage(record, message)
        for block in message.get("content") or []:
            if block.get("type") == "text" and block["text"].strip():
                self.session.events.append(AssistantText(at, block["text"].strip()))
            elif block.get("type") == "tool_use":
                arguments = block.get("input")
                call = ToolCall(at, block["name"], arguments if isinstance(arguments, dict) else {})
                self._open_calls[block["id"]] = call
                self.session.events.append(call)

    def _count_usage(self, record: dict[str, Any], message: dict[str, Any]) -> None:
        request = str(record.get("requestId") or message.get("id"))
        usage = message.get("usage")
        if not isinstance(usage, dict) or request in self._seen_requests:
            return
        self._seen_requests.add(request)
        self.session.usage_by_model.setdefault(str(message.get("model")), ApiUsage()).add(
            fresh=usage.get("input_tokens") or 0,
            cache_read=usage.get("cache_read_input_tokens") or 0,
            cache_creation=usage.get("cache_creation_input_tokens") or 0,
            output=usage.get("output_tokens") or 0,
        )

    def _feed_attachment(self, record: dict[str, Any]) -> None:
        attachment = record.get("attachment") or {}
        if attachment.get("type") != "queued_command":
            return
        is_typed_by_user = (
            attachment.get("commandMode") == "prompt" and origin_kind(attachment) in HUMAN_ORIGINS
        )
        is_replayed = str(attachment.get("source_uuid")) in self._seen_prompts
        if is_typed_by_user and is_replayed:
            return
        self._append_prompt(content_text(attachment.get("prompt")), attachment.get("timestamp"))

    def _feed_system(self, record: dict[str, Any]) -> None:
        if record.get("subtype") == "api_error":
            at = parse_timestamp(record.get("timestamp"))
            self.session.events.append(
                Marker(at, MarkerKind.API_ERROR, json.dumps(record.get("error"))[:300])
            )


def read_transcript(path: Path, source: Source) -> Session:
    session = Session(uuid=path.stem, source=source, project_cwd="", log_path=str(path))
    reader = TranscriptReader(session)
    for record in iter_records(path):
        reader.feed(record)
    return session


def primary_sessions() -> Iterator[Session]:
    for path in sorted(PROJECTS_DIR.glob("*/*.jsonl")):
        yield read_transcript(path, Source.CLAUDE_CODE)


def subagent_sessions() -> Iterator[Session]:
    for path in sorted(PROJECTS_DIR.glob("*/*/subagents/**/*.jsonl")):
        session = read_transcript(path, Source.CLAUDE_CODE_SUBAGENT)
        session.parent_uuid = path.relative_to(PROJECTS_DIR).parts[1]
        meta_path = path.with_suffix(".meta.json")
        if meta_path.exists():
            session.agent_type = str(json.loads(meta_path.read_text()).get("agentType", ""))
        yield session
