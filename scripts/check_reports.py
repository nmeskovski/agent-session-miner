from __future__ import annotations

import json
import re
import sys
from collections import defaultdict

from extract_and_pack import discover_sessions
from findings import normalise
from paths import REPORTS
from redaction import scrub

UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
QUOTE = re.compile(r"“([^”]+)”")


def words_by_session() -> dict[str, str]:
    words: defaultdict[str, list[str]] = defaultdict(list)
    for session in discover_sessions():
        if not session.is_subagent:
            words[session.uuid] += [scrub(turn.text) for turn in session.user_turns]
    for finding in json.loads((REPORTS / "03_all_verified_findings.json").read_text()):
        words[finding["session_uuid"]] += finding["trace_excerpts"]
    return {uuid: normalise("\n".join(texts)) for uuid, texts in words.items()}


def section_errors(section: str, words: dict[str, str]) -> list[str]:
    cited = set(UUID.findall(section))
    heard = "\n".join(words.get(uuid, "") for uuid in cited)
    return [f"unknown session {uuid}" for uuid in sorted(cited - words.keys())] + [
        f"quote not found in the sessions cited beside it: {quote}"
        for quote in QUOTE.findall(section)
        if normalise(quote) not in heard
    ]


def report_errors(text: str, words: dict[str, str]) -> list[str]:
    return [error for section in text.split("\n## ") for error in section_errors(section, words)]


def main() -> None:
    words = words_by_session()
    failed = False
    for path in sorted(REPORTS.glob("*.md")):
        text = path.read_text()
        errors = report_errors(text, words)
        failed = failed or bool(errors)
        print(
            f"{path.name}: {len(set(UUID.findall(text)))} sessions, {len(QUOTE.findall(text))} quotes, {len(errors)} errors"
        )
        print("\n".join(errors))
    sys.exit(failed)


if __name__ == "__main__":
    main()
