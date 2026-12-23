#!/usr/bin/env python3
"""Positive, missing and tampered ODCS fixtures, the Flink DDL and dbt model-contract schema
sources, narrowing and the compatibility report; no cluster or dependencies."""

import copy
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts/ci/check-data-contracts.py"
GATE = runpy.run_path(str(CHECKER))
FIXTURES = ROOT / "tests/fixtures/data-contracts"
sys.path.insert(0, str(ROOT / "scripts/ci"))
import contract_tree as TREE  # noqa: E402
# Inputs that tests edit or assert values of: a frozen copy, so an approved change of a live contract or
# registry value cannot break the suite. The live files are checked by the gate run and by the *live* tests.
FROZEN = FIXTURES / "frozen"
CONTRACT = Path("contracts/lake.events_enriched.json")
DDL = Path("gitops/charts/beluga-data/files/flink-sql/events_sessionization.sql")
GOLD = Path("contracts/gold_shop.daily_revenue.json")
DBT_SCHEMA = Path("dbt/models/schema.yml")
GOLD_SQL = Path("dbt/models/gold/daily_revenue.sql")
SQL = (FROZEN / DDL).read_text(encoding="utf-8")
SCHEMA_YML = (FROZEN / DBT_SCHEMA).read_text(encoding="utf-8")


class DataContractsTest(unittest.TestCase):
    def setUp(self):
        self.good = GATE["load_contract"](FIXTURES / "good.json")

    def test_good_and_repository_contract(self):
        GATE["validate"](self.good, SQL)
        for live in (CONTRACT, GOLD):
            GATE["validate"](GATE["load_contract"](ROOT / live))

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


