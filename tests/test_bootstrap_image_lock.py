#!/usr/bin/env python3
"""D-UPS-17 (#103): a tag-only or substituted image in the bootstrap scripts fails CI.

Every image reference the bootstrap and cluster scripts run or apply from repository text (scripts/ and csp/: a
`kubectl run --image=`, an `*IMAGE*=` default, heredoc `image:` lines, overlay/manifest image fields, env and Secret
`*IMAGE*` values, `kubectl set image` pairs, Kustomization `images:` entries and inline patches) must be a literal
repo:tag@sha256 equal to its `<path> IMAGE <pin>` record in a VERSIONS.md table row
(scripts/ci/check-pin-enforcement.py, scan_bootstrap_images). Every SHA-256-locked upstream artifact must have an
entry with the same SHA-256 and its image list in scripts/ci/bootstrap-upstream-images.yaml (scan_upstream_images).
These tests copy scripts/, csp/ and VERSIONS.md into a temporary root, change one reference or record, and run the
real scan.

Evidence class: static only. The gate binds the repository text to the reviewed record; it does not pull images, and
the upstream inventory is a reviewed record tied to the lock's SHA-256, not a live extraction.
"""
import base64
import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_bootstrap", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
VERSIONS = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
LOCK = (ROOT / "configs/upstream-artifacts.sha256").read_text(encoding="utf-8")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
BUSYBOX = "busybox:1.38@sha256:850f8d5ddea5167d5818f023fbbf809d9dcffc9d3c844e597e26b27b401ab7d5"
SEAWEED = "docker.io/chrislusf/seaweedfs:4.41@sha256:43b768cd62b00d132439cda881b93fd1adebf1b315e996e794087743821d771d"
PLUGIN = "ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0@sha256:6404a416718bd7aad943c67a25a7bb20d0558b43edfeab0bf167f013ca435882"
SIDECAR = ("ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar:v0.16.0@sha256:"
           "c669259e20ed1e11fad821f735c396c19d929985aa05b9544b13ecc8b5a386d0")
CURL = "curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13"
FLINK = ("ghcr.io/dasomel/beluga-flink:sha-7b897d214759c3c0989b4338fa91b4bac05c3dab@sha256:"
         "d3a9b60ac8e0ae919787d67da21ab10aaeea2aa06fba3c6d2d489e088eb030c7")
# The image references present when D-UPS-17 landed (file -> literal reference), plus the tests/ probe images D-UPS-18
# added to the scan (the curl probe in 13 live tests, the Flink image test 13 expects).
EXPECTED = {
    "scripts/cluster/10-dnsmasq.sh": BUSYBOX,
    "scripts/ops/seaweedfs-fsync-crash-test.sh": SEAWEED,
    "scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml": PLUGIN,
    "scripts/gitops/barman-cloud-plugin/sidecar-image.yaml": SIDECAR,
    "tests/13-flink-sql-idempotent.sh": FLINK,
    **{f"tests/{name}.sh": CURL for name in (
        "08-apisix-admin-restrict", "09-seaweedfs-authz-live", "12-gateway-route-consistency", "16-lakehouse-netpol",
        "39-orchestration-netpol", "40-analytics-netpol", "41-database-netpol", "42-streaming-netpol",
        "43-cert-manager-netpol", "44-argocd-netpol", "45-iam-netpol", "46-platform-system-netpol",
        "47-storage-netpol")},
}
SIDECAR_B64 = base64.b64encode(SIDECAR.encode()).decode()


def flip(digest: str) -> str:
    return digest[:-1] + ("0" if digest[-1] != "0" else "1")


