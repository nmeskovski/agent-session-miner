from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any

from antigravity_logs import antigravity_sessions
from archive_sources import CLAUDE_HOME, archive
from batches import Batch, manifest_entry, pack, paginate, session_parts, user_text_by_session
from claude_logs import primary_sessions, subagent_sessions
from paths import (
    BATCHES,
    GROUNDING,
    LEASES,
    MANIFEST,
    RAW_FINDINGS,
    ROOT,
    SESSIONS_TELEMETRY,
    TELEMETRY,
    grounding_path,
    page_path,
)
from recovered_logs import prompt_history_sessions, t3_sessions
from session_trace import Session
from telemetry import compute_telemetry


def discover_sessions() -> Iterator[Session]:
    found: set[str] = set()
    for reader in (primary_sessions, antigravity_sessions):
        for session in reader():
            found.add(session.uuid)
            yield session
    for session in t3_sessions(found):
        found.add(session.uuid)
        yield session
    yield from prompt_history_sessions(found)
    yield from subagent_sessions()


def belongs_to_this_analysis(session: Session) -> bool:
    return session.project_cwd.startswith(str(ROOT))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


def claimed_batch_ids() -> set[str]:
    leased = {lease.read_text() for lease in LEASES.glob("*")}
    return leased | {path.stem.removeprefix("findings_") for path in RAW_FINDINGS.glob("findings_*.json")}


def keep_claimed_batches() -> list[dict[str, Any]]:
    claimed = claimed_batch_ids()
    for path in (*BATCHES.glob("batch_*"), *GROUNDING.glob("*.json")):
        batch_id = re.search(r"\d{3}", path.name)
        if batch_id and batch_id.group(0) not in claimed:
            path.unlink()
    if not claimed:
        return []
    return [entry for entry in json.loads(MANIFEST.read_text())["batches"] if entry["batch_id"] in claimed]


def fully_claimed_sessions(entries: list[dict[str, Any]]) -> set[tuple[str, str]]:
    claimed_parts: defaultdict[tuple[str, str, int], set[int]] = defaultdict(set)
    for part in (part for entry in entries for part in entry["parts"]):
        claimed_parts[part["source"], part["session_uuid"], part["of"]].add(part["part"])
    return {(source, uuid) for (source, uuid, total), parts in claimed_parts.items() if len(parts) == total}


def free_batch_ids(taken: set[str]) -> Iterator[str]:
    return (batch_id for number in count(1) if (batch_id := f"{number:03d}") not in taken)


def write_batch(batch_id: str, batch: Batch) -> dict[str, object]:
    for number, page in enumerate(paginate(batch), 1):
        page_path(batch_id, number).write_text(page, encoding="utf-8")
    write_json(grounding_path(batch_id), user_text_by_session(batch))
    return manifest_entry(batch_id, batch)


def refresh_telemetry() -> None:
    known = {(r["source"], r["session_uuid"]) for r in json.loads(SESSIONS_TELEMETRY.read_text())}
    sessions = [s for s in discover_sessions() if (str(s.source), s.uuid) in known]
    records = {(session.source, session.uuid): compute_telemetry(session) for session in sessions}
    write_json(SESSIONS_TELEMETRY, list(records.values()))
    print(f"telemetry refreshed for {len(records)} of {len(known)} recorded sessions")


def main() -> None:
    if sys.argv[1:] == ["--telemetry-only"]:
        refresh_telemetry()
        return
    for folder in (BATCHES, GROUNDING, LEASES, RAW_FINDINGS, TELEMETRY):
        folder.mkdir(parents=True, exist_ok=True)
    archive(CLAUDE_HOME)
    sessions = [session for session in discover_sessions() if not belongs_to_this_analysis(session)]
    records = {(session.source, session.uuid): compute_telemetry(session) for session in sessions}
    write_json(SESSIONS_TELEMETRY, list(records.values()))

    primary = [session for session in sessions if not session.is_subagent and session.events]
    primary.sort(key=lambda s: (Path(s.project_cwd).name, str(records[s.source, s.uuid]["start_ts"])))
    entries = keep_claimed_batches()
    finished = fully_claimed_sessions(entries)
    unscouted = [s for s in primary if (s.source, s.uuid) not in finished]
    pending = [part for s in unscouted for part in session_parts(s, records[s.source, s.uuid])]
    batch_ids = free_batch_ids({entry["batch_id"] for entry in entries})
    entries.extend(
        write_batch(batch_id, batch) for batch_id, batch in zip(batch_ids, pack(pending), strict=False)
    )
    entries.sort(key=lambda entry: entry["batch_id"])

    manifest = {
        "sessions_discovered": len(primary),
        "sessions_by_source": dict(Counter(str(session.source) for session in primary)),
        "sessions_packed": len({part["session_uuid"] for entry in entries for part in entry["parts"]}),
        "session_parts": sum(len(entry["parts"]) for entry in entries),
        "batch_count": len(entries),
        "estimated_tokens": sum(entry["estimated_tokens"] for entry in entries),
        "empty_sessions": [s.uuid for s in sessions if not s.is_subagent and not s.events],
        "subagent_sessions_telemetry_only": sum(session.is_subagent for session in sessions),
        "batches": entries,
    }
    write_json(MANIFEST, manifest)
    print(json.dumps({key: value for key, value in manifest.items() if key != "batches"}, indent=1))
    print(f"newly packed parts: {len(pending)}")


if __name__ == "__main__":
    main()
