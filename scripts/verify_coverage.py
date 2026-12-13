from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_logs import iter_records
from extract_and_pack import discover_sessions, write_json
from findings import (
    finding_errors,
    grounded_excerpts,
    manifest_batches,
    normalise,
    ungrounded_quotes,
    validation_errors,
)
from label_batches import finding_id, labels_by_finding
from paths import RAW_FINDINGS, REPORTS, ROOT, SESSIONS_TELEMETRY, findings_path
from read_audit import partially_read_batches, scout_transcripts
from redaction import scrub

CONTEXT_CEILING_TOKENS = 100_000
VERIFIED_FINDINGS = REPORTS / "03_all_verified_findings.json"
COVERAGE_REPORT = ROOT / "data" / "coverage.json"


@dataclass(slots=True)
class Coverage:
    complete: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    invalid: dict[str, list[str]] = field(default_factory=dict)
    verified: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)


def source_user_text() -> dict[str, str]:
    return {
        session.uuid: normalise("\n".join(scrub(turn.text) for turn in session.user_turns))
        for session in discover_sessions()
        if not session.is_subagent
    }


def check_batch(batch_id: str, spoken: dict[str, str], coverage: Coverage) -> None:
    path = findings_path(batch_id)
    if not path.exists():
        coverage.missing.append(batch_id)
        return
    raw = path.read_text(encoding="utf-8")
    if errors := validation_errors(batch_id, raw):
        coverage.invalid[batch_id] = errors
    else:
        coverage.complete.append(batch_id)
    try:
        candidates = json.loads(raw)["findings"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return
    for finding in candidates:
        reasons = list(finding_errors(batch_id, finding))
        if not reasons and ungrounded_quotes(finding, spoken.get(finding["session_uuid"], "")):
            reasons = ["quote not found in the source log"]
        if reasons:
            coverage.dropped.append({"batch_id": batch_id, "reasons": reasons, "finding": finding})
        else:
            excerpts = grounded_excerpts(batch_id, finding)
            coverage.verified.append({"batch_id": batch_id, **finding, "trace_excerpts": excerpts})


MISCOUNTED_LIMITS = (
    "The scout was given a usage-limit count that was really lost connections; no limit was hit here."
)
USAGE_FIELDS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
)


@dataclass(slots=True)
class ScoutRun:
    peak_context: int = 0
    compactions: int = 0
    totals: Counter[str] = field(default_factory=Counter)
    models: Counter[str] = field(default_factory=Counter)
    batches_read: set[str] = field(default_factory=set)
    foreign_reads: set[str] = field(default_factory=set)


def read_targets(message: dict[str, Any]) -> Iterator[str]:
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Read":
            yield Path(str(block["input"].get("file_path"))).name


def scout_run(path: Path) -> ScoutRun:
    run = ScoutRun()
    seen: set[str] = set()
    for record in iter_records(path):
        run.compactions += record.get("subtype") == "compact_boundary"
        if record.get("type") != "assistant":
            continue
        for name in read_targets(record["message"]):
            page = re.fullmatch(r"batch_(\d{3})(?:_p\d)?\.txt", name)
            if page:
                run.batches_read.add(page.group(1))
            else:
                run.foreign_reads.add(name)
        usage = record["message"].get("usage")
        request = str(record.get("requestId"))
        if not usage or request in seen:
            continue
        seen.add(request)
        spent = {name: usage.get(name) or 0 for name in USAGE_FIELDS}
        run.totals.update(spent)
        run.models[record["message"]["model"]] += 1
        run.peak_context = max(run.peak_context, sum(spent.values()) - spent["output_tokens"])
    return run


def scout_usage() -> dict[str, Any]:
    runs = {path.stem: scout_run(path) for path in scout_transcripts()}
    strayed = {name: sorted(run.foreign_reads) for name, run in runs.items() if run.foreign_reads}
    return {
        "scouts": len(runs),
        "models": dict(sum((run.models for run in runs.values()), Counter())),
        "highest_context_tokens": max((run.peak_context for run in runs.values()), default=0),
        "scouts_over_100k": {
            n: r.peak_context for n, r in runs.items() if r.peak_context >= CONTEXT_CEILING_TOKENS
        },
        "compactions": sum(run.compactions for run in runs.values()),
        "scouts_reading_several_batches": [name for name, run in runs.items() if len(run.batches_read) > 1],
        "scouts_reading_other_files": strayed,
        "token_totals": dict(sum((run.totals for run in runs.values()), Counter())),
    }


def repeats_miscounted_limits(finding: dict[str, Any], record: dict[str, Any]) -> bool:
    claim = " ".join([finding["title"], finding["what_happened"], *finding["telemetry_flags"]])
    signals = record["completion_signals"]
    return bool(
        re.search(r"(?i)usage[ _-]limit[ _-]hits", claim)
        and signals["connection_losses"]
        and not signals["usage_limit_hits"]
    )


def with_telemetry(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = {
        r["session_uuid"]: r for r in json.loads(SESSIONS_TELEMETRY.read_text()) if not r["is_subagent"]
    }
    keys = (
        "source",
        "project_cwd",
        "start_ts",
        "active_minutes",
        "user_turn_count",
        "total_tool_calls",
        "error_count",
        "estimated_total_tokens",
        "tool_result_token_share",
    )
    labels = labels_by_finding()
    enriched = []
    for finding in findings:
        record = records[finding["session_uuid"]]
        project = Path(record["project_cwd"]).name
        correction = (
            {"telemetry_correction": MISCOUNTED_LIMITS} if repeats_miscounted_limits(finding, record) else {}
        )
        enriched.append(
            {
                **finding,
                "root_cause": labels.get(finding_id(finding), "unlabelled"),
                **correction,
                "project": project,
                "telemetry": {key: record[key] for key in keys},
            }
        )
    return enriched


def deduplicate(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for finding in findings:
        key = (finding["session_uuid"], normalise(finding["title"]).casefold())
        held = unique.get(key)
        if held is None or finding["severity_score"] > held["severity_score"]:
            unique[key] = finding
    return list(unique.values())


def main() -> None:
    batches = manifest_batches()
    unknown = {path.stem.removeprefix("findings_") for path in RAW_FINDINGS.glob("*.json")} - batches.keys()
    coverage = Coverage()
    spoken = source_user_text()
    for batch_id in batches:
        check_batch(batch_id, spoken, coverage)

    partially_read = partially_read_batches()
    remaining = sorted({*coverage.missing, *coverage.invalid, *partially_read})
    unread = {(p["session_uuid"]) for batch_id in remaining for p in batches[batch_id]["parts"]}
    every = {p["session_uuid"] for entry in batches.values() for p in entry["parts"]}
    usage = scout_usage()
    summary = {
        "batches_complete": f"{len(coverage.complete)}/{len(batches)}",
        "batches_remaining": remaining,
        "invalid": coverage.invalid,
        "partially_read": partially_read,
        "findings_without_batch": sorted(unknown),
        "sessions_fully_read": len(every - unread),
        "sessions_with_unread_parts": sorted(unread),
        "findings_verified": len(coverage.verified),
        "findings_dropped": len(coverage.dropped),
        "scout_usage": usage,
    }
    write_json(COVERAGE_REPORT, {**summary, "dropped": coverage.dropped})
    write_json(VERIFIED_FINDINGS, with_telemetry(deduplicate(coverage.verified)))
    shown = {**summary, "sessions_with_unread_parts": len(unread)}
    print(json.dumps(shown, indent=1))
    sys.exit(bool(remaining or unknown or usage["scouts_over_100k"]))


if __name__ == "__main__":
    main()
