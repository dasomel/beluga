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
BUSYBOX = "busybox:1.38@sha256:850f8d5ddea5167d5818f023fbbf809d9dcffc9d3c844e597e26b27b401ab7d5"
SEAWEED = "docker.io/chrislusf/seaweedfs:4.57@sha256:ac75168c58bd25cb9a01ae7e41647373c53a20894ed5696f3aa2d17f12a29e6f"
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
        for top in ("scripts", "csp", "tests", "gitops"):  # gitops: helm values files the bootstrap reads (D-UPS-25)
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
            f"kubectl -n cnpg-system patch deployment barman-cloud --type=json -p '{self.JSON_OP.format('busybox:1.38')}'\n",
            f"kubectl -n cnpg-system patch deployment/barman-cloud --type json --patch '{self.JSON_OP.format('busybox:1.38')}'\n",
            f"kubectl patch deploy barman-cloud --type=json \\\n  --patch='{self.JSON_OP.format('busybox:1.38')}'\n",
            "kubectl patch deploy x -p 'spec: {template: {spec: {containers: [{name: c, image: \"busybox:1.38\"}]}}}'\n",
            "kubectl patch deploy x --type=json -p '[{\"op\":\"add\",\"path\":\"/spec/template/spec/containers/-\","
            "\"value\":{\"name\":\"c\",\"image\":\"busybox:1.38\"}}]'\n",
        ):
            with self.subTest(line=line):
                tmp = self.copy_tree()
                self.append(tmp, SCRIPT, line)
                self.assertFailsAt(self.scan(tmp), f"{SCRIPT}:", "busybox:1.38")

    def test_secret_and_configmap_image_data_is_checked(self):
        b64 = base64.b64encode(b"busybox:1.38").decode()
        for line in (
            f"kubectl -n cnpg-system patch secret plugin-barman-cloud --type merge -p '{{\"data\":{{\"SIDECAR_IMAGE\":\"{b64}\"}}}}'\n",
            "kubectl patch cm x --type merge -p '{\"data\":{\"OPERATOR_IMAGE\":\"busybox:1.38\"}}'\n",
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
        records = {"s.sh": {("busybox", "1.38"): {BUSYBOX.split("@")[1]}}}
        for label, text in cases.items():
            with self.subTest(label):
                refs, errors = pin.shell_image_refs("s.sh", text)
                errors += pin.evaluate_bootstrap_lock({"s.sh": refs} if refs else {}, records, {})
                self.assertTrue([e for e in errors if "stale" not in e], f"{label}: {errors}")

    def test_unconditional_assignments_still_pass(self):
        records = {"s.sh": {("busybox", "1.38"): {BUSYBOX.split("@")[1]}}}
        for label, text in {
            "top level": f"PROBE_IMAGE='{BUSYBOX}'\nrun() {{\n  kubectl run p --image=\"$PROBE_IMAGE\"\n}}\nrun\n",
            "export": f"export PROBE_IMAGE=\"{BUSYBOX}\"\nkubectl run p --image=\"${{PROBE_IMAGE}}\"\n",
            "readonly": f"readonly PROBE_IMAGE='{BUSYBOX}'\nkubectl run p --image=\"$PROBE_IMAGE\"\n",
            "assignment before &&": f"PROBE_IMAGE='{BUSYBOX}' && true\nkubectl run p --image=\"$PROBE_IMAGE\"\n",
            "early return guard": f"[ -n \"$X\" ] && return 0\nPROBE_IMAGE='{BUSYBOX}'\n"
                                  "kubectl run p --image=\"$PROBE_IMAGE\"\n",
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
            "command list": 'import subprocess\nsubprocess.run(["kubectl", "run", "p", "--image=busybox:1.38"])\n',
            "command list, separate value": 'subprocess.run(["kubectl", "run", "p", "--image", "busybox:1.38"])\n',
            "docker run list": 'subprocess.run(["docker", "run", "--rm", "busybox:1.38", "true"])\n',
            "shell string": 'subprocess.run("kubectl run p --image=busybox:1.38", shell=True)\n',
            "IMAGE constant": 'PROBE_IMAGE = "busybox:1.38"\n',
            "manifest string": 'M = """\nspec:\n  containers:\n  - name: c\n    image: busybox:1.38\n"""\n',
            "manifest dict": 'POD = {"name": "c", "image": "busybox:1.38"}\n',
            "keyword": 'container = client.V1Container(name="c", image="busybox:1.38")\n',
            "patch list": 'subprocess.run(["kubectl", "patch", "deploy", "x", "--type=json", "-p", '
                          '\'[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"busybox:1.38"}]\'])\n',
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
            "computed IMAGE constant": 'PROBE_IMAGE = "busybox" + ":1.38"\n',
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
            ("../../../gitops/extra.yaml", {"gitops/extra.yaml": self.DEPLOY.format("busybox:1.38")}, "gitops/extra.yaml"),
            ("../../../gitops/extra", {"gitops/extra/kustomization.yaml": "resources: [deploy.yaml]\n",
                                       "gitops/extra/deploy.yaml": self.DEPLOY.format("busybox:1.38")},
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
        self.write(tmp, "gitops/extra.yaml", self.DEPLOY.format("busybox:1.38"))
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


BB_RECORDS = {"s.sh": {("busybox", "1.38"): {BUSYBOX.split("@")[1]}}}
JSON_IMAGE_OP = '[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"busybox:1.38"}]'
SECRET_IMAGE = '{"data":{"SIDECAR_IMAGE":"YnVzeWJveDoxLjM2"}}'
P_LIT = f"PROBE_IMAGE='{BUSYBOX}'\n"
P_USE = 'kubectl run p --image="${PROBE_IMAGE}"\n'
PY_LIT = f'import os, sys, subprocess\nPROBE_IMAGE = "{BUSYBOX}"\n'
PY_USE = 'subprocess.run(["kubectl", "run", "p", "--image", PROBE_IMAGE])\n'


def lock_errors(kind: str, text: str) -> list[str]:
    """Scanner errors plus record-check errors for one file recorded with the pinned busybox probe image."""
    refs, errors = (pin.shell_image_refs if kind == "sh" else pin.python_image_refs)("s.sh", text)
    errors += pin.evaluate_bootstrap_lock({"s.sh": refs} if refs else {}, BB_RECORDS, {})
    return [e for e in errors if "stale" not in e]


class ReviewRegressionTests(unittest.TestCase):
    """Independent review of D-UPS-20 (ebf9959): every bypass below passed that commit and fails now."""

    def assertAllFail(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertTrue(lock_errors(kind, text), f"{label} passed the gate:\n{text}")

    def assertAllPass(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertEqual(lock_errors(kind, text), [], label)

    def test_h1_shell_conditional_and_function_assignments(self):
        self.assertAllFail("sh", {
            "&& at the end of a line": f"[ -n \"$USE_DEFAULT\" ] &&\n  {P_LIT}" + P_USE,
            "|| at the end of a line": f"[ -n \"$PROBE_SET\" ] ||\n  {P_LIT}" + P_USE,
            "| at the end of a line": f"echo x |\n  {P_LIT}" + P_USE,
            "backslash then &&": f"[ -n \"$X\" ] \\\n  && {P_LIT}" + P_USE,
            "never-called function": f"set_image() {{\n  {P_LIT}}}\n" + P_USE,
            "function called conditionally": f"set_image() {{\n  {P_LIT}}}\n[ -n \"$X\" ] && set_image\n" + P_USE,
            "one-line function": f"set_image() {{ {P_LIT.strip()}; }}\n" + P_USE,
            "subshell function body": f"set_image() (\n  {P_LIT})\nset_image\n" + P_USE,
            "function-local literal": f"f() {{\n  local {P_LIT}  {P_USE}}}\n",
            "function defined before the assignment": f"f() {{\n  {P_USE}}}\n{P_LIT}f\n",
            "background assignment": P_LIT.strip() + " &\n" + P_USE,
            "pipeline assignment": P_LIT.strip() + " | true\n" + P_USE,
        })

    def test_h1_shell_rebinding_after_the_literal(self):
        self.assertAllFail("sh", {
            "read": P_LIT + "read -r PROBE_IMAGE < /tmp/f\n" + P_USE,
            "printf -v": P_LIT + "printf -v PROBE_IMAGE '%s' \"$OVERRIDE\"\n" + P_USE,
            "for": P_LIT + "for PROBE_IMAGE in \"$@\"; do :; done\n" + P_USE,
            "select": P_LIT + "select PROBE_IMAGE in a b; do break; done\n" + P_USE,
            "mapfile": P_LIT + "mapfile -t PROBE_IMAGE < /tmp/f\n" + P_USE,
            "readarray": P_LIT + "readarray PROBE_IMAGE < /tmp/f\n" + P_USE,
            "getopts": P_LIT + "getopts i: PROBE_IMAGE\n" + P_USE,
            "unset": P_LIT + "unset PROBE_IMAGE\n" + P_USE,
            "eval": P_LIT + "eval \"PROBE_IMAGE=\\$OVERRIDE\"\n" + P_USE,
            "eval of a variable": P_LIT + "eval \"$CMD\"\n" + P_USE,
            "source": P_LIT + ". ./env.sh\n" + P_USE,
            "source keyword": P_LIT + "source ./env.sh\n" + P_USE,
            "+=": P_LIT + "PROBE_IMAGE+=\"$SUFFIX\"\n" + P_USE,
            "declare from a variable": P_LIT + "declare PROBE_IMAGE=\"$OTHER\"\n" + P_USE,
            "declare -l": P_LIT + "declare -l PROBE_IMAGE\n" + P_USE,
            "declare -x without a value": P_LIT + "declare -x PROBE_IMAGE\n" + P_USE,
            "typeset": P_LIT + "typeset PROBE_IMAGE\n" + P_USE,
            "export without a value": "export PROBE_IMAGE\n" + P_USE,
            "local without a value": P_LIT + "local PROBE_IMAGE\n" + P_USE,
            "let": P_LIT + "let PROBE_IMAGE=1\n" + P_USE,
            "declare -n": P_LIT + "declare -n PROBE_IMAGE=OTHER\n" + P_USE,
        })

    def test_h1_python_rebinding(self):
        self.assertAllFail("py", {
            "BoolOp env override": PY_LIT + 'PROBE_IMAGE = os.getenv("PROBE_REF") or PROBE_IMAGE\n' + PY_USE,
            "IfExp argv override": PY_LIT + "PROBE_IMAGE = sys.argv[1] if len(sys.argv) > 1 else PROBE_IMAGE\n" + PY_USE,
            "environ.copy().get": PY_LIT + 'PROBE_IMAGE = os.environ.copy().get("PROBE_IMAGE", PROBE_IMAGE)\n' + PY_USE,
            "BoolOp only": 'import os\nPROBE_IMAGE = os.getenv("PROBE_REF") or "busybox:1.38"\n'
                           'POD = {"name": "c", "image": PROBE_IMAGE, "command": ["true"]}\n',
            "input()": PY_LIT + "PROBE_IMAGE = input()\n" + PY_USE,
            "augmented": PY_LIT + "PROBE_IMAGE += sys.argv[1]\n" + PY_USE,
            "tuple unpacking": PY_LIT + "PROBE_IMAGE, x = sys.argv[1], 2\n" + PY_USE,
            "starred unpacking": PY_LIT + "*PROBE_IMAGE, = sys.argv\n" + PY_USE,
            "for target": PY_LIT + "for PROBE_IMAGE in sys.argv:\n    pass\n" + PY_USE,
            "walrus": PY_LIT + "if (PROBE_IMAGE := sys.argv[1]):\n    pass\n" + PY_USE,
            "with target": PY_LIT + "with open('f') as PROBE_IMAGE:\n    pass\n" + PY_USE,
            "global rebinding": PY_LIT + "def f():\n    global PROBE_IMAGE\n    PROBE_IMAGE = 'x'\n" + PY_USE,
            "function parameter": PY_LIT + "def f(PROBE_IMAGE):\n    " + PY_USE,
            "second different literal": PY_LIT + f'PROBE_IMAGE = "{BUSYBOX.replace("850f", "0000")}"\n' + PY_USE,
            "literal inside if": "import sys, subprocess\nif sys.argv[1:]:\n"
                                 f'    PROBE_IMAGE = "{BUSYBOX}"\n' + PY_USE,
            "literal in a function": f'import subprocess\ndef f():\n    PROBE_IMAGE = "{BUSYBOX}"\n    ' + PY_USE,
            "import": "from settings import PROBE_IMAGE\n" + PY_USE,
            "del": PY_LIT + "del PROBE_IMAGE\n" + PY_USE,
        })
        self.assertAllPass("py", {
            "module constant": PY_LIT + PY_USE,
            "same literal twice": PY_LIT + f'PROBE_IMAGE = "{BUSYBOX}"\n' + PY_USE,
            "compiled pattern": 'import re\nIMAGE_ROW_RE = re.compile(r"`([a-z./-]+):([0-9.]+)`")\n',
        })

    def test_m1_unknown_kubectl_flags_fail_closed(self):
        self.assertAllFail("sh", {
            "--profile before patch": f"kubectl --profile none patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "--vmodule before patch": f"kubectl --vmodule x=2 patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "--log-flush-frequency": f"kubectl --log-flush-frequency 5s patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "--profile after patch": f"kubectl patch --profile none secret s --type merge -p '{SECRET_IMAGE}'\n",
            "--profile before patch, secret": f"kubectl --profile none patch secret s --type merge -p '{SECRET_IMAGE}'\n",
            "--dry-run with a separate value": f"kubectl patch --dry-run server secret s --type merge -p '{SECRET_IMAGE}'\n",
            "-p and --patch-file": "kubectl patch deploy x --patch-file evil.json -p '{}'\n",
            "-p twice": f"kubectl patch deploy x --type=json -p '{JSON_IMAGE_OP}' -p '[]'\n",
        })

    def test_m2_unparsed_patch_invocations_fail_closed(self):
        self.assertAllFail("sh", {
            "backticks": f"x=`kubectl patch deploy x --type=json -p '{JSON_IMAGE_OP}'`\n",
            "bash -c": "bash -c 'kubectl patch deploy x --type=json -p \"$P\"'\n",
            "sh -c with a literal body": "sh -c \"kubectl patch deploy x --type=json -p '[]'\"\n",
            "$KUBECTL": f"\"$KUBECTL\" patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "${KUBECTL_BIN}": f"${{KUBECTL_BIN}} patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "alias k": f"k patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
            "wrapper function": f"kc() {{ kubectl \"$@\"; }}\nkc patch deploy x --type=json -p '{JSON_IMAGE_OP}'\n",
        })

    def test_m3_printf_escapes_fail_closed(self):
        tail = " | kubectl patch secret s --type merge --patch-file /dev/stdin\n"
        self.assertAllFail("sh", {
            "\\x escape": "printf '{\"stringData\":{\"SIDECAR_\\x49MAGE\":\"busybox:1.38\"}}'" + tail,
            "octal escape": "printf '{\"stringData\":{\"SIDECAR_\\111MAGE\":\"busybox:1.38\"}}'" + tail,
            "\\u escape": "printf '{\"stringData\":{\"SIDECAR_\\u0049MAGE\":\"busybox:1.38\"}}'" + tail,
            "JSON \\u escape": "printf '{\"stringData\":{\"SIDECAR_\\\\u0049MAGE\":\"busybox:1.38\"}}'" + tail,
            "%b argument": "printf '{\"stringData\":{\"%b\":\"busybox:1.38\"}}' 'SIDECAR_\\x49MAGE'" + tail,
            "escaped literal argument": "printf '{\"stringData\":{\"%s\":\"busybox:1.38\"}}' 'SIDECAR_\\u0049MAGE'" + tail,
        })
        self.assertAllPass("sh", {
            "rbac newline": "printf '{\"data\":{\"policy.csv\":\"g, admins, role:admin\\\\n\"}}'"
                            " | kubectl -n argocd patch configmap argocd-rbac-cm --type merge --patch-file /dev/stdin\n",
        })

    def test_m4_python_strings_built_from_parts(self):
        self.assertAllFail("py", {
            "concatenated shell string": 'import subprocess, sys\nsubprocess.run("kubectl run p --restart=Never --image="'
                                         ' + sys.argv[1], shell=True)\n',
            "concatenated patch": 'import subprocess, sys\nsubprocess.run("kubectl patch deploy x --type=json -p \'[{\\"op\\":'
                                  '\\"replace\\",\\"path\\":\\"/spec/template/spec/containers/0/image\\",\\"value\\":\\""'
                                  ' + sys.argv[1] + "\\"}]\'", shell=True)\n',
            "concatenation in a function": 'def f(i):\n    subprocess.run("kubectl run p --image=" + i, shell=True)\n',
            "shlex.split": 'import shlex\ndef f(i):\n    subprocess.run(shlex.split("kubectl run p --image " + i))\n',
            "%-format": 'def f(i):\n    subprocess.run("kubectl run p --image=%s" % i, shell=True)\n',
            "/usr/bin/env prefix": 'def f(i):\n    subprocess.run(["/usr/bin/env", "kubectl", "run", "p", "--image", i])\n',
            "command name from a variable": 'KUBECTL = "kubectl"\ndef f(i):\n'
                                            '    subprocess.run([KUBECTL, "run", "p", "--image", i])\n',
            "list concatenation": 'def f(i):\n    subprocess.run(["kubectl"] + ["run", "p", "--image", i])\n',
            "bytes": 'import subprocess\nsubprocess.run(b"kubectl run p --image=busybox:1.38", shell=True)\n',
            "environ imported by name": 'from os import environ\nimg = environ.get("PROBE_IMAGE")\n',
            "computed environment key": 'import os\nk = "PROBE_" + "IMAGE"\nimg = os.environ[k]\n',
            "copied environment": 'import os\ne = dict(os.environ)\nimg = e["PROBE_IMAGE"]\n',
            "getattr environ": 'import os\nimg = getattr(os, "environ")["PROBE_IMAGE"]\n',
            "pod dict without container keys": 'def f(i):\n    return {"spec": {"containers": [{"name": "c", "image": i}]}}\n',
            "item assignment": 'def f(c, i):\n    c["image"] = i\n',
            "V1Container positional": 'def f(i):\n    return client.V1Container("c", i)\n',
        })

    def test_l1_env_value_by_index_fails_closed(self):
        self.assertAllFail("sh", {
            "env value": "kubectl patch deploy x --type=json -p '[{\"op\":\"replace\","
                         "\"path\":\"/spec/template/spec/containers/0/env/0/value\",\"value\":\"busybox:1.38\"}]'\n",
            "env name": "kubectl patch deploy x --type=json -p '[{\"op\":\"replace\","
                        "\"path\":\"/spec/template/spec/containers/0/env/0/name\",\"value\":\"SIDECAR_IMAGE\"}]'\n",
        })
        errors: list[str] = []
        pin.json6902_image_refs("p.yaml", [{"op": "replace", "path": "/spec/template/spec/containers/0/env/1/value",
                                            "value": "x"}], errors)
        self.assertTrue(errors)

    def test_l3_allowed_json_syntax_key(self):
        self.assertFalse(pin.is_dockerfile_content('{"syntax": "docker/dockerfile:1", "x": 1}\n'))
        self.assertTrue(pin.is_dockerfile_content('{"syntax": "docker/dockerfile:1", "SYNTAX": "evil/fe:1"}\n'))


PY_HEAD = "import os, sys, subprocess\n"
ARGV = "sys.argv[1]"


class DUps21Tests(unittest.TestCase):
    """D-UPS-21 (#103): the Medium/Low follow-ups of the D-UPS-20 review (2d0bc4a). Every bypass below passed the
    D-UPS-20 gate (056bbae) and fails now; the pass cases keep the forms the repository uses."""

    def assertAllFail(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertTrue(lock_errors(kind, text), f"{label} passed the gate:\n{text}")

    def assertAllPass(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertEqual(lock_errors(kind, text), [], label)

    def test_m1_incrementally_built_command_lists_fail_closed(self):
        self.assertAllFail("py", {k: PY_LIT + v for k, v in {
            "+=": f'cmd = ["kubectl"]\ncmd += ["run", "p", "--image", {ARGV}]\nsubprocess.run(cmd)\n',
            "extend": f'cmd = ["kubectl", "run", "p"]\ncmd.extend(["--image", {ARGV}])\nsubprocess.run(cmd)\n',
            "append after --image": f'cmd = ["kubectl", "run", "p", "--image"]\ncmd.append({ARGV})\n'
                                    "subprocess.run(cmd)\n",
            "insert of the command": f'cmd = ["run", "p", "--image", {ARGV}]\ncmd.insert(0, "kubectl")\n',
            "empty list then append": f'cmd = []\ncmd.append("kubectl")\ncmd.extend(["run", "p", "--image", {ARGV}])\n',
            "cmd = cmd + [...]": f'cmd = ["kubectl", "run", "p"]\ncmd = cmd + ["--image", {ARGV}]\n',
            "tuple +=": f'cmd = ("kubectl",)\ncmd += ("run", "p", "--image", {ARGV})\n',
            "docker run positional": f'cmd = ["docker"]\ncmd.extend(["run", "--rm", {ARGV}])\n',
            "in a function": 'def f(i):\n    cmd = ["kubectl"]\n    cmd += ["run", "p", "--image", i]\n'
                             "    subprocess.run(cmd)\n",
            "extend with a non-literal": 'cmd = ["kubectl", "run", "p"]\ncmd.extend(sys.argv[1:])\n',
            "+= a non-literal": 'cmd = ["kubectl", "run", "p"]\ncmd += sys.argv[1:]\n',
            "append in a loop": 'cmd = ["kubectl", "run", "p"]\nfor a in sys.argv[1:]:\n    cmd.append(a)\n',
            "+= in a branch": f'cmd = ["kubectl", "run", "p"]\nif sys.argv[1:]:\n    cmd += ["--image", {ARGV}]\n',
            "slice assignment": f'cmd = ["kubectl", "get", "pods"]\ncmd[1:] = ["run", "p", "--image", {ARGV}]\n',
            "item assignment": f'cmd = ["kubectl", "run", "p", "--image", PROBE_IMAGE]\ncmd[4] = {ARGV}\n',
            "insert at a computed index": f'cmd = ["kubectl", "run", "p"]\ncmd.insert(len(cmd), "--image=" + {ARGV})\n',
            "dangling --image then +": f'cmd = ["kubectl", "run", "p", "--image"]\nsubprocess.run(cmd + [{ARGV}])\n',
            "list spliced with +": f'args = ["run", "p", "--image", {ARGV}]\nsubprocess.run(["kubectl"] + args)\n',
            "list spliced with *": f'args = ["run", "p", "--image", {ARGV}]\nsubprocess.run(["kubectl", *args])\n',
            "alias then extend": f'cmd = ["docker"]\nc2 = cmd\nc2.extend(["run", {ARGV}])\nsubprocess.run(c2)\n',
            "command name constant": f'KUBECTL = "kubectl"\ncmd = [KUBECTL]\ncmd += ["run", "p", "--image", {ARGV}]\n',
            "starred item in the bound list": f'cmd = ["kubectl", *sys.argv[2:]]\ncmd += ["run", "p", "--image", {ARGV}]\n',
            "annotated binding": f'cmd: list = ["kubectl"]\ncmd += ["run", "p", "--image", {ARGV}]\n',
        }.items()})
        self.assertAllPass("py", {
            "folded onto a checked constant": PY_LIT + 'cmd = ["kubectl"]\ncmd += ["run", "p", "--image", PROBE_IMAGE]\n'
                                              "subprocess.run(cmd)\n",
            "helm template with optional extra args": PY_HEAD + 'def r(chart, extra):\n'
                                                      '    command = ["helm", "template", chart]\n'
                                                      "    if extra:\n        command.extend(extra)\n"
                                                      "    subprocess.run(command)\n",
            "kubectl get with a conditional flag": PY_HEAD + 'cmd = ["kubectl", "get", "pods"]\nif sys.argv[1:]:\n'
                                                   '    cmd.append("-A")\n',
            "report lines": PY_HEAD + 'lines = ["# Report", ""]\nfor row in sys.argv:\n    lines.append(row)\n'
                            'lines.extend(["", "end"])\n',
        })

    def test_review_exemption_spoofing_and_untracked_bindings(self):
        """Independent review of 5d34191: the helm/kubectl-get exemption only looked at the initial head, a few
        binding forms were not tracked, and a `x[:]` splice was not resolved."""
        get = 'cmd = ["kubectl", "get"]\n'
        self.assertAllFail("py", {k: PY_HEAD + v for k, v in {
            "item assignment of the subcommand": get + f'cmd[1] = "run"\ncmd.append("p")\ncmd.append({ARGV})\n',
            "slice assignment": get + "cmd[1:] = sys.argv[1:]\n",
            "nested insert at 1": get + 'if True:\n    cmd.insert(1, "run")\n    cmd.extend(sys.argv[1:])\n',
            "nested insert at a computed index": get + 'if True:\n    cmd.insert(len(sys.argv), "x")\n'
                                                       "    cmd.extend(sys.argv[1:])\n",
            "del": get + "del cmd[1]\ncmd.extend(sys.argv[1:])\n",
            "remove": get + 'cmd.remove("get")\ncmd.extend(sys.argv[1:])\n',
            "pop": get + "cmd.pop()\ncmd.extend(sys.argv[1:])\n",
            "alias": get + 'c2 = cmd\nc2[1] = "run"\nc2.extend(sys.argv[1:])\nsubprocess.run(cmd)\n',
            "rebinding to a computed value": get + "cmd = sys.argv[1:]\ncmd.extend(sys.argv[2:])\n",
            "walrus": f'subprocess.run(cmd := ["kubectl", "run", "p"])\ncmd += ["--image", {ARGV}]\n',
            "chained assignment": f'cmd = base = ["kubectl", "run", "p"]\ncmd += ["--image", {ARGV}]\n',
            "tuple unpacking": f'cmd, y = ["kubectl", "run", "p"], 1\ncmd += ["--image", {ARGV}]\n',
            "attribute target": 'class C:\n    def __init__(self):\n        self.cmd = ["kubectl", "run", "p"]\n'
                                f'    def f(self):\n        self.cmd += ["--image", {ARGV}]\n',
            "untracked list given --image": f'def f(cmd):\n    cmd.extend(["--image", {ARGV}])\n',
            "x[:] splice": f'cmd = ["kubectl", "run", "p"]\nsubprocess.run(cmd[:] + ["--image", {ARGV}])\n',
        }.items()})
        self.assertAllPass("py", {
            "appends after an exempt head": PY_HEAD + get + 'if sys.argv[1:]:\n    cmd += ["-A"]\n'
                                            '    cmd.insert(2, "pods")\n    cmd.extend(sys.argv[2:])\n',
        })

    def test_m2_unrecognised_container_dicts_fail_closed(self):
        self.assertAllFail("py", {k: PY_LIT + v for k, v in {
            "V1Container(**{...})": f'c = client.V1Container(**{{"name": "p", "image": {ARGV}}})\n',
            "**name into a call": f'kw = {{"image": {ARGV}}}\nc = client.V1Container(name="p", **kw)\n',
            "dict variable in a containers list": f'c = {{"name": "p", "image": {ARGV}}}\npod = {{"containers": [c]}}\n',
            "image-only dict in a containers list": f'c = {{"image": {ARGV}}}\npod = {{"spec": {{"containers": [c]}}}}\n',
            "containers= keyword": f'c = {{"image": {ARGV}}}\nspec = client.V1PodSpec(containers=[c])\n',
            "init_containers= keyword": f'c = {{"image": {ARGV}}}\nspec = client.V1PodSpec(init_containers=[c])\n',
            "append to a containers key": f'c = {{"image": {ARGV}}}\nspec = {{"containers": []}}\n'
                                          'spec["containers"].append(c)\n',
            "name and image keys": f'POD = {{"name": "p", "image": {ARGV}}}\n',
            "imageName": f'c = {{"imageName": {ARGV}}}\n',
        }.items()})
        self.assertAllPass("py", {
            "report row": PY_HEAD + 'def row(image, c):\n    return {"image": image, "component": c, "version": "1"}\n',
            "checked constant in a containers list": PY_LIT + 'c = {"name": "p", "image": PROBE_IMAGE}\n'
                                                     'pod = {"containers": [c]}\n',
        })

    def test_l1_xargs_kubectl_patch_fails_closed(self):
        self.assertAllFail("sh", {
            "xargs -I{} placeholder body": 'echo "$1" | xargs -I{} kubectl patch deploy x -p {}\n',
            "xargs with a literal body": "echo x | xargs kubectl patch deploy x --type merge -p '{}'\n",
            "xargs -I placeholder %": "echo \"$1\" | xargs -I % kubectl patch deploy x -p %\n",
        })


WRAP = PY_LIT + ("def kubectl(*args, input=None, timeout=60):\n"
                 "    return subprocess.check_output(['kubectl', '--request-timeout=30s', *args], input=input,\n"
                 "                                   text=True, timeout=timeout)\n")
LIVE_CHECKS = "scripts/common/live_checks.py"


class DUps22Tests(Base):
    """D-UPS-22 (#103): calls of a Python command wrapper (a function that splices its own parameter into a command
    list, such as `kubectl(*args)` in scripts/common/live_checks.py) are scanned as command lines, in the same file
    and through imports. Every must-fail case passed the D-UPS-21 gate unless noted in the docs."""
    REL = "scripts/ops/probe.py"

    def assertAllFail(self, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertTrue(lock_errors("py", text), f"{label} passed the gate:\n{text}")

    def assertAllPass(self, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertEqual(lock_errors("py", text), [], label)

    def test_same_file_wrapper_calls_fail_closed(self):
        self.assertAllFail({
            "argv after --image": WRAP + f"kubectl('-n', 'x', 'run', 'p', '--image', {ARGV})\n",
            "f-string --image=": WRAP + "def f(x):\n    kubectl('run', 'p', f'--image={x}')\n",
            "parameter after --image": WRAP + "def f(x):\n    kubectl('run', 'p', '--image', x)\n",
            "tag-only literal": WRAP + "kubectl('run', 'p', '--image', 'busybox:1.38')\n",
            "trailing bare --image": WRAP + "kubectl('run', 'p', '--image')\n",
            "opaque splice into run": WRAP + "kubectl('run', 'p', *sys.argv[2:])\n",
            "opaque splice into set image": WRAP + "kubectl('set', 'image', *sys.argv[1:])\n",
            "opaque splice with a flag": WRAP + "kubectl('-n', 'x', '--image', *sys.argv[1:])\n",
            "docker wrapper positional": PY_LIT + "def docker(*a):\n    subprocess.run(['docker', *a])\n"
                                         f"docker('run', '--rm', {ARGV})\n",
            "tuple head": PY_LIT + "def k(*a):\n    subprocess.run(('kubectl', *a))\n"
                          f"k('run', 'p', '--image', {ARGV})\n",
            "concatenated list(args)": PY_LIT + "def k(*args):\n    subprocess.run(['kubectl'] + list(args))\n"
                                       f"k('run', 'p', '--image', {ARGV})\n",
            "list parameter": PY_LIT + "def k(extra):\n    subprocess.run(['kubectl', 'run', 'p'] + extra)\n"
                              f"k(['--image', {ARGV}])\n",
            "list parameter by keyword": PY_LIT + "def k(ns, extra):\n"
                                         "    subprocess.run(['kubectl', '-n', ns, 'run', 'p', *extra])\n"
                                         f"k('x', extra=['--image', {ARGV}])\n",
            "list parameter from a variable": PY_LIT + "def k(extra):\n    subprocess.run(['kubectl', *extra])\n"
                                              f"a = ['run', 'p', '--image', {ARGV}]\nk(a)\n",
            "starred resolved list": WRAP + f"a = ['run', 'p', '--image', {ARGV}]\nkubectl(*a)\n",
            "head holds the subcommand": PY_LIT + "def run_pod(*a):\n    subprocess.run(['kubectl', 'run', 'p', *a])\n"
                                         f"run_pod('--image', {ARGV})\n",
            "command name constant": PY_LIT + "KUBECTL = 'kubectl'\ndef k(*a):\n    subprocess.run([KUBECTL, *a])\n"
                                     f"k('run', 'p', '--image', {ARGV})\n",
            "vararg used whole": PY_LIT + "def run(*cmd):\n    subprocess.run(cmd)\n"
                                 f"run('docker', 'run', {ARGV})\n",
            "nested wrapper": PY_LIT + "def main():\n    def k(*a):\n        subprocess.run(['kubectl', *a])\n"
                              f"    k('run', 'p', '--image', {ARGV})\n",
            "method wrapper": PY_LIT + "class C:\n    def k(self, *a):\n        subprocess.run(['kubectl', *a])\n"
                              f"    def f(self):\n        self.k('run', 'p', '--image', {ARGV})\n",
            "pass-through wrapper": WRAP + "def k2(*a):\n    return kubectl('-n', 'x', *a)\n"
                                    f"k2('run', 'p', '--image', {ARGV})\n",
            "pass-through wrapper, f-string": WRAP + "def k2(*a):\n    return kubectl('-n', 'x', *a)\n"
                                              "def f(x):\n    k2('run', 'p', f'--image={x}')\n",
            "non-literal head": PY_LIT + "def k(exe, *a):\n    subprocess.run([exe, *a])\n"
                                f"k('kubectl', 'run', 'p', '--image', {ARGV})\n",
        })

    def test_same_file_wrapper_calls_that_pass(self):
        self.assertAllPass({
            "pinned constant": WRAP + "kubectl('run', 'p', '--image', PROBE_IMAGE)\n",
            "pinned literal": WRAP + f"kubectl('run', 'p', '--image={BUSYBOX}')\n",
            "pinned constant through a list parameter": PY_LIT + "def k(extra):\n"
                                                        "    subprocess.run(['kubectl', 'run', 'p'] + extra)\n"
                                                        "k(['--image', PROBE_IMAGE])\n",
            "live_checks reads and exec": WRAP + "def secret(ns, name):\n"
                                          "    return kubectl('-n', ns, 'get', 'secret', name, '-o', 'json')\n"
                                          "out = kubectl('-n', 'orchestration', 'exec', '-i', 'deployment/a', '-c', 'a',"
                                          " '--', 'python', '-c', open(__file__).read(), input='{}', timeout=75)\n",
            "pipeline_e2e kafka_probe": WRAP + "def kafka_probe(*args):\n"
                                        "    return kubectl('-n', 'streaming', 'exec', '-i', 'deploy/c', '-c', 'p', '--',"
                                        " 'python', '-', *args, input='x', timeout=30)\n"
                                        "kafka_probe('consume', 'topic', sys.argv[1], sys.argv[2], '30')\n",
            "opaque splice after -- names run": WRAP + "kubectl('-n', 'x', 'exec', 'deploy/y', '--', 'dbt', 'run', "
                                                "*sys.argv[1:])\n",
            "opaque splice into get": WRAP + "kubectl('get', *sys.argv[1:])\n",
            "git wrapper": PY_HEAD + "def git(*a):\n    return subprocess.run(['git', *a])\n"
                           f"git('log', {ARGV})\n",
            "print-style vararg": PY_HEAD + "def log(*a):\n    print(*a)\nlog('run', sys.argv[1])\n",
        })

    def _tree_with(self, files: dict[str, str]) -> Path:
        tmp = self.copy_tree()
        for rel, text in files.items():
            self.write(tmp, rel, text)
        return tmp

    def test_imported_wrapper_calls_fail_closed(self):
        call = f"('-n', 'x', 'run', 'p', '--image', {ARGV})\n"
        cases = {
            "from live_checks import kubectl": "from live_checks import kubectl\nkubectl" + call,
            "from common.live_checks import kubectl": "from common.live_checks import kubectl\nkubectl" + call,
            "aliased import": "from live_checks import kubectl as k\nk" + call,
            "aliased import, f-string": "from live_checks import kubectl as k\n"
                                        "def f(x):\n    k('run', 'p', f'--image={x}')\n",
            "module attribute": "import live_checks\nlive_checks.kubectl" + call,
            "aliased module attribute": "import common.live_checks as lc\nlc.kubectl" + call,
            "dotted module attribute": "import common.live_checks\ncommon.live_checks.kubectl" + call,
            "from package import module": "from common import live_checks\nlive_checks.kubectl" + call,
            "opaque splice into run": "from live_checks import kubectl\nkubectl('run', 'p', *sys.argv[2:])\n",
            "imported pass-through wrapper": "from pipeline_e2e import kafka_probe\n"
                                             f"kafka_probe('run', '--image', {ARGV})\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                tmp = self._tree_with({self.REL: "import sys\n" + text})
                self.assertFailsAt(self.scan(tmp), f"{self.REL}:")

    def test_relative_import_and_new_module(self):
        wrapper = "import subprocess\n\n\ndef docker(*a):\n    return subprocess.run(['docker', *a])\n"
        tmp = self._tree_with({"scripts/ops/dockerwrap.py": wrapper,
                               "scripts/ops/user.py": f"import sys\nfrom .dockerwrap import docker\n"
                                                      f"docker('run', '--rm', {ARGV})\n"})
        self.assertFailsAt(self.scan(tmp), "scripts/ops/user.py:3:")
        tmp = self._tree_with({"scripts/ops/dockerwrap.py": wrapper,
                               "scripts/ops/user.py": f"import sys\nimport dockerwrap\n"
                                                      f"dockerwrap.docker('pull', {ARGV})\n"})
        self.assertFailsAt(self.scan(tmp), "scripts/ops/user.py:3:")

    def test_imported_pinned_constant_passes(self):
        tmp = self._tree_with({self.REL: f'from live_checks import kubectl\nPROBE_IMAGE = "{BUSYBOX}"\n'
                                         "kubectl('-n', 'x', 'run', 'p', '--image', PROBE_IMAGE)\n"})
        self.assertFailsAt(self.scan(tmp), f"{self.REL}:", "not recorded in VERSIONS.md")
        self.assertEqual(self.scan(tmp, record(self.REL)), [])

    def test_repository_wrappers_are_found(self):
        live = pin.python_wrappers(LIVE_CHECKS, (ROOT / LIVE_CHECKS).read_text(encoding="utf-8"))
        self.assertEqual(live["kubectl"]["shapes"], [("cmd", "args", ["kubectl", "--request-timeout=30s"], [])])
        e2e = pin.python_wrappers("scripts/ops/pipeline_e2e.py",
                                  (ROOT / "scripts/ops/pipeline_e2e.py").read_text(encoding="utf-8"))
        self.assertIn(("opaque", "args", None, None), e2e["kafka_probe"]["shapes"])
        self.assertEqual(pin.scan_bootstrap_images(), [])


class DUps23Tests(unittest.TestCase):
    """D-UPS-23 (#103): the D-UPS-22 review follow-ups. A starred list/tuple literal (`*['run', ...]`) is inlined
    wherever a starred item is read (wrapper call arguments, command lists, bound lists); a parameter passed on to a
    call named after a command (`kubectl('-n', ns, *a)`) is scanned like a command wrapper; and a vararg read through
    `list(a)`/`tuple(a)`/`a[:]` bound to a name, or through any slice, is the vararg. 16 of the 24 must-fail cases
    passed the D-UPS-22 gate (14315681); the other 8 are kept as regression guards. "pass-through, pinned constant"
    failed there (any `--image` literal at a pass-through call) and passes now."""
    assertAllFail = DUps22Tests.assertAllFail
    assertAllPass = DUps22Tests.assertAllPass

    def test_starred_literals_fail_closed(self):
        k2 = WRAP + "def kp(*a):\n    return kubectl('-n', 'x', *a)\n"
        self.assertAllFail({
            "wrapper call, starred list with a parameter": WRAP + "def f(x):\n    kubectl(*['run', 'p', '--image', x])\n",
            "wrapper call, starred list with a tag": WRAP + "kubectl(*['run', 'p', '--image', 'nginx:latest'])\n",
            "wrapper call, starred set image": WRAP + "kubectl(*['set', 'image', 'deploy/x', 'c=nginx:latest'])\n",
            "wrapper call, starred tuple": WRAP + f"kubectl(*('run', 'p', '--image', {ARGV}))\n",
            "wrapper call, nested starred": WRAP + f"kubectl('run', *['p', *['--image', {ARGV}]])\n",
            "wrapper call, starred after a positional": PY_LIT + "def k(ns, *a):\n"
                                                        "    subprocess.run(['kubectl', '-n', ns, *a])\n"
                                                        f"k(*['x', 'run', 'p', '--image', {ARGV}])\n",
            "list parameter, starred item": PY_LIT + "def k(extra):\n    subprocess.run(['kubectl', *extra])\n"
                                            f"k(['run', *['p', '--image', {ARGV}]])\n",
            "command list, starred list": PY_HEAD + f"subprocess.run(['kubectl', *['run', 'p', '--image', {ARGV}]])\n",
            "command list, starred tuple": PY_HEAD + f"subprocess.run(['kubectl', *('run', 'p', '--image', {ARGV})])\n",
            "command list, starred tag": PY_HEAD + "subprocess.run(['kubectl', *['run', 'p', '--image=nginx:latest']])\n",
            "command list, starred command": PY_HEAD + f"subprocess.run([*['docker', 'run'], {ARGV}])\n",
            "+ chain, starred list": PY_HEAD + f"subprocess.run(['kubectl'] + [*['run', 'p', '--image', {ARGV}]])\n",
            "bound list, starred item": PY_HEAD + f"a = ['run', *['p', '--image', {ARGV}]]\n"
                                        "subprocess.run(['kubectl', *a])\n",
            "folded list, starred item": PY_HEAD + f"cmd = ['kubectl', *['run', 'p']]\ncmd.append('--image')\n"
                                         f"cmd.append({ARGV})\nsubprocess.run(cmd)\n",
            "wrapper head, starred list": PY_LIT + "def k(*a):\n    subprocess.run([*['kubectl', 'run'], 'p', *a])\n"
                                          f"k('--image', {ARGV})\n",
            "pass-through, set image f-string": k2 + "def f(x):\n    kp('set', 'image', 'deploy/x', f'c={x}')\n",
            "pass-through, set image tag": k2 + "kp('set', 'image', 'deploy/x', 'c=nginx:latest')\n",
            "pass-through, run positional": k2 + f"kp('run', 'p', '--image', {ARGV})\n",
            "pass-through, starred list": k2 + f"kp(*['run', 'p', '--image', {ARGV}])\n",
            "pass-through, opaque splice into run": k2 + "kp('run', 'p', *sys.argv[2:])\n",
            "vararg through list(args)": PY_LIT + "def k(*args):\n    rest = list(args)\n"
                                         "    subprocess.run(['kubectl', *rest])\n"
                                         f"k('run', 'p', '--image', {ARGV})\n",
            "vararg through tuple(args) and +": PY_LIT + "def k(*args):\n    rest = tuple(args)\n"
                                                "    subprocess.run(('kubectl',) + rest)\n"
                                                f"k('run', 'p', '--image', {ARGV})\n",
            "vararg slice args[0:]": PY_LIT + "def k(*args):\n    subprocess.run(['kubectl', *args[0:]])\n"
                                     f"k('run', 'p', '--image', {ARGV})\n",
            "vararg slice bound": PY_LIT + "def k(*args):\n    rest = args[0:]\n"
                                  "    subprocess.run(['kubectl'] + list(rest))\n"
                                  f"k('run', 'p', '--image', {ARGV})\n",
        })

    def test_starred_literals_that_pass(self):
        k2 = WRAP + "def kp(*a):\n    return kubectl('-n', 'x', *a)\n"
        self.assertAllPass({
            "wrapper call, starred pinned literal": WRAP + f"kubectl(*['run', 'p', '--image={BUSYBOX}'])\n",
            "wrapper call, starred pinned constant": WRAP + "kubectl(*('run', 'p', '--image', PROBE_IMAGE))\n",
            "wrapper call, starred read": WRAP + "kubectl(*['get', 'pods', '-A'])\n",
            "command list, starred pinned literal": PY_LIT + f"subprocess.run(['kubectl', *['run', 'p', '--image={BUSYBOX}']])\n",
            "command list, starred pinned constant": PY_LIT + "subprocess.run(['kubectl', *['run', 'p', '--image', PROBE_IMAGE]])\n",
            "command list, starred get": PY_HEAD + "subprocess.run(['kubectl', *['get', 'pods'], '-A'])\n",
            "pass-through, pinned constant": k2 + "kp('run', 'p', '--image', PROBE_IMAGE)\n",
            "pass-through, read with a parameter": k2 + "def f(ns):\n    kp('get', 'pods', '-n', ns)\n",
            "pass-through after --": WRAP + "def probe(*a):\n"
                                    "    return kubectl('exec', 'deploy/c', '--', 'python', '-', *a)\n"
                                    "probe('run', sys.argv[1])\n",
            "vararg through list(args), read": PY_HEAD + "def k(*args):\n    rest = list(args)\n"
                                               "    subprocess.run(['kubectl', *rest])\nk('get', sys.argv[1])\n",
            "print-style vararg through list": PY_HEAD + "def log(*a):\n    rest = list(a)\n    print(*rest)\n"
                                               "log('run', sys.argv[1])\n",
        })


class DUps24Tests(unittest.TestCase):
    """D-UPS-24 (#103): the D-UPS-23 review follow-ups. A starred `list(<literal>)`, `tuple(<literal>)` or identity
    comprehension (`*(w for w in [...])`, `*[w for w in [...]]`) is inlined like a starred literal; inside a wrapper
    `[*p]`, `(*p,)` and `[*p[i:j]]` (also bound once to a name) are the parameter, and a starred name bound once to
    such a list resolves in a list literal as it already did in a `+` chain."""
    assertAllFail = DUps22Tests.assertAllFail
    assertAllPass = DUps22Tests.assertAllPass

    def test_starred_calls_fail_closed(self):
        self.assertAllFail({
            "wrapper call, starred list([...])": WRAP + f"kubectl(*list(['run', 'p', '--image', {ARGV}]))\n",
            "wrapper call, starred tuple([...])": WRAP + f"kubectl(*tuple(['run', 'p', '--image', {ARGV}]))\n",
            "wrapper call, starred list((...))": WRAP + "kubectl(*list(('run', 'p', '--image', 'nginx:latest')))\n",
            "wrapper call, starred nested list(tuple())": WRAP + f"kubectl(*list(tuple(['run', 'p', '--image', {ARGV}])))\n",
            "wrapper call, starred generator": WRAP + f"kubectl(*(w for w in ['run', 'p', '--image', {ARGV}]))\n",
            "wrapper call, starred list comprehension": WRAP + f"kubectl(*[w for w in ['run', 'p', '--image', {ARGV}]])\n",
            "wrapper call, starred set image": WRAP + "kubectl(*list(['set', 'image', 'deploy/x', 'c=nginx:latest']))\n",
            "command list, starred list([...])": PY_HEAD + f"subprocess.run(['kubectl', *list(['run', 'p', '--image', {ARGV}])])\n",
            "command list, starred tuple((...))": PY_HEAD + f"subprocess.run(['kubectl', *tuple(('run', 'p', '--image', {ARGV}))])\n",
            "command list, starred generator": PY_HEAD + f"subprocess.run(['kubectl', *(w for w in ['run', 'p', '--image', {ARGV}])])\n",
            "command list, starred command": PY_HEAD + f"subprocess.run([*list(['docker', 'run']), {ARGV}])\n",
            "+ chain, starred list([...])": PY_HEAD + f"subprocess.run(['kubectl'] + [*list(['run', 'p', '--image', {ARGV}])])\n",
            "bound list, starred list([...])": PY_HEAD + f"a = ['run', *list(['p', '--image', {ARGV}])]\n"
                                               "subprocess.run(['kubectl', *a])\n",
            "pass-through, starred list([...])": WRAP + "def kp(*a):\n    return kubectl('-n', 'x', *a)\n"
                                                 f"kp(*list(['run', 'p', '--image', {ARGV}]))\n",
        })

    def test_vararg_copies_fail_closed(self):
        call = f"k('run', 'p', '--image', {ARGV})\n"
        self.assertAllFail({
            "rest = [*args] then *rest": PY_LIT + "def k(*args):\n    rest = [*args]\n"
                                         "    subprocess.run(['kubectl', *rest])\n" + call,
            "rest = (*args,) then *rest": PY_LIT + "def k(*args):\n    rest = (*args,)\n"
                                           "    subprocess.run(('kubectl', *rest))\n" + call,
            "rest = [*args[0:]] then *rest": PY_LIT + "def k(*args):\n    rest = [*args[0:]]\n"
                                              "    subprocess.run(['kubectl', *rest])\n" + call,
            "rest = [*args] then + rest": PY_LIT + "def k(*args):\n    rest = [*args]\n"
                                           "    subprocess.run(['kubectl'] + rest)\n" + call,
            "alias of an alias": PY_LIT + "def k(*args):\n    a = [*args]\n    b = [*a]\n"
                                 "    subprocess.run(['kubectl', *b])\n" + call,
            "list(rest) of [*args]": PY_LIT + "def k(*args):\n    rest = [*args]\n"
                                     "    subprocess.run(['kubectl', *list(rest)])\n" + call,
            "list parameter copy": PY_LIT + "def k(extra):\n    rest = [*extra]\n"
                                   "    subprocess.run(['kubectl', *rest])\n"
                                   f"k(['run', 'p', '--image', {ARGV}])\n",
        })

    def test_same_name_lists_elsewhere_keep_the_parameter(self):
        """Review of 1808f0a: a list bound to the parameter's name elsewhere in the file must not replace `*args`."""
        k = "def k(*args):\n    return subprocess.check_output(['kubectl', '--request-timeout=30s', *args])\n"
        call = f"k('run', 'p', '--image', {ARGV})\n"
        self.assertAllFail({
            "other function binds args": PY_LIT + "def main():\n    args = ['get']\n    print(args)\n" + k + call,
            "module-level args = []": PY_LIT + "args = []\n" + k + call,
            "module-level args = ['get']": PY_LIT + "args = ['get']\n" + k + call,
            "binding after the call": PY_LIT + k + call + "args = ['get']\n",
            "class attribute args": PY_LIT + "class C:\n    args = ['get']\n" + k + call,
            "list parameter, same name elsewhere": PY_LIT + "extra = ['get']\n"
                                                   "def k(extra):\n    subprocess.run(['kubectl', *extra])\n"
                                                   f"k(['run', 'p', '--image', {ARGV}])\n",
            "+ chain bare name, same name elsewhere": PY_LIT + "args = ['get']\n"
                                                      "def k(*args):\n    subprocess.run(['kubectl'] + args)\n" + call,
            "+ chain, same name elsewhere": PY_LIT + "args = ['get']\n"
                                            "def k(*args):\n    subprocess.run(['kubectl'] + list(args))\n" + call,
            "alias, same name elsewhere": PY_LIT + "rest = ['get']\n"
                                          "def k(*args):\n    rest = [*args]\n"
                                          "    subprocess.run(['kubectl', *rest])\n" + call,
        })

    def test_starred_calls_and_copies_that_pass(self):
        self.assertAllPass({
            "wrapper call, starred list([...]) pinned": WRAP + f"kubectl(*list(['run', 'p', '--image={BUSYBOX}']))\n",
            "wrapper call, starred tuple([...]) constant": WRAP + "kubectl(*tuple(['run', 'p', '--image', PROBE_IMAGE]))\n",
            "wrapper call, starred generator pinned": WRAP + "kubectl(*(w for w in ['run', 'p', '--image', PROBE_IMAGE]))\n",
            "wrapper call, starred list read": WRAP + "kubectl(*list(['get', 'pods', '-A']))\n",
            "command list, starred list([...]) pinned": PY_LIT + "subprocess.run(['kubectl', *list(['run', 'p', '--image', PROBE_IMAGE])])\n",
            "command list, starred comprehension get": PY_HEAD + "subprocess.run(['kubectl', *[w for w in ['get', 'pods']]])\n",
            "rest = [*args], pinned": PY_LIT + "def k(*args):\n    rest = [*args]\n"
                                      "    subprocess.run(['kubectl', *rest])\n"
                                      "k('run', 'p', '--image', PROBE_IMAGE)\n",
            "rest = [*args], read": PY_HEAD + "def k(*args):\n    rest = [*args]\n"
                                    "    subprocess.run(['kubectl', *rest])\nk('get', sys.argv[1])\n",
            "rest = (*args,), read": PY_HEAD + "def k(*args):\n    rest = (*args,)\n"
                                     "    subprocess.run(('kubectl', *rest))\nk('logs', sys.argv[1])\n",
            "same name elsewhere, pinned": PY_LIT + "args = ['get']\ndef k(*args):\n"
                                           "    subprocess.run(['kubectl', *args])\n"
                                           "k('run', 'p', '--image', PROBE_IMAGE)\n",
            "print-style [*a]": PY_HEAD + "def log(*a):\n    rest = [*a]\n    print(*rest)\nlog('run', sys.argv[1])\n",
        })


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
        self.assertEqual(names, {"demo/clickstream-gen/Dockerfile", "images/dbt/Dockerfile", "images/debezium-connect/Dockerfile",
                                 "images/flink/Dockerfile", "manager/packages/domain-api/Dockerfile",
                                 "manager/packages/web/Dockerfile"})
        self.assertEqual([e for e in pin.scan_dockerfiles() if "submodule" in e or ".gitmodules" in e], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
