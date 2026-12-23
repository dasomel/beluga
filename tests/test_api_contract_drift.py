#!/usr/bin/env python3
"""Hermetic good/missing/tampered contract fixtures for Issue #78."""

import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/check-api-contract-drift.py"
FIXTURE = ROOT / "contracts/apis/mock-rest"
spec = importlib.util.spec_from_file_location("api_contract_drift", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class ContractDriftTest(unittest.TestCase):
    def setUp(self):
        self.doc = mod.load(FIXTURE / "openapi.json")

    def props(self, doc):
        return doc["components"]["schemas"]["Record"]["properties"]

    def response(self, doc):
        return doc["paths"]["/records"]["get"]["responses"]["200"]

    def changes(self, doc):
        return mod.compare(mod.inventory(self.doc), mod.inventory(doc))

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False)

    def test_checked_in_fixtures_cli(self):
        cases = [("openapi.json", 0, "0 breaking, 0 non-breaking"),
                 ("observed-additive.json", 0, "field added"),
                 ("observed-breaking.json", 1, "field removed")]
        for filename, status, message in cases:
            with self.subTest(filename=filename):
                result = self.cli("--observed", FIXTURE / filename)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(message, result.stdout)
        self.assertIn("type changed", self.cli("--observed", FIXTURE / "observed-breaking.json").stdout)

    def test_optional_removal_type_and_rename_break(self):
        for change in ("remove", "type", "rename", "array"):
            doc = copy.deepcopy(self.doc)
            props = self.props(doc)
            if change == "remove":
                del props["name"]
            elif change == "type":
                props["id"] = {"type": "string"}
            elif change == "rename":
                props["label"] = props.pop("name")
            else:
                props["name"] = {"type": "array", "items": {"type": "integer"}}
            with self.subTest(change=change):
                self.assertTrue(any(c[0] == "BREAKING" for c in self.changes(doc)))

    def test_required_guarantee_direction(self):
        for required, expected in [([], "BREAKING"), (["id", "name"], "NON_BREAKING")]:
            doc = copy.deepcopy(self.doc)
            doc["components"]["schemas"]["Record"]["required"] = required
            self.assertEqual([c[0] for c in self.changes(doc)], [expected])

    def test_endpoint_operation_status_and_media_changes(self):
        for change, expected in [("path_removed", "BREAKING"), ("method_removed", "BREAKING"),
                                 ("id", "BREAKING"), ("status", "BREAKING"),
                                 ("media", "BREAKING"), ("added", "NON_BREAKING")]:
            doc = copy.deepcopy(self.doc)
            if change == "path_removed":
                doc["paths"]["/other"] = doc["paths"].pop("/records")
            elif change == "method_removed":
                doc["paths"]["/records"]["post"] = doc["paths"]["/records"].pop("get")
            elif change == "id":
                doc["paths"]["/records"]["get"]["operationId"] = "renamed"
            elif change == "status":
                responses = doc["paths"]["/records"]["get"]["responses"]
                responses["201"] = responses.pop("200")
            elif change == "media":
                self.response(doc)["content"] = {}
            else:
                doc["paths"]["/extra"] = copy.deepcopy(doc["paths"]["/records"])
                doc["paths"]["/extra"]["get"]["operationId"] = "extra"
            with self.subTest(change=change):
                self.assertIn(expected, [c[0] for c in self.changes(doc)])

    def test_nested_array_field_and_nullable_changes(self):
        doc = copy.deepcopy(self.doc)
        self.props(doc)["name"] = {"type": "object", "properties": {"nested": {"type": "boolean"}}}
        self.assertIn("BREAKING", [c[0] for c in self.changes(doc)])
        doc = copy.deepcopy(self.doc)
        self.props(doc)["id"]["type"] = ["integer", "null"]
        self.assertIn("BREAKING", [c[0] for c in self.changes(doc)])
        # Equivalent nullable syntax across 3.0 and 3.1 normalizes identically.
        old = copy.deepcopy(doc)
        old["openapi"] = "3.0.3"
        self.props(old)["id"] = {"type": "integer", "nullable": True}
        self.assertEqual(mod.compare(mod.inventory(old), mod.inventory(doc)), [])

    def test_invalid_documents_fail_closed_cli(self):
        bad = []
        for key in ("openapi", "info", "paths"):
            doc = copy.deepcopy(self.doc)
            del doc[key]
            bad.append(doc)
        for replacement in ({}, {"type": "bogus"}, {"type": "array"},
                            {"type": "string", "enum": ["a"]},
                            {"type": "object", "required": ["missing"]},
                            {"$ref": "https://example.invalid/schema"},
                            {"$ref": "#/components/schemas/Missing"},
                            {"$ref": "#/components/schemas/Record"}):
            doc = copy.deepcopy(self.doc)
            self.props(doc)["id"] = replacement
            bad.append(doc)
        doc = copy.deepcopy(self.doc)
        self.response(doc)["content"]["application/json"] = {}
        bad.append(doc)
        doc = copy.deepcopy(self.doc)
        doc["paths"]["/records"]["get"]["responses"] = {}
        bad.append(doc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tampered.json"
            for i, doc in enumerate(bad):
                with self.subTest(case=i):
                    path.write_text(json.dumps(doc))
                    for side in ("--declared", "--observed"):
                        result = self.cli(side, path)
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn("ERROR:", result.stderr)
                        self.assertNotIn("Traceback", result.stderr)
            for text in ('{', '{"openapi":"3.1.0","openapi":"3.0.3"}', '[]'):
                path.write_text(text)
                self.assertEqual(self.cli("--observed", path).returncode, 2)
            self.assertEqual(self.cli("--observed", Path(tmp) / "missing.json").returncode, 2)

    def test_ref_and_inline_equivalence_and_annotations(self):
        doc = copy.deepcopy(self.doc)
        schema = self.response(doc)["content"]["application/json"]["schema"]
        schema["properties"]["records"]["items"] = copy.deepcopy(doc["components"]["schemas"]["Record"])
        schema["description"] = "annotation only"
        doc["info"]["version"] = "1.0.1"
        self.assertEqual(self.changes(doc), [])


LEGACY = ROOT / "contracts/apis/mock-legacy"


class RegisteredContractTest(unittest.TestCase):
    """JSON-Schema contracts for APIs without an OpenAPI document (Issue #78)."""

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False, env=env)

    def test_registered_fixtures_cli(self):
        cases = [("observed-additive.json", 0, "field added"),
                 ("observed-breaking.json", 1, "field removed")]
        for filename, status, message in cases:
            with self.subTest(filename=filename):
                result = self.cli("--declared", LEGACY / "contract.json",
                                  "--observed", LEGACY / filename)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(message, result.stdout)
                self.assertIn("OPERATION fetchLegacyRecords", result.stdout)

    def test_schema_only_drift_uses_same_classification(self):
        doc = mod.load(LEGACY / "contract.json")
        old = mod.inventory(doc)
        for change, expected in [("remove", "BREAKING"), ("type", "BREAKING"),
                                 ("add", "NON_BREAKING"), ("optional", "BREAKING")]:
            new_doc = copy.deepcopy(doc)
            record = new_doc["$defs"]["Record"]
            if change == "remove":
                del record["properties"]["name"]
            elif change == "type":
                record["properties"]["id"] = {"type": "string"}
            elif change == "add":
                record["properties"]["extra"] = {"type": "boolean"}
            else:
                record["required"] = []
            with self.subTest(change=change):
                levels = [c[0] for c in mod.compare(old, mod.inventory(new_doc))]
                self.assertIn(expected, levels)

    def test_registered_profile_rejects_bad_documents(self):
        doc = mod.load(LEGACY / "contract.json")
        mutations = {
            "wrong marker": lambda d: d.update({"beluga-contract": "json-schema/v9"}),
            "mixed markers": lambda d: d.update({"openapi": "3.1.0"}),
            "unknown top-level": lambda d: d.update({"paths": {}}),
            "no operations": lambda d: d.update({"operations": {}}),
            "missing info": lambda d: d.pop("info"),
            "openapi-style ref": lambda d: d["$defs"]["Record"]["properties"].update(
                {"id": {"$ref": "#/components/schemas/Record"}}),
            "missing def": lambda d: d["$defs"]["Record"]["properties"].update(
                {"id": {"$ref": "#/$defs/Missing"}}),
            "unsupported keyword": lambda d: d["$defs"]["Record"]["properties"].update(
                {"id": {"type": "integer", "minimum": 0}}),
            "no description": lambda d: d["operations"]["fetchLegacyRecords"]["responses"]["200"].pop("description"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            for name, mutate in mutations.items():
                bad = copy.deepcopy(doc)
                mutate(bad)
                path.write_text(json.dumps(bad))
                with self.subTest(name=name):
                    result = self.cli("--declared", path, "--observed", path)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("ERROR:", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_format_mismatch_fails_closed(self):
        result = self.cli("--declared", FIXTURE / "openapi.json",
                          "--observed", LEGACY / "contract.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("different formats", result.stderr)


class VersionBumpTest(unittest.TestCase):
    """Breaking changes must increase the contract version (offline, base copy supplied)."""

    def cli(self, *args, env=None):
        full_env = {k: v for k, v in os.environ.items() if not k.startswith("API_CONTRACT_")}
        full_env.update(env or {})
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False, env=full_env)

    def variant(self, tmp, name, doc):
        path = Path(tmp) / name
        path.write_text(json.dumps(doc))
        return path

    def openapi(self, change, version):
        doc = mod.load(FIXTURE / "openapi.json")
        record = doc["components"]["schemas"]["Record"]["properties"]
        if change == "breaking":
            del record["name"]
        elif change == "additive":
            record["description"] = {"type": "string"}
        doc["info"]["version"] = version
        return doc

    def check(self, tmp, base_doc, current_doc, *extra, env=None):
        base = self.variant(tmp, "base.json", base_doc)
        current = self.variant(tmp, "current.json", current_doc)
        return self.cli("--declared", current, "--observed", current, "--base-file", base, *extra, env=env)

    def test_version_rule_matrix(self):
        cases = [
            # change, base version, current version, exit, expected text
            ("breaking", "1.0.0", "1.0.0", 1, "breaking change requires a contract version increase"),
            ("breaking", "1.0.0", "2.0.0", 0, "VERSION: PASS"),
            ("additive", "1.0.0", "1.1.0", 0, "VERSION: PASS"),
            ("additive", "1.0.0", "1.0.0", 0, "VERSION: PASS"),
            ("none", "1.0.0", "1.0.1", 0, "VERSION: PASS"),
            ("none", "1.1.0", "1.0.0", 1, "contract version decreased 1.1.0 -> 1.0.0"),
            ("breaking", "1.0.0", "0.9.0", 1, "contract version decreased"),
        ]
        for change, base_version, current_version, status, message in cases:
            with self.subTest(change=change, base=base_version, current=current_version), \
                    tempfile.TemporaryDirectory() as tmp:
                # the base is the previous contract; the current contract applies the change
                result = self.check(tmp, self.openapi("none", base_version),
                                    self.openapi(change, current_version))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertIn(message, result.stdout)

    def test_registered_contract_uses_same_rule(self):
        base = mod.load(LEGACY / "contract.json")
        current = copy.deepcopy(base)
        del current["$defs"]["Record"]["properties"]["name"]
        with tempfile.TemporaryDirectory() as tmp:
            result = self.check(tmp, base, current)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking change requires a contract version increase", result.stdout)
            current["info"]["version"] = "2.0.0"
            self.assertEqual(self.check(tmp, base, current).returncode, 0)

    def test_invalid_or_mismatched_base_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            current = self.openapi("none", "1.0.0")
            for name, base in [("non-semver", self.openapi("none", "v1")),
                               ("other format", mod.load(LEGACY / "contract.json"))]:
                with self.subTest(name=name):
                    result = self.check(tmp, base, current)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertIn("ERROR:", result.stderr)
            missing = self.cli("--declared", FIXTURE / "openapi.json", "--base-file", Path(tmp) / "none.json")
            self.assertEqual(missing.returncode, 2)

    def test_missing_base_skips_locally_and_fails_closed_when_required(self):
        skipped = self.cli()
        self.assertEqual(skipped.returncode, 0, skipped.stderr)
        self.assertIn("VERSION: SKIPPED", skipped.stdout)
        for args, env in [(("--require-base",), None), ((), {"API_CONTRACT_REQUIRE_BASE": "1"})]:
            result = self.cli(*args, env=env)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("base contract required", result.stderr)

    def test_base_from_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self.variant(tmp, "base.json", self.openapi("none", "1.0.0"))
            result = self.cli("--declared", FIXTURE / "openapi.json", env={"API_CONTRACT_BASE_FILE": str(base)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("VERSION: PASS", result.stdout)

    def test_git_base_ref(self):
        if shutil.which("git") is None:
            self.skipTest("git not available")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            contract = repo / "contracts/apis/demo/openapi.json"
            contract.parent.mkdir(parents=True)
            contract.write_text(json.dumps(self.openapi("none", "1.0.0")))

            def git(*args):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                "-c", "commit.gpgsign=false", *args], cwd=repo, check=True,
                               capture_output=True)

            git("init", "-q")
            git("add", ".")
            git("commit", "-q", "-m", "base")
            run = lambda: self.cli("--root", repo, "--declared", contract, "--observed", contract,
                                   "--base-ref", "HEAD")
            self.assertEqual(run().returncode, 0)
            contract.write_text(json.dumps(self.openapi("breaking", "1.0.0")))
            result = run()
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("breaking change requires a contract version increase", result.stdout)
            contract.write_text(json.dumps(self.openapi("breaking", "2.0.0")))
            self.assertEqual(run().returncode, 0)
            bad = self.cli("--root", repo, "--declared", contract, "--observed", contract,
                           "--base-ref", "no-such-ref")
            self.assertEqual(bad.returncode, 2)
            self.assertIn("does not resolve", bad.stderr)
            new = repo / "contracts/apis/new/openapi.json"
            new.parent.mkdir(parents=True)
            fresh = self.openapi("none", "1.0.0")
            fresh["info"]["title"] = "A genuinely new source"  # same title would count as a rename
            new.write_text(json.dumps(fresh))
            result = self.cli("--root", repo, "--declared", new, "--observed", new, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("new at the base ref", result.stdout)


class ContractCoverageTest(unittest.TestCase):
    """Every contracts/apis/<dir>/ goes through the version rule; renames and removals are visible."""

    def cli(self, *args, env=None, cwd=None):
        full_env = {k: v for k, v in os.environ.items() if not k.startswith("API_CONTRACT_")}
        full_env.update(env or {})
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True,
                              text=True, check=False, env=full_env, cwd=cwd)

    def openapi(self, title="Demo source", version="1.0.0", drop_name=False):
        doc = mod.load(FIXTURE / "openapi.json")
        doc["info"]["title"] = title
        doc["info"]["version"] = version
        if drop_name:
            del doc["components"]["schemas"]["Record"]["properties"]["name"]
        return doc

    def make_repo(self, tmp, contracts):
        repo = Path(tmp)
        for relative, doc in contracts.items():
            self.write(repo, relative, doc)
        self.git(repo, "init", "-q")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-q", "-m", "base")
        return repo

    def write(self, repo, relative, doc):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc))

    def git(self, repo, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args], cwd=repo, check=True, capture_output=True)

    def test_ignored_files_do_not_matter_and_forgotten_ones_do(self):
        contract = "contracts/apis/demo/openapi.json"
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {contract: self.openapi()})
            (repo / ".gitignore").write_text(".DS_Store\n*.local.json\n")
            for relative in ("contracts/apis/demo/x.local.json", "contracts/apis/junk/.DS_Store",
                             "contracts/apis/junk/deep/openapi.local.json"):
                self.write(repo, relative, {})
            result = self.cli("--root", repo, "--all", "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.write(repo, "contracts/apis/demo/forgotten.json", {})
            result = self.cli("--root", repo, "--all")
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("contracts/apis/demo/forgotten.json", result.stderr)

    def test_symlinks_are_rejected_in_the_tree_and_at_the_base(self):
        contract = "contracts/apis/demo/openapi.json"
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {contract: self.openapi()})
            link = repo / "contracts/apis/linked"
            link.symlink_to("demo")
            for args in (("--all",), ("--declared", repo / contract, "--observed", repo / contract)):
                result = self.cli("--root", repo, *args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("contracts/apis/linked: symlink not allowed under contracts/", result.stderr)
            self.git(repo, "add", "contracts/apis/linked")
            self.git(repo, "commit", "-q", "-m", "link")
            link.unlink()
            for args in (("--all",), ("--declared", repo / contract, "--observed", repo / contract)):
                result = self.cli("--root", repo, *args, "--base-ref", "HEAD")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("base HEAD: contracts/apis/linked: symlink not allowed", result.stderr)
            with self.assertRaisesRegex(ValueError, "symlink not allowed"):
                mod.base_contract_paths(repo, "HEAD")

    def test_unusual_base_directory_names_are_not_dropped(self):
        for name in ("a b", "\uacc4\uc57d", 'q"uote', "tab\there"):
            old = f"contracts/apis/{name}/openapi.json"
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp, {old: self.openapi()})
                self.assertEqual(mod.base_contract_paths(repo, "HEAD"), [old])
                shutil.rmtree(repo / old.rsplit("/", 1)[0])
                new = "contracts/apis/moved/openapi.json"
                self.write(repo, new, self.openapi(drop_name=True))
                result = self.cli("--root", repo, "--declared", repo / new, "--observed", repo / new,
                                  "--base-ref", "HEAD")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("breaking change requires a contract version increase", result.stdout)

    def test_makefile_step_covers_every_contract_directory(self):
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        recipe = [line for line in makefile.splitlines()
                  if "check-api-contract-drift.py" in line and not line.lstrip().startswith("#")]
        self.assertEqual([line.strip() for line in recipe],
                         ["python3 scripts/ci/check-api-contract-drift.py --all"])
        self.assertNotIn("contracts/apis/", "\n".join(recipe))
        result = self.cli("--all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        kept = mod.contract_tree.files(ROOT)
        directories = sorted(p.name for p in (ROOT / "contracts/apis").iterdir()
                             if p.is_dir() and not mod.contract_tree.only_ignored(ROOT, p, kept))
        self.assertTrue(directories)
        for name in directories:
            self.assertRegex(result.stdout, rf"== contracts/apis/{name}/(openapi|contract)\.json")

    def test_discovery_rejects_incomplete_directories(self):
        cases = {"no contract": ({"observed-additive.json": self.openapi()}, "no declared contract"),
                 "readme only": ({}, "no declared contract"),
                 "both names": ({"openapi.json": self.openapi(), "contract.json": self.openapi("Other")},
                               "keep exactly one")}
        for name, (files, message) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                self.write(Path(tmp), "contracts/apis/ok/openapi.json", self.openapi("Ok"))
                (Path(tmp) / "contracts/apis/bad").mkdir()
                (Path(tmp) / "contracts/apis/bad/README.md").write_text("x")
                for filename, doc in files.items():
                    self.write(Path(tmp), f"contracts/apis/bad/{filename}", doc)
                result = self.cli("--all", "--root", tmp)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(message, result.stderr)

    def test_discovery_rejects_duplicate_titles_and_runs_the_rule_per_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                        "contracts/apis/b/openapi.json": self.openapi("B")})
            self.write(repo, "contracts/apis/b/openapi.json", self.openapi("B", drop_name=True))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("contracts/apis/b/openapi.json", result.stdout)
            self.assertIn("breaking change requires a contract version increase", result.stdout)
            self.write(repo, "contracts/apis/b/openapi.json", self.openapi("A"))
            result = self.cli("--all", "--root", repo)
            self.assertEqual(result.returncode, 2)
            self.assertIn("duplicates", result.stderr)

    def test_base_ref_never_reaches_a_shell(self):
        evil = "x'; echo INJECT; '"
        if shutil.which("make"):
            dry = subprocess.run(["make", "-n", "validate"], cwd=ROOT, capture_output=True, text=True,
                                 check=False, env={**os.environ, "API_CONTRACT_BASE_REF": evil})
            self.assertNotIn("INJECT", dry.stdout)
            self.assertIn("check-api-contract-drift.py --all", dry.stdout)
        real = self.cli("--all", env={"API_CONTRACT_BASE_REF": evil})
        self.assertEqual(real.returncode, 2, real.stdout)
        self.assertIn("does not resolve", real.stderr)
        self.assertNotEqual(real.stdout.strip(), "INJECT")

    def test_ci_passes_the_base_ref_only_as_environment(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        lines = [line for line in ci.splitlines() if "API_CONTRACT_BASE_REF" in line]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line.strip(), r"^(# .*|API_CONTRACT_BASE_REF: .*)$")

    def test_renamed_contract_is_compared_against_its_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/old/openapi.json": self.openapi("Source")})
            self.git(repo, "mv", "contracts/apis/old", "contracts/apis/new")
            self.write(repo, "contracts/apis/new/openapi.json", self.openapi("Source", drop_name=True))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("treated as a rename", result.stdout)
            self.assertIn("breaking change requires a contract version increase", result.stdout)
            self.assertIn("renamed from contracts/apis/old/openapi.json", result.stdout)
            self.write(repo, "contracts/apis/new/openapi.json", self.openapi("Source", "2.0.0", True))
            self.assertEqual(self.cli("--all", "--root", repo, "--base-ref", "HEAD").returncode, 0)

    def test_retitled_rename_is_compared_and_ack_names_the_pair(self):
        pair = "contracts/apis/old/openapi.json=contracts/apis/new/openapi.json"
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/old/openapi.json": self.openapi("Source")})
            self.git(repo, "mv", "contracts/apis/old", "contracts/apis/new")
            self.write(repo, "contracts/apis/new/openapi.json", self.openapi("Renamed source", drop_name=True))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("WARNING: base contract contracts/apis/old/openapi.json no longer exists", result.stdout)
            self.assertIn("breaking change requires a contract version increase", result.stdout)
            self.assertIn(f"--allow-new-contract {pair}", result.stdout)
            for kwargs in ({"args": ("--allow-new-contract", pair)},
                           {"env": {"API_CONTRACT_ALLOW_NEW": pair}}):
                ok = self.cli("--all", "--root", repo, "--base-ref", "HEAD", *kwargs.get("args", ()),
                              env=kwargs.get("env"))
                self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
                self.assertIn(f"skipped by acknowledgement {pair}", ok.stdout)
            # A retitled rename that honours the version rule needs no acknowledgement at all.
            self.write(repo, "contracts/apis/new/openapi.json", self.openapi("Renamed source", "2.0.0", True))
            ok = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_title_swap_cannot_hide_a_breaking_move(self):
        # Move A under a new title with a breaking change, and add C carrying A's old title.
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                        "contracts/apis/other/openapi.json": self.openapi("Other")})
            self.git(repo, "mv", "contracts/apis/a", "contracts/apis/a2")
            self.write(repo, "contracts/apis/a2/openapi.json", self.openapi("A moved", drop_name=True))
            self.write(repo, "contracts/apis/c/openapi.json", self.openapi("A"))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            a2 = result.stdout.split("== contracts/apis/a2/openapi.json")[1].split("== ")[0]
            self.assertIn("VERSION: FAIL", a2)
            self.assertIn("possible successor from contracts/apis/a/openapi.json", a2)
            c = result.stdout.split("== contracts/apis/c/openapi.json")[1].split("== ")[0]
            self.assertIn("treated as a rename", c)
            self.assertIn("VERSION: PASS", c)
            # The base whose path survived is not a candidate for the new paths.
            self.assertNotIn("from contracts/apis/other/openapi.json", result.stdout)
            self.write(repo, "contracts/apis/a2/openapi.json", self.openapi("A moved", "2.0.0", True))
            ok = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_decoy_at_the_old_path_cannot_hide_a_breaking_move(self):
        # S3b: move A to x under a new title, break it at the same version, and put an unrelated
        # C (other title, high version) at A's old path. A's title is gone, so x is compared to A.
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A")})
            self.write(repo, "contracts/apis/x/openapi.json", self.openapi("X", drop_name=True))
            self.write(repo, "contracts/apis/a/openapi.json", self.openapi("C", "9.0.0"))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            x = result.stdout.split("== contracts/apis/x/openapi.json")[1].split("== ")[0]
            self.assertIn("VERSION: FAIL", x)
            self.assertIn("possible successor from contracts/apis/a/openapi.json", x)
            self.write(repo, "contracts/apis/x/openapi.json", self.openapi("X", "2.0.0", True))
            ok = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_decoy_keeping_path_and_title_is_the_documented_residual_limit(self):
        # S3: the decoy keeps BOTH A's path and A's title, so under the (path, title) identity
        # model A is continued at its path (and must honour the version rule there); the
        # retitled copy at a new path is a new contract. Documented limit, asserted so a change
        # in behaviour is noticed.
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A")})
            self.write(repo, "contracts/apis/x/openapi.json", self.openapi("X", drop_name=True))
            self.write(repo, "contracts/apis/a/openapi.json", self.openapi("A", "9.0.0"))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("new at the base ref", result.stdout)
            # The decoy itself is still held to the version rule at A's path.
            self.write(repo, "contracts/apis/a/openapi.json", self.openapi("A", drop_name=True))
            self.assertEqual(self.cli("--all", "--root", repo, "--base-ref", "HEAD").returncode, 1)

    def test_stale_branch_compares_against_its_fork_point(self):
        # main gains contract z after the branch forked; the branch adds n. z must not look
        # "gone" (merge-base is used for renames/removals), so n is simply new.
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A")})
            self.git(repo, "branch", "-q", "-M", "main")
            self.git(repo, "checkout", "-q", "-b", "feature")
            self.git(repo, "checkout", "-q", "main")
            self.write(repo, "contracts/apis/z/openapi.json", self.openapi("Z"))
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", "z on main")
            self.git(repo, "checkout", "-q", "feature")
            self.write(repo, "contracts/apis/n/openapi.json", self.openapi("N", drop_name=True))
            result = self.cli("--all", "--root", repo, "--base-ref", "main")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("contracts/apis/z/", result.stdout)
            self.assertIn("new at the base ref", result.stdout)

    def test_acknowledgement_is_scoped_to_one_base_new_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                        "contracts/apis/b/openapi.json": self.openapi("B")})
            self.git(repo, "rm", "-q", "-r", "contracts/apis/a", "contracts/apis/b")
            self.write(repo, "contracts/apis/n/openapi.json", self.openapi("N", drop_name=True))
            a_pair = "contracts/apis/a/openapi.json=contracts/apis/n/openapi.json"
            b_pair = "contracts/apis/b/openapi.json=contracts/apis/n/openapi.json"
            only_a = self.cli("--all", "--root", repo, "--base-ref", "HEAD", "--allow-new-contract", a_pair)
            self.assertEqual(only_a.returncode, 1, only_a.stdout + only_a.stderr)
            self.assertIn("possible successor from contracts/apis/b/openapi.json", only_a.stdout)
            self.assertNotIn("possible successor from contracts/apis/a/openapi.json", only_a.stdout)
            both = self.cli("--all", "--root", repo, "--base-ref", "HEAD",
                            env={"API_CONTRACT_ALLOW_NEW": f"{a_pair},{b_pair}"})
            # Both comparisons are settled, but one new contract replaces only one removed contract.
            self.assertEqual(both.returncode, 1, both.stdout + both.stderr)
            self.assertNotIn("VERSION: FAIL", both.stdout)
            self.assertEqual(both.stdout.count("API contract removed"), 1, both.stdout)
            self.write(repo, "contracts/apis/m/openapi.json", self.openapi("M", "2.0.0"))
            two = self.cli("--all", "--root", repo, "--base-ref", "HEAD",
                           env={"API_CONTRACT_ALLOW_NEW": f"{a_pair},{b_pair}"})
            self.assertEqual(two.returncode, 0, two.stdout + two.stderr)
            shutil.rmtree(repo / "contracts/apis/m")
            reversed_pair = "contracts/apis/n/openapi.json=contracts/apis/a/openapi.json"
            wrong = self.cli("--all", "--root", repo, "--base-ref", "HEAD", "--allow-new-contract", reversed_pair)
            self.assertEqual(wrong.returncode, 1, wrong.stdout)
            self.assertIn(f"acknowledgement {reversed_pair} matched no comparison", wrong.stderr)
            for bad in ("contracts/apis/n/openapi.json", "contracts/apis/a/openapi.json",
                        "contracts/apis/a/v2/openapi.json=contracts/apis/n/openapi.json",
                        "contracts/apis/n/openapi.json=contracts/apis/n/openapi.json"):
                with self.subTest(ack=bad):
                    result = self.cli("--all", "--root", repo, "--base-ref", "HEAD", "--allow-new-contract", bad)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertIn("must be BASE=NEW", result.stderr)

    def test_nested_and_unrecognized_contract_files_fail(self):
        cases = {"contracts/apis/ok/v2/openapi.json": "nested file below a contract directory",
                 "contracts/apis/ok/v2/contract.json": "nested file below a contract directory",
                 "contracts/apis/stray.json": "contract-like file the gate does not read",
                 "contracts/apis/ok/openapi-v2.json": "contract-like file the gate does not read",
                 "contracts/apis/ok/openapi.yaml": "contract-like file the gate does not read",
                 "contracts/apis/ok/contract.YML": "contract-like file the gate does not read",
                 "contracts/apis/ok/observed-additive.JSON": "contract-like file the gate does not read",
                 "contracts/apis/ok/Records.Json": "contract-like file the gate does not read",
                 "contracts/apis/stray.yaml": "contract-like file the gate does not read"}
        for relative, message in cases.items():
            with self.subTest(path=relative), tempfile.TemporaryDirectory() as tmp:
                self.write(Path(tmp), "contracts/apis/ok/openapi.json", self.openapi("Ok"))
                self.write(Path(tmp), relative, self.openapi("Nested"))
                result = self.cli("--all", "--root", tmp)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(f"ERROR: {relative}: {message}", result.stderr)
                self.assertIn("== contracts/apis/ok/openapi.json", result.stdout)  # others still checked
        with tempfile.TemporaryDirectory() as tmp:  # notes such as README.md stay allowed
            self.write(Path(tmp), "contracts/apis/ok/openapi.json", self.openapi("Ok"))
            (Path(tmp) / "contracts/apis/ok/README.md").write_text("notes")
            (Path(tmp) / "contracts/apis/ok/README-ko.md").write_text("notes")
            self.assertEqual(self.cli("--all", "--root", tmp).returncode, 0)

    def test_every_invalid_declared_contract_is_reported_with_its_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, "contracts/apis/good/openapi.json", self.openapi("Good"))
            (root / "contracts/apis/broken").mkdir(parents=True)
            (root / "contracts/apis/broken/openapi.json").write_text("{not json")
            untitled = self.openapi("x")
            del untitled["info"]["title"]
            self.write(root, "contracts/apis/untitled/contract.json", untitled)
            result = self.cli("--all", "--root", tmp)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("ERROR: contracts/apis/broken/openapi.json: invalid declared contract", result.stderr)
            self.assertIn("ERROR: contracts/apis/untitled/contract.json: invalid declared contract: info/title",
                          result.stderr)
            self.assertIn("== contracts/apis/good/openapi.json", result.stdout)
            self.assertNotIn("ALL:", result.stdout)

    def test_real_repository_passes_against_its_own_head(self):
        result = self.cli("--all", "--base-ref", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ALL:", result.stdout)
        self.assertNotIn("ERROR", result.stderr)

    def run_all(self, repo, *args, ref="HEAD"):
        return self.cli("--all", "--root", repo, "--base-ref", ref, *args)

    def two_contracts(self, tmp):
        return self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                    "contracts/apis/b/openapi.json": self.openapi("B")})

    def assert_removed(self, result, path="contracts/apis/a/openapi.json", status=1):
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertIn(f"FAIL: {path}: API contract removed: expected", result.stdout)
        self.assertIn("actual: no", result.stdout)
        self.assertNotIn("ALL:", result.stdout)

    def test_deleting_a_contract_directory_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis/a")
            self.assert_removed(self.run_all(repo))

    def test_deleting_every_contract_directory_reports_each(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis")
            result = self.run_all(repo)
            for name in ("a", "b"):
                self.assert_removed(result, f"contracts/apis/{name}/openapi.json", status=2)

    def test_partial_removals_fail(self):
        contract = "contracts/apis/a/openapi.json"
        no_operations = self.openapi("A", "2.0.0")
        no_operations["paths"] = {}
        for label, content in {"file removed": None, "empty file": "", "empty object": "{}",
                               "unparsable": "{not json", "no operations": json.dumps(no_operations)}.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                repo = self.two_contracts(tmp)
                (repo / "contracts/apis/a/README.md").write_text("stays")
                if content is None:
                    (repo / contract).unlink()
                else:
                    (repo / contract).write_text(content)
                result = self.run_all(repo)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("contracts/apis/a", result.stderr)
                if content is None:
                    self.assert_removed(result, status=2)

    def test_one_new_contract_cannot_succeed_two_removed_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis/a")
            shutil.rmtree(repo / "contracts/apis/b")
            self.write(repo, "contracts/apis/c/openapi.json", self.openapi("C", "2.0.0"))
            result = self.run_all(repo)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count("API contract removed"), 1, result.stdout)
            self.write(repo, "contracts/apis/d/openapi.json", self.openapi("D", "2.0.0"))
            ok = self.run_all(repo)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_successors_are_matched_one_to_one_in_any_order(self):
        # c can succeed a or b, d only a: a greedy a->c would wrongly leave b without one.
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                        "contracts/apis/b/openapi.json": self.openapi("B", "3.0.0")})
            shutil.rmtree(repo / "contracts/apis/a")
            shutil.rmtree(repo / "contracts/apis/b")
            self.write(repo, "contracts/apis/c/openapi.json", self.openapi("C", "3.0.0"))
            self.write(repo, "contracts/apis/d/openapi.json", self.openapi("D", "1.0.0"))
            result = self.run_all(repo)
            self.assertNotIn("API contract removed", result.stdout)

    def test_an_existing_contract_is_not_a_successor(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis/a")
            self.write(repo, "contracts/apis/b/openapi.json", self.openapi("A", "2.0.0"))
            self.assert_removed(self.run_all(repo))

    def test_an_incompatible_rename_is_also_a_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            self.git(repo, "mv", "contracts/apis/a", "contracts/apis/a2")
            self.write(repo, "contracts/apis/a2/openapi.json", self.openapi("A", drop_name=True))
            self.assert_removed(self.run_all(repo))

    def test_removal_is_measured_from_the_fork_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            self.git(repo, "branch", "-q", "-M", "main")
            self.git(repo, "checkout", "-q", "-b", "feature")
            self.git(repo, "checkout", "-q", "main")
            self.write(repo, "contracts/apis/z/openapi.json", self.openapi("Z"))
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", "added on main")
            self.git(repo, "checkout", "-q", "feature")
            ok = self.run_all(repo, ref="main")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.git(repo, "rm", "-q", "-r", "contracts/apis/a")
            self.git(repo, "commit", "-q", "-m", "remove a")
            self.assert_removed(self.run_all(repo, ref="main"))

    def test_unreadable_base_state_of_a_removed_contract_fails_closed(self):
        for content in ("{not json", "{}", ""):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                self.write(repo, "contracts/apis/b/openapi.json", self.openapi("B"))
                (repo / "contracts/apis/a").mkdir()
                (repo / "contracts/apis/a/openapi.json").write_text(content)
                self.git(repo, "init", "-q")
                self.git(repo, "add", ".")
                self.git(repo, "commit", "-q", "-m", "base")
                shutil.rmtree(repo / "contracts/apis/a")
                result = self.run_all(repo)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("contracts/apis/a/openapi.json", result.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis")
            result = self.run_all(repo, ref="no-such-ref")
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("does not resolve", result.stderr)

    def test_deleting_a_checked_in_contract_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            shutil.copytree(ROOT / "contracts/apis", repo / "contracts/apis")
            self.git(repo, "init", "-q")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", "base")
            shutil.rmtree(repo / "contracts/apis/mock-rest")
            self.assert_removed(self.run_all(repo), "contracts/apis/mock-rest/openapi.json")

    def test_acknowledging_a_surviving_contract_keeps_new_free_to_succeed_a_moved_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A"),
                                        "contracts/apis/b/openapi.json": self.openapi("B", "3.0.0")})
            self.git(repo, "mv", "contracts/apis/a", "contracts/apis/a2")
            self.write(repo, "contracts/apis/b/openapi.json", self.openapi("B renamed", "3.0.0"))
            pair = "contracts/apis/b/openapi.json=contracts/apis/a2/openapi.json"
            self.assertIn(f"--allow-new-contract {pair}", self.run_all(repo).stdout)
            result = self.run_all(repo, "--allow-new-contract", pair)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("NOTICE", result.stdout)  # a2 kept a's title

    def test_a_successor_with_another_title_is_announced(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            shutil.rmtree(repo / "contracts/apis/a")
            self.write(repo, "contracts/apis/n/openapi.json", self.openapi("N", "2.0.0"))
            result = self.run_all(repo)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("NOTICE: contracts/apis/n/openapi.json accepted as the successor of removed "
                          "contracts/apis/a/openapi.json, but info.title differs ('A' -> 'N')", result.stdout)

    def test_no_merge_base_fails_closed_instead_of_reporting_a_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.two_contracts(tmp)
            self.git(repo, "branch", "-q", "-M", "main")
            self.git(repo, "checkout", "-q", "--orphan", "feature")  # like a shallow clone: no common commit
            self.git(repo, "commit", "-q", "-m", "unrelated history")
            self.git(repo, "checkout", "-q", "main")
            self.write(repo, "contracts/apis/z/openapi.json", self.openapi("Z"))
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", "added on main")
            self.git(repo, "checkout", "-q", "feature")
            result = self.run_all(repo, ref="main")
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("no merge base of main and HEAD; fetch full history", result.stderr)
            self.assertNotIn("API contract removed", result.stdout)

    def test_genuinely_new_contract_still_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"contracts/apis/a/openapi.json": self.openapi("A")})
            self.write(repo, "contracts/apis/b/openapi.json", self.openapi("B"))
            result = self.cli("--all", "--root", repo, "--base-ref", "HEAD")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("new at the base ref", result.stdout)

    def test_deleting_a_contract_still_referenced_by_a_source_manifest_fails(self):
        onboarding = ROOT / "scripts/ci/check-source-onboarding.py"
        spec = importlib.util.spec_from_file_location("check_source_onboarding", onboarding)
        source = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(source)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, "contracts/apis/a/openapi.json", self.openapi("A"))
            manifest = {"apiContract": {"contract": "contracts/apis/a/openapi.json",
                                        "operationId": "listRecords", "version": "1.0.0"},
                        "sourceClass": "external-api"}
            source.check_api_contract(root, manifest)  # present: the link validates
            (root / "contracts/apis/a/openapi.json").unlink()
            with self.assertRaises(Exception) as caught:
                source.check_api_contract(root, manifest)
            self.assertIn("not found", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