class BootstrapImageLockTests(unittest.TestCase):
    def copy_tree(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="bootstrap-lock-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for top in ("scripts", "csp", "tests", "gitops"):  # gitops: helm values files the bootstrap reads (D-UPS-25)
            shutil.copytree(ROOT / top, tmp / top, ignore=shutil.ignore_patterns("__pycache__", ".terraform"))
        return tmp

    def scan(self, root: Path, versions: str = VERSIONS) -> list[str]:
        return pin.scan_bootstrap_images(root, versions, (len(EXPECTED), len(EXPECTED)))

    def edit(self, root: Path, rel: str, old: str, new: str) -> None:
        path = root / rel
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, f"{rel}: {old!r}")
        path.write_text(text.replace(old, new), encoding="utf-8")

    def test_repository_passes_and_every_reference_is_found(self):
        self.assertEqual(pin.scan_bootstrap_images(), [])
        self.assertEqual(self.scan(self.copy_tree()), [])
        found = {}
        for path in pin.bootstrap_image_paths():
            rel = str(path.relative_to(ROOT))
            scanner = pin.yaml_image_refs if pin.is_bootstrap_yaml(path.name) else (
                pin.python_image_refs if path.name.endswith(".py") else pin.shell_image_refs)  # D-UPS-20: Python
            refs, errors = scanner(rel, path.read_text(encoding="utf-8"))
            self.assertEqual(errors, [], rel)
            refs = [r for r in refs if not r[1].startswith(pin.HELM_VALUES_KIND)]  # D-UPS-25: chart values re-read
            if refs:
                found[rel] = [ref for _n, _k, ref in refs]
        self.assertEqual(found, {rel: [ref] for rel, ref in EXPECTED.items()})
        self.assertFalse(any("scripts/ci/" in str(p) for p in pin.bootstrap_image_paths()), "scripts/ci is not scanned")

    def test_the_former_tag_only_probe_fails(self):
        """The busybox probe before D-UPS-17 (`--image=busybox:1.38`) fails as tag-only."""
        tmp = self.copy_tree()
        self.edit(tmp, "scripts/cluster/10-dnsmasq.sh", f"--image={BUSYBOX}", "--image=busybox:1.38")
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith("scripts/cluster/10-dnsmasq.sh:") and "tag-only" in e for e in errors), errors)
        self.assertTrue(any("stale bootstrap image record" in e for e in errors), errors)

    def test_substituting_any_digest_fails(self):
        for rel, ref in EXPECTED.items():
            with self.subTest(file=rel):
                tmp = self.copy_tree()
                digest = DIGEST.search(ref).group(0)
                changed = ref.replace(digest, flip(digest))
                if rel.endswith("sidecar-image.yaml"):
                    self.edit(tmp, rel, SIDECAR_B64, base64.b64encode(changed.encode()).decode())
                else:
                    self.edit(tmp, rel, ref, changed)
                errors = self.scan(tmp)
                self.assertTrue(any(e.startswith(f"{rel}:") and "digest substitution" in e for e in errors), errors)

    def test_tag_only_in_each_file_fails(self):
        for rel, ref in EXPECTED.items():
            with self.subTest(file=rel):
                tmp = self.copy_tree()
                tag_only = ref.split("@", 1)[0]
                if rel.endswith("sidecar-image.yaml"):
                    self.edit(tmp, rel, SIDECAR_B64, base64.b64encode(tag_only.encode()).decode())
                else:
                    self.edit(tmp, rel, ref, tag_only)
                errors = self.scan(tmp)
                self.assertTrue(any(e.startswith(f"{rel}:") and "tag-only" in e for e in errors), errors)

    def test_versions_record_flip_and_removal_fail(self):
        for rel, ref in EXPECTED.items():
            with self.subTest(file=rel):
                digest = DIGEST.search(ref).group(0)
                record = f"`{rel} IMAGE {ref}`"
                self.assertEqual(VERSIONS.count(record), 1, record)
                flipped = VERSIONS.replace(record, record.replace(digest, flip(digest)))
                self.assertTrue(any("digest substitution" in e for e in self.scan(self.copy_tree(), flipped)))
                removed = VERSIONS.replace(record, "")
                self.assertTrue(any("not recorded in VERSIONS.md" in e for e in self.scan(self.copy_tree(), removed)))
        two = VERSIONS.replace(f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}`",
                               f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}` "
                               f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX[:-1]}0`")
        self.assertTrue(any("exactly one" in e for e in self.scan(self.copy_tree(), two)))
        malformed = VERSIONS.replace(f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}`",
                                     "`scripts/cluster/10-dnsmasq.sh IMAGE busybox:1.38`")
        self.assertTrue(any("malformed bootstrap image record" in e for e in self.scan(self.copy_tree(), malformed)))

    def test_record_for_a_deleted_file_is_stale(self):
        tmp = self.copy_tree()
        (tmp / "scripts/ops/seaweedfs-fsync-crash-test.sh").unlink()
        errors = self.scan(tmp)
        self.assertTrue(any("stale bootstrap image record" in e and "seaweedfs-fsync-crash-test.sh" in e
                            for e in errors), errors)

    def test_fsync_harness_must_match_the_deployed_seaweedfs_pin(self):
        """The record alone is not enough: the deployed SeaweedFS pin (D-UPS-15) must agree."""
        other = SEAWEED.replace(DIGEST.search(SEAWEED).group(0), "sha256:" + "e" * 64)
        tmp = self.copy_tree()
        self.edit(tmp, "scripts/ops/seaweedfs-fsync-crash-test.sh", SEAWEED, other)
        versions = VERSIONS.replace(f"IMAGE {SEAWEED}`", f"IMAGE {other}`")
        errors = self.scan(tmp, versions)
        self.assertTrue(any("differs from the deployed VERSIONS.md pin chrislusf/seaweedfs:4.41" in e for e in errors),
                        errors)

    def test_new_tag_only_references_fail_closed(self):
        cases = {
            "csp/kakao-cloud/scripts/probe.sh": "kubectl debug node/x -it --image=alpine:3.20 -- true\n",
            "scripts/cluster/extra.sh": 'PROBE_IMAGE="nicolaka/netshoot:v0.13"\nkubectl run p --image="${PROBE_IMAGE}"\n',
            "scripts/gitops/extra.sh": "cat <<EOF | kubectl apply -f -\nspec:\n  containers:\n    - image: nginx:1.27\nEOF\n",
            "scripts/gitops/barman-cloud-plugin/extra-patch.yaml":
                "kind: Deployment\nspec:\n  template:\n    spec:\n      containers:\n        - name: x\n          image: x:1\n",
            "csp/kakao-cloud/gitops/extra.json": '{"kind": "Pod", "spec": {"containers": [{"image": "x:1"}]}}\n',
            "csp/kakao-cloud/terraform/templates/extra.yaml.tftpl": "runcmd:\n  - k3s ctr images pull docker.io/library/x:1\n",
            "scripts/ops/runtime.sh": "docker run --rm busybox:1.38 true\n",
            "scripts/ops/variable.sh": 'kubectl run p --image="$(pick_image)"\n',
        }
        for rel, text in cases.items():
            with self.subTest(file=rel):
                tmp = self.copy_tree()
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(text, encoding="utf-8")
                errors = self.scan(tmp)
                self.assertTrue(any(e.startswith(f"{rel}:") for e in errors), errors)

    def test_kustomize_images_override_fails(self):
        """Review repro (HIGH): an `images:` override in the Barman overlay rendered tag-only v0.15.0 and passed."""
        rel = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
        repro = "images: [{name: ghcr.io/cloudnative-pg/plugin-barman-cloud, newTag: v0.15.0}]\n"
        tmp = self.copy_tree()
        with (tmp / rel).open("a", encoding="utf-8") as handle:
            handle.write(repro)
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith(f"{rel}:") and "ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.15.0" in e
                            and "tag-only" in e for e in errors), errors)
        # Same override with the digest but no record for the kustomization: unrecorded.
        tmp = self.copy_tree()
        digest = DIGEST.search(PLUGIN).group(0)
        with (tmp / rel).open("a", encoding="utf-8") as handle:
            handle.write(f"images:\n- name: ghcr.io/cloudnative-pg/plugin-barman-cloud\n  newTag: v0.16.0\n"
                         f"  digest: {digest}\n")
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith(f"{rel}:") and "not recorded in VERSIONS.md" in e for e in errors), errors)
        # Recorded for the kustomization: passes (reject unless recorded).
        versions = VERSIONS.replace(f"`scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml IMAGE {PLUGIN}`",
                                    f"`scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml IMAGE {PLUGIN}` "
                                    f"`{rel} IMAGE {PLUGIN}`")
        self.assertEqual(self.scan(tmp, versions), [])
        # A recorded entry with another digest, or a newName, fails.
        for override in (f"  newTag: v0.16.0\n  digest: {flip(digest)}\n",
                         f"  newName: example.invalid/barman\n  newTag: v0.16.0\n  digest: {digest}\n"):
            with self.subTest(override=override):
                tmp = self.copy_tree()
                with (tmp / rel).open("a", encoding="utf-8") as handle:
                    handle.write(f"images:\n- name: ghcr.io/cloudnative-pg/plugin-barman-cloud\n{override}")
                self.assertTrue(any(e.startswith(f"{rel}:") for e in self.scan(tmp, versions)))

    def test_extensionless_kustomization_is_scanned(self):
        """Review repro (round 2): the overlay renamed to `Kustomization` with a tag-only `images:` override passed."""
        rel = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
        new = "scripts/gitops/barman-cloud-plugin/Kustomization"
        tmp = self.copy_tree()
        text = (tmp / rel).read_text(encoding="utf-8")
        (tmp / rel).unlink()
        (tmp / new).write_text(text + "images: [{name: ghcr.io/cloudnative-pg/plugin-barman-cloud, newTag: v0.15.0}]\n",
                               encoding="utf-8")
        self.assertIn(tmp / new, pin.bootstrap_image_paths(tmp))
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith(f"{new}:") and "plugin-barman-cloud:v0.15.0" in e and "tag-only" in e
                            for e in errors), errors)
        # Renamed without the override: still passes (patch paths resolve against the renamed file's directory).
        tmp = self.copy_tree()
        (tmp / new).write_text((tmp / rel).read_text(encoding="utf-8"), encoding="utf-8")
        (tmp / rel).unlink()
        self.assertEqual(self.scan(tmp), [])

    def test_json6902_patch_file_is_read(self):
        """Review repro (round 2): a `patches: - path:` file holding a JSON 6902 op list set a tag-only image unread."""
        rel = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
        patch = "scripts/gitops/barman-cloud-plugin/image-patch.yaml"
        op = "- op: replace\n  path: /spec/template/spec/containers/0/image\n  value: {value}\n"
        tmp = self.copy_tree()
        self.edit(tmp, rel, "  - path: sidecar-image.yaml\n", "  - path: sidecar-image.yaml\n  - path: image-patch.yaml\n"
                  "    target: {kind: Deployment, name: barman-cloud}\n")
        (tmp / patch).write_text(op.format(value="busybox:1.38"), encoding="utf-8")
        errors = self.scan(tmp)
        self.assertTrue(any(e.startswith(f"{patch}:") and "busybox:1.38" in e and "tag-only" in e for e in errors),
                        errors)
        # A pinned, recorded value passes; the same pinned value unrecorded fails.
        (tmp / patch).write_text(op.format(value=BUSYBOX), encoding="utf-8")
        self.assertTrue(any(e.startswith(f"{patch}:") and "not recorded in VERSIONS.md" in e for e in self.scan(tmp)))
        versions = VERSIONS.replace(f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}`",
                                    f"`scripts/cluster/10-dnsmasq.sh IMAGE {BUSYBOX}` `{patch} IMAGE {BUSYBOX}`")
        self.assertEqual(self.scan(tmp, versions), [])
        # An op on an image path whose value is not a string fails closed.
        (tmp / patch).write_text("- op: replace\n  path: /spec/template/spec/containers/0/image\n  value: {a: b}\n",
                                 encoding="utf-8")
        self.assertTrue(any(e.startswith(f"{patch}:") and "fail closed" in e for e in self.scan(tmp, versions)))
        # A JSON op-list file anywhere under scripts/ is read too, whether or not a kustomization names it.
        tmp = self.copy_tree()
        (tmp / "scripts/ops/stray-patch.json").write_text(
            '[{"op": "add", "path": "/spec/containers/0/image", "value": "busybox:1.38"}]', encoding="utf-8")
        self.assertTrue(any(e.startswith("scripts/ops/stray-patch.json:") and "tag-only" in e for e in self.scan(tmp)))

    def test_kustomization_patch_file_the_gate_does_not_read_fails_closed(self):
        """A patch file the scanner does not collect (other extension, missing, outside scripts/ and csp/) fails."""
        rel = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
        for entry, create in (("  - path: image.patch\n", "scripts/gitops/barman-cloud-plugin/image.patch"),
                              ("  - path: missing.yaml\n", None),
                              ("  - path: ../../../gitops/x.yaml\n", None),
                              ("patchesStrategicMerge:\n  - image.txt\n", "scripts/gitops/barman-cloud-plugin/image.txt"),
                              ("patchesJson6902:\n  - path: ops.patch\n    target: {kind: Deployment, name: x}\n",
                               "scripts/gitops/barman-cloud-plugin/ops.patch")):
            with self.subTest(entry=entry):
                tmp = self.copy_tree()
                if entry.startswith("  "):
                    self.edit(tmp, rel, "  - path: sidecar-image.yaml\n", "  - path: sidecar-image.yaml\n" + entry)
                else:
                    with (tmp / rel).open("a", encoding="utf-8") as handle:
                        handle.write(entry)
                if create:
                    (tmp / create).write_text("- op: replace\n  path: /spec/template/spec/containers/0/image\n"
                                              "  value: busybox:1.38\n", encoding="utf-8")
                errors = self.scan(tmp)
                self.assertTrue(any("Kustomize patch file is not a scanned" in e for e in errors), errors)

    def test_kustomize_fields_the_gate_does_not_follow_fail(self):
        rel = "scripts/gitops/barman-cloud-plugin/kustomization.yaml"
        for extra in ("replacements:\n- source: {kind: Secret, name: x}\n  targets: []\n",
                      "helmCharts:\n- name: c\n  repo: https://example.invalid\n",
                      "components:\n- ../c\n",
                      "patchesJson6902:\n- target: {kind: Deployment, name: barman-cloud}\n  patch: |\n"
                      "    - op: replace\n      path: /spec/template/spec/containers/0/image\n      value: x:1\n",
                      "patches:\n- target: {kind: Deployment}\n  patch: |\n    - op: replace\n"
                      "      path: /spec/template/spec/containers/0/image\n      value: busybox:1.38\n"):
            with self.subTest(extra=extra.splitlines()[0]):
                tmp = self.copy_tree()
                with (tmp / rel).open("a", encoding="utf-8") as handle:
                    handle.write(extra)
                errors = self.scan(tmp)
                self.assertTrue(any(e.startswith(f"{rel}") for e in errors), errors)

    def test_kubectl_set_image_fails(self):
        """Review repro (MEDIUM): `kubectl set image` in a bootstrap script passed."""
        rel = "scripts/common/barman-cloud-plugin.sh"
        cases = (
            "kubectl -n cnpg-system set image deployment/barman-cloud barman-cloud=busybox:1.38\n",
            f"kubectl -n cnpg-system set image deployment/barman-cloud a={PLUGIN} barman-cloud=busybox:1.38\n",
            "kubectl set image deployment/barman-cloud '*=busybox:1.38'\n",
            f"kubectl set image deployment/barman-cloud barman-cloud={PLUGIN.replace('6404', '6405')}\n",
            "kustomize edit set image ghcr.io/cloudnative-pg/plugin-barman-cloud=ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.15.0\n",
        )
        for line in cases:
            with self.subTest(line=line):
                tmp = self.copy_tree()
                with (tmp / rel).open("a", encoding="utf-8") as handle:
                    handle.write(line)
                errors = self.scan(tmp)
                self.assertTrue(any(e.startswith(f"{rel}:") for e in errors), errors)

    def test_minimum_counts_fail_closed(self):
        errors = pin.scan_bootstrap_images(self.copy_tree(), VERSIONS, (len(EXPECTED) + 1, len(EXPECTED)))
        self.assertTrue(any("coverage silently vanished" in e for e in errors), errors)


class UpstreamImageInventoryTests(unittest.TestCase):
    def write(self, lock: str) -> tuple[Path, Path]:
        tmp = Path(tempfile.mkdtemp(prefix="upstream-images-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "lock").write_text(lock, encoding="utf-8")
        return tmp / "lock", pin.UPSTREAM_IMAGES_PATH

    def test_repository_inventory_matches_the_lock(self):
        self.assertEqual(pin.scan_upstream_images(), [])

    def test_changed_new_or_removed_lock_entry_fails(self):
        url = "https://github.com/strimzi/strimzi-kafka-operator/releases/download/1.1.0/strimzi-cluster-operator-1.1.0.yaml"
        line = next(line for line in LOCK.splitlines() if line.endswith(url))
        sha = line.split()[0]
        cases = {
            "changed": LOCK.replace(line, f"{flip(sha)}  {url}"),
            "new": LOCK + f"{'a' * 64}  https://example.invalid/operator-1.0.0.yaml\n",
            "removed": LOCK.replace(line + "\n", ""),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                errors = pin.scan_upstream_images(*self.write(text))
                self.assertTrue(errors, label)

    def test_inventory_records_the_deployed_tag_only_operator_images(self):
        inventory = pin.yaml.safe_load(pin.UPSTREAM_IMAGES_PATH.read_text(encoding="utf-8"))
        images = {i for e in inventory["artifacts"] for i in e["images"]}
        for ref in ("quay.io/argoproj/argocd:v3.6.4", "quay.io/jetstack/cert-manager-controller:v1.21.3",
                    "ghcr.io/cloudnative-pg/cloudnative-pg:1.30.0", "quay.io/strimzi/kafka:1.1.0-kafka-4.3.0",
                    "quay.io/metallb/controller:v0.16.2", "ghcr.io/apache/flink-kubernetes-operator:79d730b",
                    "docker.io/rancher/mirrored-coredns-coredns:1.15.0"):
            self.assertIn(ref, images)

    def test_deployed_tag_only_count_excludes_the_overlay_replaced_refs(self):
        inventory = pin.yaml.safe_load(pin.UPSTREAM_IMAGES_PATH.read_text(encoding="utf-8"))
        tag_only = {i for e in inventory["artifacts"] for i in e["images"] if "@sha256:" not in i}
        replaced = {i for e in inventory["artifacts"] if e.get("overridden_by") for i in e["images"]}
        self.assertEqual((len(tag_only), len(tag_only - replaced)), (31, 29))
        self.assertEqual(replaced, {PLUGIN.split("@")[0], SIDECAR.split("@")[0]})
        bad = {"artifacts": [{**e, "overridden_by": "no/such/dir"} if e.get("overridden_by") else e
                             for e in inventory["artifacts"]]}
        self.assertTrue(pin.evaluate_upstream_images(pin.load_upstream_lock(LOCK), bad))

    def test_apisix_crd_loop_urls_are_locked(self):
        """The CRD loop builds its fetch_verified URLs from variables, which check-upstream-artifacts.py cannot match
        to the lock; check them here (they carry no images)."""
        text = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
        base = re.search(r'^APISIX_CRD_BASE="(https://[^"]+)"$', text, re.M).group(1)
        # #757: 2.2.0 ships config/crd/bases/apisix.apache.org_<plural>.yaml; the list may wrap with a backslash.
        loop = re.search(r"^for crd in ([a-z0-9 \\\n]+); do\n\s+fetch_verified "
                         r"\"\$\{APISIX_CRD_BASE\}/apisix\.apache\.org_\$\{crd\}\.yaml\"",
                         text, re.M)
        self.assertIsNotNone(loop)
        crds = loop.group(1).replace("\\", " ").split()
        self.assertEqual(len(crds), 12)
        lock = pin.load_upstream_lock(LOCK)
        urls = {f"{base}/apisix.apache.org_{crd}.yaml" for crd in crds}
        for url in urls:
            self.assertIn(url, lock)
        # Every locked controller CRD is installed by the loop (no locked-but-unapplied CRD).
        self.assertEqual({u for u in lock if "/apache/apisix-ingress-controller/" in u}, urls)


if __name__ == "__main__":
    unittest.main()
