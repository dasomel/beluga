#!/usr/bin/env python3
"""D-UPS-14 (#103): Flink jar substitution and the static verified-download gate (offline, stdlib only).

1. The real images/flink/Dockerfile passes the structural gate shared by check-upstream-artifacts.py and
   generate_sbom.py.
2. Substitution: the hash list is extracted from the real Dockerfile, files with wrong bytes are written at those
   names (paths rewritten from /opt/flink/lib to a temp dir), and the Dockerfile's own `printf ... | sha256sum -c -`
   pipeline (run by `sh` when `sha256sum` exists) and a hashlib re-implementation both fail; with fixture jars whose
   hashes are injected into the Dockerfile text, the gate still passes and both checks pass, and one flipped byte fails.
3. Negative fixtures: each structural rule rejects its bypass.
"""
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import dockerfile_verified_downloads as vd  # noqa: E402

DOCKERFILE = ROOT / "images/flink/Dockerfile"
LIB = "/opt/flink/lib"
SHA256SUM = shutil.which("sha256sum")

A = "a" * 64
B = "b" * 64
URL_A = "https://repo1.maven.org/maven2/org/x/a/1.0/a-1.0.jar"
URL_B = "https://repo1.maven.org/maven2/org/x/b/2.0/b-2.0.jar"
BASE = f"""FROM flink:1@sha256:{"f" * 64}
USER root
RUN set -eu; \\
  curl -fsSL -o /opt/flink/lib/a-1.0.jar \\
    {URL_A}; \\
  curl -fsSL -o /opt/flink/lib/b-2.0.jar \\
    {URL_B}; \\
  printf '%s\\n' \\
    '{A}  /opt/flink/lib/a-1.0.jar' \\
    '{B}  /opt/flink/lib/b-2.0.jar' \\
    | sha256sum -c -; \\
  chown flink:flink /opt/flink/lib/a-1.0.jar /opt/flink/lib/b-2.0.jar; \\
  chmod 0644 /opt/flink/lib/a-1.0.jar /opt/flink/lib/b-2.0.jar
COPY conf.yaml /opt/flink/conf/
USER flink
"""


def codes(text, allowed_hosts=vd.ALLOWED_HOSTS):
    return {finding.code for finding in vd.check_dockerfile(text, allowed_hosts).findings}


def verify_pipeline(dockerfile_text: str) -> str:
    """The Dockerfile's own verification pipeline, as the RUN shell sees it after continuation joining."""
    runs = [args for _, keyword, args in vd.instructions(dockerfile_text) if keyword == "RUN" and vd.DL_WORD.search(args)]
    assert len(runs) == 1, runs
    match = re.search(r"printf '%s\\n' .*?\| sha256sum -c -", runs[0])
    assert match, runs[0]
    return match.group(0)


def run_sha256sum(pipeline: str, root: Path) -> subprocess.CompletedProcess:
    rewritten = pipeline.replace(f"{LIB}/", f"{root}{LIB}/")
    assert f" {LIB}/" not in rewritten
    return subprocess.run(["sh", "-c", "set -eu; " + rewritten], capture_output=True, text=True, check=False)


