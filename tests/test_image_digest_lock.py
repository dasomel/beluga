#!/usr/bin/env python3
"""D-UPS-15 (#103): substituting a pinned image digest fails CI.

Every digest-pinned image the charts, plain GitOps manifests and Airflow DAGs deploy must carry the exact
`repo:tag@sha256:` pin recorded in VERSIONS.md (scripts/ci/check-pin-enforcement.py, evaluate_digest_lock). These
tests run the real collection path (helm render of both charts, plain manifests, DAG ast scan) on a temporary copy of
gitops/ in which one digest is replaced by another well-formed digest, and assert that the gate fails.

Evidence class: static/render only. The gate binds the deployed digest to the reviewed source; it does not pull image
bytes. Byte integrity at pull time is enforced by the container runtime (content-addressed digest), not by this test.
"""
import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_lock", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
imm = pin._load_immutability()
VERSIONS = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
OTHER = "sha256:" + "e" * 64

# One site per source kind: a chart value, a chart template (one of two sites of the same image), a DAG literal.
SITES = (
    ("charts/beluga-platform/values.yaml", "grafana/grafana:13.3.0@"),
    ("charts/beluga-data/values.yaml", "trinodb/trino:483@"),
    ("charts/beluga-data/templates/14-flink-jobs.yaml", "ghcr.io/dasomel/beluga-flink:"),
    ("charts/beluga-data/files/dags/dbt_shop_medallion.py", 'image="ghcr.io/dasomel/beluga-dbt:'),
)


def flip(digest: str) -> str:
    """A different, well-formed sha256 digest (only the last hex digit changes)."""
    last = digest[-1]
    return digest[:-1] + ("0" if last != "0" else "1")


class ImageDigestLockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = pin.load_versions_pins(VERSIONS)
        cls.refs = pin.collect_refs(imm)

    def lock_errors(self, refs, versions_text=VERSIONS):
        return pin.evaluate_digest_lock(refs, pin.load_versions_pins(versions_text), imm)

    def collect_from_copy(self, rel: str, marker: str):
        """Copy gitops/, substitute the first digest after `marker` in `rel`, return (refs, old, new)."""
        tmp = Path(tempfile.mkdtemp(prefix="digest-lock-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copytree(ROOT / "gitops", tmp / "gitops")
        path = tmp / "gitops" / rel
        text = path.read_text(encoding="utf-8")
        start = text.index(marker)
        old = DIGEST.search(text, start).group(0)
        line_end = text.index("\n", start)
        self.assertLess(text.index(old, start), line_end, f"{rel}: digest for {marker!r} is not on its line")
        new = flip(old)
        at = text.index(old, start)
        path.write_text(text[:at] + new + text[at + len(old):], encoding="utf-8")
        with patch.object(imm, "GITOPS_ROOT", tmp / "gitops"):
            return pin.collect_refs(imm), old, new

    def test_repository_passes_and_every_deployed_image_is_digest_locked(self):
        self.assertGreaterEqual(len(self.refs), 26)
        self.assertTrue(all(imm.parse_ref(ref)[2] for ref in self.refs), "every deployed image is digest-pinned")
        self.assertEqual(self.lock_errors(self.refs), [])

    def test_substituting_any_deployed_digest_fails(self):
        for ref in sorted(self.refs):
            with self.subTest(ref=ref):
                repo, _tag, digest = imm.parse_ref(ref)
                changed = (self.refs - {ref}) | {ref.replace(digest, flip(digest))}
                errors = self.lock_errors(changed)
                self.assertTrue(any(f"image {repo}:" in e and "digest substitution" in e for e in errors), errors)

    def test_substitution_in_each_source_kind_fails_through_real_collection(self):
        for rel, marker in SITES:
            with self.subTest(source=rel):
                refs, old, new = self.collect_from_copy(rel, marker)
                self.assertTrue(any(new in ref for ref in refs), f"{rel}: substituted digest was not collected")
                errors = self.lock_errors(refs)
                self.assertTrue(any(new in e and "digest substitution" in e for e in errors), errors)
                self.assertFalse(any(old in e and "substitution" not in e for e in errors), errors)

    def test_versions_only_digest_change_fails(self):
        trino = next(ref for ref in self.refs if ref.startswith("trinodb/trino:"))
        digest = imm.parse_ref(trino)[2]
        self.assertEqual(VERSIONS.count(digest), 1)
        errors = self.lock_errors(self.refs, VERSIONS.replace(digest, flip(digest)))
        self.assertTrue(any(trino in e and "digest substitution" in e for e in errors), errors)

    def test_versions_row_without_digest_fails(self):
        """Before D-UPS-15 eight rows kept the digest only in the notes column, so nothing compared it."""
        grafana = next(ref for ref in self.refs if ref.startswith("grafana/grafana:"))
        unpinned = VERSIONS.replace(f"`{grafana}`", "`" + grafana.split("@", 1)[0] + "`")
        self.assertNotEqual(unpinned, VERSIONS)
        errors = self.lock_errors(self.refs, unpinned)
        self.assertTrue(any(grafana in e and "not recorded" in e for e in errors), errors)

    def test_second_recorded_digest_for_a_deployed_tag_fails(self):
        trino = next(ref for ref in self.refs if ref.startswith("trinodb/trino:"))
        repo_tag = trino.split("@", 1)[0]
        errors = self.lock_errors(self.refs, VERSIONS + f"\n| Extra | x | `{repo_tag}@{OTHER}` | MIT | |\n")
        self.assertTrue(any("different digests" in e and repo_tag in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
