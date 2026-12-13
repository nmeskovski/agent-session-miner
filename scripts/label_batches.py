from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from paths import REPORTS, ROOT

LABELS = ROOT / "data" / "labels"
FINDINGS_PER_FILE = 150
ROOT_CAUSES = {
    "unearned_done": "Agent or its checks said done, verified, passing or clean when it was not; checks weakened to pass; silent errors that surfaced later",
    "money_admin": "The person's own bank, bookkeeping, portfolio or bank-account administration is manual or cannot be trusted",
    "human_is_the_memory": "Context, decisions or project status must be re-explained, handed off or hand-synced; docs drift; parallel agent sessions coordinated by hand",
    "quota_and_context_burn": "Usage limits, context exhaustion, huge or repeated reads, wasteful polling, oversized agent fan-out",
    "facts_without_a_source": "Facts, numbers, citations or provenance conflict, are invented, or must be re-verified; includes CV facts and research claims",
    "walled_off_data": "Data the person needs or owns cannot be fetched because of logins, paywalls, licences, bot blocks, or missing exports",
    "open_loops_with_people": "Deadlines, promises, payments, scope, replies or hand-offs with other people are chased or relayed by the person",
    "cannot_defend_ai_work": "The person must understand, explain or be graded on AI output that is opaque, wrong, too terse or sounds like AI; study and exam prep",
    "autonomy_boundary": "Agent acted beyond or against what the person allowed, or was blocked by permissions so the person had to do it by hand; secrets exposed",
    "polish_loops": "Repeated render, layout, length or wording rounds on decks, CVs, PDFs, papers, emails or screens",
    "meeting_to_action": "Turning recorded meetings into accurate transcripts, decisions or tasks",
    "life_errands": "Travel, shopping, home internet, account recovery, moving and other personal errands",
    "toolchain_breakage": "Installs, environments, flaky machine, slow tests or tooling bugs not covered above",
    "domain_specific": "A problem internal to one project's subject matter or product with no broader root cause",
}


def finding_id(finding: dict[str, Any]) -> str:
    key = f"{finding['batch_id']}|{finding['session_uuid']}|{finding['title']}"
    return hashlib.sha1(key.encode()).hexdigest()[:8]


def load_findings() -> list[dict[str, Any]]:
    return json.loads((REPORTS / "03_all_verified_findings.json").read_text())


def labels_by_finding() -> dict[str, str]:
    merged: dict[str, str] = {}
    for path in sorted(LABELS.glob("labels_*.json")):
        merged.update(json.loads(path.read_text()))
    return merged


def write_label_inputs(findings: list[dict[str, Any]]) -> list[Path]:
    LABELS.mkdir(parents=True, exist_ok=True)
    taxonomy = "\n".join(f"{name}: {meaning}" for name, meaning in ROOT_CAUSES.items())
    paths = []
    for number, start in enumerate(range(0, len(findings), FINDINGS_PER_FILE), 1):
        rows = "\n".join(
            f"{finding_id(f)} | {f['project']} | {f['title']} | {f['what_happened'][:170]}"
            for f in findings[start : start + FINDINGS_PER_FILE]
        )
        path = LABELS / f"input_{number:02d}.txt"
        path.write_text(f"ROOT CAUSES\n{taxonomy}\n\nFINDINGS (id | project | title | detail)\n{rows}\n")
        paths.append(path)
    return paths


def label_errors(findings: list[dict[str, Any]]) -> list[str]:
    labels = labels_by_finding()
    expected = {finding_id(finding) for finding in findings}
    errors = [f"{len(expected - labels.keys())} findings unlabelled"] if expected - labels.keys() else []
    unknown = Counter(label for label in labels.values() if label not in ROOT_CAUSES)
    return errors + [f"unknown label {label}: {count}" for label, count in unknown.items()]


def main() -> None:
    findings = load_findings()
    if sys.argv[1:] == ["--check"]:
        print("\n".join(label_errors(findings)) or "all findings labelled")
        return
    for path in write_label_inputs(findings):
        print(path.name, path.stat().st_size)


if __name__ == "__main__":
    main()