REGISTRY_TEXT = (FROZEN / GATE["REGISTRY"]).read_text(encoding="utf-8")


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
        live_registry = (ROOT / GATE["REGISTRY"]).read_text(encoding="utf-8")
        for live in (CONTRACT, GOLD):
            GATE["check_registry"](GATE["load_contract"](ROOT / live), live_registry, "repo")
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
        for rel in (DDL, GATE["REGISTRY"], Path("contracts/apis/mock-rest/openapi.json")):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes((FROZEN / rel).read_bytes())
        (repo / "contracts").mkdir(exist_ok=True)
        if base_contract is not None:
            (repo / CONTRACT).write_text(json.dumps(base_contract), encoding="utf-8")
        self.run_git(repo, "init", "-q", "-b", "main")
        self.run_git(repo, "add", "-A")
        self.run_git(repo, "commit", "-q", "-m", "base")
        return repo

    def run_checker(self, repo, *extra, ci=False):
        env = {k: v for k, v in os.environ.items() if k not in {"CI", "GITHUB_ACTIONS", "CONTRACT_BASE_REF"}}
        if ci:
            env["CI"] = "true"
        return subprocess.run([sys.executable, str(CHECKER), "--root", str(repo),
                               "--contract", str(repo / CONTRACT), *extra],
                              capture_output=True, text=True, check=False, env=env)

    def test_new_contract_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, None)
            (repo / CONTRACT).write_bytes((FROZEN / CONTRACT).read_bytes())
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("new contract (id absent on main)", result.stdout)

    def test_unchanged_and_bad_bump_through_git_base(self):
        good = GATE["load_contract"](FROZEN / CONTRACT)
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, good)
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("unchanged vs main", result.stdout)
            # Contract and DDL both lose a column but the version stays: breaking without major bump.
            ddl = repo / DDL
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
            (repo / CONTRACT).write_text(json.dumps(bad), encoding="utf-8")
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking schema change requires a major version bump", result.stderr)
            bad["version"] = "2.0.0"
            (repo / CONTRACT).write_text(json.dumps(bad), encoding="utf-8")
            result = self.run_checker(repo, "--base-ref", "main", ci=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("breaking vs main", result.stdout)

    def test_base_unavailable_skips_locally_and_fails_in_ci(self):
        good = GATE["load_contract"](FROZEN / CONTRACT)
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
            for rel in (DDL, GATE["REGISTRY"], CONTRACT):
                (plain / rel).parent.mkdir(parents=True, exist_ok=True)
                (plain / rel).write_bytes((FROZEN / rel).read_bytes())
            self.assertEqual(self.run_checker(plain).returncode, 0)
            self.assertEqual(self.run_checker(plain, ci=True).returncode, 1)


class PolicyBreakingTest(unittest.TestCase):
    """Base and head commits in a throwaway repo; head changes contract, registry and DDL together."""

    BASE = {"user_id": "pii", "window_start": "internal"}
    TABLE = "  - id: iceberg.lake.events_enriched"
    run_git = BaseRefCliTest.run_git
    make_repo = BaseRefCliTest.make_repo
    run_checker = BaseRefCliTest.run_checker

    def edit(self, repo, classes, days=90, version="1.0.0", rename=(), drop=(), change=None, registry=True):
        contract = copy.deepcopy(GATE["load_contract"](FROZEN / CONTRACT))
        contract["version"] = version
        contract["slaProperties"][0]["value"] = days
        props = contract["schema"][0]["properties"]
        for prop in props:
            prop["classification"] = classes.get(prop["name"], "internal")
            if prop["name"] in dict(rename):
                prop["name"], prop["classification"] = dict(rename)[prop["name"]], "internal"
        props[:] = [p for p in props if p["name"] not in drop]
        if change:
            change(contract)
        (repo / CONTRACT).write_text(json.dumps(contract), encoding="utf-8")
        ddl = (FROZEN / DDL).read_text(encoding="utf-8")
        text = (FROZEN / GATE["REGISTRY"]).read_text(encoding="utf-8")
        head, block = text.split(self.TABLE)
        block, tail = block.split("\n  # D-PII-3", 1)
        table = "pii" if any(p.get("classification") == "pii" for p in props) else "internal"
        block = block.replace("      classification: internal\n", f"      classification: {table}\n")
        block = block.replace("retention: P90D", f"retention: P{days}D")
        for name, value in classes.items():
            block = re.sub(rf"(      {name}: \{{.*classification: )internal", rf"\g<1>{value}", block)
        for old, new in rename:
            block = re.sub(rf"      {old}: \{{(.*classification: )\w+", rf"      {new}: {{\g<1>internal", block)
            ddl = re.sub(rf"\b{old}\b", new, ddl)
        for name in drop:
            block = re.sub(rf"\n      {name}: \{{.*", "", block)
            ddl = re.sub(rf"\n\s*{name} [A-Z]+(\(3\))?,", "", ddl)
        (repo / DDL).write_text(ddl, encoding="utf-8")
        if registry:
            (repo / GATE["REGISTRY"]).write_text(head + self.TABLE + block + "\n  # D-PII-3" + tail,
                                                 encoding="utf-8")

    def check(self, base=None, **head):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, GATE["load_contract"](FROZEN / CONTRACT))
            self.edit(repo, **{"classes": self.BASE, **(base or {})})
            self.run_git(repo, "commit", "-q", "--allow-empty", "-am", "classified base")
            self.edit(repo, **{"classes": self.BASE, **head})
            self.run_git(repo, "commit", "-q", "--allow-empty", "-am", "head")
            return self.run_checker(repo, "--base-ref", "HEAD~1", ci=True)

    def assert_rejected(self, result, *messages):
        self.assertEqual(result.returncode, 1, result.stdout)
        for message in messages:
            self.assertIn(message, result.stderr)

    def assert_passes(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unchanged_and_tightening_pass(self):
        self.assert_passes(self.check())
        self.assert_passes(self.check(classes={"user_id": "pii", "window_start": "pii"}, days=365))
        self.assert_passes(self.check(base={"classes": {}}))

    def test_downgrade_in_contract_only(self):
        self.assert_rejected(self.check(classes={}, registry=False), "classification")

    def test_downgrade_in_contract_and_registry(self):
        for version in ("1.0.0", "2.0.0"):
            with self.subTest(version=version):
                self.assert_rejected(self.check(classes={}, version=version),
                                     "policy-breaking", "column user_id classification lowered pii -> internal",
                                     "product classification lowered", "owner")

    def test_classification_removed(self):
        def remove(contract):
            del contract["schema"][0]["properties"][0]["classification"]
        self.assert_rejected(self.check(change=remove), "classification")

    def test_retention_shortened_and_removed(self):
        self.assert_rejected(self.check(days=30, version="2.0.0"), "policy-breaking", "retention shortened 90d -> 30d")
        self.assert_rejected(self.check(change=lambda c: c.pop("slaProperties")), "retention")

    def test_non_comparable_retention(self):
        def years(contract):
            contract["slaProperties"][0].update(value=1, unit="y")

        def scoped(contract):
            contract["slaProperties"][0]["element"] = "events_enriched.event_count"
        self.assert_rejected(self.check(base={"change": years}, days=365), "policy-breaking", "not comparable")
        self.assert_rejected(self.check(change=scoped), "policy-breaking", "not comparable")

    def test_rename_cannot_launder_a_downgrade(self):
        for base in (self.BASE, {"user_id": "pii", "window_start": "pii"}):
            with self.subTest(base=base):
                result = self.check(base={"classes": base}, classes=base, version="2.0.0",
                                    rename=(("user_id", "visitor_id"),))
                self.assert_rejected(result, "policy-breaking", "user_id", "visitor_id")

    def test_removing_a_pii_column(self):
        both = {"user_id": "pii", "window_start": "pii"}
        self.assert_passes(self.check(base={"classes": both}, classes=both, drop=("user_id",), version="2.0.0"))
        self.assert_rejected(self.check(drop=("user_id",), version="2.0.0"),
                             "policy-breaking", "product classification lowered")

    def test_id_change_and_file_rename(self):
        def new_id(contract):
            contract["id"] = "00000000-0000-0000-0000-000000000000"
        self.assert_rejected(self.check(classes={}, change=new_id), "policy-breaking", "lowered", "deletion")
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, GATE["load_contract"](FROZEN / CONTRACT))
            self.edit(repo, self.BASE)
            self.run_git(repo, "commit", "-q", "-am", "classified base")
            self.edit(repo, {}, change=new_id)
            (repo / CONTRACT).rename(repo / "contracts/recreated.json")
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "-m", "head")
            env = {k: v for k, v in os.environ.items() if k != "CONTRACT_BASE_REF"}
            result = subprocess.run([sys.executable, str(CHECKER), "--root", str(repo), "--base-ref", "HEAD~1"],
                                    capture_output=True, text=True, check=False, env=env)
            self.assert_rejected(result, "policy-breaking", "lowered")
            report = json.loads((repo / GATE["REPORT"]).read_text(encoding="utf-8"))
            self.assertTrue(any(e.get("policyBreaking") and e["result"] == "fail" for e in report["contracts"]))

    def test_missing_classification_and_retention_are_named(self):
        base = GATE["load_contract"](FROZEN / CONTRACT)
        head = copy.deepcopy(base)
        del head["schema"][0]["properties"][0]["classification"]
        del head["slaProperties"]
        reasons = "; ".join(GATE["policy_breaking"](base, head))
        self.assertIn("column user_id classification removed", reasons)
        self.assertIn("retention removed", reasons)

    def check_base_at(self, name, head_name=None, **head):
        """Base holds the classified contract at `name`; head downgrades it, at `head_name` or in place."""
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, None)
            self.edit(repo, self.BASE)
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / CONTRACT).rename(repo / name)
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "-m", "classified base")
            self.edit(repo, **{"classes": {}, **head})
            (repo / name).unlink()
            (repo / (head_name or name)).parent.mkdir(parents=True, exist_ok=True)
            (repo / CONTRACT).rename(repo / (head_name or name))
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "-m", "head")
            return self.run_repository(repo)

    def run_repository(self, repo):
        env = {k: v for k, v in os.environ.items() if k != "CONTRACT_BASE_REF"}
        env["CI"] = "true"
        return subprocess.run([sys.executable, str(CHECKER), "--root", str(repo), "--base-ref", "HEAD~1"],
                              capture_output=True, text=True, check=False, env=env)

    def test_unusual_base_file_names_are_compared(self):
        for name in ("contracts/a b.json", "contracts/\uacc4\uc57d.json", 'contracts/q"uote.json',
                     "contracts/tab\there.json"):
            with self.subTest(name=name):
                self.assert_rejected(self.check_base_at(name), "policy-breaking", "lowered pii -> internal")

    def test_nested_base_contract_is_compared(self):
        result = self.check_base_at("contracts/sub dir/x.json", "contracts/x.json")
        self.assert_rejected(result, "policy-breaking", "contracts/sub dir/x.json", "lowered pii -> internal")

    def test_unread_head_json_fails(self):
        for name in ("contracts/sub/x.json", "contracts/intake/x.json", "contracts/X.JSON"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                repo = self.make_repo(directory, GATE["load_contract"](FROZEN / CONTRACT))
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text("{}", encoding="utf-8")
                self.run_git(repo, "add", "-A")
                self.run_git(repo, "commit", "-q", "-m", "head")
                self.assert_rejected(self.run_repository(repo), name, "not read by this gate")

    def test_unreadable_base_entries_are_named(self):
        for name, content, message in ((b"contracts/bad\xff.json", b"{}", "not valid UTF-8"),
                                       (b"contracts/latin.json", b"\xff", "contracts/latin.json"),
                                       (b"contracts/broken.json", b"{", "contracts/broken.json")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                repo = self.make_repo(directory, GATE["load_contract"](FROZEN / CONTRACT))
                blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=content,
                                      capture_output=True, check=True).stdout.strip()
                # Through the index only: macOS cannot create a non-UTF-8 file name.
                self.run_git(repo, "update-index", "--add", "--cacheinfo", b"100644," + blob + b"," + name)
                self.run_git(repo, "commit", "-q", "-m", "base with a bad entry")
                self.run_git(repo, "rm", "-q", "--cached", name)
                self.run_git(repo, "commit", "-q", "-m", "head")
                self.assert_rejected(self.run_repository(repo), message)

    def test_same_id_is_linked_without_a_shared_registry_target(self):
        base = GATE["load_contract"](FROZEN / CONTRACT)
        base["schema"][0]["properties"][0]["classification"] = "pii"
        head = copy.deepcopy(base)
        head["schema"][0]["properties"][0]["classification"] = "internal"
        head["customProperties"] = [{"property": "beluga.registry",
                                     "value": "policies/data-standards.yaml#iceberg.lake.other"}]
        errors = GATE["policy_violations"]("new.json", head, "main", [("old.json", base)])
        self.assertEqual(len(errors), 1)
        self.assertIn("lowered pii -> internal", errors[0])

    def test_non_day_retention_never_compares(self):
        base = GATE["load_contract"](FROZEN / CONTRACT)
        base["slaProperties"][0].update(value=1, unit="y")
        head = copy.deepcopy(base)
        head["slaProperties"][0]["value"] = 2
        reasons = "; ".join(GATE["policy_breaking"](base, head))
        self.assertIn("retention not comparable (only integer day values compare)", reasons)

    def test_retention_message_names_differing_properties(self):
        base = GATE["load_contract"](FROZEN / CONTRACT)
        head = copy.deepcopy(base)
        head["slaProperties"][0]["description"] = "kept for audit"
        reasons = "; ".join(GATE["policy_breaking"](base, head))
        self.assertIn("both are day values but other properties differ: ['description']", reasons)
        self.assertNotIn("only integer day values", reasons)

    def test_possible_rename_message_offers_a_split_only_when_it_would_pass(self):
        advice = "separate PRs"
        both = {"user_id": "pii", "window_start": "pii"}
        kept = self.check(base={"classes": both}, classes=both, version="2.0.0",
                          rename=(("user_id", "visitor_id"),))
        self.assert_rejected(kept, "possible rename", advice)
        last = self.check(version="2.0.0", rename=(("user_id", "visitor_id"),))
        self.assert_rejected(last, "possible rename", "product classification lowered")
        self.assertNotIn(advice, last.stderr)

    def test_report_marks_a_matched_policy_violation_as_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, None)
            self.edit(repo, self.BASE)
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "-m", "classified base")
            self.edit(repo, {})
            self.run_git(repo, "commit", "-q", "-am", "head")
            self.assert_rejected(self.run_repository(repo), "policy-breaking")
            report = json.loads((repo / GATE["REPORT"]).read_text(encoding="utf-8"))
            entry = next(e for e in report["contracts"] if e["path"] == CONTRACT.as_posix())
            self.assertEqual((entry["class"], entry["result"]), ("unchanged", "fail"))
            self.assertTrue(entry["policyBreaking"])


