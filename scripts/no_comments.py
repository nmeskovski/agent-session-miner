from __future__ import annotations

import sys
import tokenize
from pathlib import Path

ALLOWED_PREFIXES = ("#!", "# upstream-quirk:")


def python_files(targets: list[str]) -> list[Path]:
    return [
        path
        for target in map(Path, targets)
        for path in (target.rglob("*.py") if target.is_dir() else [target])
    ]


def comments(path: Path) -> list[str]:
    with path.open("rb") as handle:
        return [
            f"{path}:{token.start[0]}: {token.string}"
            for token in tokenize.tokenize(handle.readline)
            if token.type == tokenize.COMMENT and not token.string.startswith(ALLOWED_PREFIXES)
        ]


def main() -> None:
    found = [comment for path in python_files(sys.argv[1:]) for comment in comments(path)]
    if found:
        print("Comments are not allowed; express intent in names and types.", *found, sep="\n")
    sys.exit(bool(found))


if __name__ == "__main__":
    main()
