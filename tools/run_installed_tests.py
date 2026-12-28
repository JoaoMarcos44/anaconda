"""Run the installed wheel's tests from outside the checkout in stable pytest batches."""
from pathlib import Path
import subprocess
import sys


def batches(tests, part: int, parts: int) -> list[tuple[Path, ...]]:
    """Distribute complete three-module batches across one-based partitions."""
    if type(part) is not int or type(parts) is not int or not 1 <= part <= parts:
        raise ValueError("Invalid test partition.")
    paths = sorted(tests)
    assigned = [tuple(paths[start:start + 3]) for start in range(3 * (part - 1), len(paths), 3 * parts)]
    if not assigned:
        raise ValueError("No test modules found for this partition.")
    return assigned


def run(checkout: Path, part: int, parts: int) -> None:
    tests = (checkout.resolve() / "tests").glob("test_*.py")
    assigned = batches(tests, part, parts)
    command = [sys.executable, "-m", "pytest", "-q", "--import-mode=importlib", "-p", "no:cacheprovider"]
    failed = []
    for index, batch in enumerate(assigned, 1):
        names = [path.name for path in batch]
        print(f"Partition {part}/{parts}, batch {index}/{len(assigned)}", *names, flush=True)
        if subprocess.run([*command, *batch]).returncode:
            failed.extend(names)
    if failed:
        raise SystemExit("Batches with failures: " + ", ".join(failed))
