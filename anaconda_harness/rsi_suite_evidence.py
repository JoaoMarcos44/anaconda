"""Bounded, anonymous pytest collection and execution receipts for a single RSI check."""
from dataclasses import dataclass, field
from typing import BinaryIO


MAX_SUITE_CASES = 131_072
MAX_CASE_FILES = 32
_CASE_BYTES = 32
NO_COLLECTION = bytes([1]) * _CASE_BYTES
UNKNOWN_INPUT = bytes([2]) * _CASE_BYTES


def read_cases(stream: BinaryIO, count: int) -> tuple[bytes | None, ...] | None:
    """Preserve file order and distinguish no collection from uncomparable inputs."""
    if type(count) is not int or not 1 <= count <= MAX_CASE_FILES:
        return None
    size = count * _CASE_BYTES
    data = stream.read(size + 1)
    if len(data) != size:
        return None
    cases = []
    for offset in range(0, size, _CASE_BYTES):
        digest = data[offset:offset + _CASE_BYTES]
        if digest == bytes(_CASE_BYTES):
            return None
        cases.append(None if digest == NO_COLLECTION else b"" if digest == UNKNOWN_INPUT else digest)
    return tuple(cases)


@dataclass(frozen=True)
class SuiteEvidence:
    collected: frozenset[bytes] = field(repr=False)
    skipped: frozenset[bytes] = field(repr=False)

    def preserves(self, baseline: "SuiteEvidence") -> bool:
        """Allow additional calls and newly enabled tests, never a lost case or a new skip."""
        return baseline.collected <= self.collected and self.skipped <= baseline.skipped


def read_suite(stream: BinaryIO) -> SuiteEvidence | None:
    """Read an exact count followed by a skip flag and one SHA-256 per collected case."""
    header = stream.read(4)
    count = int.from_bytes(header, "big")
    if len(header) != 4 or count > MAX_SUITE_CASES:
        return None
    collected, skipped = set(), set()
    for _ in range(count):
        record = stream.read(33)
        if len(record) != 33 or record[0] not in (0, 1):
            return None
        digest = record[1:]
        if digest == bytes(32) or digest in collected:
            return None
        collected.add(digest)
        if record[0]:
            skipped.add(digest)
    if stream.read(1):
        return None
    return SuiteEvidence(frozenset(collected), frozenset(skipped))
