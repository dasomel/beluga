#!/usr/bin/env python3
"""D-UPS-16 (#103): substituting a Dockerfile base digest fails CI.

Every external base of every Dockerfile in the repository (`FROM`, `COPY --from=`, `RUN --mount=...,from=`) must equal
the `<Dockerfile path> FROM <repo:tag@sha256:...>` record in a VERSIONS.md table row
(scripts/ci/check-pin-enforcement.py, scan_dockerfiles). These tests copy the real Dockerfiles and VERSIONS.md into a
temporary root, change one base or one record, and run the real scan.

Evidence class: static only. The gate binds the Dockerfile text to the reviewed record; it does not pull the base
image. BuildKit verifies pulled content against the digest at build time. `--build-arg` overrides passed by repository
build invocations and ONBUILD are covered by tests/test_build_override_lock.py (D-UPS-18).
"""
import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_base", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
VERSIONS = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
FROM_PIN = re.compile(r"^FROM (?P<ref>\S+@(?P<digest>sha256:[0-9a-f]{64}))", re.M)
# The Dockerfiles and external bases present when D-UPS-16 landed (file -> external FROM line count).
EXPECTED = {
    "demo/clickstream-gen/Dockerfile": 1,
    "images/debezium-connect/Dockerfile": 1,
    "images/dbt/Dockerfile": 1,
    "images/flink/Dockerfile": 1,
    "manager/packages/domain-api/Dockerfile": 2,
    "manager/packages/web/Dockerfile": 2,
}


def flip(digest: str) -> str:
    return digest[:-1] + ("0" if digest[-1] != "0" else "1")


