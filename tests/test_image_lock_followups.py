#!/usr/bin/env python3
"""D-UPS-20 (#103): the documented fail-open limits of the bootstrap image lock (D-UPS-17) and of the content-based
Dockerfile base lock (D-UPS-19) are closed, each fail closed:
  1. `kubectl patch` bodies (`-p`/`--patch`, JSON 6902 `value`, merge/strategic bodies, Secret/ConfigMap `*IMAGE*`
     data) are read; a body the gate cannot read (`--patch-file`, a variable, a heredoc, stdin) fails, except a
     Secret/ConfigMap patch fed by a literal `printf '{...}'` format on the same line with no `image` on it.
  2. An image variable cannot be overridden from the environment: `${X_IMAGE:-default}` (and `:=`, `-`, `=`, `+`)
     fails anywhere, a variable is checked only after an unconditional literal assignment of the same file (not one
     inside if/while/case or after `&&`/`||`), and Python `os.environ`/`os.getenv` lookups of an `*IMAGE*` name fail.
  3. Python under scripts/ and csp/ (not scripts/ci/) is scanned with the same rules: string constants, command
     lists, `*IMAGE*` constants, `image`/`imageName` dict keys and keyword arguments.
  4. Local Kustomize `resources:`/`bases:` are followed (outside scripts/, csp/ and tests/ too) and their images
     checked; a missing resource fails unless it is the recorded upstream artifact the bootstrap fetches next to the
     overlay (`fetched_as` in scripts/ci/bootstrap-upstream-images.yaml); JSON 6902 `copy`/`move` fail closed.
  5. A `.gitmodules` file or a gitlink fails the base lock; a leading third-party `# syntax=` frontend (or `//`
     directive, or a JSON `syntax` key) makes any file Dockerfile-shaped; an overlong line is not shlex-split
     (quadratic) but fails closed at once.
Every case fails on the D-UPS-19 gate (a808cfc) and passes on this one; the real repository passes unchanged.

Evidence class: static only. Nothing is pulled, built or applied.
"""
import base64
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_followups", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
VERSIONS = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
BUSYBOX = "busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662"
SEAWEED = "docker.io/chrislusf/seaweedfs:4.41@sha256:43b768cd62b00d132439cda881b93fd1adebf1b315e996e794087743821d771d"
SCRIPT = "scripts/common/barman-cloud-plugin.sh"
OVERLAY = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
INVENTORY = "scripts/ci/bootstrap-upstream-images.yaml"
FSYNC = "scripts/ops/seaweedfs-fsync-crash-test.sh"
MIN = (18, 18)
GIT = shutil.which("git")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def record(rel: str, ref: str = BUSYBOX) -> str:
    """VERSIONS.md with one more per-file bootstrap image record (next to the busybox probe record)."""
    anchor = f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}`"
    assert VERSIONS.count(anchor) == 1
    return VERSIONS.replace(anchor, f"{anchor} `{rel} IMAGE {ref}`")


class Base(unittest.TestCase):
    def copy_tree(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="image-lock-followups-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for top in ("scripts", "csp", "tests"):
            shutil.copytree(ROOT / top, tmp / top, ignore=shutil.ignore_patterns("__pycache__", ".terraform"))
        return tmp

    def scan(self, root: Path, versions: str = VERSIONS) -> list[str]:
        return pin.scan_bootstrap_images(root, versions, MIN)

    def append(self, root: Path, rel: str, text: str) -> None:
        with (root / rel).open("a", encoding="utf-8") as handle:
            handle.write(text)

    def write(self, root: Path, rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    def edit(self, root: Path, rel: str, old: str, new: str) -> None:
        text = (root / rel).read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, f"{rel}: {old!r}")
        (root / rel).write_text(text.replace(old, new), encoding="utf-8")

    def assertFailsAt(self, errors: list[str], rel: str, needle: str = "") -> None:
        self.assertTrue(any(e.startswith(rel) and needle in e for e in errors), errors)


class RepositoryTests(Base):
    def test_repository_passes(self):
        self.assertEqual(pin.scan_bootstrap_images(), [])
        self.assertEqual(self.scan(self.copy_tree()), [])

    def test_python_files_are_scanned_except_the_gates(self):
        paths = {str(p.relative_to(ROOT)) for p in pin.bootstrap_image_paths()}
        self.assertIn("scripts/ops/check-live-drift.py", paths)
        self.assertIn("scripts/release/generate_sbom.py", paths)
        self.assertFalse(any(p.startswith("scripts/ci/") for p in paths))
        self.assertFalse(any(p.startswith("tests/") and p.endswith(".py") for p in paths), "tests/*.py are gate tests")

    def test_fsync_harness_has_no_environment_override(self):
        text = (ROOT / FSYNC).read_text(encoding="utf-8")
        self.assertIn(f'IMAGE="{SEAWEED}"', text)
        self.assertNotIn("${FSYNC_TEST_IMAGE", text)


class KubectlPatchTests(Base):
    """Item 1: an image set through `kubectl patch` is read and checked."""
    JSON_OP = "[{{\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/image\",\"value\":\"{}\"}}]"

    def test_json_patch_value_is_checked(self):
        for line in (
            f"kubectl -n cnpg-system patch deployment barman-cloud --type=json -p '{self.JSON_OP.format('busybox:1.36')}'\n",
            f"kubectl -n cnpg-system patch deployment/barman-cloud --type json --patch '{self.JSON_OP.format('busybox:1.36')}'\n",
            f"kubectl patch deploy barman-cloud --type=json \\\n  --patch='{self.JSON_OP.format('busybox:1.36')}'\n",
            "kubectl patch deploy x -p 'spec: {template: {spec: {containers: [{name: c, image: \"busybox:1.36\"}]}}}'\n",
            "kubectl patch deploy x --type=json -p '[{\"op\":\"add\",\"path\":\"/spec/template/spec/containers/-\","
            "\"value\":{\"name\":\"c\",\"image\":\"busybox:1.36\"}}]'\n",
        ):
            with self.subTest(line=line):
                tmp = self.copy_tree()
                self.append(tmp, SCRIPT, line)
                self.assertFailsAt(self.scan(tmp), f"{SCRIPT}:", "busybox:1.36")

    def test_secret_and_configmap_image_data_is_checked(self):
        b64 = base64.b64encode(b"busybox:1.36").decode()
        for line in (
            f"kubectl -n cnpg-system patch secret plugin-barman-cloud --type merge -p '{{\"data\":{{\"SIDECAR_IMAGE\":\"{b64}\"}}}}'\n",
            "kubectl patch cm x --type merge -p '{\"data\":{\"OPERATOR_IMAGE\":\"busybox:1.36\"}}'\n",
            f"kubectl patch secret x --type=json -p '[{{\"op\":\"replace\",\"path\":\"/data/SIDECAR_IMAGE\",\"value\":\"{b64}\"}}]'\n",
        ):
            with self.subTest(line=line):
                tmp = self.copy_tree()
                self.append(tmp, SCRIPT, line)
                self.assertFailsAt(self.scan(tmp), f"{SCRIPT}:")

    def test_pinned_recorded_patch_passes(self):
        tmp = self.copy_tree()
        self.append(tmp, SCRIPT, f"kubectl patch deploy x --type=json -p '{self.JSON_OP.format(BUSYBOX)}'\n")
        self.assertFailsAt(self.scan(tmp), f"{SCRIPT}:", "not recorded in VERSIONS.md")
        self.assertEqual(self.scan(tmp, record(SCRIPT)), [])

    def test_unreadable_patch_bodies_fail_closed(self):
        for line in (
            "kubectl patch deploy x --patch-file image-patch.json\n",
            "kubectl patch deploy x --patch-file=image-patch.yaml\n",
            "cat image-patch.json | kubectl patch deploy x --patch-file /dev/stdin\n",
            "kubectl patch deploy x -p \"$PATCH\"\n",
            "kubectl patch deploy x -p \"$(cat image-patch.json)\"\n",
            "kubectl patch secret x --type merge --patch-file /dev/stdin <<EOF\n{\"data\": {}}\nEOF\n",
            "cat p.json | kubectl patch secret x --type merge --patch-file /dev/stdin\n",
            "printf '{\"data\":{\"SIDECAR_IMAGE\":\"%s\"}}' \"$v\" | kubectl patch secret x --type merge --patch-file /dev/stdin\n",
            "kubectl patch -f thing.yaml -p \"$PATCH\"\n",
            "echo '{\"data\":{}}' | kubectl patch secret x --type merge --patch-file /dev/stdin\n",
            "printf '%s' \"$(cat p.json)\" | kubectl patch secret x --type merge --patch-file /dev/stdin\n",
            "out=$(kubectl patch deploy x --patch-file p.json)\n",
            "kubectl patch deploy x --type=json -p '[{\"op\":\"copy\",\"from\":\"/spec/template/spec/containers/0\","
            "\"path\":\"/spec/template/spec/containers/1\"}]'\n",
            "kubectl patch deploy x --type=json -p '{\"op\": \"replace\"}'\n",
        ):
            with self.subTest(line=line):
                tmp = self.copy_tree()
                self.append(tmp, SCRIPT, line)
                self.assertFailsAt(self.scan(tmp), f"{SCRIPT}:", "fail closed")

    def test_literal_secret_patches_without_images_pass(self):
        refs, errors = pin.shell_image_refs("s.sh", (
            "printf '{\"stringData\":{\"%s\":\"%s\"}}' \"$1\" \"$(openssl rand -hex 16)\" | \\\n"
            "  kubectl -n platform-system patch secret beluga-credentials --type merge --patch-file /dev/stdin\n"
            "kubectl -n argocd patch configmap argocd-cmd-params-cm --type merge \\\n"
            "  -p '{\"data\":{\"server.insecure\":\"true\"}}'\n"
            "kubectl -n kube-system patch addon coredns --type=merge -p '{\"spec\":{\"checksum\":\"\"}}'\n"))
        self.assertEqual((refs, errors), ([], []))


class EnvironmentOverrideTests(Base):
    """Item 2: an image variable cannot take its value from the environment."""

    def test_override_default_fails(self):
        tmp = self.copy_tree()
        self.edit(tmp, FSYNC, f'IMAGE="{SEAWEED}"', f'IMAGE="${{FSYNC_TEST_IMAGE:-{SEAWEED}}}"')
        self.assertFailsAt(self.scan(tmp), f"{FSYNC}:", "environment")

    def test_shell_override_forms_fail(self):
        p = f"PROBE_IMAGE='{BUSYBOX}'\n"
        use = 'kubectl run p --image="${PROBE_IMAGE}"\n'
        cases = {
            "assign default": f': "${{PROBE_IMAGE:={BUSYBOX}}}"\n' + use,
            "default at the use": p + 'kubectl run p --image="${PROBE_IMAGE:-x:1}"\n',
            "alternate value": p + 'echo "${PROBE_IMAGE:+x}"\n' + use,
            "conditional assignment": f'if [[ -z "$PROBE_IMAGE" ]]; then\n  PROBE_IMAGE=\'{BUSYBOX}\'\nfi\n' + use,
            "assignment after ||": f"[[ -v PROBE_IMAGE ]] || PROBE_IMAGE='{BUSYBOX}'\n" + use,
            "assignment in a loop": f"while false; do\n  PROBE_IMAGE='{BUSYBOX}'\ndone\n" + use,
            "use before the assignment": use + p,
            "brace group after &&": f"[[ -n x ]] && {{\n  PROBE_IMAGE='{BUSYBOX}'\n}}\n" + use,
            "fake fi inside a multi-line string": f"if [[ -n \"${{X:-}}\" ]]; then\n  echo 'a\nfi\n}}'\n"
                                                  f"  PROBE_IMAGE='{BUSYBOX}'\nfi\n" + use,
            "command prefix only": f"PROBE_IMAGE='{BUSYBOX}' true\n" + use,
            "inside a heredoc": f"cat <<EOF\nPROBE_IMAGE='{BUSYBOX}'\nEOF\n" + use,
        }
        records = {"s.sh": {("busybox", "1.36"): {BUSYBOX.split("@")[1]}}}
        for label, text in cases.items():
            with self.subTest(label):
                refs, errors = pin.shell_image_refs("s.sh", text)
                errors += pin.evaluate_bootstrap_lock({"s.sh": refs} if refs else {}, records, {})
                self.assertTrue([e for e in errors if "stale" not in e], f"{label}: {errors}")

    def test_unconditional_assignments_still_pass(self):
        records = {"s.sh": {("busybox", "1.36"): {BUSYBOX.split("@")[1]}}}
        for label, text in {
            "top level": f"PROBE_IMAGE='{BUSYBOX}'\nrun() {{\n  kubectl run p --image=\"$PROBE_IMAGE\"\n}}\nrun\n",
            "export": f"export PROBE_IMAGE=\"{BUSYBOX}\"\nkubectl run p --image=\"${{PROBE_IMAGE}}\"\n",
            "function-local": f"f() {{\n  local PROBE_IMAGE='{BUSYBOX}'\n  kubectl run p --image=\"$PROBE_IMAGE\"\n}}\n",
            "function defined first": f"f() {{\n  kubectl run p --image=\"$PROBE_IMAGE\"\n}}\nPROBE_IMAGE='{BUSYBOX}'\nf\n",
        }.items():
            with self.subTest(label):
                refs, errors = pin.shell_image_refs("s.sh", text)
                errors += pin.evaluate_bootstrap_lock({"s.sh": refs} if refs else {}, records, {})
                self.assertEqual(errors, [], label)

    def test_python_environment_lookup_fails(self):
        for body in (f'IMAGE = os.environ.get("FSYNC_TEST_IMAGE", "{SEAWEED}")\n',
                     'image = os.getenv("PROBE_IMAGE")\n',
                     'image = os.environ["PROBE_IMAGE"]\n'):
            with self.subTest(body=body):
                tmp = self.copy_tree()
                self.write(tmp, "scripts/ops/probe.py", "import os\n" + body)
                self.assertFailsAt(self.scan(tmp), "scripts/ops/probe.py:", "environment")


class PythonTests(Base):
    """Item 3: Python under scripts/ references images under the same rules."""
    REL = "scripts/ops/probe.py"

    def test_tag_only_images_in_python_fail(self):
        cases = {
            "command list": 'import subprocess\nsubprocess.run(["kubectl", "run", "p", "--image=busybox:1.36"])\n',
            "command list, separate value": 'subprocess.run(["kubectl", "run", "p", "--image", "busybox:1.36"])\n',
            "docker run list": 'subprocess.run(["docker", "run", "--rm", "busybox:1.36", "true"])\n',
            "shell string": 'subprocess.run("kubectl run p --image=busybox:1.36", shell=True)\n',
            "IMAGE constant": 'PROBE_IMAGE = "busybox:1.36"\n',
            "manifest string": 'M = """\nspec:\n  containers:\n  - name: c\n    image: busybox:1.36\n"""\n',
            "manifest dict": 'POD = {"name": "c", "image": "busybox:1.36"}\n',
            "keyword": 'container = client.V1Container(name="c", image="busybox:1.36")\n',
            "patch list": 'subprocess.run(["kubectl", "patch", "deploy", "x", "--type=json", "-p", '
                          '\'[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"busybox:1.36"}]\'])\n',
        }
        for label, text in cases.items():
            with self.subTest(label):
                tmp = self.copy_tree()
                self.write(tmp, self.REL, text)
                self.assertFailsAt(self.scan(tmp), f"{self.REL}:")

    def test_unverifiable_python_images_fail_closed(self):
        cases = {
            "variable in a command list": 'def f(image):\n    subprocess.run(["kubectl", "run", "p", "--image", image])\n',
            "f-string flag": 'def f(image):\n    subprocess.run(["kubectl", "run", "p", f"--image={image}"])\n',
            "runtime without a literal": 'def f(i):\n    subprocess.run(["docker", "run", i])\n',
            "container dict from a variable": 'def f(i):\n    return {"name": "c", "image": i, "command": ["true"]}\n',
            "keyword from a variable": 'def f(i):\n    return client.V1Container(name="c", image=i)\n',
            "computed IMAGE constant": 'PROBE_IMAGE = "busybox" + ":1.36"\n',
            "unparsable": "def f(:\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                tmp = self.copy_tree()
                self.write(tmp, self.REL, text)
                self.assertFailsAt(self.scan(tmp), f"{self.REL}:")

    def test_pinned_recorded_python_image_passes(self):
        tmp = self.copy_tree()
        self.write(tmp, self.REL, f'import subprocess\nPROBE_IMAGE = "{BUSYBOX}"\n\n\ndef run():\n'
                                  '    subprocess.run(["kubectl", "run", "p", "--image", PROBE_IMAGE])\n'
                                  '    return {"name": "c", "image": PROBE_IMAGE, "command": ["true"]}\n')
        self.assertFailsAt(self.scan(tmp), f"{self.REL}:", "not recorded in VERSIONS.md")
        self.assertEqual(self.scan(tmp, record(self.REL)), [])


class KustomizeResourceTests(Base):
    """Item 4: local resources are followed wherever they are; copy/move ops fail closed."""
    DEPLOY = "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: x\nspec:\n  template:\n    spec:\n" \
             "      containers:\n      - name: c\n        image: {}\n"

    def add_resource(self, root: Path, entry: str, key: str = "resources") -> None:
        if key == "resources":
            self.edit(root, OVERLAY, "  - manifest.yaml\n", f"  - manifest.yaml\n  - {entry}\n")
        else:
            self.append(root, OVERLAY, f"{key}:\n  - {entry}\n")

    def test_resource_outside_the_scan_roots_is_followed(self):
        for entry, files, failing in (
            ("../../../gitops/extra.yaml", {"gitops/extra.yaml": self.DEPLOY.format("busybox:1.36")}, "gitops/extra.yaml"),
            ("../../../gitops/extra", {"gitops/extra/kustomization.yaml": "resources: [deploy.yaml]\n",
                                       "gitops/extra/deploy.yaml": self.DEPLOY.format("busybox:1.36")},
             "gitops/extra/deploy.yaml"),
            ("../../../gitops/extra", {"gitops/extra/kustomization.yaml": "resources: [deploy.yaml]\n"
                                                                          "images:\n- name: x\n  newTag: '2'\n",
                                       "gitops/extra/deploy.yaml": self.DEPLOY.format(BUSYBOX)},
             "gitops/extra/kustomization.yaml"),
            ("../../../gitops/extra", {"gitops/extra/kustomization.yaml": "resources: [deploy.yaml]\n"
                                                                          "replacements:\n- source: {kind: X}\n",
                                       "gitops/extra/deploy.yaml": "kind: ConfigMap\n"},
             "gitops/extra/kustomization.yaml"),
        ):
            with self.subTest(entry=entry, failing=failing):
                tmp = self.copy_tree()
                for rel, text in files.items():
                    self.write(tmp, rel, text)
                self.add_resource(tmp, entry)
                self.assertFailsAt(self.scan(tmp), failing)

    def test_bases_entry_is_followed(self):
        tmp = self.copy_tree()
        self.write(tmp, "gitops/extra.yaml", self.DEPLOY.format("busybox:1.36"))
        self.add_resource(tmp, "../../../gitops/extra.yaml", key="bases")
        self.assertFailsAt(self.scan(tmp), "gitops/extra.yaml", "tag-only")

    def test_pinned_recorded_outside_resource_passes(self):
        tmp = self.copy_tree()
        self.write(tmp, "gitops/extra.yaml", self.DEPLOY.format(BUSYBOX))
        self.add_resource(tmp, "../../../gitops/extra.yaml")
        self.assertFailsAt(self.scan(tmp), "gitops/extra.yaml", "not recorded")
        self.assertEqual(self.scan(tmp, record("gitops/extra.yaml")), [])

    def test_unfollowable_resources_fail_closed(self):
        for entry, create in (("missing.yaml", None), ("../../../gitops/missing.yaml", None),
                              ("../../../../outside.yaml", None), ("/etc/manifest.yaml", None),
                              ("extra.txt", "scripts/gitops/barman-cloud-plugin/extra.txt"),
                              ("../../../gitops/nokust", "gitops/nokust/deploy.yaml")):
            with self.subTest(entry=entry):
                tmp = self.copy_tree()
                if create:
                    self.write(tmp, create, self.DEPLOY.format(BUSYBOX))
                self.add_resource(tmp, entry)
                self.assertFailsAt(self.scan(tmp), OVERLAY, "Kustomize resource")

    def test_fetched_upstream_manifest_needs_its_record(self):
        tmp = self.copy_tree()
        self.edit(tmp, INVENTORY, "    fetched_as: manifest.yaml\n", "")
        self.assertFailsAt(self.scan(tmp), OVERLAY, "manifest.yaml")
        errors = pin.evaluate_upstream_images({}, {"artifacts": [{"url": "u", "sha256": "s", "images": [], "note": "n",
                                                                   "fetched_as": "a/b.yaml"}]})
        self.assertTrue(any("fetched_as" in e for e in errors), errors)

    def test_json6902_copy_and_move_fail_closed(self):
        for op in ("copy", "move"):
            with self.subTest(op=op):
                tmp = self.copy_tree()
                patch = "scripts/gitops/barman-cloud-plugin/dup.yaml"
                self.edit(tmp, OVERLAY, "  - path: sidecar-image.yaml\n",
                          "  - path: sidecar-image.yaml\n  - path: dup.yaml\n    target: {kind: Deployment}\n")
                self.write(tmp, patch, f"- op: {op}\n  from: /spec/template/spec/containers/0\n"
                                       "  path: /spec/template/spec/containers/1\n")
                self.assertFailsAt(self.scan(tmp), patch, "fail closed")


class ContentLockFollowupTests(unittest.TestCase):
    """Item 5: D-UPS-19 Low notes."""

    def tree(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="content-followups-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    def write(self, root: Path, rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    @unittest.skipUnless(GIT, "git is required (CI has it)")
    def test_submodules_fail_closed(self):
        tmp = self.tree()
        git(tmp, "init", "-q")
        self.write(tmp, "README", "x\n")
        git(tmp, "add", "README")
        git(tmp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
        head = subprocess.run(["git", "-C", str(tmp), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        git(tmp, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/sub")
        self.assertTrue(any("vendor/sub" in e and "submodule" in e for e in pin.scan_dockerfiles(tmp, "", (0, 0))))
        tmp = self.tree()
        self.write(tmp, ".gitmodules", '[submodule "x"]\n\tpath = x\n\turl = https://example.invalid/x\n')
        self.assertTrue(any(".gitmodules" in e for e in pin.scan_dockerfiles(tmp, "", (0, 0))))

    def test_third_party_syntax_frontend_is_dockerfile_shaped(self):
        for label, text in {
            "hash directive": "# syntax=docker.io/evil/frontend:1\nnot a dockerfile body\n",
            "after shebang-like comment": "# just a note\n# syntax = evil/fe@sha256:" + "a" * 64 + "\nhello\n",
            "slash directive": "#!/usr/bin/env thing\n// syntax=evil/fe:1\nbody\n",
            "json syntax key": '{"syntax": "evil/fe:1", "x": 1}\n',
        }.items():
            with self.subTest(label):
                tmp = self.tree()
                self.write(tmp, "images/dbt/build.txt", text)
                self.assertTrue(pin.is_dockerfile_content(text), label)
                self.assertTrue([e for e in pin.scan_dockerfiles(tmp, "", (0, 0)) if e.startswith("images/dbt/build.txt")])
        self.assertFalse(pin.is_dockerfile_content("# syntax=docker/dockerfile:1\nnot a dockerfile body\n"))
        self.assertFalse(pin.is_dockerfile_content("#!/bin/sh\necho syntax=x\n"))

    def test_overlong_arg_line_fails_closed_quickly(self):
        text = "ARG A=" + "x" * (2 * 1024 * 1024) + "\nFROM busybox\n"
        start = time.monotonic()
        _bases, errors = pin.dockerfile_bases("D", text)
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(any("fail closed" in e for e in errors), errors)

    def test_overlong_shell_line_fails_closed_quickly(self):
        line = "kubectl patch deploy x -p '" + "y" * (2 * 1024 * 1024) + "'\n"
        start = time.monotonic()
        _refs, errors = pin.shell_image_refs("s.sh", line)
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(any("fail closed" in e for e in errors), errors)

    def test_real_repository_dockerfiles_unchanged(self):
        names = {str(p.relative_to(ROOT)) for p in pin.dockerfile_paths(ROOT)}
        self.assertEqual(names, {"demo/clickstream-gen/Dockerfile", "images/dbt/Dockerfile",
                                 "images/flink/Dockerfile", "manager/packages/domain-api/Dockerfile",
                                 "manager/packages/web/Dockerfile"})
        self.assertEqual([e for e in pin.scan_dockerfiles() if "submodule" in e or ".gitmodules" in e], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
