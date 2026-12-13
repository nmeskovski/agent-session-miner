from __future__ import annotations

from batches import PAGES_PER_BATCH
from paths import LEASES, ROOT, findings_path, page_path, page_paths
from read_audit import partially_read_batches

SUPERSEDED = ROOT / "data" / "superseded"


def repaginate(batch_id: str) -> None:
    pages = page_paths(batch_id)
    lines = "".join(page.read_text(encoding="utf-8") for page in pages).splitlines(keepends=True)
    size = sum(map(len, lines)) / PAGES_PER_BATCH
    rebuilt = [""] * PAGES_PER_BATCH
    written = 0
    for line in lines:
        rebuilt[min(int(written / size), PAGES_PER_BATCH - 1)] += line
        written += len(line)
    for number, text in enumerate(rebuilt, 1):
        page_path(batch_id, number).write_text(text or "(empty page)\n", encoding="utf-8")


def main() -> None:
    SUPERSEDED.mkdir(parents=True, exist_ok=True)
    for batch_id in partially_read_batches():
        findings_path(batch_id).rename(SUPERSEDED / findings_path(batch_id).name)
        for lease in LEASES.glob("*"):
            if lease.read_text() == batch_id:
                lease.unlink()
        repaginate(batch_id)
        print(batch_id)


if __name__ == "__main__":
    main()
