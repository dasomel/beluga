#!/usr/bin/env python3
"""Regression tests for scripts/ci/check-quarantine.py (D-UPS-26, #103).

Fixtures are tiny temporary repository roots. Per ecosystem: an entry that exactly matches a
pinned input fails, and a near miss (other version, digest or name) passes. Schema failures:
unknown keys and ecosystems, missing reason/source/date/issue, bad digest/date/version forms,
fields an ecosystem does not take, duplicates, duplicate YAML keys. The real repository passes
with its reviewed list, and quarantining a real pin of the repository (a "yanked" version)
makes the gate fail: the criterion-8 negative test of #103.
"""
import importlib.util
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "check-quarantine.py"
spec = importlib.util.spec_from_file_location("check_quarantine", SCRIPT)
mod = importlib.util.module_from_spec(spec)
sys.modules["check_quarantine"] = mod
spec.loader.exec_module(mod)

SHA_A = "a" * 63 + "1"
SHA_B = "b" * 63 + "2"
IMG_DIGEST = "c" * 63 + "3"
WHEEL_HASH = "d" * 63 + "4"
ACTION_SHA = "1d88384fd173af6ecb012dfd0264a306b711241a"
LOCK_URL = "https://github.com/example/proj/releases/download/v1.2.3/manifest.yaml"

FIXTURE = {
    "configs/upstream-artifacts.sha256": f"# lock\n{SHA_A}  {LOCK_URL}\n",
    "VERSIONS.md": f"| Thing | 1.0 | `example/thing:1.0@sha256:{IMG_DIGEST}` | Apache-2.0 | - |\n",
    "images/app/Dockerfile": "FROM python:3.12-slim@sha256:" + "e" * 64 + "\n",
    "gitops/values/app.yaml": "image:\n  repository: quay.io/org/tool\n  tag: v2.0.0\n",
    "scripts/run.sh": "#!/bin/sh\nkubectl run probe --image=docker.io/library/busybox:1.36 -- true\n",
    "requirements-ci.txt": (f"PyYAML==6.0.3 \\\n    --hash=sha256:{WHEEL_HASH}\n"
                            "zope.interface[test]==7.2 ; python_version >= '3.10'\n"),
    "gitops/charts/x/files/pylock/svc.constraints": "Requests==2.32.3\n",
    "tools/pylock.toml": 'lock-version = "1.0"\n[[packages]]\nname = "Flask_Login"\nversion = "0.6.3"\n',
    "manager/package-lock.json": textwrap.dedent("""\
        {"name": "m", "lockfileVersion": 3, "packages": {
          "": {"name": "m", "version": "0.1.0"},
          "node_modules/left-pad": {"version": "1.3.0"},
          "node_modules/@scope/lib": {"version": "2.0.1"},
          "node_modules/alias-x": {"name": "real-x", "version": "4.5.6"},
          "node_modules/ws-link": {"link": true}
        }}
        """),
    ".github/workflows/ci.yml": textwrap.dedent(f"""\
        jobs:
          a:
            steps:
              - uses: actions/checkout@{ACTION_SHA} # v7
              - name: x
                uses: "Owner/Tool/sub@{'f' * 40}"
        """),
    "docs/notes.md": f"`left-pad@1.3.0` and {SHA_B} are prose, not pins\n",
    "README.md": "pin example/thing:9.9 is prose\n",
}

BASE = {"reason": "yanked upstream", "source": "GHSA-xxxx-yyyy-zzzz", "date": "2026-12-14", "issue": "#103"}


def make_repo(tmp: str, entries_yaml: str = "entries: []\n", extra: dict | None = None) -> Path:
    root = Path(tmp)
    for rel, text in {**FIXTURE, **(extra or {})}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "policies").mkdir(exist_ok=True)
    (root / "policies" / "quarantine.yaml").write_text(entries_yaml, encoding="utf-8")
    return root


def entry_yaml(**fields) -> str:
    lines = []
    items = [(k, v) for k, v in {**fields, **{k: v for k, v in BASE.items() if k not in fields}}.items()
             if v is not None]
    for i, (key, value) in enumerate(items):
        lead = "  - " if i == 0 else "    "
        lines.append(f"{lead}{key}: {value!r}" if isinstance(value, str) else f"{lead}{key}: {value}")
    return "entries:\n" + "\n".join(lines) + "\n"


