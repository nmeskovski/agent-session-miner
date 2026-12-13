from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "data" / "claude_archive"
BATCHES = ROOT / "data" / "batches"
MANIFEST = BATCHES / "manifest.json"
GROUNDING = ROOT / "data" / "grounding"
LEASES = ROOT / "data" / "leases"
RAW_FINDINGS = ROOT / "data" / "raw_findings"
TELEMETRY = ROOT / "data" / "telemetry"
SESSIONS_TELEMETRY = TELEMETRY / "sessions_telemetry.json"
REPORTS = ROOT / "reports"


def page_path(batch_id: str, page: int) -> Path:
    return BATCHES / f"batch_{batch_id}_p{page}.txt"


def page_paths(batch_id: str) -> list[Path]:
    return sorted(BATCHES.glob(f"batch_{batch_id}_p*.txt"))


def findings_path(batch_id: str) -> Path:
    return RAW_FINDINGS / f"findings_{batch_id}.json"


def grounding_path(batch_id: str) -> Path:
    return GROUNDING / f"user_text_{batch_id}.json"
