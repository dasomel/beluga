#!/usr/bin/env python3
"""D-UPS-19 (#103): the content-based Dockerfile base lock has no detection escapes.

D-UPS-18 base-locks every file whose text parses as a Dockerfile, whatever its name. Review noted four ways a file
BuildKit would build as a Dockerfile was still not scanned; each case below writes a tag-only `FROM` (no VERSIONS.md
record) and expects the base lock to fail on that path:
  1. a leading `# escape=` directive (BuildKit then continues lines on a backtick), any case or spacing;
  2. a file that is not valid UTF-8 (detection skipped it; BuildKit does not check the encoding);
  3. a file over the detection size cap (it was skipped unread);
  4. a committed file under a `node_modules` (or `.claude`, `.terraform`) directory: only Git-ignored paths are
     skipped now, so the file set is Git's listing (tracked plus untracked-not-ignored); under CI an unlistable
     repository root fails closed.
Against the first D-UPS-18 merge (3dee9e7) every regression case fails its assertion; the no-false-positive cases
pass on both.

Evidence class: static only. Nothing is built or pulled.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_content", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
TAG_ONLY = "FROM python:3.12-slim\nRUN true\n"
GIT = shutil.which("git")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


class ContentLockEscapeTests(unittest.TestCase):
    def tree(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="content-lock-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    def write(self, root: Path, rel: str, data) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8", newline="")

    def errors_for(self, root: Path, rel: str) -> list[str]:
        return [e for e in pin.scan_dockerfiles(root, "", (0, 0)) if e.startswith(rel)]

    def assertLocked(self, root: Path, rel: str) -> None:
        self.assertTrue(self.errors_for(root, rel), f"{rel} must be base-locked (and fail: no record)")

    def assertNotLocked(self, root: Path, rel: str) -> None:
        self.assertEqual(self.errors_for(root, rel), [], f"{rel} must not be treated as a Dockerfile")

    # 1. escape directive
    def test_escape_directive_dockerfile_is_locked(self):
        cases = {
            "repro": "# escape=`\nFROM `\n  python:3.12-slim\nRUN true\n",
            "spacing and case": "  #  ESCAPE = `\nFROM `\n  python:3.12-slim\nRUN true\n",
            "crlf": "# escape=`\r\nFROM `\r\n  python:3.12-slim\r\nRUN true\r\n",
            "split keyword": "# escape=`\nFR`\nOM python:3.12-slim\nRUN true\n",
            "after ARG": "# escape=`\nARG A=1\nFROM `\n python:3.12-slim\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                tmp = self.tree()
                self.write(tmp, "images/dbt/build.txt", text)
                self.assertLocked(tmp, "images/dbt/build.txt")

    # 2. encoding
    def test_non_utf8_dockerfile_is_locked(self):
        cases = {
            "latin-1 comment": b"FROM python:3.12-slim\n# caf\xe9\nRUN true\n",
            "invalid byte first": b"# \xff\xfe\nFROM python:3.12-slim\n",
            "bom then latin-1": b"\xef\xbb\xbfFROM python:3.12-slim\nLABEL x=\xe9\n",
        }
        for label, data in cases.items():
            with self.subTest(label):
                tmp = self.tree()
                self.write(tmp, "images/dbt/build.txt", data)
                self.assertLocked(tmp, "images/dbt/build.txt")

    # 3. size cap
    def test_file_over_the_size_cap_is_not_skipped(self):
        cap = pin.DOCKERFILE_CONTENT_MAX_BYTES
        tmp = self.tree()
        self.write(tmp, "images/dbt/big.txt", TAG_ONLY + "# " + "x" * (cap + 10) + "\n")
        self.assertLocked(tmp, "images/dbt/big.txt")
        with mock.patch.object(pin, "DOCKERFILE_CONTENT_MAX_BYTES", 256):
            for label, text in {"comments past the cap, then FROM": "# pad\n" * 100 + TAG_ONLY,
                                "ARG past the cap, then FROM": "ARG A=1\n" * 100 + TAG_ONLY,
                                "FROM continued past the cap": "FROM \\\n" + " \\\n" * 200 + "python:3.12-slim\n"}.items():
                with self.subTest(label):
                    tmp = self.tree()
                    self.write(tmp, "images/dbt/big.txt", text)
                    self.assertLocked(tmp, "images/dbt/big.txt")

    def test_large_non_dockerfiles_are_not_locked(self):
        with mock.patch.object(pin, "DOCKERFILE_CONTENT_MAX_BYTES", 256):
            tmp = self.tree()
            self.write(tmp, "docs/big.md", "# Title\n\nSome prose.\n" + "word " * 500 + "\nFROM x:1\n")
            self.write(tmp, "docs/big.sql", "SELECT a\nFROM t\n" + "-- pad\n" * 200)
            self.write(tmp, "docs/image.png", b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8)
            self.write(tmp, "docs/one-line.bin", b"\x00\x01binary" * 100)
            for rel in ("docs/big.md", "docs/big.sql", "docs/image.png", "docs/one-line.bin"):
                self.assertNotLocked(tmp, rel)

    # 4. Git-ignored paths only
    @unittest.skipUnless(GIT, "git is required for the Git listing case (CI has it)")
    def test_committed_file_under_an_ignored_directory_name_is_locked(self):
        tmp = self.tree()
        git(tmp, "init", "-q")
        self.write(tmp, ".gitignore", "ignored/\n")
        for rel in ("images/node_modules/build.txt", "x/.claude/build.txt", "x/.terraform/build.txt"):
            self.write(tmp, rel, TAG_ONLY)
        self.write(tmp, "ignored/build.txt", TAG_ONLY)
        self.write(tmp, "manager/node_modules/pkg/Dockerfile", TAG_ONLY)
        self.write(tmp, "manager/.gitignore", "node_modules/\n")
        git(tmp, "add", "images", "x", ".gitignore", "manager/.gitignore")
        git(tmp, "add", "-f", "ignored/build.txt")  # force-added: tracked although ignored
        self.write(tmp, "untracked/node_modules/build.txt", TAG_ONLY)  # untracked, not ignored
        for rel in ("images/node_modules/build.txt", "x/.claude/build.txt", "x/.terraform/build.txt",
                    "ignored/build.txt", "untracked/node_modules/build.txt"):
            with self.subTest(rel):
                self.assertLocked(tmp, rel)
        self.assertNotLocked(tmp, "manager/node_modules/pkg/Dockerfile")  # ignored and untracked: skipped

    def test_unlistable_repository_root_fails_closed_under_ci(self):
        tmp = self.tree()
        self.write(tmp, "images/dbt/build.txt", TAG_ONLY)
        self.assertTrue(hasattr(pin, "repo_files"), "the gate must list files through Git (D-UPS-19)")
        with mock.patch.object(pin, "REPO_ROOT", tmp), mock.patch.object(pin, "git_listed_files", return_value=None), \
                mock.patch.dict(os.environ, {"CI": "true"}):
            pin._REPO_FILES_CACHE.clear()
            with self.assertRaises(SystemExit):
                pin.repo_files(tmp)
        pin._REPO_FILES_CACHE.clear()

    def test_real_repository_has_no_false_positives(self):
        names = {str(p.relative_to(ROOT)) for p in pin.dockerfile_paths(ROOT)}
        self.assertEqual(names, {"demo/clickstream-gen/Dockerfile", "images/dbt/Dockerfile", "images/debezium-connect/Dockerfile",
                                 "images/flink/Dockerfile", "manager/packages/domain-api/Dockerfile",
                                 "manager/packages/web/Dockerfile"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
