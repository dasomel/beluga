#!/usr/bin/env python3
"""Fail-closed regression tests for scripts/ci/check-security-exceptions.py (Issue #50 C18)."""
import contextlib
import copy
import io
import datetime
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("security_exceptions", ROOT / "scripts/ci/check-security-exceptions.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

TODAY = datetime.date(2026, 6, 1)
KAFKA = {"2027-03-31"}


def summary(trigger="t"):
    return {"trigger": trigger, "ko": {"control": "통제", "scope": "범위", "trigger": "트리거"}}


def base(eid, title, **extra):
    entry = {
        "id": eid, "title": title, "control": "Control", "scope": "scope", "owner": "dasomel",
        "owner_source": "src", "owner_confirmed": False, "rationale": "why", "mitigation": "how",
        "evidence": ["evidence.txt#L1-L2"], "summary": summary(),
    }
    entry.update(extra)
    return entry


def register():
    return {"schema_version": 1, "entries": [
        base("SE-001", "Not applicable", status="N/A", kind="na", review_trigger="mesh decision"),
        base("SE-002", "Pending one", status="interim", kind="exception", expiry=gate.PENDING,
             review_trigger="T-010 labeling"),
        base("SE-003", "Kafka listeners", status="accepted, gate-pinned", kind="exception",
             expires_on="2027-03-31", date_confirmed=False, gate_source=gate.KAFKA_GATE,
             summary=summary("review by 2027-03-31")),
        base("SE-004", "Closed one", status="closed", kind="closed", closed_on="2026-01-01"),
    ]}


def doc(entries, lang, drop_heading=None):
    body = gate.render_summary(entries, lang)
    parts = ["# Register", gate.START, body, gate.END, "## Entries"]
    for e in entries:
        if e["id"] == drop_heading:
            continue
        if lang == "ko":
            parts.append(f'<a id="{e["id"].lower()}"></a>')
            parts.append(f"### {e['id']} 제목")
        else:
            parts.append(f"### {e['id']} {e['title']}")
    return "\n\n".join(parts) + "\n"


class SecurityExceptionGateTests(unittest.TestCase):
    def build(self, data=None, en=None, ko=None, drop_ko_heading=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        data = register() if data is None else data
        (root / "policies").mkdir()
        (root / "docs").mkdir()
        (root / "scripts/ci").mkdir(parents=True)
        (root / "evidence.txt").write_text("a\nb\nc\n", encoding="utf-8")
        (root / gate.KAFKA_GATE).write_text("BASELINE = {}\n", encoding="utf-8")
        (root / gate.REGISTER).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        # Docs render from the fixture's entries; a mutation that breaks rendering gets the valid docs
        # (it must then fail on the register itself, before any doc check).
        entries = data["entries"]
        try:
            doc(entries, "en"), doc(entries, "ko")
        except (KeyError, TypeError, AttributeError):
            entries = register()["entries"]
        (root / gate.DOC).write_text(en if en is not None else doc(entries, "en"), encoding="utf-8")
        (root / gate.DOC_KO).write_text(ko if ko is not None else doc(entries, "ko", drop_ko_heading), encoding="utf-8")
        return root

    def run_check(self, root, today=TODAY, review_by=None):
        return gate.check(root, today=today, review_by=KAFKA if review_by is None else review_by)

    def rejects(self, root, text, **kwargs):
        with self.assertRaises(ValueError) as ctx:
            self.run_check(root, **kwargs)
        self.assertIn(text, str(ctx.exception))

    def mutate(self, index, **changes):
        data = register()
        entry = data["entries"][index]
        for key, value in changes.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        return data

    def test_valid_fixture_passes(self):
        self.assertEqual(len(self.run_check(self.build())), 4)

    def test_missing_common_field_fails_for_each_kind(self):
        for index in range(4):
            for field in sorted(gate.COMMON - {"id", "kind"}):
                with self.subTest(index=index, field=field):
                    self.rejects(self.build(self.mutate(index, **{field: None})), field)

    def test_na_requires_review_trigger(self):
        self.rejects(self.build(self.mutate(0, review_trigger=None)), "needs review_trigger")

    def test_exception_requires_expiry_or_marker(self):
        self.rejects(self.build(self.mutate(1, expiry=None)), "exactly one of expires_on or expiry")

    def test_exception_rejects_both_date_and_marker(self):
        self.rejects(self.build(self.mutate(2, expiry=gate.PENDING)), "exactly one of expires_on or expiry")

    def test_exception_rejects_other_marker_value(self):
        self.rejects(self.build(self.mutate(1, expiry="never")), "expiry must be")

    def test_pending_marker_accepted(self):
        entries = self.run_check(self.build())
        self.assertEqual(entries[1]["expiry"], gate.PENDING)

    def test_expires_on_requires_date_confirmed(self):
        self.rejects(self.build(self.mutate(2, date_confirmed=None)), "needs date_confirmed")

    def test_closed_requires_closed_on(self):
        self.rejects(self.build(self.mutate(3, closed_on=None)), "needs closed_on")

    def test_closed_requires_evidence(self):
        self.rejects(self.build(self.mutate(3, evidence=[])), "evidence must be a non-empty list")

    def test_closed_rejects_expiry_fields(self):
        self.rejects(self.build(self.mutate(3, expires_on="2027-01-01")), "kind-disallowed")

    def test_closed_on_in_future_fails(self):
        self.rejects(self.build(self.mutate(3, closed_on="2026-07-01")), "in the future")

    def test_expired_date_fails_even_when_unconfirmed(self):
        root = self.build()
        self.rejects(root, "has passed", today=datetime.date(2027, 4, 1))
        self.run_check(root, today=datetime.date(2027, 3, 31))

    def test_expired_na_date_fails(self):
        data = self.mutate(0, expires_on="2026-05-01", date_confirmed=True, summary=summary("by 2026-05-01"))
        self.rejects(self.build(data), "has passed")

    def test_malformed_date_fails(self):
        for value in ("2027-3-31", "2027-02-30", 20270331):
            with self.subTest(value=value):
                self.rejects(self.build(self.mutate(2, expires_on=value)), "expires_on")

    def test_yaml_native_date_fails(self):
        root = self.build()
        path = root / gate.REGISTER
        path.write_text(path.read_text(encoding="utf-8").replace("'2026-01-01'", "2026-01-01"), encoding="utf-8")
        self.rejects(root, "quoted YYYY-MM-DD")

    def test_summary_trigger_must_show_date(self):
        self.rejects(self.build(self.mutate(2, summary=summary("enforced"))), "must show expires_on")

    def test_malformed_and_duplicate_ids_fail(self):
        self.rejects(self.build(self.mutate(1, id="SE-2")), "malformed id")
        data = self.mutate(1, id="SE-001")
        self.rejects(self.build(data, en="", ko=""), "duplicate id")

    def test_out_of_order_ids_fail(self):
        data = register()
        data["entries"].reverse()
        self.rejects(self.build(data, en="", ko=""), "ascending id order")

    def test_unknown_field_and_status_fail(self):
        self.rejects(self.build(self.mutate(0, approved=True)), "unknown or kind-disallowed")
        self.rejects(self.build(self.mutate(0, status="waived")), "register vocabulary")

    def test_duplicate_yaml_key_fails(self):
        root = self.build()
        path = root / gate.REGISTER
        path.write_text(path.read_text(encoding="utf-8").replace("schema_version: 1", "schema_version: 1\nschema_version: 1"),
                        encoding="utf-8")
        self.rejects(root, "duplicate key")

    def test_missing_evidence_path_fails(self):
        self.rejects(self.build(self.mutate(0, evidence=["nope.txt"])), "does not exist or is unsafe")

    def test_unsafe_evidence_paths_fail(self):
        for ref in ("../evidence.txt", "/etc/passwd", "evidence.txt#L9", "evidence.txt#Lx"):
            with self.subTest(ref=ref):
                self.rejects(self.build(self.mutate(0, evidence=[ref])), "evidence")

    def test_symlink_evidence_fails(self):
        root = self.build(self.mutate(0, evidence=["link.txt"]))
        os.symlink(root / "evidence.txt", root / "link.txt")
        self.rejects(root, "does not exist or is unsafe")

    def test_stale_summary_fails(self):
        root = self.build()
        path = root / gate.DOC
        path.write_text(path.read_text(encoding="utf-8").replace("mesh decision", "other", 1)
                        .replace("| t |", "| stale |", 1), encoding="utf-8")
        self.rejects(root, "Summary table is stale")

    def test_missing_markers_fail(self):
        self.rejects(self.build(en="# no markers\n"), "needs exactly one")

    def test_missing_ko_heading_fails(self):
        self.rejects(self.build(drop_ko_heading="SE-002"), "missing heading ### SE-002")

    def test_en_heading_must_match_title(self):
        root = self.build()
        path = root / gate.DOC
        path.write_text(path.read_text(encoding="utf-8").replace("### SE-001 Not applicable", "### SE-001 Other"),
                        encoding="utf-8")
        self.rejects(root, "differs from title")

    def test_extra_heading_fails(self):
        root = self.build()
        path = root / gate.DOC_KO
        path.write_text(path.read_text(encoding="utf-8") + "\n### SE-099 extra\n", encoding="utf-8")
        self.rejects(root, "SE-099 has no entry")

    def test_kafka_drift_fails(self):
        self.rejects(self.build(), "differs from review_by", review_by={"2027-06-30"})

    def test_kafka_entry_required_while_baseline_open(self):
        self.rejects(self.build(self.mutate(2, gate_source="evidence.txt")), "exactly one open entry")

    def test_kafka_split_dates_fail(self):
        self.rejects(self.build(), "differing review_by", review_by={"2027-03-31", "2027-06-30"})

    def test_kafka_empty_baseline_requires_closing(self):
        self.rejects(self.build(), "close the Kafka listener entry", review_by=set())

    def test_write_regenerates_summary(self):
        root = self.build()
        for rel in (gate.DOC, gate.DOC_KO):
            path = root / rel
            text = path.read_text(encoding="utf-8")
            head, _body, tail = gate._split(text, rel)
            path.write_text(f"{head}{gate.START}\nold\n{gate.END}{tail}", encoding="utf-8")
        self.rejects(root, "Summary table is stale")
        with contextlib.redirect_stdout(io.StringIO()):
            gate.write(root, today=TODAY)
        self.run_check(root)

    # --- M1/M2: expiry markers, unbounded exceptions and owner gaps are surfaced, never hidden ---
    def unbounded(self, **extra):
        return self.mutate(1, expiry=gate.NONE_RECORDED, review_trigger=None, **extra)

    def test_none_recorded_marker_accepted_and_listed(self):
        root = self.build(self.unbounded())
        self.run_check(root)
        en = (root / gate.DOC).read_text(encoding="utf-8")
        ko = (root / gate.DOC_KO).read_text(encoding="utf-8")
        self.assertIn("Open exceptions with no time bound recorded: SE-002.", en)
        self.assertIn("1 with `expiry: none-recorded`", en)
        self.assertIn("시간 제한이 기록되지 않은 열린 예외: SE-002.", ko)

    def test_count_line_says_none_when_all_bounded(self):
        root = self.build()
        self.assertIn("no time bound recorded: none.", (root / gate.DOC).read_text(encoding="utf-8"))

    def test_none_recorded_with_review_trigger_fails(self):
        self.rejects(self.build(self.mutate(1, expiry=gate.NONE_RECORDED)), "contradicts a recorded review_trigger")

    def test_pending_marker_needs_review_trigger(self):
        self.rejects(self.build(self.mutate(1, review_trigger=None)), "needs the review_trigger")

    def test_unrecorded_owner_on_open_exception_needs_owner_gap(self):
        self.rejects(self.build(self.mutate(1, owner="unrecorded")), "needs owner_gap: true")

    def test_owner_gap_accepted_and_listed(self):
        root = self.build(self.mutate(1, owner="unrecorded", owner_gap=True))
        self.run_check(root)
        self.assertIn("no owner recorded (`owner_gap`): SE-002.", (root / gate.DOC).read_text(encoding="utf-8"))
        self.assertIn("소유자가 기록되지 않은 열린 예외(`owner_gap`): SE-002.",
                      (root / gate.DOC_KO).read_text(encoding="utf-8"))

    def test_owner_gap_misuse_fails(self):
        self.rejects(self.build(self.mutate(1, owner_gap=True)), "owner_gap may only be true")
        self.rejects(self.build(self.mutate(1, owner="unrecorded", owner_gap=False)), "owner_gap may only be true")
        self.rejects(self.build(self.mutate(0, owner="unrecorded", owner_gap=True)), "owner_gap may only be true")

    def test_unrecorded_owner_allowed_on_closed_entry(self):
        self.run_check(self.build(self.mutate(3, owner="unrecorded")))

    # --- L3: status and kind follow the register vocabulary ---
    def test_status_kind_mismatch_fails(self):
        cases = [(0, "interim"), (1, "N/A"), (1, "N/A, review triggered"), (1, "closed"), (3, "interim")]
        for index, status in cases:
            with self.subTest(index=index, status=status):
                self.rejects(self.build(self.mutate(index, status=status)), "requires kind")

    def test_every_status_maps_to_a_kind(self):
        self.assertEqual(set(gate.STATUS_KIND), gate.STATUSES)

    def test_gate_pinned_needs_gate_source(self):
        self.rejects(self.build(self.mutate(1, status="accepted, gate-pinned")), "needs gate_source")

    def test_pending_owner_confirmation_contradicts_confirmed_values(self):
        self.rejects(self.build(self.mutate(2, status="pending owner confirmation", date_confirmed=True)),
                     "contradicts owner_confirmed/date_confirmed")
        self.rejects(self.build(self.mutate(1, status="pending owner confirmation", owner_confirmed=True)),
                     "contradicts owner_confirmed/date_confirmed")
        self.run_check(self.build(self.mutate(2, status="pending owner confirmation")))

    # --- L4 ---
    def test_schema_version_must_be_int_not_bool(self):
        for value in (True, "1", 1.0, 2):
            with self.subTest(value=value):
                data = register()
                data["schema_version"] = value
                self.rejects(self.build(data), "schema_version must be 1")

    def test_slug_matches_github(self):
        self.assertEqual(gate.slug("SE-013 CI egress in release.yml"), "se-013-ci-egress-in-releaseyml")
        self.assertEqual(gate.slug("SE-003 Public/private Gateway separation"), "se-003-publicprivate-gateway-separation")

    def test_real_repository_passes(self):
        entries = gate.check(ROOT)
        self.assertEqual([e["id"] for e in entries], [f"SE-{n:03d}" for n in range(1, len(entries) + 1)])
        kafka = [e for e in entries if e.get("gate_source") == gate.KAFKA_GATE and e["kind"] != "closed"]
        self.assertEqual(kafka[0]["expires_on"], next(iter(gate.kafka_review_by(ROOT))))
        # The register records no owner or date confirmation; flipping one needs a reviewed owner decision.
        self.assertEqual([e["id"] for e in entries if e["owner_confirmed"]], ["SE-015"])
        self.assertFalse(any(e.get("date_confirmed") for e in entries))
        unbounded = [e["id"] for e in entries if e.get("expiry") == gate.NONE_RECORDED]
        self.assertEqual(unbounded, ["SE-009", "SE-015"])
        en = (ROOT / gate.DOC).read_text(encoding="utf-8")
        self.assertIn("Open exceptions with no time bound recorded: SE-009, SE-015.", en)

    def test_real_repository_copy_is_unmodified_by_check(self):
        data = gate.load(ROOT)
        before = copy.deepcopy(data)
        gate.check_register(ROOT, data, datetime.date.today())
        self.assertEqual(before, data)


if __name__ == "__main__":
    unittest.main()