class QuarantineFixtureTest(unittest.TestCase):
    def run_gate(self, entries_yaml: str, extra: dict | None = None) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, entries_yaml, extra)
            errors, _, _ = mod.check(root)
            return errors

    def assertFails(self, needle: str, **fields):
        errors = self.run_gate(entry_yaml(**fields))
        self.assertTrue(any("still pinned" in e and needle in e for e in errors), errors)

    def assertPasses(self, **fields):
        self.assertEqual(self.run_gate(entry_yaml(**fields)), [])

    def test_empty_list_passes(self):
        self.assertEqual(self.run_gate("entries: []\n"), [])

    # upstream-artifact
    def test_upstream_url_match_fails(self):
        self.assertFails("configs/upstream-artifacts.sha256:2 (lock entry)", ecosystem="upstream-artifact", name=LOCK_URL)

    def test_upstream_digest_match_fails(self):
        self.assertFails("configs/upstream-artifacts.sha256:2", ecosystem="upstream-artifact",
                         name="https://example.org/other.yaml", digest=f"sha256:{SHA_A}")

    def test_upstream_near_miss_passes(self):
        self.assertPasses(ecosystem="upstream-artifact", name=LOCK_URL.replace("v1.2.3", "v1.2.4"),
                          digest=f"sha256:{SHA_B}")
        self.assertPasses(ecosystem="upstream-artifact", name=LOCK_URL[:-5])  # prefix of a pinned URL

    # oci-image
    def test_oci_digest_match_fails(self):
        self.assertFails("VERSIONS.md:1", ecosystem="oci-image", name="example/thing", digest=f"sha256:{IMG_DIGEST}")

    def test_oci_tag_match_fails(self):
        self.assertFails("VERSIONS.md:1", ecosystem="oci-image", name="example/thing", version="1.0")
        self.assertFails("scripts/run.sh:2", ecosystem="oci-image", name="busybox", version="1.36")
        self.assertFails("scripts/run.sh:2", ecosystem="oci-image", name="docker.io/library/busybox", version="1.36")

    def test_oci_near_miss_passes(self):
        self.assertPasses(ecosystem="oci-image", name="example/thing", version="1.0.1")
        self.assertPasses(ecosystem="oci-image", name="example/thing", version="1")  # tag prefix
        self.assertPasses(ecosystem="oci-image", name="thing", version="1.0")  # repository suffix
        self.assertPasses(ecosystem="oci-image", name="example/thing", digest=f"sha256:{SHA_B}")
        self.assertPasses(ecosystem="oci-image", name="example/thing", version="9.9")  # only in README prose
        self.assertPasses(ecosystem="oci-image", name="quay.io/busybox", version="1.36")  # other registry

    # pypi
    def test_pypi_match_fails(self):
        self.assertFails("requirements-ci.txt:1", ecosystem="pypi", name="pyyaml", version="6.0.3")
        self.assertFails("requirements-ci.txt:3", ecosystem="pypi", name="zope-interface", version="7.2")
        self.assertFails("svc.constraints:1", ecosystem="pypi", name="requests", version="2.32.3")
        self.assertFails("tools/pylock.toml ([[packages]])", ecosystem="pypi", name="flask-login", version="0.6.3")

    def test_pypi_hash_match_fails(self):
        self.assertFails("requirements-ci.txt:2", ecosystem="pypi", name="pyyaml", version="6.0.4",
                         digest=f"sha256:{WHEEL_HASH}")

    def test_pypi_near_miss_passes(self):
        self.assertPasses(ecosystem="pypi", name="pyyaml", version="6.0.2")
        self.assertPasses(ecosystem="pypi", name="pyyaml", version="6.0")  # version prefix
        self.assertPasses(ecosystem="pypi", name="yaml", version="6.0.3")

    def test_pypi_inline_pin_fails(self):
        errors = self.run_gate(entry_yaml(ecosystem="pypi", name="psycopg2-binary", version="2.9.10"),
                               {"images/app/install.sh": "pip " + "install psycopg2_binary==2.9.10\n"})  # split: not a real install
        self.assertTrue(any("images/app/install.sh:1" in e for e in errors), errors)

    # npm
    def test_npm_match_fails(self):
        self.assertFails("node_modules/left-pad", ecosystem="npm", name="left-pad", version="1.3.0")
        self.assertFails("node_modules/@scope/lib", ecosystem="npm", name="@scope/lib", version="2.0.1")
        self.assertFails("node_modules/alias-x", ecosystem="npm", name="real-x", version="4.5.6")

    def test_npm_near_miss_passes(self):
        self.assertPasses(ecosystem="npm", name="left-pad", version="1.3.1")
        self.assertPasses(ecosystem="npm", name="pad", version="1.3.0")
        self.assertPasses(ecosystem="npm", name="lib", version="2.0.1")

    def test_npm_lockfile_v1_fails_closed(self):
        errors = self.run_gate("entries: []\n", {"manager/package-lock.json": '{"lockfileVersion": 1, "dependencies": {}}'})
        self.assertTrue(any("lockfileVersion 1" in e for e in errors), errors)

    # github-action
    def test_action_match_fails(self):
        self.assertFails(".github/workflows/ci.yml:4", ecosystem="github-action", name="actions/checkout",
                         version=ACTION_SHA)
        self.assertFails(".github/workflows/ci.yml:6", ecosystem="github-action", name="owner/tool/sub",
                         version="f" * 40)

    def test_action_near_miss_passes(self):
        self.assertPasses(ecosystem="github-action", name="actions/checkout", version="0" + ACTION_SHA[1:])
        self.assertPasses(ecosystem="github-action", name="actions/setup-python", version=ACTION_SHA)

    def test_prose_is_not_a_pin(self):
        self.assertPasses(ecosystem="oci-image", name="example/thing", digest=f"sha256:{SHA_B}")
        self.assertPasses(ecosystem="upstream-artifact", name="https://example.org/x", digest=f"sha256:{SHA_B}")

    def test_error_names_entry_file_and_reason(self):
        errors = self.run_gate(entry_yaml(ecosystem="npm", name="left-pad", version="1.3.0"))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("policies/quarantine.yaml: entries[0] (npm left-pad@1.3.0; reason: yanked upstream", errors[0])
        self.assertIn("manager/package-lock.json", errors[0])


