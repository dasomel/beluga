#!/usr/bin/env python3
"""Positive, missing and tampered ODCS fixtures; no cluster or dependencies."""

import copy
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts/ci/check-data-contracts.py"
GATE = runpy.run_path(str(CHECKER))
FIXTURES = ROOT / "tests/fixtures/data-contracts"
SQL = (ROOT / GATE["DDL"]).read_text(encoding="utf-8")


class DataContractsTest(unittest.TestCase):
    def setUp(self):
        self.good = GATE["load_contract"](FIXTURES / "good.json")

    def test_good_and_repository_contract(self):
        GATE["validate"](self.good, SQL)
        GATE["validate"](GATE["load_contract"](ROOT / GATE["CONTRACT"]), SQL)

    def test_bad_fixtures(self):
        for name, message in (("missing-id.json", "contract.id"),
                              ("tampered-type.json", "schema drift")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                GATE["validate"](GATE["load_contract"](FIXTURES / name), SQL)

    def test_required_fields(self):
        for key in ("apiVersion", "kind", "id", "version", "status", "schema", "team"):
            for value in (None, [], "", 42):
                bad = copy.deepcopy(self.good)
                bad[key] = value
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    GATE["validate"](bad, SQL)

    def test_contract_drift_and_duplicates(self):
        for change in ("remove", "add", "rename", "duplicate", "logical"):
            bad = copy.deepcopy(self.good)
            props = bad["schema"][0]["properties"]
            if change == "remove":
                props.pop()
            elif change in {"add", "duplicate"}:
                props.append(copy.deepcopy(props[0]))
                if change == "add":
                    props[-1]["name"] = "extra_column"
            elif change == "rename":
                props[0]["name"] = "renamed_user"
            else:
                props[0]["logicalType"] = "integer"
            with self.subTest(change=change), self.assertRaises(ValueError):
                GATE["validate"](bad, SQL)

    def test_ddl_changes(self):
        for old, new in (("event_count BIGINT", "event_count STRING"),
                         ("event_count BIGINT,", ""),
                         ("event_count BIGINT,", "event_count BIGINT, extra BIGINT,"),
                         ("event_count BIGINT", "event_count DECIMAL(10,2)"),
                         ("event_count BIGINT", "event_count BIGINT NOT NULL"),
                         ("lakekeeper.lake.events_enriched (", "lakekeeper.lake.other (")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                GATE["validate"](self.good, SQL.replace(old, new))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            GATE["validate"](self.good, SQL + SQL)
        GATE["validate"](self.good, SQL.replace("event_count BIGINT", "event_count /* type */ bigint"))

    def test_cli_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "contract.json"
            for content, message in ((None, "FAIL data contracts"),
                                     ("{", "FAIL data contracts"),
                                     ('{"id": "first", "id": "second"}', "duplicate JSON key"),
                                     (json.dumps([]), "expected object")):
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                result = subprocess.run([sys.executable, str(CHECKER), "--contract", str(path)],
                                        capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)
            result = subprocess.run([sys.executable, str(CHECKER), "--root", directory],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1, result.stderr)


REGISTRY_TEXT = (ROOT / GATE["REGISTRY"]).read_text(encoding="utf-8")


def bumped(contract, version, mutate=None):
    result = copy.deepcopy(contract)
    result["version"] = version
    if mutate:
        mutate(result["schema"][0]["properties"])
    return result


class RegistryAndLinkTest(unittest.TestCase):
    def setUp(self):
        self.good = GATE["load_contract"](FIXTURES / "good.json")

    def test_registry_equal_passes(self):
        GATE["check_registry"](self.good, REGISTRY_TEXT, "good")

    def test_registry_mismatches_name_the_reason(self):
        GATE["check_registry"](GATE["load_contract"](ROOT / GATE["CONTRACT"]), REGISTRY_TEXT, "repo")
        with self.assertRaisesRegex(ValueError, "owner mismatch"):
            GATE["check_registry"](GATE["load_contract"](FIXTURES / "registry-owner-mismatch.json"), REGISTRY_TEXT, "x")
        cases = {
            "classification mismatch for column user_id": lambda c: c["schema"][0]["properties"][0].update(classification="pii"),
            "retention mismatch": lambda c: c["slaProperties"][0].update(value=30),
            "retention mismatch: slaProperties needs exactly one": lambda c: c.update(slaProperties=[]),
            "registry link missing": lambda c: c.update(customProperties=[]),
            "no unique entry for iceberg.lake.nope": lambda c: c.update(customProperties=[
                {"property": "beluga.registry", "value": "policies/data-standards.yaml#iceberg.lake.nope"}]),
        }
        for message, mutate in cases.items():
            bad = copy.deepcopy(self.good)
            mutate(bad)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                GATE["check_registry"](bad, REGISTRY_TEXT, "x")

    def test_registry_table_classification_and_unit(self):
        bad = copy.deepcopy(self.good)
        for prop in bad["schema"][0]["properties"]:
            prop["classification"] = "pii"
        with self.assertRaisesRegex(ValueError, "classification mismatch"):
            GATE["check_registry"](bad, REGISTRY_TEXT, "x")
        with self.assertRaisesRegex(ValueError, "no defined conversion"):
            GATE["check_registry"](self.good, REGISTRY_TEXT.replace("retention: P90D", "retention: P1Y", 1), "x")

    def test_links(self):
        GATE["check_links"](self.good, ROOT, "good")
        ok = copy.deepcopy(self.good)
        ok["authoritativeDefinitions"] = [{"type": "implementation", "url": "contracts/apis/mock-rest/openapi.json"}]
        GATE["check_links"](ok, ROOT, "ok")
        with self.assertRaisesRegex(ValueError, "dangling authoritativeDefinitions link"):
            GATE["check_links"](GATE["load_contract"](FIXTURES / "dangling-link.json"), ROOT, "x")
        for url, message in (("https://example.com/x", "only repository paths"),
                             ("contracts/apis/../../README.md", "only repository paths"),
                             ("docs/x.md", "only repository paths")):
            bad = copy.deepcopy(self.good)
            bad["authoritativeDefinitions"] = [{"type": "implementation", "url": url}]
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, message):
                GATE["check_links"](bad, ROOT, "x")
        bad = copy.deepcopy(self.good)
        bad["authoritativeDefinitions"] = [{"url": "contracts/apis/mock-rest/openapi.json"}]
        with self.assertRaisesRegex(ValueError, "type"):
            GATE["check_links"](bad, ROOT, "x")

    def test_registry_reader_fails_closed(self):
        line = "      user_id: {description: Clickstream user identifier., classification: internal}"
        self.assertIn(line, REGISTRY_TEXT)
        probes = {
            "quoted": line.replace("classification: internal", "classification: 'pii'"),
            "comment": line + "  # note",
            "block": "      user_id:\n        classification: pii",
        }
        for name, replacement in probes.items():
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "unsupported column line"):
                GATE["check_registry"](self.good, REGISTRY_TEXT.replace(line, replacement, 1), "x")
        with self.subTest(name="deleted"), self.assertRaisesRegex(ValueError, "registry column set mismatch"):
            GATE["check_registry"](self.good, REGISTRY_TEXT.replace(line + "\n", "", 1), "x")
        extra = line.replace("user_id", "extra_col") + "\n"
        with self.subTest(name="extra"), self.assertRaisesRegex(ValueError, "registry column set mismatch"):
            GATE["check_registry"](self.good, REGISTRY_TEXT.replace(line + "\n", line + "\n" + extra, 1), "x")
        with self.subTest(name="duplicate"), self.assertRaisesRegex(ValueError, "duplicate column"):
            GATE["check_registry"](self.good, REGISTRY_TEXT.replace(line + "\n", line + "\n" + line + "\n", 1), "x")

    def test_retention_type_and_duplicate_owner(self):
        for value in (True, 90.0, "90"):
            bad = copy.deepcopy(self.good)
            bad["slaProperties"][0]["value"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "retention mismatch"):
                GATE["check_registry"](bad, REGISTRY_TEXT, "x")
        dup = copy.deepcopy(self.good)
        dup["team"]["members"].append(copy.deepcopy(dup["team"]["members"][0]))
        GATE["check_registry"](dup, REGISTRY_TEXT, "x")

    def test_link_fragment_and_symlink(self):
        bad = copy.deepcopy(self.good)
        bad["authoritativeDefinitions"] = [{"type": "implementation", "url": "contracts/apis/mock-rest/openapi.json#/paths"}]
        with self.assertRaisesRegex(ValueError, "fragments are not supported"):
            GATE["check_links"](bad, ROOT, "x")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "contracts/apis").mkdir(parents=True)
            (root / "outside.json").write_text("{}", encoding="utf-8")
            (root / "contracts/apis/link.json").symlink_to(root / "outside.json")
            bad["authoritativeDefinitions"] = [{"type": "implementation", "url": "contracts/apis/link.json"}]
            with self.assertRaisesRegex(ValueError, "resolves outside"):
                GATE["check_links"](bad, root, "x")


class CompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.base = GATE["load_contract"](FIXTURES / "good.json")  # version 1.0.0

    def add_column(self, props):
        extra = copy.deepcopy(props[0])
        extra["name"] = "extra_column"
        props.append(extra)

    def test_unchanged_and_description_only(self):
        self.assertEqual(GATE["check_compat"](self.base, self.base, "c"), "unchanged")
        self.assertEqual(GATE["check_compat"](self.base, bumped(self.base, "1.0.1"), "c"), "unchanged")

    def test_additive(self):
        self.assertEqual(GATE["check_compat"](self.base, bumped(self.base, "1.1.0", self.add_column), "c"), "additive")
        self.assertEqual(GATE["check_compat"](self.base, bumped(self.base, "2.0.0", self.add_column), "c"), "additive")
        for version in ("1.0.0", "1.0.1"):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "additive schema change requires a minor or major"):
                GATE["check_compat"](self.base, bumped(self.base, version, self.add_column), "c")

    def test_breaking(self):
        def removed(props):
            props.pop()

        def retyped(props):
            props[3]["physicalType"], props[3]["logicalType"] = "STRING", "string"

        def renamed(props):
            props[0]["name"] = "renamed_user"
        for mutate in (removed, retyped, renamed):
            self.assertEqual(GATE["check_compat"](self.base, bumped(self.base, "2.0.0", mutate), "c"), "breaking")
            for version in ("1.0.0", "1.1.0", "1.0.1"):
                with self.subTest(mutate=mutate.__name__, version=version), \
                        self.assertRaisesRegex(ValueError, "breaking schema change requires a major version bump"):
                    GATE["check_compat"](self.base, bumped(self.base, version, mutate), "c")

    def test_reasons_are_named(self):
        with self.assertRaisesRegex(ValueError, r"removed=\['total_duration_ms'\]"):
            GATE["check_compat"](self.base, bumped(self.base, "1.1.0", lambda p: p.pop()), "c")
        with self.assertRaisesRegex(ValueError, r"added=\['extra_column'\]"):
            GATE["check_compat"](self.base, bumped(self.base, "1.0.0", self.add_column), "c")

    def test_version_decrease(self):
        base = bumped(self.base, "2.0.0")
        with self.assertRaisesRegex(ValueError, "version decreased"):
            GATE["check_compat"](base, self.base, "c")


