from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from typing import Any

from extract_and_pack import write_json
from label_batches import ROOT_CAUSES, load_findings
from paths import SESSIONS_TELEMETRY, TELEMETRY
from redaction import scrub

USER_RITUALS = {
    "opens_by_pointing_at_docs": r"(?:read|look at|see|check)\b.{0,40}\b(?:CLAUDE\.md|HANDOFF)",
    "asks_for_next_session_prompt": r"(?:drop|give|craft|write|make)\b.{0,30}\bprompt\b.{0,60}\b(?:next|new|fresh|session|continue|pick up)",
    "asks_if_safe_to_clear": r"(?:ready|safe|clean|good|clear)\b.{0,30}\b(?:for a clear|to clear|/clear|for clear)",
    "asks_to_document_and_commit": r"\bdocument\b.{0,60}\b(?:commit|push|finish|session)|\bcommit\b.{0,30}\bpush\b",
    "bare_continue": r"^\s*(?:continue|resume|go on|keep going)\b.{0,60}$",
    "checks_usage": r"/usage\b|\b\d{1,2}\s?%\s.{0,40}(?:limit|usage|left|remaining)",
    "challenges_completion": r"are you sure|did you (?:actually|really)|is (?:it|everything|that) (?:done|finished|all)|what(?:'s| is) left|double.?check",
}
RITUAL_PATTERNS = {
    name: re.compile(pattern, re.IGNORECASE | re.MULTILINE) for name, pattern in USER_RITUALS.items()
}


def summarise(findings: list[dict[str, Any]]) -> dict[str, Any]:
    by_session: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in findings:
        by_session[finding["session_uuid"]].append(finding)
    telemetry = [group[0]["telemetry"] for group in by_session.values()]
    starts = sorted(record["start_ts"] for record in telemetry if record["start_ts"])
    return {
        "findings": len(findings),
        "sessions": len(by_session),
        "project_count": len({finding["project"] for finding in findings}),
        "projects": dict(Counter(group[0]["project"] for group in by_session.values()).most_common(12)),
        "months": dict(sorted(Counter(start[:7] for start in starts).items())),
        "domains": dict(Counter(finding["problem_domain"] for finding in findings)),
        "severity_4_plus": sum(finding["severity_score"] >= 4 for finding in findings),
        "mean_severity": round(
            sum(finding["severity_score"] for finding in findings) / max(len(findings), 1), 2
        ),
        "active_hours_in_those_sessions": round(
            sum(record["active_minutes"] for record in telemetry) / 60, 1
        ),
        "tool_errors_in_those_sessions": sum(record["error_count"] for record in telemetry),
        "trace_tokens_in_those_sessions": sum(record["estimated_total_tokens"] for record in telemetry),
        "example_titles": [
            f"{finding['session_uuid'][:8]} [{finding['severity_score']}] {finding['title']}"
            for finding in sorted(findings, key=lambda item: item["severity_score"], reverse=True)[:8]
        ],
    }


def ritual_counts() -> dict[str, dict[str, Any]]:
    from extract_and_pack import belongs_to_this_analysis, discover_sessions

    counts = {name: Counter() for name in RITUAL_PATTERNS}
    sessions = 0
    for session in discover_sessions():
        if (
            session.is_subagent
            or session.is_automated
            or belongs_to_this_analysis(session)
            or not session.user_turns
        ):
            continue
        sessions += 1
        turns = [scrub(turn.text) for turn in session.user_turns]
        for name, pattern in RITUAL_PATTERNS.items():
            hits = sum(bool(pattern.search(text)) for text in turns)
            counts[name].update(turns=hits, sessions=bool(hits))
    return {
        "sessions_scanned": {"sessions": sessions},
        **{name: dict(count) for name, count in counts.items()},
    }


def main() -> None:
    findings = load_findings()
    groups = {name: [f for f in findings if f["root_cause"] == name] for name in ROOT_CAUSES}
    report = {
        "findings_total": len(findings),
        "primary_sessions": sum(
            not record["is_subagent"] for record in json.loads(SESSIONS_TELEMETRY.read_text())
        ),
        "root_causes": {name: summarise(group) for name, group in groups.items()},
        "user_rituals": ritual_counts(),
    }
    write_json(TELEMETRY / "root_cause_clusters.json", report)
    for name, cluster in report["root_causes"].items():
        print(
            f"{name:26} findings {cluster['findings']:4} sessions {cluster['sessions']:4} projects {cluster['project_count']:3} "
            f"sev4+ {cluster['severity_4_plus']:3} mean {cluster['mean_severity']} "
            f"active h {cluster['active_hours_in_those_sessions']} months {cluster['months']}"
        )
    print(json.dumps(report["user_rituals"], indent=1))


if __name__ == "__main__":
    main()
