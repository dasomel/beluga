#!/usr/bin/env python3
"""Fail-closed CI drift gate for platform asset inventory (Issue #42).

Enforces that committed platform asset inventory documentation
(`docs/platform-asset-inventory.md` and `docs/platform-asset-inventory-ko.md`)
matches the declared state statically generated from `helm template`
of both Helm charts (`beluga-platform` and `beluga-data`) with KUBECONFIG=/dev/null
and VERSIONS.md.
"""
from __future__ import annotations

import copy
import datetime
import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC_EN = REPO_ROOT / "docs" / "platform-asset-inventory.md"
DOC_KO = REPO_ROOT / "docs" / "platform-asset-inventory-ko.md"
CI_HELM_VERSION = "v4.3.3"


def helm_version_report(actual: str) -> str:
    return f"Helm: {actual} (CI pin: {CI_HELM_VERSION}; reproducibility check scoped to CI pin)"

# Load generator module dynamically to support execution from any directory
GENERATOR_PATH = REPO_ROOT / "scripts" / "generate_platform_asset_inventory.py"
spec = importlib.util.spec_from_file_location("generate_platform_asset_inventory", GENERATOR_PATH)
if spec is None or spec.loader is None:
    print(f"FAIL: could not load {GENERATOR_PATH}", file=sys.stderr)
    sys.exit(1)
gen = importlib.util.module_from_spec(spec)
sys.modules["generate_platform_asset_inventory"] = gen
spec.loader.exec_module(gen)


def lifecycle_self_test(inventory: dict) -> None:
    """Positive and negative fixtures for the lifecycle register (injectable `today`)."""
    today = datetime.date(2026, 12, 15)
    real = gen.load_lifecycle()
    components = {image["component"] for image in inventory["images"]}

    def errors_for(policy: dict, when: datetime.date = today, comps: set[str] = components) -> list[str]:
        return gen.validate_lifecycle(policy, comps, when)

    def expect(policy: dict, needle: str, when: datetime.date = today, comps: set[str] = components) -> None:
        errs = errors_for(policy, when, comps)
        if not any(needle in err for err in errs):
            raise AssertionError(f"expected a lifecycle error containing {needle!r}, got {errs}")

    # Positive: the committed register passes for the real inventory on the day it was written and today.
    assert not errors_for(real), errors_for(real)
    assert not errors_for(real, datetime.date(2027, 1, 1))
    assert all(image.get("lifecycle") for image in inventory["images"])

    # A duplicate mapping key must be rejected instead of letting the last one win.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        dup = Path(tmp) / "dup.yaml"
        dup.write_text('components:\n  - component: "X"\n    support_status: supported\n    support_status: eol\n', encoding="utf-8")
        try:
            gen.load_lifecycle(dup)
        except ValueError as exc:
            assert "duplicate key" in str(exc), exc
        else:
            raise AssertionError("duplicate YAML keys in the lifecycle register must be rejected")

    def fixture() -> dict:
        return copy.deepcopy(real)

    def entry(policy: dict, name: str) -> dict:
        return next(e for e in policy["components"] if e["component"] == name)

    # Negative: missing entry, stale entry, empty file, schema errors.
    missing = fixture()
    missing["components"] = [e for e in missing["components"] if e["component"] != "Grafana"]
    expect(missing, "inventoried component 'Grafana' has no lifecycle entry")
    stale = fixture()
    stale["components"].append({**entry(stale, "Grafana"), "component": "Removed Thing"})
    expect(stale, "stale entry 'Removed Thing'")
    expect({}, "missing or empty")
    bad_status = fixture()
    entry(bad_status, "Grafana")["support_status"] = "fine"
    expect(bad_status, "support_status must be one of")
    bad_date = fixture()
    entry(bad_date, "Grafana")["eol_date"] = "2027-13-40"
    expect(bad_date, "eol_date must be a quoted")
    unquoted = fixture()
    entry(unquoted, "Grafana")["eol_date"] = datetime.date(2027, 7, 20)
    expect(unquoted, "eol_date must be a quoted")
    no_source = fixture()
    entry(no_source, "Grafana")["eol_source"] = None
    expect(no_source, "has no eol_source")
    http_source = fixture()
    entry(http_source, "Grafana")["eol_source"] = "http://example.invalid/policy"
    expect(http_source, "eol_source must be an https URL")
    bad_owner = fixture()
    entry(bad_owner, "Grafana")["owner"] = "Someone"
    expect(bad_owner, "owner must be one of owner_roles")
    no_note = fixture()
    entry(no_note, "Grafana")["note"] = " "
    expect(no_note, "needs a non-empty note")
    extra_key = fixture()
    entry(extra_key, "Grafana")["since"] = "2026"
    expect(extra_key, "unknown key 'since'")
    duplicate = fixture()
    duplicate["components"].append(copy.deepcopy(entry(duplicate, "Grafana")))
    expect(duplicate, "duplicate entry")
    eol_no_date = fixture()
    entry(eol_no_date, "Grafana").update({"support_status": "eol", "eol_date": None})
    expect(eol_no_date, "is eol but has no eol_date")

    # Past EOL: fails without an exception, on the day after, and for a month-only date after the month ends.
    expect(real, "is past its EOL date 2027-07-20", datetime.date(2027, 7, 21))
    assert not errors_for(real, datetime.date(2027, 7, 20)) or all(
        "Grafana" not in err for err in errors_for(real, datetime.date(2027, 7, 20)))
    expect(real, "is past its EOL date 2030-10", datetime.date(2030, 11, 1))
    assert all("'Python'" not in err for err in errors_for(real, datetime.date(2030, 10, 31)))
    eol_marked = fixture()
    entry(eol_marked, "Grafana").update({"support_status": "eol", "eol_date": "2026-06-01"})
    expect(eol_marked, "component 'Grafana' is past its EOL date 2026-06-01 and has no unexpired exception")

    # Exceptions: a valid one clears the failure; expired, unknown-component and malformed ones fail.
    excepted = copy.deepcopy(eol_marked)
    excepted["exceptions"] = [{"component": "Grafana", "approver": "owner", "rationale": "migration tracked in #42",
                               "expires": "2027-01-31"}]
    assert not errors_for(excepted), errors_for(excepted)
    expired = copy.deepcopy(excepted)
    expired["exceptions"][0]["expires"] = "2026-12-14"
    expect(expired, "exception for 'Grafana' expired on 2026-12-14")
    expect(excepted, "expired on 2027-01-31", datetime.date(2027, 2, 1))
    unused_expired = fixture()
    unused_expired["exceptions"] = copy.deepcopy(expired["exceptions"])
    expect(unused_expired, "expired on 2026-12-14")
    no_such = copy.deepcopy(excepted)
    no_such["exceptions"][0]["component"] = "Nope"
    expect(no_such, "names 'Nope', which has no lifecycle entry")
    bad_exc = copy.deepcopy(excepted)
    del bad_exc["exceptions"][0]["approver"]
    expect(bad_exc, "needs non-empty approver")
    extra_exc = copy.deepcopy(excepted)
    extra_exc["exceptions"][0]["ticket"] = "x"
    expect(extra_exc, "unknown key 'ticket'")
    not_list = fixture()
    not_list["exceptions"] = None
    expect(not_list, "exceptions must be a list")