class RealDockerfile(unittest.TestCase):
    def setUp(self):
        self.text = DOCKERFILE.read_text(encoding="utf-8")
        self.report = vd.check_dockerfile(self.text)
        self.tmp = Path(tempfile.mkdtemp(prefix="flink-jar-subst-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / LIB.lstrip("/")).mkdir(parents=True)

    def test_real_dockerfile_passes_the_gate(self):
        self.assertEqual([str(f) for f in self.report.findings], [])
        self.assertEqual(len(self.report.runs), 1)
        run = self.report.runs[0]
        self.assertTrue(run.ok)
        self.assertEqual(len(run.downloads), 4)
        self.assertEqual(sorted(d.output for d in run.downloads), sorted(path for _, path in run.entries))
        self.assertTrue(all(d.url.startswith("https://repo1.maven.org/") for d in run.downloads))

    def _write(self, path: str, data: bytes) -> Path:
        target = self.tmp / path.lstrip("/")
        target.write_bytes(data)
        return target

    def test_substituted_jars_fail_verification(self):
        entries = self.report.runs[0].entries
        for digest, path in entries:
            self._write(path, b"substituted bytes for " + path.encode())
        ok, failures = vd.sha256sum_check(entries, self.tmp)
        self.assertFalse(ok)
        self.assertEqual(len(failures), len(entries))
        if SHA256SUM:
            result = run_sha256sum(verify_pipeline(self.text), self.tmp)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count("FAILED"), len(entries), result.stdout)

    def test_missing_jar_fails_verification(self):
        entries = self.report.runs[0].entries
        ok, failures = vd.sha256sum_check(entries, self.tmp)
        self.assertFalse(ok)
        if SHA256SUM:
            self.assertNotEqual(run_sha256sum(verify_pipeline(self.text), self.tmp).returncode, 0)

    def test_injected_fixture_hashes_pass_and_one_flipped_byte_fails(self):
        text = self.text
        fixtures = {}
        for index, (digest, path) in enumerate(self.report.runs[0].entries):
            data = f"fixture jar {index} {path}".encode()
            fixtures[path] = self._write(path, data)
            text = text.replace(digest, hashlib.sha256(data).hexdigest())
        report = vd.check_dockerfile(text)
        self.assertEqual([str(f) for f in report.findings], [])  # a reviewed hash bump keeps the gate green
        entries = report.runs[0].entries
        self.assertEqual(vd.sha256sum_check(entries, self.tmp), (True, []))
        if SHA256SUM:
            result = run_sha256sum(verify_pipeline(text), self.tmp)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        victim = entries[1][1]
        raw = bytearray(fixtures[victim].read_bytes())
        raw[0] ^= 0x01
        fixtures[victim].write_bytes(bytes(raw))
        ok, failures = vd.sha256sum_check(entries, self.tmp)
        self.assertFalse(ok)
        self.assertEqual(failures, [f"{victim}: FAILED"])
        if SHA256SUM:
            result = run_sha256sum(verify_pipeline(text), self.tmp)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"{victim}: FAILED", result.stdout)


