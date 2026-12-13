from __future__ import annotations

import json
import os
import re
import sys
from contextlib import suppress
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from findings import manifest_batches, validation_errors
from paths import LEASES, findings_path, page_paths

MAX_REPORTED_ERRORS = 12


def block(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(2)


def leased_batch(agent_id: str, requested: str) -> str:
    lease = LEASES / agent_id
    if requested:
        claim = LEASES / f".{agent_id}-{os.getpid()}"
        claim.write_text(requested)
        with suppress(FileExistsError):
            os.link(claim, lease)
        claim.unlink()
    return lease.read_text() if lease.exists() else ""


def stop_if_accepted(batch_id: str) -> None:
    accepted = findings_path(batch_id)
    if accepted.exists() and not validation_errors(batch_id, accepted.read_text(encoding="utf-8")):
        block(
            f"Findings for batch {batch_id} are already accepted. Do not read or write again; send your final line."
        )


def check_read(path: Path, agent_id: str) -> None:
    match = re.fullmatch(r"batch_(\d{3})_p\d\.txt", path.name)
    if match is None or match.group(1) not in manifest_batches() or path not in page_paths(match.group(1)):
        block("Scouts may only Read the pages of their own batch.")
        return
    stop_if_accepted(match.group(1))
    leased = leased_batch(agent_id, match.group(1))
    if leased != match.group(1):
        block(f"This scout is assigned batch {leased}; reading a second batch would exceed the token budget.")


def check_write(path: Path, content: str, agent_id: str) -> None:
    leased = leased_batch(agent_id, "")
    if not leased:
        block("Read your batch before writing findings.")
    stop_if_accepted(leased)
    if path != findings_path(leased):
        block(f"Write only to {findings_path(leased)}")
    errors = validation_errors(leased, content)
    if errors:
        hidden = len(errors) - MAX_REPORTED_ERRORS
        suffix = f"\n...and {hidden} more" if hidden > 0 else ""
        block(
            "Findings rejected, fix and Write again:\n- " + "\n- ".join(errors[:MAX_REPORTED_ERRORS]) + suffix
        )


def main() -> None:
    event = json.load(sys.stdin)
    arguments = event["tool_input"]
    agent_id = str(event.get("agent_id") or event["session_id"])
    path = Path(arguments["file_path"]).resolve()
    if event["tool_name"] == "Read":
        check_read(path, agent_id)
    else:
        check_write(path, str(arguments.get("content", "")), agent_id)


if __name__ == "__main__":
    main()
