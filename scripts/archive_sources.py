from __future__ import annotations

import shutil
import sys
from pathlib import Path

from paths import ARCHIVE

CLAUDE_HOME = Path.home() / ".claude"
ARCHIVED_PATTERNS = ("projects/**/*.jsonl", "projects/**/*.meta.json", "history.jsonl", "paste-cache/*.txt")


def is_newer_or_missing(source: Path, copy: Path) -> bool:
    return not copy.exists() or source.stat().st_size > copy.stat().st_size


def archive(claude_home: Path) -> int:
    copied = 0
    for pattern in ARCHIVED_PATTERNS:
        for source in claude_home.glob(pattern):
            copy = ARCHIVE / source.relative_to(claude_home)
            if is_newer_or_missing(source, copy):
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, copy)
                copied += 1
    return copied


def main() -> None:
    homes = [CLAUDE_HOME, *map(Path, sys.argv[1:])]
    for home in homes:
        print(f"{home}: {archive(home)} files archived")


if __name__ == "__main__":
    main()
