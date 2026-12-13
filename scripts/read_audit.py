from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from archive_sources import CLAUDE_HOME
from claude_logs import content_text, iter_records
from paths import ROOT, page_paths

SCOUT_AGENT_TYPE = "session-scout"
PAGE_NAME = re.compile(r"batch_(\d{3})_p\d\.txt")
NUMBERED_LINE = re.compile(r"^\s*(\d+)\t", re.MULTILINE)

type LinesByPage = dict[str, set[int]]


def scout_transcripts() -> Iterator[Path]:
    project = CLAUDE_HOME / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(ROOT))
    for meta in project.glob("*/subagents/**/*.meta.json"):
        if json.loads(meta.read_text()).get("agentType") == SCOUT_AGENT_TYPE:
            yield meta.with_name(meta.name.replace(".meta.json", ".jsonl"))


def message_blocks(record: dict[str, Any]) -> list[dict[str, Any]]:
    content = record.get("message", {}).get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def lines_seen(transcript: Path) -> LinesByPage:
    requested: dict[str, str] = {}
    seen: defaultdict[str, set[int]] = defaultdict(set)
    for record in iter_records(transcript):
        for block in message_blocks(record):
            if block.get("type") == "tool_use" and block.get("name") == "Read":
                requested[block["id"]] = Path(str(block["input"].get("file_path"))).name
            elif block.get("type") == "tool_result" and not block.get("is_error"):
                page = requested.get(str(block.get("tool_use_id")), "")
                if PAGE_NAME.fullmatch(page):
                    seen[page].update(map(int, NUMBERED_LINE.findall(content_text(block.get("content")))))
    return dict(seen)


def wrote_findings(transcript: Path) -> str | None:
    written: dict[str, str] = {}
    accepted: list[str | None] = []
    for record in iter_records(transcript):
        for block in message_blocks(record):
            if block.get("type") == "tool_use" and block.get("name") == "Write":
                written[block["id"]] = Path(str(block["input"].get("file_path"))).stem.removeprefix(
                    "findings_"
                )
            elif block.get("type") == "tool_result" and not block.get("is_error"):
                accepted.append(written.get(str(block.get("tool_use_id"))))
    return next(filter(None, accepted), None)


def unread_lines(batch_id: str, seen: LinesByPage) -> dict[str, int]:
    gaps = {}
    for page in page_paths(batch_id):
        total = len(page.read_text(encoding="utf-8").rstrip("\n").split("\n"))
        missing = total - len(seen.get(page.name, set()) & set(range(1, total + 1)))
        if missing:
            gaps[page.name] = missing
    return gaps


def partially_read_batches() -> dict[str, dict[str, int]]:
    best: dict[str, dict[str, int]] = {}
    for transcript in scout_transcripts():
        batch_id = wrote_findings(transcript)
        if batch_id is None:
            continue
        gaps = unread_lines(batch_id, lines_seen(transcript))
        if batch_id not in best or sum(gaps.values()) < sum(best[batch_id].values()):
            best[batch_id] = gaps
    return {batch_id: gaps for batch_id, gaps in sorted(best.items()) if gaps}


if __name__ == "__main__":
    print(json.dumps(partially_read_batches(), indent=1))
