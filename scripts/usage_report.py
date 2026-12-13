from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from extract_and_pack import write_json
from paths import SESSIONS_TELEMETRY, TELEMETRY

T3_MODEL_RATES = Path.home() / ".t3" / "userdata" / "usage-model-rates.json"
RATE_FIELDS = {
    "input_tokens": "input_cost_per_token",
    "cache_read_tokens": "cache_read_input_token_cost",
    "cache_creation_tokens": "cache_creation_input_token_cost",
    "output_tokens": "output_cost_per_token",
}
EFFORT_SUFFIX = re.compile(r"-(?:low|medium|high)$")
TOP = 15


def context_tokens(usage: dict[str, int]) -> int:
    return usage["input_tokens"] + usage["cache_read_tokens"] + usage["cache_creation_tokens"]


def rates_for(model: str, rates: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    family = EFFORT_SUFFIX.sub("", model)
    candidates = (family, f"anthropic.{family}", f"gemini/{family}")
    return next((rates[name] for name in candidates if name in rates), None)


def base_rate_cost(model: str, usage: dict[str, int], rates: dict[str, dict[str, Any]]) -> dict[str, float]:
    rate = rates_for(model, rates)
    return {name: usage[name] * rate.get(price, 0) for name, price in RATE_FIELDS.items()} if rate else {}


def total_usage(records: list[dict[str, Any]]) -> Counter[str]:
    totals: Counter[str] = Counter()
    for record in records:
        for usage in record["api_usage_by_model"].values():
            totals.update({name: value for name, value in usage.items() if name != "peak_context_tokens"})
    return totals


def group_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    usage = total_usage(records)
    summed = (
        "user_turn_count",
        "total_tool_calls",
        "error_count",
        "estimated_total_tokens",
        "tool_result_tokens",
    )
    return {
        "sessions": len(records),
        **{name: sum(record[name] for record in records) for name in summed},
        "active_hours": round(sum(record["active_minutes"] for record in records) / 60, 1),
        "api_requests": usage["requests"],
        "context_tokens_processed": context_tokens(usage),
        "output_tokens": usage["output_tokens"],
        "share_of_requests_over_100k": round(usage["requests_over_100k"] / usage["requests"], 3)
        if usage["requests"]
        else None,
    }


def tool_sinks(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    tokens: Counter[str] = Counter()
    for record in records:
        calls.update(record["tool_calls_by_name"])
        errors.update(record["errors_by_tool"])
        tokens.update(record["tool_result_tokens_by_name"])
    return [
        {"tool": tool, "calls": calls[tool], "errors": errors[tool], "result_tokens": count}
        for tool, count in tokens.most_common(TOP)
    ]


def session_row(record: dict[str, Any]) -> dict[str, Any]:
    usage = total_usage([record])
    repeats = record["repeated_tool_sequences"]
    return {
        "session_uuid": record["session_uuid"],
        "source": record["source"],
        "parent_uuid": record["parent_uuid"],
        "project": Path(record["project_cwd"]).name,
        "title": record["title"],
        "user_turns": record["user_turn_count"],
        "tool_calls": record["total_tool_calls"],
        "errors": record["error_count"],
        "edit_calls": repeats["edit_calls"],
        "failed_commands_retried": repeats["failed_commands_retried_verbatim"],
        "longest_error_streak": repeats["longest_error_streak"],
        "context_tokens_processed": context_tokens(usage),
        "peak_context": max(
            (u["peak_context_tokens"] for u in record["api_usage_by_model"].values()), default=0
        ),
        "trace_tokens": record["estimated_total_tokens"],
        "tool_result_share": record["tool_result_token_share"],
    }


def top_rows(records: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return sorted(map(session_row, records), key=lambda row: row[key], reverse=True)[:TOP]


def usage_by_model(records: list[dict[str, Any]], rates: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    totals: defaultdict[tuple[str, bool], Counter[str]] = defaultdict(Counter)
    for record in records:
        for model, usage in record["api_usage_by_model"].items():
            totals[model, record["is_subagent"]].update(
                {name: value for name, value in usage.items() if name != "peak_context_tokens"}
            )
    rows = []
    for (model, is_subagent), usage in totals.items():
        cost = base_rate_cost(model, usage, rates)
        rows.append(
            {
                "model": model,
                "is_subagent": is_subagent,
                **usage,
                "api_equivalent_usd_at_base_rates": round(sum(cost.values()), 2) if cost else None,
                "usd_by_kind": {name: round(value, 2) for name, value in cost.items()},
            }
        )
    return sorted(rows, key=lambda row: row["cache_read_tokens"], reverse=True)


def abandonment(records: list[dict[str, Any]]) -> dict[str, Any]:
    totals: Counter[str] = Counter()
    by_project: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for record in records:
        signals = {name: int(value) for name, value in record["completion_signals"].items()}
        totals.update(signals)
        by_project[Path(record["project_cwd"]).name].update(
            {"sessions": 1, "pushback_turns": record["user_pushback_turns"], **signals}
        )
    ranked = sorted(by_project.items(), key=lambda item: item[1]["sessions"], reverse=True)[:TOP]
    return {"totals": dict(totals), "by_project": {name: dict(+counts) for name, counts in ranked}}


def main() -> None:
    records = json.loads(SESSIONS_TELEMETRY.read_text())
    rates = json.loads(T3_MODEL_RATES.read_text())["document"] if T3_MODEL_RATES.exists() else {}
    primary = [record for record in records if not record["is_subagent"]]
    groups: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    projects: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    months: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[f"{record['source']}{' (subagent)' if record['is_subagent'] else ''}"].append(record)
    for record in primary:
        projects[Path(record["project_cwd"]).name].append(record)
        months[str(record["start_ts"])[:7]].append(record)
    report = {
        "by_source": {name: group_summary(group) for name, group in sorted(groups.items())},
        "by_month": {name: group_summary(group) for name, group in sorted(months.items())},
        "by_project": {
            name: group_summary(group)
            for name, group in sorted(projects.items(), key=lambda item: len(item[1]), reverse=True)[:25]
        },
        "by_model": usage_by_model(records, rates),
        "tool_sinks": tool_sinks(records),
        "abandonment": abandonment(primary),
        "most_context_processed": top_rows(records, "context_tokens_processed"),
        "most_tool_calls": top_rows(records, "tool_calls"),
        "most_errors": top_rows(records, "errors"),
        "longest_error_streaks": top_rows(records, "longest_error_streak"),
    }
    write_json(TELEMETRY / "usage_report.json", report)


if __name__ == "__main__":
    main()
