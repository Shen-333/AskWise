"""Fail CI if a JUnit report is empty, incomplete or contains skipped tests."""

import sys
from pathlib import Path
from xml.etree import ElementTree


def check(path: Path) -> None:
    report = ElementTree.parse(path)
    cases = report.findall(".//testcase")
    skipped = sum(case.find("skipped") is not None for case in cases)
    failed = sum(
        case.find("failure") is not None or case.find("error") is not None
        for case in cases
    )
    print(f"{path.name}: {len(cases)} tests, {skipped} skipped, {failed} failed")
    if not cases or skipped or failed:
        raise SystemExit("Expected a nonempty test run without skips or failures.")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
