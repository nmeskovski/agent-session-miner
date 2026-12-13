from __future__ import annotations

import json
import re
from collections.abc import Iterator
from functools import cache
from typing import Any

from paths import MANIFEST, grounding_path, page_paths

DOMAINS = ("personal_life", "work_or_study", "dev_workflow", "agent_or_tool_inefficiency")
OUTCOMES = ("completed", "partial", "abandoned", "trivial", "unclear")
QUOTE_OPTIONAL_DOMAINS = ("dev_workflow", "agent_or_tool_inefficiency")
MAX_QUOTES = 3
MIN_QUOTE_CHARS = 8
TEXT_FIELDS = ("title", "what_happened", "recurrence_hint")

GLYPHS = str.maketrans(
    {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "⏎": " ", " ": " ", "*": "", "`": ""}
)


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.translate(GLYPHS).replace("\\n", " ").replace('\\"', '"')).strip()


@cache
def manifest_batches() -> dict[str, dict[str, Any]]:
    return {entry["batch_id"]: entry for entry in json.loads(MANIFEST.read_text())["batches"]}


@cache
def user_text(batch_id: str) -> dict[str, str]:
    return {uuid: normalise(text) for uuid, text in json.loads(grounding_path(batch_id).read_text()).items()}


@cache
def batch_text(batch_id: str) -> str:
    return normalise("".join(page.read_text(encoding="utf-8") for page in page_paths(batch_id)))


def is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def coverage_errors(batch_id: str, reviewed: object) -> Iterator[str]:
    if not isinstance(reviewed, list) or not all(isinstance(row, dict) for row in reviewed):
        yield "sessions_reviewed must be a list of objects"
        return
    expected = {(part["session_uuid"], part["part"]) for part in manifest_batches()[batch_id]["parts"]}
    actual = {(row.get("session_uuid"), row.get("part")) for row in reviewed}
    for uuid, part in sorted(expected - actual):
        yield f"sessions_reviewed is missing session {uuid} part {part}"
    for uuid, part in sorted(actual - expected, key=str):
        yield f"sessions_reviewed lists {uuid} part {part}, which is not in this batch"
    for row in reviewed:
        if row.get("outcome") not in OUTCOMES:
            yield f"session {row.get('session_uuid')}: outcome must be one of {OUTCOMES}"


def shape_errors(finding: dict[str, Any]) -> Iterator[str]:
    for name in TEXT_FIELDS:
        if not isinstance(finding.get(name), str) or not finding[name].strip():
            yield f"{name} must be non-empty text"
    if finding.get("problem_domain") not in DOMAINS:
        yield f"problem_domain must be one of {DOMAINS}"
    if finding.get("severity_score") not in range(1, 6):
        yield "severity_score must be an integer from 1 to 5"
    for name in ("telemetry_flags", "verbatim_quotes", "trace_excerpts"):
        if not is_string_list(finding.get(name)):
            yield f"{name} must be a list of strings"


def ungrounded_quotes(finding: dict[str, Any], spoken: str) -> list[str]:
    return [q for q in finding["verbatim_quotes"] if len(q) < MIN_QUOTE_CHARS or normalise(q) not in spoken]


def grounded_excerpts(batch_id: str, finding: dict[str, Any]) -> list[str]:
    return [excerpt for excerpt in finding["trace_excerpts"] if normalise(excerpt) in batch_text(batch_id)]


def evidence_errors(batch_id: str, finding: dict[str, Any]) -> Iterator[str]:
    quotes = finding["verbatim_quotes"]
    if len(quotes) > MAX_QUOTES:
        yield f"at most {MAX_QUOTES} verbatim_quotes"
    if not quotes and finding["problem_domain"] not in QUOTE_OPTIONAL_DOMAINS:
        yield "verbatim_quotes needs at least one USER quote for this problem_domain"
    if not quotes and not finding["telemetry_flags"] and not grounded_excerpts(batch_id, finding):
        yield "no evidence: add a USER quote, a telemetry flag or a trace excerpt"
    for quote in ungrounded_quotes(finding, user_text(batch_id)[finding["session_uuid"]]):
        yield f"verbatim_quote is not in this session's USER text, copy it exactly or drop it: {quote[:120]!r}"


def finding_errors(batch_id: str, finding: object) -> Iterator[str]:
    if not isinstance(finding, dict):
        yield "must be an object"
        return
    if finding.get("session_uuid") not in user_text(batch_id):
        yield f"session_uuid {finding.get('session_uuid')!r} is not in this batch"
        return
    malformed = list(shape_errors(finding))
    yield from malformed
    if not malformed:
        yield from evidence_errors(batch_id, finding)


def validation_errors(batch_id: str, raw: str) -> list[str]:
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        return [f"invalid JSON: {error}"]
    if not isinstance(document, dict) or not isinstance(document.get("findings"), list):
        return ["top level must be an object with sessions_reviewed, findings and needs_followup"]
    errors = list(coverage_errors(batch_id, document.get("sessions_reviewed")))
    if not isinstance(document.get("needs_followup"), list):
        errors.append("needs_followup must be a list, empty if nothing needs it")
    for index, finding in enumerate(document["findings"]):
        errors.extend(f"findings[{index}]: {message}" for message in finding_errors(batch_id, finding))
    return errors
