#!/usr/bin/env python3
"""#777: licence texts and source manifests of the Beluga images, offline, with negative cases."""
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import image_source_manifests as lib  # noqa: E402

GATE = ROOT / "scripts/ci/check-image-source-manifests.py"
COVERAGE = ROOT / "scripts/ci/check-image-apk-coverage.py"


def apk_database(rows, platform):
    return "".join(f"P:{r['package']}\nV:{r['version']}\nL:{r['license']}\no:{r['origin']}\n"
                   f"c:{r['aports_commit']}\n\n" for r in rows if platform in r["platforms"])


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copy(ROOT / "VERSIONS.md", self.root)
        shutil.copytree(ROOT / lib.LICENSES, self.root / lib.LICENSES)
        shutil.copytree(ROOT / "docs/image-sources", self.root / "docs/image-sources")
        _, self.rows = lib.read_manifest(self.root / lib.APK_MANIFEST, lib.APK_COLUMNS)

    def edit(self, relative, old, new):
        path = self.root / relative
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))

    def reseal(self):
        """Refresh the pin record's manifest hash, so that only the rule under test can fail."""
        digest = hashlib.sha256((self.root / lib.APK_MANIFEST).read_bytes()).hexdigest()
        path = self.root / lib.PIN_RECORD
        lines = [f"# manifest-sha256: {digest}" if x.startswith("# manifest-sha256") else x
                 for x in path.read_text().splitlines()]
        path.write_text("\n".join(lines) + "\n")

    def gate(self):
        return subprocess.run([sys.executable, str(GATE), "--root", str(self.root)], capture_output=True, text=True)

    def assert_gate_fails(self, *needles):
        done = self.gate()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for needle in needles:
            self.assertIn(needle, done.stderr)

    def coverage(self, database, platform="linux/amd64", shipped=None):
        path = self.root / "installed"
        path.write_text(database)
        return subprocess.run([sys.executable, str(COVERAGE), "--root", str(self.root), "--platform", platform,
                               "--database", str(path), "--licenses", str(shipped or self.root / lib.LICENSES)],
                              capture_output=True, text=True)


class GateTest(Case):
    def test_repository_passes(self):
        done = self.gate()
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_missing_text(self):
        (self.root / lib.LICENSES / "spdx/Zlib.txt").unlink()
        self.assert_gate_fails("'Zlib'", "spdx/Zlib.txt")

    def test_changed_text(self):
        with (self.root / lib.LICENSES / "spdx/Zlib.txt").open("a") as handle:
            handle.write("x")
        self.assert_gate_fails("Zlib.txt", "sha256")

    def test_unknown_identifier(self):
        self.edit(lib.APK_MANIFEST, "\tZlib\t", "\tNo-Such-1.0\t")
        self.reseal()
        self.assert_gate_fails("No-Such-1.0")

    def test_unreadable_expression(self):
        self.edit(lib.APK_MANIFEST, "\tZlib\t", "\tZlib AND\t")
        self.reseal()
        self.assert_gate_fails("SPDX expression", "Zlib AND")

    def test_missing_source_line(self):
        row = next(r for r in self.rows if r["package"] == "zlib")
        self.edit(lib.APK_MANIFEST, row["source_url"], "see upstream")
        self.reseal()
        self.assert_gate_fails("source_url", "see upstream")

    def test_edited_manifest_without_regeneration(self):
        version = next(r for r in self.rows if r["package"] == "zlib")["version"]
        self.edit(lib.APK_MANIFEST, f"zlib\t{version}\t", "zlib\t9.9-r9\t")
        self.assert_gate_fails("manifest-sha256")

    def test_stale_digest(self):
        for name, path in (("debezium-connect", lib.PIN_RECORD), ("flink", "docs/image-sources/flink.tsv"),
                           ("dbt", "docs/image-sources/dbt.tsv")):
            with self.subTest(name):
                self.setUp()
                self.edit(path, lib.pinned_digest(ROOT, name), "sha256:" + "0" * 64)
                self.assert_gate_fails("read-from", lib.pinned_digest(ROOT, name))


    def test_output_counts_rows(self):
        done = self.gate()
        for needle in ("debezium-connect manifest rows", "flink package rows", "dbt package rows"):
            self.assertIn(needle, done.stdout)
        self.assertNotIn(" packages", done.stdout)