class DockerfileBaseLockTests(unittest.TestCase):
    def copy_tree(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="base-lock-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for rel in EXPECTED:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, tmp / rel)
        return tmp

    def scan(self, root: Path, versions: str = VERSIONS) -> list[str]:
        return pin.scan_dockerfiles(root, versions, (len(EXPECTED), sum(EXPECTED.values())))

    def test_repository_passes_and_every_dockerfile_is_covered(self):
        self.assertEqual({str(p.relative_to(ROOT)) for p in pin.dockerfile_paths()}, set(EXPECTED))
        for rel, count in EXPECTED.items():
            bases, errors = pin.dockerfile_bases(rel, (ROOT / rel).read_text(encoding="utf-8"))
            self.assertEqual(errors, [])
            self.assertEqual(len(bases), count, rel)
        self.assertEqual(pin.scan_dockerfiles(), [])
        self.assertEqual(self.scan(self.copy_tree()), [])

    def test_substituting_any_base_digest_fails(self):
        for rel in EXPECTED:
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(len(FROM_PIN.findall(text)), EXPECTED[rel], rel)
            for match in FROM_PIN.finditer(text):
                number = text.count("\n", 0, match.start()) + 1
                with self.subTest(dockerfile=rel, line=number):
                    tmp = self.copy_tree()
                    digest = match.group("digest")
                    changed = text[:match.start("digest")] + flip(digest) + text[match.end("digest"):]
                    (tmp / rel).write_text(changed, encoding="utf-8")
                    errors = self.scan(tmp)
                    self.assertTrue(any(e.startswith(f"{rel}:{number}:") and "base digest substitution" in e
                                        for e in errors), errors)

    def test_digest_recorded_for_another_dockerfile_fails(self):
        """A digest recorded for a different Dockerfile's base is not enough for this Dockerfile's base.

        #757: the demo and dbt python bases now share one digest, so the other-file digest comes from flink.
        """
        tmp = self.copy_tree()
        dbt = (ROOT / "images/dbt/Dockerfile").read_text(encoding="utf-8")
        other_digest = FROM_PIN.search((ROOT / "images/flink/Dockerfile").read_text()).group("digest")
        dbt_digest = FROM_PIN.search(dbt).group("digest")
        self.assertNotEqual(other_digest, dbt_digest)
        (tmp / "images/dbt/Dockerfile").write_text(dbt.replace(dbt_digest, other_digest), encoding="utf-8")
        errors = self.scan(tmp)
        self.assertTrue(any("images/dbt/Dockerfile:" in e and "base digest substitution" in e for e in errors), errors)

    def test_tag_only_base_fails(self):
        tmp = self.copy_tree()
        rel = "images/flink/Dockerfile"
        text = (ROOT / rel).read_text(encoding="utf-8")
        (tmp / rel).write_text(re.sub(r"(^FROM \S+?)@sha256:[0-9a-f]{64}", r"\1", text, count=1, flags=re.M))
        errors = self.scan(tmp)
        self.assertTrue(any(rel in e and "must be a literal" in e for e in errors), errors)

    def test_arg_substituted_base(self):
        rel = "images/flink/Dockerfile"
        text = (ROOT / rel).read_text(encoding="utf-8")
        ref = FROM_PIN.search(text).group("ref")
        cases = {
            "recorded default": (f"ARG BASE={ref}\n", "${BASE}", None),
            "substituted default": (f"ARG BASE={flip(ref)}\n", "$BASE", "base digest substitution"),
            "no default": ("ARG BASE\n", "${BASE}", "no literal default"),
            "default expansion form": (f"ARG BASE={ref}\n", "${BASE:-x}", "not resolvable"),
        }
        for label, (arg, use, expected) in cases.items():
            with self.subTest(case=label):
                tmp = self.copy_tree()
                (tmp / rel).write_text(arg + text.replace(f"FROM {ref}", f"FROM {use}", 1), encoding="utf-8")
                errors = self.scan(tmp)
                if expected is None:
                    self.assertEqual(errors, [])
                else:
                    self.assertTrue(any(rel in e and expected in e for e in errors), errors)

    def test_versions_record_change_fails(self):
        digest = FROM_PIN.search((ROOT / "images/flink/Dockerfile").read_text()).group("digest")
        self.assertEqual(VERSIONS.count(digest), 1)
        errors = self.scan(self.copy_tree(), VERSIONS.replace(digest, flip(digest)))
        self.assertTrue(any("images/flink/Dockerfile:" in e and "base digest substitution" in e for e in errors), errors)

    def test_missing_record_fails(self):
        record = re.search(r"`manager/packages/web/Dockerfile FROM nginx:[^`]+`", VERSIONS).group(0)
        errors = self.scan(self.copy_tree(), VERSIONS.replace(record, "nginx"))
        self.assertTrue(any("manager/packages/web/Dockerfile:" in e and "not recorded" in e for e in errors), errors)

    def test_new_dockerfile_without_record_fails(self):
        tmp = self.copy_tree()
        ref = FROM_PIN.search((ROOT / "images/flink/Dockerfile").read_text()).group("ref")
        (tmp / "images/extra").mkdir()
        (tmp / "images/extra/Containerfile").write_text(f"FROM {ref}\n", encoding="utf-8")
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith("images/extra/Containerfile:1:") and "not recorded" in e for e in errors), errors)

    def test_stale_record_fails(self):
        tmp = self.copy_tree()
        (tmp / "demo/clickstream-gen/Dockerfile").unlink()
        errors = pin.scan_dockerfiles(tmp, VERSIONS, (1, 1))
        self.assertTrue(any("stale Dockerfile base record `demo/clickstream-gen/Dockerfile" in e for e in errors), errors)

    def test_external_copy_from_fails(self):
        tmp = self.copy_tree()
        rel = "manager/packages/web/Dockerfile"
        text = (ROOT / rel).read_text(encoding="utf-8")
        self.assertIn("COPY --from=build ", text)
        (tmp / rel).write_text(text.replace("COPY --from=build ", "COPY --from=nginx:1.31.9-alpine ", 1))
        errors = self.scan(tmp)
        self.assertTrue(any(rel in e and "COPY --from" in e and "must be a literal" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
