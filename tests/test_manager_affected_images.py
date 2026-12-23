#!/usr/bin/env python3
"""CVE-2026-143945 (#757): the published Manager domain-api images built on Node 26.15.0 must not be pinned.

AFFECTED is every domain-api tag in GHCR whose image config said NODE_VERSION=26.15.0 (registry read of all
104 tags on 2026-12-23: 16 images, main commits 0c577302..b4cc4123). Node 22 builds are not listed, so the
rollback pin stays allowed. A closed list is enough: the Dockerfiles can no longer build on an affected base
(manager/tests/node-base-floor.test.ts). Offline; matches index digests, which is how this repo pins.
"""
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "ghcr.io/dasomel/beluga-manager-domain-api"
AFFECTED = (
    "sha256:b1a0987d89eaa5aed1245b753725743dce3c2006a7ca9c381794267e51228763",  # sha-0c577302
    "sha256:c8cf79c6082c04318e0aadbde62f2ef64e73b4d58b2ffcea107df269caeff0c3",  # sha-52814bdd
    "sha256:6a465ce071180e18deb4c44412aee941999fef538296e37901431331b678c23d",  # sha-7b6d1482
    "sha256:bd009b4f1a047977deb3c742eb2836b40a29a9aa6edb1f879b4125ddc8ac64fe",  # sha-4e267748
    "sha256:ad7afc78321f429950d91cb07b5d36260231f75acf5acaa6cbf055b9cc1b0388",  # sha-c5b1105e
    "sha256:4ad854eea7feeca3ebcb4b70fb6ece66757e3be0f52d6562ceec351b5cb91106",  # sha-45a350eb
    "sha256:0051ed93f3632f16e9e9c9990b110c9cc2741a75dae9bff216f9f26910d4fd12",  # sha-f2558f8a
    "sha256:af0315e66752ce3f59e1787122e6f343806af9a5a025ee95b7734df0d5be1d77",  # sha-b61f4d35
    "sha256:d97a07e2dcf0540412a01ff4e6d061a1d91797c938bfab980f71bd2528d29771",  # sha-da710cc5
    "sha256:642ddcb72ca0ee2448c6552024b59ea1b7443169c1e25842a8c620a3ffcb9cbe",  # sha-be565836
    "sha256:1b168919f49c23227c227a01f038f0fe37de2d9da06b88081bb9d3ac8b82d280",  # sha-42c23ef5
    "sha256:7935b69a0d7440a55eeffebee8cc9b20847d60fed3997f66314e41b592a800d5",  # sha-13e903e7
    "sha256:fd7ca8a4ac4c19dcc49c8eee2df22e44db4e3ae216fce4f26ef71f3c252f3406",  # sha-1f208537
    "sha256:4b33e380b21a3d53aa5e69ad77ab41986aa2d0fef7bee368dbe1e0f3a303cb31",  # sha-928f62f6
    "sha256:1071f19e9822145ba4b97e76314c5d1ca3e6984b8e30f56a03a0659962b989b0",  # sha-c0fbdb2f
    "sha256:b798fbe5d3a3cf599d8ac462dc2ad2ea1c8b7a382af7764d2fe3f0ac13bcca8e",  # sha-b4cc4123
)
SCANNED = ("VERSIONS.md", "gitops", "csp", "scripts", "manager/compose.yaml", "manager/compose.upstreams.yaml")


def findings(root: Path) -> list[str]:
    errors, pinned = [], False
    for name in SCANNED:
        top = root / name
        for path in [top] if top.is_file() else sorted(p for p in top.rglob("*") if p.is_file()):
            text = path.read_text(encoding="utf-8", errors="replace")
            pinned = pinned or f"{IMAGE}:" in text
            errors += [f"{path.relative_to(root)}: {digest} is a domain-api build on Node 26.15.0 "
                       "(CVE-2026-143945); pin a build on 26.15.1 or later" for digest in AFFECTED
                       if digest.removeprefix("sha256:") in text]
    if not pinned:
        errors.append(f"expected a {IMAGE} pin under {', '.join(SCANNED)}, found none")
    return errors


class AffectedManagerImages(unittest.TestCase):
    def test_repository_pins_no_affected_image(self):
        self.assertEqual(findings(ROOT), [])

    def test_each_affected_digest_is_rejected(self):
        for digest in AFFECTED:
            with self.subTest(digest=digest), tempfile.TemporaryDirectory() as tmp:
                chart = Path(tmp) / "gitops" / "manager.yaml"
                chart.parent.mkdir()
                chart.write_text(f"image: {IMAGE}:sha-x@{digest}\n", encoding="utf-8")
                self.assertIn("CVE-2026-143945", "\n".join(findings(Path(tmp))))

    def test_no_pin_found_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("found none", "\n".join(findings(Path(tmp))))


if __name__ == "__main__":
    unittest.main()
