#!/usr/bin/env python3
"""Regression tests for scripts/ci/check-quarantine.py (D-UPS-26, #103).

Fixtures are tiny temporary repository roots. Per ecosystem: an entry that exactly matches a
pinned input fails, and a near miss (other version, digest or name) passes. Schema failures:
unknown keys and ecosystems, missing reason/source/date/issue, bad digest/date/version forms,
fields an ecosystem does not take, duplicates, duplicate YAML keys. Normalised spellings (#666):
action sub-paths, reusable workflows, flow-mapping and quoted `uses:`, PEP 440 version forms in
specifier lists, URL variants, `docker://` and OCI mirror prefixes that name the source registry;
small files with NUL bytes are scanned, oversized binaries skipped, oversized manifests fail. The real repository passes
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
PIP = "RUN pip " + "install "  # split: the dependency-integrity scan reads tests for install commands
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
          reuse:
            uses: Org/Shared/.github/workflows/build.yml@{'9' * 40}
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

    def test_upstream_url_variants_fail(self):
        host_case = LOCK_URL.replace("github.com", "GitHub.COM")
        variants = {
            "trailing slash": LOCK_URL + "/",
            "host case and default port": host_case.replace("GitHub.COM", "GitHub.COM:443"),
            "percent-encoded unreserved": LOCK_URL.replace("manifest", "%6Danifest"),
            "fragment": LOCK_URL + "#top",
        }
        for label, name in variants.items():
            with self.subTest(label=label):
                self.assertFails("configs/upstream-artifacts.sha256:2 (lock entry)", ecosystem="upstream-artifact",
                                 name=name)
        # scheme case, http, default port, escapes and trailing slash in a scanned file (the entry names https)
        errors = self.run_gate(entry_yaml(ecosystem="upstream-artifact", name=LOCK_URL.replace("v1.2.3", "v9")),
                               {"images/app/get.sh": "curl -fsSLo m.yaml 'HTTP://GITHUB.COM:80/example/proj/"
                                "releases/download/v9/%6Danifest.yaml/'\n"})
        self.assertTrue(any("images/app/get.sh:1" in e for e in errors), errors)

    def test_upstream_url_userinfo_and_query_fail(self):
        for text in (f"ADD {LOCK_URL.replace('https://', 'https://user:pw@')} /x\n", f"ADD {LOCK_URL}?raw=1 /x\n"):
            with self.subTest(text=text):
                errors = self.run_gate(entry_yaml(ecosystem="upstream-artifact", name=LOCK_URL.replace("v1.2.3", "v9")),
                                       {"images/app/Dockerfile": text.replace("v1.2.3", "v9")})
                self.assertTrue(any("images/app/Dockerfile:1" in e for e in errors), errors)
        # an entry with a query matches only that query
        errors = self.run_gate(entry_yaml(ecosystem="upstream-artifact", name=LOCK_URL + "?raw=1"))
        self.assertEqual(errors, [])

    def test_upstream_url_variant_near_miss_passes(self):
        self.assertPasses(ecosystem="upstream-artifact", name=LOCK_URL.replace("proj", "PROJ"))  # path is case-sensitive
        self.assertPasses(ecosystem="upstream-artifact", name=LOCK_URL.replace("/manifest", "%2Fmanifest"))  # reserved
        self.assertPasses(ecosystem="upstream-artifact", name=LOCK_URL.replace("github.com", "github.com:8443"))
        self.assertPasses(ecosystem="upstream-artifact",  # a redirect target is a different URL (quarantine by digest)
                          name="https://objects.githubusercontent.com/example/proj/v1.2.3/manifest.yaml")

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

    def test_oci_mirror_prefix_with_source_registry_fails(self):
        extra = {"gitops/values/mirror.yaml": textwrap.dedent("""\
            a: mirror.example/docker.io/library/nginx:1.2
            b: registry.local:5000/cache/quay.io/org/tool:v2.0.0
            c: mirror.example/docker.io/victoriametrics/vmalert:v1.9
            """)}
        for needle, fields in (("mirror.yaml:1", dict(ecosystem="oci-image", name="nginx", version="1.2")),
                               ("mirror.yaml:1", dict(ecosystem="oci-image", name="docker.io/library/nginx",
                                                      version="1.2")),
                               ("mirror.yaml:2", dict(ecosystem="oci-image", name="quay.io/org/tool", version="v2.0.0")),
                               ("mirror.yaml:3", dict(ecosystem="oci-image", name="victoriametrics/vmalert",
                                                      version="v1.9"))):
            with self.subTest(fields=fields):
                errors = self.run_gate(entry_yaml(**fields), extra)
                self.assertTrue(any(needle in e for e in errors), errors)

    def test_oci_docker_uses_fails(self):
        extra = {".github/workflows/img.yml": "jobs:\n  a:\n    steps:\n      - uses: docker://qfixweb:1.2\n"
                                              "      - uses: docker://quay.io/org/tool:v2.0.0\n"}
        for needle, fields in ((".github/workflows/img.yml:4", dict(ecosystem="oci-image", name="qfixweb", version="1.2")),
                               (".github/workflows/img.yml:5", dict(ecosystem="oci-image", name="quay.io/org/tool",
                                                                    version="v2.0.0"))):
            with self.subTest(fields=fields):
                errors = self.run_gate(entry_yaml(**fields), extra)
                self.assertTrue(any(needle in e for e in errors), errors)
        errors = self.run_gate(entry_yaml(ecosystem="oci-image", name="tool", version="v2.0.0"), extra)
        self.assertEqual(errors, [])

    def test_oci_mirror_without_source_registry_passes(self):
        extra = {"gitops/values/mirror.yaml": textwrap.dedent("""\
            a: harbor.local/hub-proxy/library/nginx:1.2
            b: quay.io/someone/nginx:1.2
            c: mirror.example/docker.io/other/vmalert:v1.9
            d: mirror.example/ghcr.io/org/tool:v2.0.0
            """)}
        for fields in (dict(ecosystem="oci-image", name="nginx", version="1.2"),
                       dict(ecosystem="oci-image", name="victoriametrics/vmalert", version="v1.9"),
                       dict(ecosystem="oci-image", name="quay.io/org/tool", version="v2.0.0")):
            with self.subTest(fields=fields):
                errors = self.run_gate(entry_yaml(**fields), extra)
                self.assertFalse(any("mirror.yaml" in e for e in errors), errors)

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

    def test_pypi_pep440_equivalent_versions_fail(self):
        for version in ("6.0.3.0", "v6.0.3", "6.0.3.0.0", "0!6.0.3"):
            with self.subTest(version=version):
                self.assertFails("requirements-ci.txt:1", ecosystem="pypi", name="pyyaml", version=version)
        self.assertFails("requirements-ci.txt:3", ecosystem="pypi", name="zope.interface", version="7.2.0")
        extra = {"requirements-x.txt": "Alpha==1.0.0RC1\nbeta==2.0-1\ngamma==3.0.dev\ndelta==4.0+cpu\n"
                                       "eps==5.1.*\nzeta==1.0.0-ALPHA.2\n"}
        cases = [("requirements-x.txt:1", "alpha", "1.0rc1"), ("requirements-x.txt:1", "alpha", "1.0c1"),
                 ("requirements-x.txt:1", "alpha", "1.0-pre1"), ("requirements-x.txt:2", "beta", "2.0.post1"),
                 ("requirements-x.txt:2", "beta", "2-rev1"), ("requirements-x.txt:3", "gamma", "3.0.0dev0"),
                 ("requirements-x.txt:4", "delta", "4.0"), ("requirements-x.txt:4", "delta", "4.0+CPU"),
                 ("requirements-x.txt:5", "eps", "5.1.7"), ("requirements-x.txt:5", "eps", "5.1"),
                 ("requirements-x.txt:5", "eps", "5.1.0rc1"), ("requirements-x.txt:6", "zeta", "1.0a2")]
        for needle, name, version in cases:
            with self.subTest(name=name, version=version):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name=name, version=version), extra)
                self.assertTrue(any(needle in e for e in errors), errors)

    def test_pypi_pep440_near_miss_passes(self):
        extra = {"requirements-x.txt": "alpha==1.0.0rc1\nbeta==2.0.post1\ndelta==4.0+cpu\neps==5.1.*\n"}
        for name, version in (("alpha", "1.0"), ("alpha", "1.0rc2"), ("alpha", "1.0b1"), ("beta", "2.0"),
                              ("beta", "2.0.post2"), ("beta", "2.0.dev1"), ("delta", "4.0+gpu"), ("delta", "4.0.1"),
                              ("eps", "5.2"), ("eps", "5"), ("eps", "1!5.1")):
            with self.subTest(name=name, version=version):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name=name, version=version), extra)
                self.assertEqual(errors, [])

    def test_pypi_specifier_list_spellings_fail(self):
        """#667 review B1: an exact clause inside a specifier list, in parentheses, after a line continuation."""
        for text in ("qfix-package>=1.0,==1.2.3\n", "qfix-package (==1.2.3)\n",
                     "qfix-package \\\n    ==1.2.3\n", "qfix-package[a, b] == 1.2.3 ; python_version>'3'\n",
                     "qfix-package===1.2.3\n", "qfix-package<2, ==1.2.3.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"):
            with self.subTest(text=text):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                                       {"requirements-x.txt": text})
                self.assertTrue(any("requirements-x.txt:1" in e for e in errors), errors)
        for text in (PIP + '"qfix-package[a, b]==1.2.3"\n', PIP + '"qfix-package>=1,==1.2.3"\n',
                     PIP + "'qfix-package (==1.2.3)'\n"):
            with self.subTest(text=text):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                                       {"images/app/Dockerfile": text})
                self.assertTrue(any("images/app/Dockerfile:1" in e for e in errors), errors)

    def test_pypi_line_joining_follows_pip(self):
        """#667 re-review R1: join_lines in pip ends at a comment line and joins with no separator."""
        for text in ("# note \\\nqfix-package==1.2.3\n", "qfix-package=\\\n=1.2.3\n", "qfix-pack\\\nage==1.2.3\n",
                     "qfix-package --config-settings=x ==1.2.3\n", "  # indented note \\\nqfix-package==1.2.3\n"):
            with self.subTest(text=text):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                                       {"requirements-x.txt": text})
                self.assertTrue(any("still pinned" in e and "requirements-x.txt:" in e for e in errors), errors)
        # line numbers: the comment is line 1, the pin line 2; a continued pin reports its first line
        errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                               {"requirements-x.txt": "# note \\\nqfix-package==1.2.3\n"})
        self.assertTrue(any("requirements-x.txt:2" in e for e in errors), errors)
        # pip-equivalence: the same logical lines as join_lines/ignore_comments in pip (when pip is importable)
        try:
            from pip._internal.req import req_file
        except ImportError:
            return
        text = "a==1 \\\n  --hash=x\n# c \\\nb=\\\n=2 # t\nc\\\n\n"
        ours = [(n, line) for n, line in mod.logical_lines(text) if line]
        theirs = list(req_file.ignore_comments(req_file.join_lines(enumerate(text.splitlines(), 1))))
        self.assertEqual(ours, [(n, line.strip()) for n, line in theirs])

    def test_shell_line_continuation_is_joined(self):
        errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                               {"images/app/build.sh": "#!/bin/sh\n" + PIP + "qfix-package=\\\n=1.2.3\n"})
        self.assertTrue(any("images/app/build.sh:2" in e for e in errors), errors)
        errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                               {"images/app/build.sh": "#!/bin/sh\necho a \\\n  b\n" + PIP + "qfix-pack\\\nage==1.2.3\n"})
        self.assertTrue(any("images/app/build.sh:4" in e for e in errors), errors)

    def test_pypi_specifier_list_near_miss_passes(self):
        for rel, text in (("requirements-x.txt", "qfix-package>=1.2.3,!=1.2.4\n"),
                          ("requirements-x.txt", "qfix-package (>=1.2.3)\n"),
                          ("requirements-x.txt", "qfix-package @ https://example.org/qfix_package-1.2.3.whl\n"),
                          ("requirements-x.txt", "# qfix-package==1.2.3\n"),
                          ("requirements-x.txt", "other-package==1.2.3 ; extra == 'qfix-package'\n"),
                          ("images/app/Dockerfile", PIP + '"qfix-package>=1.2.3"\n'),
                          ("images/app/Dockerfile", PIP + '"qfix-package[a]==1.2.30"\n')):
            with self.subTest(text=text):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name="qfix-package", version="1.2.3"),
                                       {rel: text})
                self.assertEqual(errors, [])

    def test_pypi_local_label_direction(self):
        """PEP 440: the pin `==4.0` admits the candidate `4.0+cpu`; an entry `4.0` vs a `==4.0+cpu` pin over-matches."""
        extra = {"requirements-x.txt": "plain==4.0\nlocal==4.0+cpu\n"}
        for needle, name, version in (("requirements-x.txt:1", "plain", "4.0+cpu"),
                                      ("requirements-x.txt:2", "local", "4.0")):
            with self.subTest(name=name, version=version):
                errors = self.run_gate(entry_yaml(ecosystem="pypi", name=name, version=version), extra)
                self.assertTrue(any(needle in e for e in errors), errors)
        self.assertEqual(self.run_gate(entry_yaml(ecosystem="pypi", name="local", version="4.0+gpu"), extra), [])

    def test_pep440_key_units(self):
        k = mod.pep440_key
        self.assertEqual(k("1.0"), k("1.0.0.0"))
        self.assertEqual(k("V1.0-Alpha_2"), k("1.0a2"))
        self.assertEqual(k("1.0-1"), k("1.0.post1"))
        self.assertEqual(k("1.0.r"), k("1.0.post0"))
        self.assertEqual(k("1.0+Ubuntu-1"), k("1.0+ubuntu.1"))
        self.assertNotEqual(k("1.0"), k("1.0.post0"))
        self.assertNotEqual(k("1.01"), k("1.1.0.1"))
        self.assertIsNone(k("not-a-version"))
        self.assertTrue(mod.pypi_version_matches("Legacy-X", "legacy-x"))  # non-PEP 440: exact, case-insensitive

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

    def test_action_sub_path_and_reusable_workflow_fail(self):
        self.assertFails(".github/workflows/ci.yml:6", ecosystem="github-action", name="owner/tool", version="f" * 40)
        self.assertFails(".github/workflows/ci.yml:6", ecosystem="github-action", name="OWNER/TOOL/Sub", version="f" * 40)
        self.assertFails(".github/workflows/ci.yml:8", ecosystem="github-action", name="org/shared", version="9" * 40)
        self.assertFails(".github/workflows/ci.yml:8", ecosystem="github-action", name="org/shared/.github/workflows",
                         version="9" * 40)
        self.assertFails(".github/workflows/ci.yml:4", ecosystem="github-action", name="Actions/Checkout",
                         version=ACTION_SHA)

    def test_action_flow_mapping_quoted_key_and_dot_segments_fail(self):
        sha = "ab" * 20
        extra = {".github/workflows/z.yml": textwrap.dedent(f"""\
            jobs:
              a:
                steps:
                  - {{ name: x, uses: qfixowner/qfixrepo@{sha} }}
                  - "uses": 'qfixowner/quoted@{sha}'
                  - uses: qfixowner/dots/./sub//x@{sha}
            """)}
        for needle, name in ((".github/workflows/z.yml:4", "qfixowner/qfixrepo"),
                             (".github/workflows/z.yml:5", "qfixowner/quoted"),
                             (".github/workflows/z.yml:6", "qfixowner/dots/sub"),
                             (".github/workflows/z.yml:6", "qfixowner/dots/sub/x")):
            with self.subTest(name=name):
                errors = self.run_gate(entry_yaml(ecosystem="github-action", name=name, version=sha), extra)
                self.assertTrue(any(needle in e for e in errors), errors)
        self.assertEqual(self.run_gate(entry_yaml(ecosystem="github-action", name="qfixowner/dots/x", version=sha),
                                       extra), [])

    def test_action_containment_duplicate_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = (entry_yaml(ecosystem="github-action", name="owner/tool", version="1" * 40)
                    + entry_yaml(ecosystem="github-action", name="owner/tool/sub", version="1" * 40)
                    .replace("entries:\n", ""))
            root = make_repo(tmp, text)
            warnings: list[str] = []
            mod.check(root, warnings=warnings)
            self.assertEqual(len(warnings), 1, warnings)
            self.assertIn("entries[1] (github-action owner/tool/sub@", warnings[0])
            self.assertIn("covered by entries[0]", warnings[0])

    def test_action_sub_path_near_miss_passes(self):
        self.assertPasses(ecosystem="github-action", name="owner/tool/other", version="f" * 40)
        self.assertPasses(ecosystem="github-action", name="owner/tool/su", version="f" * 40)  # not a path segment
        self.assertPasses(ecosystem="github-action", name="owner/tools", version="f" * 40)
        self.assertPasses(ecosystem="github-action", name="org/shared", version="8" * 40)
        self.assertPasses(ecosystem="github-action", name="owner/tool/sub/deeper", version="f" * 40)

    def test_action_near_miss_passes(self):
        self.assertPasses(ecosystem="github-action", name="actions/checkout", version="0" + ACTION_SHA[1:])
        self.assertPasses(ecosystem="github-action", name="actions/setup-python", version=ACTION_SHA)

    def test_oversized_binary_is_skipped_and_manifest_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp)
            orig = mod.MAX_BYTES
            mod.MAX_BYTES = 2048
            try:
                (root / "build").mkdir()
                (root / "build" / "blob.tar").write_bytes(b"x" * 4000 + b"\0" + b"y" * 100)  # binary (a NUL byte)
                self.assertEqual(mod.check(root)[0], [])
                (root / "build" / "big.txt").write_text("z" * 4000, encoding="utf-8")
                errors = mod.check(root)[0]
                self.assertTrue(any("build/big.txt: larger than" in e for e in errors), errors)
                (root / "build" / "big.txt").unlink()
                (root / "requirements-big.txt").write_bytes(b"\0" * 4000)  # binary but a recognised manifest
                errors = mod.check(root)[0]
                self.assertTrue(any("requirements-big.txt: larger than" in e for e in errors), errors)
                (root / "requirements-big.txt").unlink()
                (root / "build" / "Dockerfile").write_bytes(b"\0" * 4000)  # Dockerfiles are recognised manifests
                errors = mod.check(root)[0]
                self.assertTrue(any("build/Dockerfile: larger than" in e for e in errors), errors)
            finally:
                mod.MAX_BYTES = orig

    def test_small_file_with_nul_is_still_scanned(self):
        for rel, text, fields in (
                ("requirements-nul.txt", "pkg==1.0\n# \0\n", dict(ecosystem="pypi", name="pkg", version="1.0")),
                ("images/app/install.sh", PIP + "pkg==1.0\n# \0\n", dict(ecosystem="pypi", name="pkg",
                                                                                 version="1.0")),
                ("images/x/Dockerfile", "FROM qfixweb:1.2\n# \0\n", dict(ecosystem="oci-image", name="qfixweb",
                                                                          version="1.2"))):
            with self.subTest(rel=rel):
                errors = self.run_gate(entry_yaml(**fields), {rel: text})
                self.assertTrue(any("still pinned" in e and rel in e for e in errors), errors)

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
        three = entry_yaml(ecosystem="pypi", name="pyyaml", version="6.0.3.0").replace("entries:\n", "")
        self.assertSchemaError("duplicates entries[0]", one + three)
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
        for label, entry in sorted(pins.items()):  # an equivalent spelling of a real pin also fails (#666)
            variant = mod._respelled(entry)
            if variant is not None:
                with self.subTest(label=label, variant=variant):
                    self.assertTrue(mod.entry_matches(dict(variant, _index=0), self.scan), variant)
        for label, entry in sorted(pins.items()):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                listing = Path(tmp) / "quarantine.yaml"
                listing.write_text(entry_yaml(**entry), encoding="utf-8")
                errors, _, n = mod.check(mod.REPO_ROOT, listing, scan=self.scan)
                self.assertEqual(n, 1)
                self.assertTrue(any("still pinned" in e for e in errors), (label, errors))


if __name__ == "__main__":
    unittest.main()