class ApprovalTest(unittest.TestCase):
    """A downgrade or shortened retention passes only with an approval record added in the same change."""

    BASE = PolicyBreakingTest.BASE
    TABLE = PolicyBreakingTest.TABLE
    run_git = BaseRefCliTest.run_git
    make_repo = BaseRefCliTest.make_repo
    edit = PolicyBreakingTest.edit
    run_repository = PolicyBreakingTest.run_repository
    assert_rejected = PolicyBreakingTest.assert_rejected
    assert_passes = PolicyBreakingTest.assert_passes
    ID = json.loads((FROZEN / CONTRACT).read_text(encoding="utf-8"))["id"]

    def record(self, field, old, new, column=None, **extra):
        record = {"contract": CONTRACT.as_posix(), "contractId": self.ID, "field": field, "from": old, "to": new,
                  "approver": "octo-cat", "reason": "user_id is now a random token", "date": "2026-01-05"}
        if column:
            record["column"] = column
        return {**record, **extra}

    def downgrade(self):
        """The two approvals that lowering the only pii column needs."""
        return [self.record("column-classification", "pii", "internal", "user_id"),
                self.record("table-classification", "pii", "internal")]

    def write(self, repo, records):
        path = repo / GATE["APPROVALS"]
        path.parent.mkdir(parents=True, exist_ok=True)
        text = records if isinstance(records, str) else json.dumps(
            {"schema": GATE["APPROVALS_SCHEMA"], "approvals": records})
        path.write_text(text, encoding="utf-8")

    def run_case(self, records=(), base_records=None, base=None, after=None, report=False, **head):
        """records None deletes the file at head; base_records None means no file at the base."""
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory, GATE["load_contract"](FROZEN / CONTRACT))
            self.edit(repo, **{"classes": self.BASE, **(base or {})})
            if base_records is not None:
                self.write(repo, base_records)
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "--allow-empty", "-m", "base")
            self.edit(repo, **{"classes": self.BASE, **head})
            if records is None:
                (repo / GATE["APPROVALS"]).unlink()
            elif records != ():
                self.write(repo, records)
            if after:
                after(repo)
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "--allow-empty", "-m", "head")
            result = self.run_repository(repo)
            if report:
                return result, json.loads((repo / GATE["REPORT"]).read_text(encoding="utf-8"))
            return result

    def test_live_approvals_file_is_valid(self):
        self.assertTrue((ROOT / GATE["APPROVALS"]).is_file())
        GATE["head_approvals"](ROOT)  # raises on anything invalid; records may exist

    def test_approved_downgrade_passes_and_is_reported(self):
        result, report = self.run_case(self.downgrade(), classes={}, report=True)
        self.assert_passes(result)
        self.assertIn("policies/contract-approvals.json#/approvals/0", result.stdout)
        entry = next(e for e in report["contracts"] if e["path"] == CONTRACT.as_posix())
        self.assertEqual((entry["result"], entry["policyBreaking"]), ("pass", []))
        self.assertEqual([(a["approval"], a["approver"]) for a in entry["approvedPolicyChanges"]],
                         [(f"policies/contract-approvals.json#/approvals/{i}", "octo-cat") for i in (0, 1)])

    def test_approved_retention_passes(self):
        self.assert_passes(self.run_case([self.record("retention", 90, 30)], days=30))

    def test_approval_appended_after_history(self):
        old = [self.record("retention", 365, 90, date="2026-01-01")]
        self.assert_passes(self.run_case(old + [self.record("retention", 90, 30)], base_records=old, days=30))

    def test_every_weakening_needs_its_own_record(self):
        for kept, missing in ((0, "product classification lowered"), (1, "column user_id classification lowered")):
            with self.subTest(kept=kept):
                self.assert_rejected(self.run_case([self.downgrade()[kept]], classes={}), "policy-breaking", missing)
        self.assert_rejected(self.run_case(self.downgrade(), classes={}, days=30), "retention shortened 90d -> 30d")

    def test_wrong_value_column_or_contract(self):
        for name, wrong in (("value", {"to": 7}), ("old value", {"from": 365}),
                            ("path", {"contract": "contracts/other.json"}),
                            ("id", {"contractId": "00000000-0000-0000-0000-000000000000"})):
            with self.subTest(name=name):
                self.assert_rejected(self.run_case([{**self.record("retention", 90, 30), **wrong}], days=30),
                                     "retention shortened 90d -> 30d", "matches no policy-breaking change")
        wrong_column = [self.record("column-classification", "pii", "internal", "window_start"), self.downgrade()[1]]
        self.assert_rejected(self.run_case(wrong_column, classes={}),
                             "column user_id classification lowered", "matches no policy-breaking change")

    def test_record_from_base_authorises_nothing(self):
        old = self.downgrade()
        # pii -> internal was approved once, the column went back to pii, and is now lowered again.
        self.assert_rejected(self.run_case(base_records=old, classes={}), "policy-breaking", "user_id")
        self.assert_rejected(self.run_case(old, base_records=old, classes={}), "policy-breaking", "user_id")
        self.assert_rejected(self.run_case(old + old, base_records=old, classes={}), "duplicate")
        again = old + [{**r, "date": "2026-02-02", "reason": "approved again"} for r in old]
        self.assert_passes(self.run_case(again, base_records=old, classes={}))

    def test_history_is_append_only(self):
        first, second = self.record("retention", 365, 90), self.record("retention", 180, 90)
        for name, head in (("edited", [{**first, "reason": "rewritten later"}, second]), ("removed", [first]),
                           ("reordered", [second, first]), ("file deleted", None),
                           ("replaced", [first, self.record("retention", 90, 30)])):
            with self.subTest(name=name):
                result = self.run_case(head, base_records=[first, second])
                self.assert_rejected(result, "append-only", "keep the record", "RELEASING.md")

    def test_unused_approval_fails(self):
        self.assert_rejected(self.run_case([self.record("retention", 90, 30)]), "matches no policy-breaking change")

    def test_two_records_for_one_change(self):
        record = self.record("retention", 90, 30)
        self.assert_rejected(self.run_case([record, {**record, "reason": "a second reason"}], days=30), "more than one")

    def test_only_downgrade_and_shortened_retention_are_approvable(self):
        removed = self.run_case([self.record("retention", 90, 30)],
                                change=lambda c: c.pop("slaProperties"))
        self.assert_rejected(removed, "retention")
        renamed = self.run_case(self.downgrade(), version="2.0.0", rename=(("user_id", "visitor_id"),))
        self.assert_rejected(renamed, "possible rename")
        self.assert_rejected(self.run_case(self.downgrade(), classes={"user_id": "public"}), "public")

    def test_swapped_or_new_identity_is_not_approvable(self):
        other = "00000000-0000-0000-0000-000000000000"

        def new_id(contract):
            contract["id"] = other
        records = [{**r, "contractId": other} for r in self.downgrade()]
        self.assert_rejected(self.run_case(records, classes={}, change=new_id),
                             "policy-breaking", "lowered", "matches no policy-breaking change")

        def recreated(repo):
            (repo / CONTRACT).rename(repo / "contracts/recreated.json")
        moved = [{**r, "contract": "contracts/recreated.json", "contractId": other} for r in self.downgrade()]
        self.assert_rejected(self.run_case(moved, classes={}, change=new_id, after=recreated),
                             "policy-breaking", "lowered")

    def test_retargeted_registry_is_not_approvable(self):
        base = GATE["load_contract"](FROZEN / CONTRACT)
        base["slaProperties"][0]["value"] = 90
        head = copy.deepcopy(base)
        head["slaProperties"][0]["value"] = 30
        head["customProperties"] = [{"property": "beluga.registry",
                                     "value": "policies/data-standards.yaml#iceberg.lake.other"}]
        record = self.record("retention", 90, 30)
        errors = GATE["policy_violations"](CONTRACT.as_posix(), head, "main", [(CONTRACT.as_posix(), base)],
                                           {GATE["approval_binding"](record): (0, record)}, [])
        self.assertEqual(len(errors), 1)

    def test_malformed_records_fail_closed(self):
        good = self.record("retention", 90, 30)
        column = self.record("column-classification", "pii", "internal", "user_id")
        cases = [{k: v for k, v in good.items() if k != key} for key in good]
        cases += [{**good, **bad} for bad in (
            {"extra": "x"}, {"column": "user_id"}, {"reason": " "}, {"reason": 1}, {"date": "2999-01-01"},
            {"date": "2026-02-30"}, {"date": "20260105"}, {"date": "2026-01-05T00:00"}, {"approver": "a@b.example"},
            {"approver": "-x"}, {"approver": "x--y"}, {"approver": ""}, {"reason": "ask a@b.example"},
            {"field": "owner"}, {"field": ["retention"]}, {"from": "90"}, {"to": True}, {"to": 30.0},
            {"from": 30, "to": 90}, {"to": -1}, {"contract": "policies/x.json"},
            {"reason": "."}, {"reason": "too short"}, {"reason": "\u200b" * 20}, {"reason": "\u3164" * 20},
            {"reason": ". - ! ? " * 5}, {"date": "0001-01-01"}, {"date": "2025-12-31"}, {"contract": "contracts/a/../x.json"},
            {"contractId": "a b"})]
        cases += [{k: v for k, v in column.items() if k != "column"}, {**column, "column": "User Id"},
                  {**column, "from": "internal", "to": "pii"}, {**column, "to": "public"}, "record", None]
        for case in cases:
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, "contract-approvals.json"):
                GATE["load_approvals"](json.dumps({"schema": GATE["APPROVALS_SCHEMA"], "approvals": [case]}), "head")
        duplicate_key = '{"schema": "%s", "approvals": [], "approvals": []}' % GATE["APPROVALS_SCHEMA"]
        for text in (duplicate_key, "[]", "{", '{"approvals": []}', '{"schema": "v0", "approvals": []}',
                     '{"schema": "%s", "approvals": {}}' % GATE["APPROVALS_SCHEMA"],
                     '{"schema": "%s", "approvals": [], "x": 1}' % GATE["APPROVALS_SCHEMA"]):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "contract-approvals.json"):
                GATE["load_approvals"](text, "head")
        self.assert_rejected(self.run_case([{**good, "date": "2999-01-01"}], days=30), "date", "future")
        self.assert_rejected(self.run_case("{"), "contract-approvals.json")

    def test_malformed_base_file_fails(self):
        self.assert_rejected(self.run_case([], base_records="{"), "base HEAD~1", "contract-approvals.json")

    def test_meaningful_reason_and_first_day_are_accepted(self):
        for extra in ({"reason": "\ubcf4\uc874 \uae30\uac04\uc744 \uc904\uc774\uae30\ub85c \ud569\uc758"}, {"date": "2026-01-01"}):
            with self.subTest(extra=extra):
                GATE["check_approval"](self.record("retention", 90, 30, **extra), "x")

    def test_deeply_nested_json_fails_without_traceback(self):
        deep = "[" * 100000 + "]" * 100000
        document = '{"schema": "%s", "approvals": %s}' % (GATE["APPROVALS_SCHEMA"], deep)
        for records in (document, deep):
            result = self.run_case(records)
            self.assert_rejected(result, "contract-approvals.json", "nested too deeply")
            self.assertNotIn("Traceback", result.stderr)
        result = self.run_case(after=lambda repo: (repo / CONTRACT).write_text(deep, encoding="utf-8"))
        self.assert_rejected(result, CONTRACT.as_posix(), "nested too deeply")
        self.assertNotIn("Traceback", result.stderr)

    def test_nesting_limit_is_explicit(self):
        limit = GATE["MAX_JSON_DEPTH"]
        self.assertEqual(limit, 32)
        for opening, closing in (("[", "]"), ('{"a":', "}")):
            with self.subTest(opening=opening):
                GATE["parse_json"](opening * limit + "0" + closing * limit)
                with self.assertRaisesRegex(ValueError, "nested too deeply"):
                    GATE["parse_json"](opening * (limit + 1) + "0" + closing * (limit + 1))
        # Siblings do not add depth; brackets in strings, after escapes too, are not nesting.
        GATE["parse_json"]("[" + ",".join(["[]"] * 100) + "]")
        for text in ("[" * 100, '\\"' + "{" * 100, "\\\\", "]" * 100 + "[" * 100):
            GATE["parse_json"](json.dumps([text, text]))

    def test_moved_contract_is_approved_at_its_new_path(self):
        moved = "contracts/events.json"

        def move(repo):
            (repo / CONTRACT).rename(repo / moved)
        record = self.record("retention", 90, 30)
        self.assert_passes(self.run_case([{**record, "contract": moved}], days=30, after=move))
        self.assert_rejected(self.run_case([record], days=30, after=move),
                             "retention shortened 90d -> 30d", "matches no policy-breaking change")

    def test_base_listing_error_fails(self):
        with self.assertRaisesRegex(ValueError, "base no-such-ref: cannot list policies/contract-approvals.json"):
            GATE["base_approvals"](ROOT, "no-such-ref")

    def test_approved_changes_of_both_products_pass_the_whole_gate(self):
        """The two real-style changes, end to end: the CLI over both contracts, with and without records."""
        gold = json.loads((FROZEN / GOLD).read_text(encoding="utf-8"))
        records = [self.record("retention", 90, 30),
                   self.record("retention", 365, 180, contract=GOLD.as_posix(), contractId=gold["id"])]

        def shorten(repo, text, approvals):
            table = "  - id: iceberg." + text
            registry = repo / GATE["REGISTRY"]
            head, tail = registry.read_text(encoding="utf-8").split(table)
            old, new = ("P90D", "P30D") if text.startswith("lake") else ("P365D", "P180D")
            registry.write_text(head + table + tail.replace(f"retention: {old}", f"retention: {new}", 1),
                                encoding="utf-8")
            path = repo / (CONTRACT if text.startswith("lake") else GOLD)
            contract = json.loads(path.read_text(encoding="utf-8"))
            contract["slaProperties"][0]["value"] = int(new[1:-1])
            path.write_text(json.dumps(contract), encoding="utf-8")
            if approvals:
                self.write(repo, approvals)

        for approvals in (records, []):
            with self.subTest(records=len(approvals)), tempfile.TemporaryDirectory() as directory:
                repo = Path(directory)
                shutil.copytree(FROZEN, repo, dirs_exist_ok=True)
                self.run_git(repo, "init", "-q", "-b", "main")
                self.run_git(repo, "add", "-A")
                self.run_git(repo, "commit", "-q", "-m", "base")
                for table in ("lake.events_enriched", "gold_shop.daily_revenue"):
                    shorten(repo, table, approvals)
                self.run_git(repo, "add", "-A")
                self.run_git(repo, "commit", "-q", "-m", "head")
                result = self.run_repository(repo)
                if approvals:
                    self.assert_passes(result)
                    self.assertEqual(result.stdout.count("approved policy change"), 2)
                else:
                    self.assert_rejected(result, "90d -> 30d", "365d -> 180d")

    def test_symlinked_file_fails(self):
        def link(repo):
            (repo / GATE["APPROVALS"]).rename(repo / "elsewhere.json")
            (repo / GATE["APPROVALS"]).symlink_to(repo / "elsewhere.json")
        self.assert_rejected(self.run_case([], after=link), "symlink")