class QuarantineSchemaTest(unittest.TestCase):
    def errors(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, text)
            return mod.load_list(root)[1]

    def assertSchemaError(self, needle: str, text: str):
        errors = self.errors(text)
        self.assertTrue(any(needle in e for e in errors), errors)

    def test_valid_entry_has_no_schema_error(self):
        self.assertEqual(self.errors(entry_yaml(ecosystem="npm", name="x", version="1.0.0")), [])

    def test_missing_list_and_file(self):
        self.assertSchemaError("`entries` must be a list", "{}\n")
        self.assertSchemaError("unknown top-level key 'extra'", "entries: []\nextra: 1\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp)
            (root / "policies" / "quarantine.yaml").unlink()
            self.assertTrue(any("missing" in e for e in mod.load_list(root)[1]))

    def test_unknown_key_and_ecosystem(self):
        self.assertSchemaError("unknown key 'severity'", entry_yaml(ecosystem="npm", name="x", version="1.0.0",
                                                                     severity="high"))
        self.assertSchemaError("unknown ecosystem 'maven'", entry_yaml(ecosystem="maven", name="x", version="1"))

    def test_missing_required_fields(self):
        for key in ("reason", "source", "date", "issue"):
            with self.subTest(key=key):
                self.assertSchemaError(f"`{key}` is required",
                                       entry_yaml(ecosystem="npm", name="x", version="1.0.0", **{key: None}))
        self.assertSchemaError("`reason` is required", entry_yaml(ecosystem="npm", name="x", version="1.0.0", reason=" "))

    def test_bad_forms(self):
        cases = [
            ("must be sha256:<64 lowercase hex>", dict(ecosystem="oci-image", name="a/b", digest="sha256:abc")),
            ("must be sha256:<64 lowercase hex>", dict(ecosystem="oci-image", name="a/b", digest="A" * 64)),
            ("not a valid YYYY-MM-DD date", dict(ecosystem="npm", name="x", version="1.0.0", date="2026-13-01")),
            ("not a valid YYYY-MM-DD date", dict(ecosystem="npm", name="x", version="1.0.0", date="14/12/2026")),
            ("`issue`", dict(ecosystem="npm", name="x", version="1.0.0", issue="103")),
            ("not an exact npm version", dict(ecosystem="npm", name="x", version="^1.0.0")),
            ("not an exact pypi version", dict(ecosystem="pypi", name="x", version=">=1.0")),
            ("not an exact pypi version", dict(ecosystem="pypi", name="x", version="1.*")),
            ("full 40-hex commit SHA", dict(ecosystem="github-action", name="a/b", version="v4")),
            ("not an exact upstream-artifact name", dict(ecosystem="upstream-artifact", name="http://x/y")),
            ("not an exact oci-image name", dict(ecosystem="oci-image", name="a/b*", version="1")),
            ("must be a quoted string", "entries:\n  - ecosystem: pypi\n    name: x\n    version: 1.20\n"
             "    reason: r\n    source: s\n    date: 2026-12-14\n    issue: '#1'\n"),
        ]
        for needle, fields in cases:
            with self.subTest(needle=needle, fields=fields):
                self.assertSchemaError(needle, fields if isinstance(fields, str) else entry_yaml(**fields))

    def test_identity_fields_per_ecosystem(self):
        self.assertSchemaError("`version` is not allowed for ecosystem upstream-artifact",
                               entry_yaml(ecosystem="upstream-artifact", name=LOCK_URL, version="1.2.3"))
        self.assertSchemaError("`digest` is not allowed for ecosystem npm",
                               entry_yaml(ecosystem="npm", name="x", version="1.0.0", digest=f"sha256:{SHA_A}"))
        self.assertSchemaError("`version` is required for ecosystem pypi", entry_yaml(ecosystem="pypi", name="x"))
        self.assertSchemaError("oci-image needs `version` (tag) or `digest`", entry_yaml(ecosystem="oci-image", name="a/b"))

    def test_duplicates(self):
        one = entry_yaml(ecosystem="pypi", name="PyYAML", version="6.0.3")
        two = entry_yaml(ecosystem="pypi", name="pyyaml", version="6.0.3").replace("entries:\n", "")
        self.assertSchemaError("duplicates entries[0]", one + two)
        self.assertSchemaError("duplicate key 'name'",
                               entry_yaml(ecosystem="npm", name="x", version="1.0.0") + "    name: 'y'\n")

    def test_unquoted_yaml_date_is_accepted(self):
        text = ("entries:\n  - ecosystem: npm\n    name: x\n    version: '1.0.0'\n    reason: r\n    source: s\n"
                "    date: 2026-12-14\n    issue: '#1'\n")
        self.assertEqual(self.errors(text), [])


class RealRepositoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.errors, cls.scan, cls.count = mod.check(mod.REPO_ROOT, require_sources=True)

    def test_reviewed_list_passes(self):
        self.assertEqual(self.errors, [])

    def test_builtin_self_test_passes(self):
        self.assertEqual(mod.self_test(self.scan), [])

    def test_yanked_real_version_fails_the_gate(self):
        """Criterion 8 of #103: adding a real pinned version to the list makes the gate fail."""
        pins = mod.real_pins(self.scan)
        self.assertEqual({k.split("-digest")[0] for k in pins}, set(mod.ECOSYSTEMS))
        for label, entry in sorted(pins.items()):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                listing = Path(tmp) / "quarantine.yaml"
                listing.write_text(entry_yaml(**entry), encoding="utf-8")
                errors, _, n = mod.check(mod.REPO_ROOT, listing, scan=self.scan)
                self.assertEqual(n, 1)
                self.assertTrue(any("still pinned" in e for e in errors), (label, errors))


if __name__ == "__main__":
    unittest.main()
