from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from claude_logs import iter_records
from extract_and_pack import belongs_to_this_analysis, discover_sessions, write_json
from paths import SESSIONS_TELEMETRY, TELEMETRY
from session_trace import ToolCall
from telemetry import EDIT_TOOLS, READ_TOOLS, SHELL_TOOLS, file_target, shell_command

CONTEXT_BANDS = ((100_000, "under_100k"), (200_000, "100k_200k"), (400_000, "200k_400k"))
WIDEST_BAND = "over_400k"
COLD_REFRESH_MINIMUM_TOKENS = 100_000
COLD_REFRESH_SHARE = 0.5
OPUS_5_5_READ_USD, OPUS_5_5_WRITE_USD, OPUS_5_5_OUTPUT_USD = 0.20e-6, 5e-6, 20e-6
SHELL_PURPOSES = {
    "reads_files": r"(?:echo \S* ?&& )?(?:cat|sed -n|head|tail|less|wc|ls|find|tree|stat|file)\b",
    "searches": r"(?:grep|rg|ag|fd)\b|git grep",
    "git": r"git\b",
    "runs_python": r"(?:uv run |\S*/)?python3?\b",
    "runs_r": r"Rscript\b|R -",
    "tests_and_lint": r"(?:uv run |npx |\S*/)?(?:pytest|ruff|mypy|pyright|vitest|tsc|eslint)\b|bash \S*check",
    "edits_files": r"(?:mkdir|sed -i|rm|mv|cp|touch|chmod)\b",
    "loops_over_files": r"for \w+ in\b",
    "waits": r"sleep\b|until\b|while\b",
}
NARRATION = {"toolAction", "toolSummary", "description", "waitForPreviousTools"}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".pdf")
PREFIX = re.compile(
    r"^(?:cd (?:\"[^\"]*\"|'[^']*'|(?:\\.|[^\s;&])+)(?: ?&& ?|; ?| )|&& |[A-Z_]+=\S+ |export \S+(?: ?&& ?|; ?))+"
)


def context_band(tokens: int) -> str:
    return next((name for ceiling, name in CONTEXT_BANDS if tokens < ceiling), WIDEST_BAND)


def requests(log_path: str, seen: set[str]) -> Iterator[tuple[str, dict[str, int], str]]:
    for record in iter_records(Path(log_path)):
        if record.get("type") != "assistant":
            continue
        usage = record["message"].get("usage")
        request = str(record.get("requestId"))
        if usage and request not in seen:
            seen.add(request)
            yield record["timestamp"], usage, str(record["message"].get("model"))


def minutes_between(earlier: str, later: str) -> float:
    parse = datetime.fromisoformat
    return (parse(later) - parse(earlier)).total_seconds() / 60


def context_costs(records: list[dict[str, Any]]) -> dict[str, Any]:
    seen: set[str] = set()
    bands: defaultdict[str, Counter[str]] = defaultdict(Counter)
    refreshes: list[dict[str, Any]] = []
    openings: list[int] = []
    for record in records:
        previous = ""
        for at, usage, model in requests(record["log_path"], seen):
            read = usage.get("cache_read_input_tokens") or 0
            written = usage.get("cache_creation_input_tokens") or 0
            context = read + written + (usage.get("input_tokens") or 0)
            if not previous:
                openings.append(context)
            elif context >= COLD_REFRESH_MINIMUM_TOKENS and written / context >= COLD_REFRESH_SHARE:
                refreshes.append(
                    {
                        "session_uuid": record["session_uuid"],
                        "tokens_rewritten": written,
                        "idle_minutes": round(minutes_between(previous, at), 1),
                    }
                )
            previous = at
            if model == "claude-opus-5-5":
                bands[context_band(context)].update(
                    requests=1, read=read, written=written, output=usage.get("output_tokens") or 0
                )
    priced = {
        name: {
            **band,
            "usd": round(
                band["read"] * OPUS_5_5_READ_USD
                + band["written"] * OPUS_5_5_WRITE_USD
                + band["output"] * OPUS_5_5_OUTPUT_USD,
                2,
            ),
        }
        for name, band in bands.items()
    }
    return {
        "opus_5_5_by_context_band": priced,
        "median_first_request_tokens": sorted(openings)[len(openings) // 2],
        "cold_refreshes": {
            "count": len(refreshes),
            "sessions": len({refresh["session_uuid"] for refresh in refreshes}),
            "tokens_rewritten": sum(refresh["tokens_rewritten"] for refresh in refreshes),
            "after_an_hour_idle": sum(refresh["idle_minutes"] > 60 for refresh in refreshes),
            "largest": sorted(refreshes, key=lambda item: -item["tokens_rewritten"])[:8],
        },
    }


def shell_purpose(command: str) -> str:
    stripped = PREFIX.sub("", command)
    return next(
        (name for name, pattern in SHELL_PURPOSES.items() if re.match(pattern, stripped)),
        "other",
    )


def redundant_calls(calls: list[ToolCall]) -> Counter[str]:
    counted: Counter[str] = Counter()
    already: dict[str, str] = {}
    for call in calls:
        target = file_target(call)
        if call.name in EDIT_TOOLS:
            already = {key: path for key, path in already.items() if path != target}
        elif call.name in READ_TOOLS:
            key = json.dumps({k: v for k, v in call.arguments.items() if k not in NARRATION}, sort_keys=True)
            if key in already:
                is_image = target.lower().endswith(IMAGE_SUFFIXES)
                counted["render_looked_at_again" if is_image else "same_text_read_again"] += 1
            already[key] = target
        elif call.name in SHELL_TOOLS:
            command = shell_command(call)
            if command in already:
                counted["identical_command_repeated"] += 1
            already[command] = ""
    return counted


def tool_waste() -> dict[str, Any]:
    purposes: defaultdict[str, Counter[str]] = defaultdict(Counter)
    offenders = []
    totals: Counter[str] = Counter()
    for session in discover_sessions():
        calls = session.tool_calls
        if not calls or belongs_to_this_analysis(session):
            continue
        for call in calls:
            if call.name in SHELL_TOOLS:
                purposes[shell_purpose(shell_command(call))].update(
                    calls=1, errors=call.is_error, result_chars=call.result_chars
                )
        repeats = redundant_calls(calls)
        totals.update(repeats)
        if not session.is_subagent:
            offenders.append(
                {
                    "session_uuid": session.uuid,
                    "source": session.source,
                    "project": Path(session.project_cwd).name,
                    "tool_calls": len(calls),
                    **repeats,
                    "redundant": sum(repeats.values()),
                    "redundant_share": round(sum(repeats.values()) / len(calls), 3),
                }
            )
    return {
        "totals": dict(totals),
        "shell_purposes": {
            name: dict(count) for name, count in sorted(purposes.items(), key=lambda kv: -kv[1]["calls"])
        },
        "worst_sessions": sorted(offenders, key=lambda row: -row["redundant"])[:15],
    }


def main() -> None:
    records = [
        record
        for record in json.loads(SESSIONS_TELEMETRY.read_text())
        if record["source"] == "claude_code" and not record["is_subagent"]
    ]
    report = {"context_costs": context_costs(records), "tool_waste": tool_waste()}
    write_json(TELEMETRY / "waste_audit.json", report)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