class GoldDbtContractTest(unittest.TestCase):
    """gold_shop.daily_revenue: schema source is the enforced dbt model contract in schema.yml."""

    def setUp(self):
        self.gold = GATE["load_contract"](FROZEN / GOLD)

    def test_real_contract_matches_schema_yml(self):
        GATE["validate"](self.gold)
        self.assertEqual(GATE["dbt_model_columns"](SCHEMA_YML, "daily_revenue"), {
            "order_date": "DATE", "order_count": "BIGINT", "completed_order_count": "BIGINT",
            "completed_revenue": "DECIMAL(18,2)"})
        GATE["check_registry"](self.gold, REGISTRY_TEXT, "gold")

    def test_dbt_drift_fixtures(self):
        for name in ("dbt-schema-extra-column.yml", "dbt-schema-retyped.yml"):
            text = (FIXTURES / name).read_text(encoding="utf-8")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "schema drift"):
                GATE["validate"](self.gold, text)
        with self.assertRaisesRegex(ValueError, "enforced: true"):
            GATE["validate"](self.gold, (FIXTURES / "dbt-schema-not-enforced.yml").read_text(encoding="utf-8"))

    def test_reader_fails_closed(self):
        cases = {
            "config missing": (SCHEMA_YML.replace("    config:\n      contract:\n        enforced: true\n", ""), "enforced: true"),
            "extra config": (SCHEMA_YML.replace("        enforced: true\n", "        enforced: true\n      materialized: view\n"), "enforced: true"),
            "enforced True": (SCHEMA_YML.replace("enforced: true", "enforced: True"), "enforced: true"),
            "data_type missing": (SCHEMA_YML.replace("        data_type: date\n", ""), r"data_type required for columns \['order_date'\]"),
            "unsupported type": (SCHEMA_YML.replace("data_type: date", "data_type: varchar"), "unsupported or repeated data_type"),
            "quoted type": (SCHEMA_YML.replace("data_type: date", "data_type: 'date'"), "unsupported or repeated data_type"),
            "inline comment": (SCHEMA_YML.replace("data_type: date", "data_type: date  # utc"), "unsupported or repeated data_type"),
            "repeated type": (SCHEMA_YML.replace("data_type: date\n", "data_type: date\n        data_type: date\n"), "unsupported or repeated data_type"),
            "column key": (SCHEMA_YML.replace("        data_type: date\n", "        data_type: date\n        constraints: [not_null]\n"), "unsupported column key"),
            "model key": (SCHEMA_YML.replace("    config:\n      contract:", "    meta: {x: y}\n    config:\n      contract:"), "unsupported model key"),
            "duplicate column": (SCHEMA_YML.replace("      - name: order_count\n", "      - name: order_date\n"), "duplicate column"),
            "model renamed": (SCHEMA_YML.replace("  - name: daily_revenue", "  - name: daily_revenue_v2"), "no unique model"),
            "tab": (SCHEMA_YML.replace("data_type: date", "data_type:\tdate"), "tabs"),
            "no models key": (SCHEMA_YML.replace("models:", "sources:"), "top-level `models:`"),
        }
        for name, (text, message) in cases.items():
            self.assertNotEqual(text, SCHEMA_YML, name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                GATE["dbt_model_columns"](text, "daily_revenue")

    def test_schema_source_and_sql_override(self):
        def with_source(value):
            bad = copy.deepcopy(self.gold)
            for prop in bad["customProperties"]:
                if prop["property"] == "beluga.schemaSource":
                    prop["value"] = value
            return bad
        for value, message in (("dbt/models/schema.yml", "one '<path>#<object>'"),
                               ("dbt/models/other.yml#daily_revenue", "no reader"),
                               ("../dbt/models/schema.yml#daily_revenue", "unsupported value")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, message):
                GATE["validate"](with_source(value))
        with self.assertRaisesRegex(ValueError, "schemaSource mismatch"):
            GATE["check_registry"](with_source("dbt/models/schema.yml#orders"), REGISTRY_TEXT, "x")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / GOLD_SQL).parent.mkdir(parents=True)
            sql = (FROZEN / GOLD_SQL).read_text(encoding="utf-8")
            (root / GOLD_SQL).write_text(sql, encoding="utf-8")
            GATE["validate"](self.gold, SCHEMA_YML, root)
            (root / GOLD_SQL).write_text("{{ config(contract={'enforced': false}) }}\n" + sql, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must not override the contract"):
                GATE["validate"](self.gold, SCHEMA_YML, root)

    def test_registry_identity(self):
        bad = copy.deepcopy(self.gold)
        bad["customProperties"] = [p for p in bad["customProperties"] if p["property"] != "beluga.registry"]
        bad["customProperties"].append({"property": "beluga.registry",
                                        "value": "policies/data-standards.yaml#iceberg.silver_shop.orders"})
        with self.assertRaisesRegex(ValueError, "does not name the product"):
            GATE["check_registry"](bad, REGISTRY_TEXT, "x")


class NarrowingTest(unittest.TestCase):
    def setUp(self):
        self.base = GATE["load_contract"](FROZEN / GOLD)

    def test_narrowing_classification(self):
        for old, new, narrowed in (("BIGINT", "INTEGER", True), ("INTEGER", "BIGINT", False),
                                   ("DECIMAL(18,2)", "DECIMAL(10,2)", True),
                                   ("DECIMAL(18,2)", "DECIMAL(18,1)", True),
                                   ("DECIMAL(18,2)", "DECIMAL(18,4)", True),
                                   ("DECIMAL(18,2)", "DECIMAL(20,2)", False),
                                   ("DECIMAL(18,2)", "BIGINT", False)):
            with self.subTest(old=old, new=new):
                self.assertIs(GATE["is_narrowing"](old, new), narrowed)

    def test_narrowing_needs_major(self):
        minor = GATE["load_contract"](FIXTURES / "gold-narrowed-minor.json")
        major = GATE["load_contract"](FIXTURES / "gold-narrowed-major.json")
        report = GATE["compat_report"](self.base, minor)
        self.assertEqual(report["class"], "breaking")
        self.assertEqual(report["narrowed"], [
            {"column": "completed_revenue", "from": "DECIMAL(18,2)", "to": "DECIMAL(10,2)"},
            {"column": "order_count", "from": "BIGINT", "to": "INTEGER"}])
        self.assertEqual(report["retyped"], [])
        with self.assertRaisesRegex(ValueError, r"narrowed=\['completed_revenue', 'order_count'\]"):
            GATE["check_compat"](self.base, minor, "c")
        self.assertEqual(GATE["check_compat"](self.base, major, "c"), "breaking")

    def test_widening_is_retyped_and_breaking(self):
        widened = bumped(self.base, "1.1.0", lambda props: props[3].update(physicalType="DECIMAL(20,2)"))
        report = GATE["compat_report"](self.base, widened)
        self.assertEqual((report["narrowed"], report["retyped"][0]["column"]), ([], "completed_revenue"))
        with self.assertRaisesRegex(ValueError, "breaking schema change requires a major"):
            GATE["check_compat"](self.base, widened, "c")


class GoldCliTest(unittest.TestCase):
    """Real CLI on a temp git repo holding the Gold contract and its dbt schema source."""

    def run_git(self, repo, *args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    def run_checker(self, repo):
        env = {k: v for k, v in os.environ.items() if k not in {"CI", "GITHUB_ACTIONS", "CONTRACT_BASE_REF"}}
        env["CI"] = "true"
        return subprocess.run([sys.executable, str(CHECKER), "--root", str(repo), "--base-ref", "main"],
                              capture_output=True, text=True, check=False, env=env)

    def report(self, repo):
        document = json.loads((repo / "target/contract-compat.json").read_text(encoding="utf-8"))
        self.assertEqual(document["schema"], "beluga-contract-compat/v1")
        return {entry["path"]: entry for entry in document["contracts"]}

    def make_repo(self, directory):
        repo = Path(directory)
        for rel in (GATE["REGISTRY"], GOLD, DBT_SCHEMA, GOLD_SQL):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes((FROZEN / rel).read_bytes())
        self.run_git(repo, "init", "-q", "-b", "main")
        self.run_git(repo, "add", "-A")
        self.run_git(repo, "commit", "-q", "-m", "base")
        return repo

    def write_contract(self, repo, contract):
        (repo / GOLD).write_text(json.dumps(contract), encoding="utf-8")

    def test_breaking_removal_rejected_without_major_and_reported(self):
        gold = GATE["load_contract"](FROZEN / GOLD)
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.report(repo)[GOLD.as_posix()]["class"], "unchanged")
            # Remove completed_revenue from schema.yml, registry and contract, keeping 1.0.0.
            schema = repo / DBT_SCHEMA
            text = schema.read_text(encoding="utf-8")
            column = text[text.index("      - name: completed_revenue"):]
            schema.write_text(text.replace(column, ""), encoding="utf-8")
            registry = repo / GATE["REGISTRY"]
            lines = registry.read_text(encoding="utf-8").splitlines(keepends=True)
            start = next(i for i, line in enumerate(lines) if "id: iceberg.gold_shop.daily_revenue" in line)
            drop = next(i for i in range(start, len(lines)) if lines[i].lstrip().startswith("completed_revenue:"))
            del lines[drop]
            registry.write_text("".join(lines), encoding="utf-8")
            bad = copy.deepcopy(gold)
            bad["schema"][0]["properties"].pop()
            self.write_contract(repo, bad)
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking schema change requires a major version bump", result.stderr)
            entry = self.report(repo)[GOLD.as_posix()]
            self.assertEqual((entry["class"], entry["result"], entry["removed"]),
                             ("breaking", "fail", ["completed_revenue"]))
            self.assertEqual((entry["baseVersion"], entry["version"]), ("1.0.0", "1.0.0"))
            bad["version"] = "2.0.0"
            self.write_contract(repo, bad)
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 0, result.stderr)
            entry = self.report(repo)[GOLD.as_posix()]
            self.assertEqual((entry["class"], entry["result"], entry["version"]), ("breaking", "pass", "2.0.0"))

    def test_narrowing_through_schema_yml_needs_major(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            schema = repo / DBT_SCHEMA
            schema.write_text(schema.read_text(encoding="utf-8").replace(
                "data_type: decimal(18,2)", "data_type: decimal(10,2)").replace(
                "        data_type: bigint\n        description: All latest-state",
                "        data_type: integer\n        description: All latest-state"), encoding="utf-8")
            # Schema source changed but the contract did not: drift fails first.
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1)
            self.assertIn("schema drift", result.stderr)
            self.write_contract(repo, GATE["load_contract"](FIXTURES / "gold-narrowed-minor.json"))
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("narrowed=['completed_revenue', 'order_count']", result.stderr)
            self.assertEqual(len(self.report(repo)[GOLD.as_posix()]["narrowed"]), 2)
            self.write_contract(repo, GATE["load_contract"](FIXTURES / "gold-narrowed-major.json"))
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_rename_with_breaking_change_needs_major(self):
        gold = GATE["load_contract"](FROZEN / GOLD)
        moved = Path("contracts/shop.daily_revenue.json")
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            self.run_git(repo, "mv", GOLD.as_posix(), moved.as_posix())
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"unchanged vs main (moved from {GOLD.as_posix()})", result.stdout)
            # Same id at the new path, column dropped everywhere, version kept at 1.0.0.
            schema = repo / DBT_SCHEMA
            text = schema.read_text(encoding="utf-8")
            schema.write_text(text.replace(text[text.index("      - name: completed_revenue"):], ""), encoding="utf-8")
            registry = repo / GATE["REGISTRY"]
            lines = registry.read_text(encoding="utf-8").splitlines(keepends=True)
            start = next(i for i, line in enumerate(lines) if "id: iceberg.gold_shop.daily_revenue" in line)
            del lines[next(i for i in range(start, len(lines)) if lines[i].lstrip().startswith("completed_revenue:"))]
            registry.write_text("".join(lines), encoding="utf-8")
            bad = copy.deepcopy(gold)
            bad["schema"][0]["properties"].pop()
            (repo / moved).write_text(json.dumps(bad), encoding="utf-8")
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking schema change requires a major version bump", result.stderr)
            entry = self.report(repo)[moved.as_posix()]
            self.assertEqual((entry["class"], entry["basePath"], entry["result"]),
                             ("breaking", GOLD.as_posix(), "fail"))

    def test_deleted_base_contract_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            (repo / "contracts/other.json").write_text("{}", encoding="utf-8")
            self.run_git(repo, "add", "-A")
            self.run_git(repo, "commit", "-q", "-m", "second contract")
            (repo / "contracts/other.json").unlink()
            (repo / "target/contract-compat.json").parent.mkdir(exist_ok=True)
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1)
            self.assertIn("has no contract id", result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            (repo / GOLD).unlink()
            (repo / "contracts/placeholder.json").write_bytes((FROZEN / CONTRACT).read_bytes())
            for rel in (DDL,):
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_bytes((FROZEN / rel).read_bytes())
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("deletion is not supported", result.stderr)
            entry = next(e for e in self.report(repo).values() if e["class"] == "deleted")
            self.assertEqual((entry["basePath"], entry["result"]), (GOLD.as_posix(), "fail"))

    def test_duplicates_and_stale_report(self):
        gold = GATE["load_contract"](FROZEN / GOLD)
        with tempfile.TemporaryDirectory() as directory:
            repo = self.make_repo(directory)
            (repo / "contracts/copy.json").write_bytes((FROZEN / GOLD).read_bytes())
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1)
            self.assertIn("duplicate contract id", result.stderr)
            other = copy.deepcopy(gold)
            other["id"] = "00000000-0000-4000-8000-000000000000"
            (repo / "contracts/copy.json").write_text(json.dumps(other), encoding="utf-8")
            result = self.run_checker(repo)
            self.assertIn("duplicate contract name", result.stderr)
            (repo / "contracts/copy.json").unlink()
            report = repo / "target/contract-compat.json"
            report.parent.mkdir(exist_ok=True)
            report.write_text("stale", encoding="utf-8")
            (repo / GATE["REGISTRY"]).write_text("", encoding="utf-8")
            result = self.run_checker(repo)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(report.exists(), "an early failure must not leave a stale report")
        contracts = {"a": gold, "b": dict(gold, id="x", name="other")}
        with self.assertRaisesRegex(ValueError, "duplicate registry target"):
            GATE["require_unique"](contracts, GATE["contract_registry_id"], "registry target")

    def test_real_repository_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "compat.json"
            notes = GATE["check_repository"](ROOT, "HEAD", report)
            self.assertTrue(any(GOLD.as_posix() in note for note in notes), notes)
            paths = {e["path"] for e in json.loads(report.read_text(encoding="utf-8"))["contracts"]}
            self.assertEqual(paths, {CONTRACT.as_posix(), GOLD.as_posix()})