def self_test() -> None:
    """Validate drift detection fail-closed behavior against synthetic fixtures."""
    inventory = gen.build_inventory()
    content_en = gen.render_markdown_en(inventory)
    content_ko = gen.render_markdown_ko(inventory)
    conditional = {item["id"] for item in inventory["workloads"] if "default" not in item["profiles"]}
    assert "Job/governance/openmetadata-migration" in conditional
    assert "Deployment/analytics/trino-worker" in conditional
    assert "openmetadata-db-init" not in content_en + content_ko
    assert {"KafkaUser/streaming/beluga-admin", "KafkaUser/streaming/beluga-analyst",
            "KafkaUser/streaming/beluga-engineer"} <= {item["id"] for item in inventory["customResources"]}
    # D-KTLS-1 (#6): the SCRAM-over-TLS listener "tls" is present in every profile, including OAuth.
    # D-KTLS-5c: no profile renders the plaintext "plain" listener any more (only the insecure dev profile does).
    for profile, listener_names, authorization in (
        ("oauth", {"oauth", "tls"}, "simple"),
        ("acl", {"tls"}, "simple"),
        ("default", {"tls"}, None),
        ("all-enabled", {"oauth", "tls"}, "simple"),
    ):
        rendered = gen.render_chart("beluga-data", gen.PROFILES[profile])
        kafka = next(doc for doc in rendered if doc["kind"] == "Kafka")
        assert {listener["name"] for listener in kafka["spec"]["kafka"]["listeners"]} == listener_names
        assert kafka["spec"]["kafka"].get("authorization", {}).get("type") == authorization
    # #361: Flink runs on the Beluga image pinned in VERSIONS.md; it must map to that row, never "Unmapped",
    # and the upstream tag-only flink image must no longer be rendered.
    flink = [item for item in inventory["images"] if item["image"].startswith("ghcr.io/dasomel/beluga-flink:")]
    assert flink and all(item["version"] not in ("", "Unmapped") for item in flink)
    assert not any(item["image"].startswith("flink:") for item in inventory["images"])
    assert "EOL not assessed" not in content_en + content_ko and "EOL 미평가" not in content_ko
    assert "Support Status" in content_en and "지원 상태" in content_ko and "Lifecycle Register" in content_en
    assert "Unsupported/EOL assets are flagged. | **Complete**" not in content_en
    lifecycle_self_test(inventory)
    assert CI_HELM_VERSION in content_en and CI_HELM_VERSION in content_ko
    assert helm_version_report("v4-fixture").startswith("Helm: v4-fixture (CI pin: v4.3.3")
    assert "v4-fixture" not in content_en + content_ko

    cronjob = {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": {
        "initContainers": [{"image": "init:1"}], "containers": [{"image": "main:2"}]
    }}}}}}
    assert gen.extract_workload_images(cronjob) == ["init:1", "main:2"]
    unknown = {"apiVersion": "example.io/v1", "kind": "NewResource", "metadata": {"name": "fixture"}}
    assert gen.extract_custom_resources([unknown])[0]["operator"] == "Uncategorized (example.io)"
    versions = gen.parse_versions(gen.VERSIONS_PATH)
    assert "flink:1.20.0-scala_2.12-java17" not in versions
    assert "ghcr.io/dasomel/beluga-flink:sha-45a350ebcc99a5cd096f7bcd726792893fc01a66" in versions
    assert "apache/airflow:3.4.0-python3.14" in versions
    assert not gen.check_relative_links(content_en, gen.DOC_EN)
    assert not gen.check_relative_links(content_ko, gen.DOC_KO)
    assert gen.check_relative_links("[missing](../gitops/charts/no-such-template.yaml)", gen.DOC_EN)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        tmp_en = tmp_path / "test-en.md"
        tmp_ko = tmp_path / "test-ko.md"

        # Case 1: Matching files pass
        tmp_en.write_text(content_en, encoding="utf-8")
        tmp_ko.write_text(content_ko, encoding="utf-8")
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if errors:
            raise AssertionError(f"Expected clean match in self-test, got: {errors}")

        # Case 2: Missing English doc fails closed
        tmp_en.unlink()
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if not any("Missing English inventory doc" in err for err in errors):
            raise AssertionError("Expected missing English doc error, got None")
        tmp_en.write_text(content_en, encoding="utf-8")

        # Case 3: Missing Korean doc fails closed
        tmp_ko.unlink()
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if not any("Missing Korean inventory doc" in err for err in errors):
            raise AssertionError("Expected missing Korean doc error, got None")
        tmp_ko.write_text(content_ko, encoding="utf-8")

        # Case 4: Drift in English doc fails closed
        tampered_en = content_en + "\nchanged"
        tmp_en.write_text(tampered_en, encoding="utf-8")
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if not any("Drift detected in" in err for err in errors):
            raise AssertionError("Expected drift detection error in English doc, got None")
        tmp_en.write_text(content_en, encoding="utf-8")

        # Case 5: Drift in Korean doc fails closed
        tampered_ko = content_ko + "\n변경"
        tmp_ko.write_text(tampered_ko, encoding="utf-8")
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if not any("Drift detected in" in err for err in errors):
            raise AssertionError("Expected drift detection error in Korean doc, got None")
        tmp_ko.write_text(content_ko, encoding="utf-8")

        # Case 6: Empty file fails closed
        tmp_en.write_text("", encoding="utf-8")
        errors = gen.check_drift(tmp_en, tmp_ko, inventory)
        if not any("Drift detected in" in err for err in errors):
            raise AssertionError("Expected drift error for empty file, got None")

    print("Platform asset inventory self-test: profile, mapping, CR, CronJob, links, lifecycle register fixtures and 6 drift fixtures passed.", file=sys.stderr)


def main() -> int:
    helm_version = subprocess.run(["helm", "version", "--short"], capture_output=True, text=True, check=True).stdout.strip()
    print(helm_version_report(helm_version), file=sys.stderr)
    try:
        self_test()
    except AssertionError as exc:
        print(f"FAIL: platform asset inventory self-test failed: {exc}", file=sys.stderr)
        return 1

    inventory = gen.build_inventory()
    errors = gen.validate_lifecycle(gen.load_lifecycle(), {image["component"] for image in inventory["images"]})
    errors += gen.check_drift(DOC_EN, DOC_KO, inventory)
    if errors:
        print("=== Platform Asset Inventory Drift Gate Check FAIL ===", file=sys.stderr)
        for err in errors:
            print(err, file=sys.stderr)
        print("\nRun 'python3 scripts/generate_platform_asset_inventory.py --write' to regenerate documentation.", file=sys.stderr)
        return 1

    print("OK: platform asset inventory documentation matches declared Helm charts and VERSIONS.md (no drift) and lifecycle register is complete, current and not past EOL.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