class LocalDatabaseRecordTest(Case):
    """A manifest built with --apk-db was not read from the pinned image, and its record must not say so."""

    def write_record(self, digest=None, platforms=lib.PLATFORMS):
        built = [f"# built-db: {p} sha256:{'1' * 64}" for p in platforms]
        manifest = hashlib.sha256((self.root / lib.APK_MANIFEST).read_bytes()).hexdigest()
        text = lib.pin_record(digest or lib.pinned_digest(ROOT, "debezium-connect"), built, manifest)
        (self.root / lib.PIN_RECORD).write_text(text)
        return text

    def test_record_names_the_pin_without_claiming_it_was_read(self):
        text = self.write_record()
        self.assertNotIn("# read-from:", text)
        self.assertIn("# pinned: ghcr.io/dasomel/beluga-debezium-connect@sha256:", text)
        done = self.gate()
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_stale_pin(self):
        self.write_record(digest="sha256:" + "0" * 64)
        self.assert_gate_fails("pinned", lib.pinned_digest(ROOT, "debezium-connect"))

    def test_one_database_is_not_enough(self):
        self.write_record(platforms=lib.PLATFORMS[:1])
        self.assert_gate_fails("built-db", "linux/arm64")

    def test_record_may_not_also_claim_a_read(self):
        self.write_record()
        with (self.root / lib.PIN_RECORD).open("a") as handle:
            handle.write(f"# read-from: x@{lib.pinned_digest(ROOT, 'debezium-connect')}\n")
        self.assert_gate_fails("read-from")


class CoverageTest(Case):
    def test_matching_image_passes_on_both_platforms(self):
        for platform in lib.PLATFORMS:
            done = self.coverage(apk_database(self.rows, platform), platform)
            self.assertEqual(done.returncode, 0, done.stderr)

    def assert_coverage_fails(self, done, *needles):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for needle in (*needles, "generate_image_source_manifests.py"):
            self.assertIn(needle, done.stderr)

    def test_changed_version(self):
        version = next(r for r in self.rows if r["package"] == "zlib")["version"]
        database = apk_database(self.rows, "linux/amd64").replace(f"P:zlib\nV:{version}", "P:zlib\nV:9.9-r9")
        self.assert_coverage_fails(self.coverage(database), "'zlib'", "9.9-r9", version)

    def test_added_and_removed_package(self):
        database = apk_database(self.rows, "linux/amd64").replace("P:zlib\n", "P:zlib-new\n")
        self.assert_coverage_fails(self.coverage(database), "'zlib-new'", "'zlib'")

    def test_unknown_identifier(self):
        database = apk_database(self.rows, "linux/amd64").replace("L:Zlib\n", "L:No-Such-1.0\n")
        self.assert_coverage_fails(self.coverage(database), "No-Such-1.0")

    def test_image_without_a_text(self):
        shipped = self.root / "shipped"
        shutil.copytree(self.root / lib.LICENSES, shipped)
        (shipped / "spdx/Zlib.txt").unlink()
        self.assert_coverage_fails(self.coverage(apk_database(self.rows, "linux/amd64"), shipped=shipped), "Zlib")

    def test_failure_hint_says_to_repin_a_deployed_image(self):
        result = self.coverage("not an apk database\n")
        self.assertIn("do not regenerate from it", result.stderr)
        self.assertIn("Pin the image that main published", result.stderr)

    def test_unreadable_database(self):
        self.assert_coverage_fails(self.coverage("not an apk database\n"), "apk field")


class WiringTest(unittest.TestCase):
    def test_image_ships_the_texts_and_both_build_paths_check_them(self):
        dockerfile = (ROOT / "images/debezium-connect/Dockerfile").read_text()
        self.assertIn("\nCOPY licenses /usr/share/licenses/beluga/\n", dockerfile)
        workflow = (ROOT / ".github/workflows/debezium-connect-image.yml").read_text()
        build, _, publish = workflow.partition("\n  publish:\n")
        for job in (build, publish.partition("\n  merge:\n")[0]):
            self.assertIn("check-image-apk-coverage.py", job)
        pin = (ROOT / ".github/workflows/debezium-connect-pin.yml").read_text()
        self.assertIn('check-image-apk-coverage.py "$REF" --platform "$PLATFORM"', pin)
        for needs in ("scripts/ci/check-image-apk-coverage.py", "scripts/ci/image_source_manifests.py"):
            self.assertEqual(pin.count(f"      - '{needs}'\n"), 2, needs)  # push and pull_request
        self.assertIn("check-image-source-manifests.py", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
