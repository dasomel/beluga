#!/usr/bin/env python3
"""Print a readable summary of Trivy JSON reports for the CI log (#31). Informational only.

Usage: trivy-json-summary.py REPORT.json [REPORT.json ...]

sast.yml writes JSON (retained as release evidence) instead of Trivy's table, so this prints one
line per misconfiguration or secret finding. It never decides pass/fail: the Trivy steps
(`exit-code: 1`), the HIGH ratchet and the release evidence check do. A missing or unreadable
report is printed as such and still exits 0, so the summary cannot hide the real failing step.
"""
import json
import sys


def summarize(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"{path}: not available ({exc.__class__.__name__}: {exc})"]
    if not isinstance(report, dict):
        return [f"{path}: not a Trivy JSON report"]
    lines, count = [], 0
    for result in report.get("Results") or []:
        if not isinstance(result, dict):
            continue
        target = result.get("Target", "?")
        for kind in ("Misconfigurations", "Secrets"):
            for finding in result.get(kind) or []:
                if not isinstance(finding, dict):
                    continue
                count += 1
                lines.append(f"  {finding.get('Severity', '?'):8} {finding.get('ID') or finding.get('RuleID', '?')}  "
                             f"{target}: {finding.get('Title', '')}")
    return [f"{path}: SchemaVersion={report.get('SchemaVersion')} findings={count}", *lines]


def main(argv: list[str]) -> int:
    for path in argv[1:]:
        print("\n".join(summarize(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
