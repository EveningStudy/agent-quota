from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    project_root = Path(__file__).resolve().parent.parent
    src_dir = str(project_root / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    from agent_quota.cli import main as cli_main

    return cli_main(["sync", "--quiet"])


if __name__ == "__main__":
    raise SystemExit(main())