class ContractTreeTest(unittest.TestCase):
    """#91: Git-ignored files do not matter, forgotten files do, and contracts/ holds no symlink."""

    run_git = GoldCliTest.run_git
    run_checker = GoldCliTest.run_checker
    make_repo = GoldCliTest.make_repo

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = self.make_repo(temporary.name)
        (self.repo / ".gitignore").write_text(".DS_Store\nlocal*.json\n", encoding="utf-8")

    def put(self, rel, text="{}"):
        (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / rel).write_text(text, encoding="utf-8")

    def assert_fails(self, *parts):
        result = self.run_checker(self.repo)
        self.assertEqual(result.returncode, 1, result.stdout)
        for part in parts:
            self.assertIn(part, result.stderr)

    def test_ignored_files_do_not_matter(self):
        for rel in ("contracts/.DS_Store", "contracts/local.json", "contracts/sub/local-x.json"):
            self.put(rel, "not json")
        result = self.run_checker(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_untracked_files_that_are_not_ignored_are_reported(self):
        self.put("contracts/sub/forgotten.json")
        self.assert_fails("contracts/sub/forgotten.json", "not read by this gate")

    def test_tracked_file_matching_an_ignore_rule_is_still_read(self):
        self.put("contracts/sub/local.json")
        self.run_git(self.repo, "add", "-f", "contracts/sub/local.json")
        self.assert_fails("contracts/sub/local.json", "not read by this gate")

    def test_tree_that_is_not_a_repository_root_hides_nothing(self):
        # A fixture tree inside another repository must not inherit that repository's ignore rules.
        nested = self.repo / "nested"
        self.put("nested/contracts/local.json")
        shutil.rmtree(self.repo / "contracts")
        self.assertEqual(TREE.files(nested), {"contracts/local.json"})
        shutil.rmtree(self.repo / ".git")
        self.put("contracts/.DS_Store")
        self.assertIn("contracts/.DS_Store", TREE.files(self.repo))

    def test_unreadable_git_metadata_fails_closed(self):
        shutil.rmtree(self.repo / ".git")
        (self.repo / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cannot list Git-ignored files"):
            TREE.files(self.repo)

    def test_working_tree_symlinks_are_rejected(self):
        for link, target in (("contracts/linkdir", "../dbt"), ("contracts/link.json", GOLD.name),
                             ("contracts/sub/dangling", "nowhere"), ("contracts/local.json", GOLD.name)):
            with self.subTest(link=link):
                path = self.repo / link
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(target)
                self.assert_fails(link, "symlink not allowed under contracts/")
                path.unlink()

    def test_symlinked_contracts_directory_is_rejected(self):
        (self.repo / "contracts").rename(self.repo / "elsewhere")
        (self.repo / "contracts").symlink_to("elsewhere")
        self.assert_fails("contracts: symlink not allowed")

    def test_base_symlinks_are_rejected(self):
        for link, target in (("contracts/linkdir", "../dbt"), ("contracts/sub/link.json", "../../x")):
            with self.subTest(link=link):
                path = self.repo / link
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(target)
                self.run_git(self.repo, "add", link)
                self.run_git(self.repo, "commit", "-q", "-m", "link")
                path.unlink()  # gone from the working tree, still in the base revision
                self.assert_fails("base main", link, "symlink not allowed under contracts/")
                self.run_git(self.repo, "rm", "-q", "--cached", link)
                self.run_git(self.repo, "commit", "-q", "-m", "unlink")

    def test_ignored_link_target_is_dangling(self):
        self.put("contracts/apis/x/local.json")
        contract = {"authoritativeDefinitions": [{"type": "t", "url": "contracts/apis/x/local.json"}]}
        with self.assertRaisesRegex(ValueError, "dangling"):
            GATE["check_links"](contract, self.repo, "c")


if __name__ == "__main__":
    unittest.main(verbosity=2)
