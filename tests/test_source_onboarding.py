#!/usr/bin/env python3
"""Good/missing/tampered fixtures exercise the preflight CLI, offline."""

import copy
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/check-source-onboarding.py"
FIXTURES = ROOT / "tests/fixtures/source-onboarding"
spec = importlib.util.spec_from_file_location("source_onboarding", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class SourceOnboardingTests(unittest.TestCase):
    def run_check(self, root):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root)],
            capture_output=True, text=True, check=False,
        )

    def prepare(self, root):
        for path in (checker.CONNECTOR, checker.SCHEMA, checker.REGISTRY):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / path).read_bytes())
        shutil.copytree(ROOT / "contracts/apis", root / "contracts/apis", dirs_exist_ok=True)
        target = root / checker.MANIFEST
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((FIXTURES / "good.json").read_bytes())

    def test_repository_and_good_fixture(self):
        result = self.run_check(ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare(root)
            result = self.run_check(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("static only", result.stdout)

    def test_api_contract_link_follows_the_shared_listing(self):
        link = {"contract": "contracts/apis/mock-rest/openapi.json", "operationId": "x", "version": "1.0.0"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare(root)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".gitignore").write_text("openapi.json\n")
            with self.assertRaisesRegex(ValueError, "apiContract.contract not found"):
                checker.check_api_contract(root, {"apiContract": link})
            (root / "contracts/apis/linked").symlink_to("mock-rest")
            with self.assertRaisesRegex(ValueError, "contracts/apis/linked: symlink not allowed"):
                checker.check_api_contract(root, {"apiContract": link})

    def test_bad_fixtures_fail_closed(self):
        cases = json.loads((FIXTURES / "bad-cases.json").read_text())
        good = json.loads((FIXTURES / "good.json").read_text())
        for case in cases:
            with self.subTest(case=case["name"]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                if "file" in case:
                    path = root / {"connector": checker.CONNECTOR, "schema": checker.SCHEMA,
                                   "registry": checker.REGISTRY}[case["file"]]
                    original = path.read_text()
                    self.assertEqual(original.count(case["old"]), 1, "stale tamper fixture")
                    path.write_text(original.replace(case["old"], case["new"]))
                else:
                    manifest = copy.deepcopy(good)
                    keys = case.get("delete", case.get("set"))
                    target = manifest
                    for key in keys[:-1]:
                        target = target[key]
                    if "delete" in case:
                        del target[keys[-1]]
                    else:
                        target[keys[-1]] = case["value"]
                    (root / checker.MANIFEST).write_text(json.dumps(manifest))
                result = self.run_check(root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(case["error"], result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def run_registry_mutation(self, mutate, manifest_mutate=None):
        """Mutate the registry (and optionally the manifest) structurally, then run the CLI."""
        import yaml
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare(root)
            registry = yaml.safe_load((root / checker.REGISTRY).read_text())
            mutate({entry["id"]: entry for entry in registry["tables"]}, registry)
            (root / checker.REGISTRY).write_text(yaml.safe_dump(registry))
            if manifest_mutate:
                manifest = json.loads((root / checker.MANIFEST).read_text())
                manifest_mutate(manifest)
                (root / checker.MANIFEST).write_text(json.dumps(manifest))
            return self.run_check(root)

    def assert_fails(self, result, message):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_registry_disagreements_fail(self):
        customers = "postgres.public.customers"

        def meta(key, value):
            return lambda tables, _: tables[customers]["metadata"].__setitem__(key, value)

        cases = [
            ("owner", meta("owner", "other-team"), "public.customers: owner mismatch"),
            ("steward", meta("steward", "other-team"), None),
            ("classification", meta("classification", "internal"),
             "public.customers: table classification mismatch"),
            ("retention", meta("retention", "P1D"), "public.customers: retention mismatch"),
            ("freshness", meta("freshness", "PT1H"), "public.customers: freshness mismatch"),
            ("column classification",
             lambda t, _: t[customers]["columns"]["email"].__setitem__("classification", "internal"),
             "public.customers.email: classification mismatch"),
            ("column only in manifest", lambda t, _: t[customers]["columns"].pop("email"),
             "public.customers: columns missing from registry: email"),
            ("column only in registry",
             lambda t, _: t[customers]["columns"].__setitem__("phone", {"classification": "pii"}),
             "public.customers: columns missing from manifest: phone"),
            ("missing entry",
             lambda t, r: r["tables"].remove(t[customers]),
             "public.customers: missing registry entry postgres.public.customers"),
            ("duplicate entry", lambda t, r: r["tables"].append(t[customers]),
             "duplicate registry table id"),
            ("wrong source", lambda t, _: t[customers].__setitem__("source", "other.sql"),
             "registry source/ddl_object mismatch"),
            ("wrong ddl_object", lambda t, _: t[customers].__setitem__("ddl_object", "orders"),
             "registry source/ddl_object mismatch"),
            ("missing metadata", lambda t, _: t[customers].pop("metadata"), "metadata must be an object"),
            ("missing columns", lambda t, _: t[customers].pop("columns"), "columns must be an object"),
            ("column not object", lambda t, _: t[customers]["columns"].__setitem__("email", "pii"),
             "public.customers.email: classification mismatch"),
            ("tables not list", lambda t, r: r.__setitem__("tables", {}), "registry tables must be a non-empty list"),
            ("entry not object", lambda t, r: r["tables"].append("x"), "registry table entry"),
            ("bad version", lambda t, r: r.__setitem__("version", 2), "registry version"),
        ]
        for name, mutate, message in cases:
            if message is None:
                continue  # steward needs a manifest declaration; covered separately
            with self.subTest(case=name):
                self.assert_fails(self.run_registry_mutation(mutate), message)

    def test_optional_manifest_steward_is_compared(self):
        def declare(manifest):
            manifest["steward"] = "data-platform"

        result = self.run_registry_mutation(lambda t, r: None, declare)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_fails(self.run_registry_mutation(
            lambda t, r: t["postgres.public.orders"]["metadata"].__setitem__("steward", "other-team"),
            declare), "public.orders: steward mismatch")

    def test_manifest_side_downgrade_fails(self):
        def downgrade(manifest):
            manifest["tables"]["public.customers"]["columns"]["email"] = "internal"

        self.assert_fails(self.run_registry_mutation(lambda t, r: None, downgrade),
                          "public.customers.email: classification mismatch: expected 'pii'")

    def test_table_override_must_be_declared_and_match(self):
        def drop(manifest):
            del manifest["tables"]["public.cdc_heartbeat"]["retention"]

        self.assert_fails(self.run_registry_mutation(lambda t, r: None, drop),
                          "public.cdc_heartbeat: retention mismatch: expected 'P1D'")
        for value in ("P2D", "", None, "forever"):
            def change(manifest, value=value):
                manifest["tables"]["public.cdc_heartbeat"]["retention"] = value

            message = ("retention mismatch: expected 'P1D'" if value == "P2D"
                       else "retention must be a positive duration")
            with self.subTest(value=value):
                self.assert_fails(self.run_registry_mutation(lambda t, r: None, change),
                                  f"public.cdc_heartbeat: {message}")

    def test_invalid_override_fails_even_when_registry_agrees(self):
        # Parity alone would accept a value both sides share.
        for key in checker.TARGETS:
            def registry(tables, _, key=key):
                tables["postgres.public.cdc_heartbeat"]["metadata"][key] = "forever"

            def manifest(data, key=key):
                data["tables"]["public.cdc_heartbeat"][key] = "forever"

            with self.subTest(key=key):
                self.assert_fails(self.run_registry_mutation(registry, manifest),
                                  f"public.cdc_heartbeat: {key} must be a positive duration")

    def test_undeclared_registry_table_of_this_source_fails(self):
        def add(source):
            def mutate(tables, registry):
                entry = copy.deepcopy(tables["postgres.public.orders"])
                entry.update(id="postgres.public.refunds", ddl_object="refunds", source=source)
                registry["tables"].append(entry)

            return mutate

        self.assert_fails(
            self.run_registry_mutation(add(checker.SCHEMA.as_posix())),
            "public.refunds: registry table postgres.public.refunds")
        # A table from another DDL file belongs to another source, not to this manifest.
        result = self.run_registry_mutation(add("other-source.sql"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_duplicate_registry_yaml_key_fails(self):
        # Otherwise valid: without the rule YAML keeps the last value and preflight passes.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare(root)
            path = root / checker.REGISTRY
            original = path.read_text()
            self.assertEqual(original.count("\nversion: 1\n"), 1, "stale tamper fixture")
            path.write_text(original.replace("\nversion: 1\n", "\nversion: 1\nversion: 1\n"))
            self.assert_fails(self.run_check(root), "duplicate YAML key: version")

    def test_registry_version_must_be_an_integer(self):
        for value in (True, 1.0, "1"):
            with self.subTest(value=value):
                self.assert_fails(
                    self.run_registry_mutation(lambda t, r: r.__setitem__("version", value)),
                    f"registry version: expected 1, actual {value!r}")

    def test_unreadable_registry_fails_closed(self):
        for content in ("{", "[]", "", "version: 1\ntables: []\n",
                        "? [a]\n: b\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / checker.REGISTRY).write_text(content)
                self.assert_fails(self.run_check(root), "FAIL source onboarding:")

    def test_api_contract_link_good_cases(self):
        good = json.loads((FIXTURES / "good.json").read_text())
        links = [
            {"contract": "contracts/apis/mock-rest/openapi.json", "operationId": "listRecords", "version": "1.0.0"},
            {"contract": "contracts/apis/mock-legacy/contract.json",
             "operationId": "fetchLegacyRecords", "version": "1.0.0"},
        ]
        for link in links:
            with self.subTest(link=link["contract"]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / checker.MANIFEST).write_text(json.dumps({**good, "apiContract": link}))
                result = self.run_check(root)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_api_contract_required_for_external_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare(root)
            with self.assertRaisesRegex(ValueError, "missing apiContract"):
                checker.check_api_contract(root, {"sourceClass": "external-api"})
            checker.check_api_contract(root, {"sourceClass": "relational-cdc"})

    def test_repository_cdc_manifest_has_no_api_contract(self):
        # shop CDC is a relational source with no API contract; the field stays absent.
        manifest = json.loads((ROOT / checker.MANIFEST).read_text())
        self.assertNotIn("apiContract", manifest)

    def test_missing_files(self):
        for path in (checker.MANIFEST, checker.CONNECTOR, checker.SCHEMA, checker.REGISTRY):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / path).unlink()
                result = self.run_check(root)
                self.assertEqual(result.returncode, 1)
                self.assertIn("FAIL source onboarding:", result.stderr)

    def test_invalid_json_and_duplicate_keys(self):
        for content in ("{", "[]", '{"owner":"one","owner":"two"}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / checker.MANIFEST).write_text(content)
                result = self.run_check(root)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