class StructuralRules(unittest.TestCase):
    def test_base_fixture_passes(self):
        self.assertEqual([str(f) for f in vd.check_dockerfile(BASE).findings], [])

    def test_wget_shape_passes(self):
        text = BASE.replace(f"curl -fsSL -o /opt/flink/lib/b-2.0.jar \\\n    {URL_B}",
                            f"wget -q -O /opt/flink/lib/b-2.0.jar {URL_B}")
        self.assertEqual(codes(text), set())

    def test_dockerfiles_without_downloads_are_out_of_scope(self):
        self.assertEqual(codes("FROM x\nRUN apt-get update\nCOPY . /\n"), set())

    def test_negative_fixtures(self):
        entry_b = f"    '{B}  /opt/flink/lib/b-2.0.jar' \\\n"
        cases = {
            # hash list <-> downloads
            "missing hash line": (BASE.replace(entry_b, ""), "missing-hash"),
            "orphan hash line": (BASE.replace(entry_b, entry_b + f"    '{A}  /opt/flink/lib/c.jar' \\\n"),
                                 "orphan-hash"),
            "duplicate hash line": (BASE.replace(entry_b, entry_b + entry_b), "duplicate-hash"),
            "duplicate download": (BASE.replace("/opt/flink/lib/b-2.0.jar \\\n    " + URL_B,
                                                "/opt/flink/lib/a-1.0.jar \\\n    " + URL_A), "duplicate-download"),
            "short hash": (BASE.replace(B, B[:63]), "verify-entry"),
            "uppercase hash": (BASE.replace(B, B.upper()), "verify-entry"),
            "single-space hash line": (BASE.replace(f"{B}  /opt", f"{B} /opt"), "verify-entry"),
            # URL and output
            "http URL": (BASE.replace(URL_A, URL_A.replace("https", "http")), "download-url"),
            "other host": (BASE.replace(URL_A, URL_A.replace("repo1.maven.org", "evil.example")), "download-host"),
            "query string": (BASE.replace(URL_A, URL_A + "?x=1"), "download-url"),
            "userinfo": (BASE.replace(URL_A, URL_A.replace("https://", "https://u@")), "download-url"),
            "basename mismatch": (BASE.replace(URL_A, URL_A.replace("a-1.0.jar", "z-1.0.jar")), "download-output"),
            "relative output": (BASE.replace("-o /opt/flink/lib/a-1.0.jar", "-o a-1.0.jar"), "download-output"),
            "curl without -f": (BASE.replace("curl -fsSL -o /opt/flink/lib/a", "curl -sSL -o /opt/flink/lib/a"),
                                "download-shape"),
            "curl -k": (BASE.replace("curl -fsSL -o /opt/flink/lib/a", "curl -fsSLk -o /opt/flink/lib/a"),
                        "download-shape"),
            "curl -O": (BASE.replace("curl -fsSL -o /opt/flink/lib/a-1.0.jar", "curl -fsSL -O"), "download-shape"),
            "curl two URLs": (BASE.replace(URL_A, URL_A + " " + URL_B), "download-shape"),
            "wget to stdout": (BASE.replace(f"curl -fsSL -o /opt/flink/lib/b-2.0.jar \\\n    {URL_B}",
                                            f"wget -q -O - {URL_B}"), "download-shape"),
            "variable URL": (BASE.replace(URL_A, "${JAR_URL}"), "run-shape"),
            "command substitution": (BASE.replace("set -eu;", "set -eu; mkdir -p $(echo /x);"), "run-shape"),
            "redirect into lib": (BASE.replace("chmod 0644", "chmod 0644 /x > /opt/flink/lib/a-1.0.jar; chmod 0644"),
                                  "run-shape"),
            "comment in RUN": (BASE.replace("set -eu;", "set -eu; mkdir -p /x #c;"), "run-shape"),
            "exec form": (BASE.replace("RUN set -eu; \\", 'RUN ["sh", "-c", "curl https://x"]\nRUN set -eu; \\'),
                          "run-shape"),
            "heredoc": (BASE.replace("RUN set -eu; \\", "RUN <<EOF curl https://x\nRUN set -eu; \\"), "run-shape"),
            "background job": (BASE.replace("    | sha256sum -c -;", "    | sha256sum -c - &"), "run-shape"),
            # errexit and neutralisation
            "no set -e": (BASE.replace("RUN set -eu; \\\n", "RUN \\\n"), "errexit"),
            "set -u only": (BASE.replace("set -eu;", "set -u;"), "errexit"),
            "set +e later": (BASE.replace("    | sha256sum -c -;", "    | sha256sum -c -; set +e;"), "errexit"),
            "set +o errexit": (BASE.replace("set -eu;", "set -eu; set +o errexit;"), "errexit"),
            "|| true": (BASE.replace("| sha256sum -c -;", "| sha256sum -c - || true;"), "neutralised"),
            "|| :": (BASE.replace("| sha256sum -c -;", "| sha256sum -c - || :;"), "neutralised"),
            "|| exit 0": (BASE.replace("| sha256sum -c -;", "| sha256sum -c - || exit 0;"), "neutralised"),
            "&& after verify": (BASE.replace("| sha256sum -c -;", "| sha256sum -c - &&"), "neutralised"),
            "&& before verify": (BASE.replace(f"{URL_B}; \\\n  printf", f"{URL_B} && \\\n  printf"), "neutralised"),
            "; true": (BASE.replace("| sha256sum -c -;", "| sha256sum -c -; true;"), "run-command"),
            "mv after verify": (BASE.replace("chmod 0644 /opt", "mv /tmp/x.jar /opt/flink/lib/a-1.0.jar; chmod 0644 /opt"),
                                "run-command"),
            "ignore missing": (BASE.replace("sha256sum -c -", "sha256sum -c --ignore-missing -"), "verify-shape"),
            "pipe after sha256sum": (BASE.replace("| sha256sum -c -;", "| sha256sum -c - | chmod 0644 /x;"),
                                     "verify-shape"),
            "no -c": (BASE.replace("sha256sum -c -", "sha256sum -"), "verify-shape"),
            "other printf format": (BASE.replace("printf '%s\\n'", "printf '%s'"), "verify-shape"),
            # placement of the verification
            "verify in a different RUN": (BASE.replace(f"{URL_B}; \\\n  printf", f"{URL_B}\nRUN set -eu; printf"),
                                          "verify-shape"),
            "verify before downloads": (
                BASE.replace(f"  curl -fsSL -o /opt/flink/lib/b-2.0.jar \\\n    {URL_B}; \\\n", "")
                    .replace("chown flink:flink",
                             f"curl -fsSL -o /opt/flink/lib/b-2.0.jar {URL_B}; chown flink:flink"),
                "verify-order"),
            # nothing writes into the verified directory afterwards
            "COPY into lib": (BASE + "COPY x.jar /opt/flink/lib/\n", "after-verify"),
            "COPY --from into lib": (BASE + "COPY --from=build /x.jar /opt/flink/lib/a-1.0.jar\n", "after-verify"),
            "COPY into an ancestor": (BASE + "COPY lib/ /opt/flink/\n", "after-verify"),
            "COPY to root": (BASE + "COPY . /\n", "after-verify"),
            "COPY relative destination": (BASE + "COPY x.jar lib/\n", "after-verify"),
            "COPY json form into lib": (BASE + 'COPY ["x.jar", "/opt/flink/lib/"]\n', "after-verify"),
            "ADD URL": (BASE + f"ADD --checksum=sha256:{A} {URL_A} /tmp/a.jar\n", "after-verify"),
            "RUN cp into lib": (BASE + "RUN cp /tmp/x.jar /opt/flink/lib/a-1.0.jar\n", "after-verify"),
            "RUN relative lib path": (BASE + "RUN cp /tmp/x.jar lib/a-1.0.jar\n", "after-verify"),
            "RUN into an ancestor": (BASE + "RUN cd /opt/flink && cp -r /tmp/lib .\n", "after-verify"),
            "second download RUN into lib": (BASE + f"RUN set -eu; curl -fsSL -o /opt/flink/lib/a-1.0.jar {URL_A}; "
                                                    f"printf '%s\\n' '{A}  /opt/flink/lib/a-1.0.jar' | sha256sum -c -\n",
                                             "after-verify"),
            "WORKDIR into lib": (BASE + "WORKDIR /opt/flink/lib\n", "after-verify"),
            "later stage": (BASE + "FROM flink:1\n", "final-stage"),
            "SHELL": (BASE.replace("USER root", 'SHELL ["/bin/bash", "-c"]'), "dockerfile-shape"),
            "escape directive": ("# escape=`\n" + BASE, "dockerfile-shape"),
        }
        for name, (text, code) in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, BASE, "fixture mutation did not apply")
                self.assertIn(code, codes(text), [str(f) for f in vd.check_dockerfile(text).findings])

    def test_harmless_later_instructions_pass(self):
        for tail in ("COPY conf.yaml /opt/flink/conf/flink-conf.yaml\n", "RUN mkdir -p /opt/flink/plugins/s3\n",
                     "RUN apt-get update\n", "USER flink\n", "WORKDIR /opt/flink\n"):
            with self.subTest(tail):
                self.assertEqual(codes(BASE + tail), set())

    def test_host_check_is_skipped_for_sbom_parsing(self):
        text = BASE.replace("repo1.maven.org", "repo.example")
        self.assertIn("download-host", codes(text))
        self.assertEqual(codes(text, allowed_hosts=None), set())

    def test_python_sha256sum_matches_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opt").mkdir()
            (root / "opt/x.jar").write_bytes(b"x")
            good = hashlib.sha256(b"x").hexdigest()
            self.assertEqual(vd.sha256sum_check([(good, "/opt/x.jar")], root), (True, []))
            self.assertFalse(vd.sha256sum_check([(A, "/opt/x.jar")], root)[0])
            self.assertFalse(vd.sha256sum_check([(good, "/opt/missing.jar")], root)[0])
            self.assertFalse(vd.sha256sum_check([], root)[0])


if __name__ == "__main__":
    unittest.main()
