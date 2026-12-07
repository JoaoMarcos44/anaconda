"""Score labeled finding IDs without running a model or executing case code."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from anaconda_harness.local_tools import (  # noqa: E402
    benchmark,
    finding_ids as finding_ids,
    score as score,
    unique_object as unique_object,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Score finding IDs from a local JSON file, without running any model.",
        epilog=(
            'Format: {"cases": {"case-id": {"expected_findings": ["id"]}}, '
            '"groups": {"group-id": {"case-id": ["id"]}}}. '
            "Every group must provide every case; use [] for an evaluated case with no findings."
        ),
    )
    parser.add_argument("file", type=Path, help="JSON file with cases and group findings")
    args = parser.parse_args()
    try:
        report = benchmark(args.file)
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
