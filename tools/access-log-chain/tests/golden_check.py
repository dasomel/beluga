#!/usr/bin/env python3
"""Independent (stdlib-only) check of the access-log-chain golden vector.

Re-implements the canonical encoding from the README without the Rust code and
checks tests/fixtures/golden: every prev_hash/record_hash of chained.jsonl, the
encoded bytes of record 0 (record0.canonical.hex), that records.jsonl equals
chained.jsonl minus the hash fields, and every manifest.json field.

Usage: python3 -I tools/access-log-chain/tests/golden_check.py
"""

import hashlib
import json
import struct
import sys
from datetime import datetime
from pathlib import Path

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "golden"
DOMAIN = "beluga-access-log-chain/v1"
GENESIS = "0" * 64
ORDER = [
    "actor_id",
    "auth_method",
    "accessed_at",
    "client_addr",
    "target_system",
    "target_object",
    "subject_id",
    "task",
    "action",
    "outcome",
    "correlation_id",
]


def enc(value):
    if value is None:
        return b"\x00"
    raw = value.encode("utf-8")
    return b"\x01" + struct.pack(">I", len(raw)) + raw


def canonical(prev, record):
    return enc(DOMAIN) + enc(prev) + b"".join(enc(record.get(k)) for k in ORDER)


def instant(ts):
    # Golden timestamps have at most 6 fractional digits.
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def main():
    chained_bytes = (GOLDEN / "chained.jsonl").read_bytes()
    chained = [json.loads(line) for line in chained_bytes.decode("utf-8").splitlines()]
    unchained = [
        json.loads(line)
        for line in (GOLDEN / "records.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    manifest = json.loads((GOLDEN / "manifest.json").read_text(encoding="utf-8"))
    record0_hex = (GOLDEN / "record0.canonical.hex").read_text(encoding="utf-8").strip()

    prev = GENESIS
    for i, rec in enumerate(chained):
        data = canonical(prev, rec)
        if i == 0 and data.hex() != record0_hex:
            sys.exit("record 0 canonical bytes differ from record0.canonical.hex")
        digest = hashlib.sha256(data).hexdigest()
        if rec["prev_hash"] != prev or rec["record_hash"] != digest:
            sys.exit(f"record {i}: hash chain differs")
        stripped = {k: v for k, v in rec.items() if k not in ("prev_hash", "record_hash")}
        if stripped != unchained[i]:
            sys.exit(f"record {i}: records.jsonl and chained.jsonl differ")
        prev = digest
    if len(chained) != len(unchained):
        sys.exit("records.jsonl and chained.jsonl have different lengths")

    times = [r["accessed_at"] for r in chained]
    expected = {
        "format": "beluga-access-log-segment-manifest/v1",
        "start_prev_hash": GENESIS,
        "record_count": len(chained),
        "first_record_hash": chained[0]["record_hash"],
        "last_record_hash": prev,
        "min_accessed_at": min(times, key=instant),
        "max_accessed_at": max(times, key=instant),
        "sha256": hashlib.sha256(chained_bytes).hexdigest(),
    }
    if manifest != expected:
        sys.exit("manifest.json differs from the independent computation")
    print(f"golden vector ok: {len(chained)} records, last_record_hash {prev}")


if __name__ == "__main__":
    main()
