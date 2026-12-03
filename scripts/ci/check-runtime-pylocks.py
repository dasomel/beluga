#!/usr/bin/env python3
"""Check pod-start Python installs use complete pinned, hash-verified chart locks."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "gitops/charts/beluga-data"
TEMPLATES = CHART / "templates"
LOCKS = CHART / "files/pylock"
INSTALL = re.compile(r"\b(?:pip(?:[0-9.]*\s+)?install|uv\s+pip\s+install)\b")
LOCK_REF = re.compile(r"/pylock/([A-Za-z0-9_.-]+\.txt)")


def fail(message):
    print(f"runtime pylock check: {message}", file=sys.stderr)
    return 1


def logical_lines(text):
    parts = []
    start = 0
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if not parts:
            start = number
        if line.rstrip().endswith("\\"):
            parts.append(line.rstrip()[:-1])
            continue
        parts.append(line)
        yield start, " ".join(part.strip() for part in parts)
        parts = []
    if parts:
        yield start, " ".join(part.strip() for part in parts)


def main():
    seen = set()
    for template in sorted(TEMPLATES.glob("*.yaml")):
        text = template.read_text(encoding="utf-8")
        for number, line in logical_lines(text):
            if not INSTALL.search(line):
                continue
            if "--require-hashes" not in line:
                return fail(f"{template.relative_to(ROOT)}:{number}: install lacks --require-hashes")
            match = LOCK_REF.search(line)
            if not match:
                return fail(f"{template.relative_to(ROOT)}:{number}: install lacks /pylock/<file>.txt")
            lock = LOCKS / match.group(1)
            if not lock.is_file():
                return fail(f"{template.relative_to(ROOT)}:{number}: missing lock {lock.relative_to(ROOT)}")
            if f"key: {lock.name}" not in text:
                return fail(f"{template.relative_to(ROOT)}:{number}: ConfigMap does not expose {lock.name}")
            if 'name: pylock' not in text or 'mountPath: /pylock' not in text or 'readOnly: true' not in text:
                return fail(f"{template.relative_to(ROOT)}:{number}: /pylock must be mounted read-only")
            if 'name: runtime-pylocks' not in text:
                return fail(f"{template.relative_to(ROOT)}:{number}: runtime-pylocks ConfigMap is not mounted")
            if "checksum/pylock:" not in text:
                return fail(f"{template.relative_to(ROOT)}:{number}: lock changes must roll the pod template")
            seen.add(lock)

    if not seen:
        return fail("no pod-start Python installs found")
    for lock in sorted(LOCKS.glob("*.txt")):
        if lock not in seen:
            return fail(f"unreferenced lock: {lock.relative_to(ROOT)}")
        block = ""
        for number, line in enumerate(lock.read_text(encoding="utf-8").splitlines() + [""], 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                if block:
                    if not re.search(r"^\s*[A-Za-z0-9_.-]+==[^\s\\]+", block):
                        return fail(f"{lock.relative_to(ROOT)}:{number}: requirement is not exactly pinned")
                    if not re.search(r"--hash=sha256:[0-9a-f]{64}", block):
                        return fail(f"{lock.relative_to(ROOT)}:{number}: requirement has no SHA-256 hash")
                    block = ""
                continue
            block += " " + stripped.rstrip("\\")
        if block:
            return fail(f"{lock.relative_to(ROOT)}: unterminated requirement")
    print(f"runtime pylock check: PASS ({len(seen)} lock files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