class BaseRefCliTest(unittest.TestCase):
    """Real CLI against a temp git repo; no network, no state in the real checkout."""

    def run_git(self, repo, *args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    def make_repo(self, directory, base_contract):
        repo = Path(directory)
        for rel in (GATE["DDL"], GATE["REGISTRY"], Path("contracts/apis/mock-rest/openapi.json")):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes((ROOT / rel).read_bytes())
        (repo / "contracts").mkdir(exist_ok=True)
        if base_contract is not None:
            (repo / GATE["CONTRACT"]).write_text(json.dumps(base_contract), encoding="utf-8")
        self.run_git(repo, "init", "-q", "-b", "main")
        self.run_git(repo, "add", "-A")
        self.run_git(repo, "commit", "-q", "-m", "base")
        return repo

    def run_checker(self, repo, *extra, ci=False):
        env = {k: v for k, v in os.environ.items() if k not in {"CI", "GITHUB_ACTIONS", "CONTRACT_BASE_REF"}}
        if ci:
            env["CI"] = "true"
        return subprocess.run([sys.executable, str(CHECKER), "--root", str(repo),
                               "--contract", str(repo / GATE["CONTRACT"]), *extra],
                              capture_output=True, text=True, check=False, env=env)

    def test_new_contract_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, None)
            (repo / GATE["CONTRACT"]).write_bytes((ROOT / GATE["CONTRACT"]).read_bytes())
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("new contract (absent on main)", result.stdout)

    def test_unchanged_and_bad_bump_through_git_base(self):
        good = GATE["load_contract"](ROOT / GATE["CONTRACT"])
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, good)
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("unchanged vs main", result.stdout)
            # Contract and DDL both lose a column but the version stays: breaking without major bump.
            ddl = repo / GATE["DDL"]
            ddl.write_text(ddl.read_text(encoding="utf-8").replace("total_duration_ms BIGINT", "").replace(
                "event_count BIGINT,", "event_count BIGINT"), encoding="utf-8")
            registry = repo / GATE["REGISTRY"]
            lines = registry.read_text(encoding="utf-8").splitlines(keepends=True)
            start = next(i for i, line in enumerate(lines) if "id: iceberg.lake.events_enriched" in line)
            drop = next(i for i in range(start, len(lines)) if lines[i].lstrip().startswith("total_duration_ms:"))
            del lines[drop]
            registry.write_text("".join(lines), encoding="utf-8")
            bad = copy.deepcopy(good)
            bad["schema"][0]["properties"].pop()
            (repo / GATE["CONTRACT"]).write_text(json.dumps(bad), encoding="utf-8")
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking schema change requires a major version bump", result.stderr)
            bad["version"] = "2.0.0"
            (repo / GATE["CONTRACT"]).write_text(json.dumps(bad), encoding="utf-8")
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("breaking vs main", result.stdout)

    def test_base_unavailable_skips_locally_and_fails_in_ci(self):
        good = GATE["load_contract"](ROOT / GATE["CONTRACT"])
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, good)
            local = self.run_checker(repo, "--base-ref", "does-not-exist")
            self.assertEqual(local.returncode, 0, local.stderr)
            self.assertIn("SKIPPED compatibility", local.stdout)
            ci = self.run_checker(repo, "--base-ref", "does-not-exist", ci=True)
            self.assertEqual(ci.returncode, 1)
            self.assertIn("unavailable in CI mode", ci.stderr)
        with tempfile.TemporaryDirectory() as directory:
            plain = Path(directory)  # not a git repository at all
            for rel in (GATE["DDL"], GATE["REGISTRY"], GATE["CONTRACT"]):
                (plain / rel).parent.mkdir(parents=True, exist_ok=True)
                (plain / rel).write_bytes((ROOT / rel).read_bytes())
            self.assertEqual(self.run_checker(plain).returncode, 0)
            self.assertEqual(self.run_checker(plain, ci=True).returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
