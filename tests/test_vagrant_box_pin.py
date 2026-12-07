#!/usr/bin/env python3
"""D-UPS-13 (#103): the Vagrant box is pinned (exact version, SHA-256 lock, catalog preflight); fail-closed tests."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vagrant_box_pin", ROOT / "scripts/cluster/vagrant-box-pin.py")
pin_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pin_mod)

NAME = "dasomel/ubuntu-26.04-xfs"
CATALOG = "https://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json"
REL = "https://github.com/dasomel/kube-ready-box/releases/download/v0.3.6/ubuntu-26.04-xfs-"
VMW = REL + "vmware_desktop-arm64-0.3.6.box"
VBX = REL + "virtualbox-amd64-0.3.6.box"
ENV = (f'VAGRANT_PROVIDER="vmware_desktop"\nK8S_VERSION="1.36"  # minor\nBOX_NAME="{NAME}"\n'
       f'BOX_VERSION="0.3.6"\nBOX_URL="{CATALOG}"\n')
LOCK = f"# lock\n{'a' * 64}  https://example.org/tool-v1.2.3.tar.gz\n{'b' * 64}  {VMW}\n{'c' * 64}  {VBX}\n"
VERSIONS = f"| Ubuntu Box | 0.3.6 | `{NAME}` | n/a | x |\n"


def catalog(**overrides):
    providers = [{"name": "vmware_desktop", "url": VMW, "checksum_type": "sha256", "checksum": "b" * 64,
                  "architecture": "arm64", "default_architecture": True},
                 {"name": "virtualbox", "url": VBX, "checksum_type": "sha256", "checksum": "c" * 64,
                  "architecture": "amd64", "default_architecture": True}]
    doc = {"name": NAME, "versions": [{"version": "0.3.7", "providers": []},
                                      {"version": "0.3.6", "providers": providers}]}
    doc.update(overrides)
    return doc


class RepositoryPin(unittest.TestCase):
    def test_repository_pin_is_consistent(self):
        self.assertEqual(pin_mod.static_errors(), [])
        pin = pin_mod.load_pin()
        self.assertTrue(pin_mod.EXACT_VERSION.fullmatch(pin.version))
        self.assertIn(pin.default_provider, {f.provider for f in pin.files})
        self.assertEqual(pin_mod.main(["check"]), 0)

    def test_up_runs_the_catalog_preflight_before_vagrant_up(self):
        text = (ROOT / "scripts/up.sh").read_text(encoding="utf-8")
        preflight = text.index("vagrant-box-pin.py\" verify-catalog")
        self.assertLess(preflight, text.index("vagrant up --provider"))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "configs").mkdir()
        self.env = self.root / "configs/cluster.env"
        self.lock = self.root / "configs/upstream-artifacts.sha256"
        self.env.write_text(ENV, encoding="utf-8")
        self.lock.write_text(LOCK, encoding="utf-8")
        shutil.copy(ROOT / "Vagrantfile", self.root / "Vagrantfile")
        (self.root / "VERSIONS.md").write_text(VERSIONS, encoding="utf-8")


class LoadPin(Fixture):
    def test_valid_fixture(self):
        self.assertEqual(pin_mod.static_errors(self.root), [])
        pin = pin_mod.load_pin(self.root)
        self.assertEqual((pin.name, pin.version, pin.catalog, pin.default_provider), (NAME, "0.3.6", CATALOG, "vmware_desktop"))
        self.assertEqual(sorted((f.provider, f.arch, f.sha256[0]) for f in pin.files),
                         [("virtualbox", "amd64", "c"), ("vmware_desktop", "arm64", "b")])

    def test_unpinned_or_loose_env_fails_closed(self):
        bad = {
            "no version": ENV.replace('BOX_VERSION="0.3.6"\n', ""),
            "empty version": ENV.replace('"0.3.6"', '""'),
            "range": ENV.replace('"0.3.6"', '">= 0.3.6"'),
            "pessimistic": ENV.replace('"0.3.6"', '"~> 0.3"'),
            "two-part": ENV.replace('"0.3.6"', '"0.3"'),
            "duplicate": ENV + 'BOX_VERSION="0.3.6"\n',
            "commented name": ENV.replace("BOX_NAME=", "# BOX_NAME="),
            "no catalog": ENV.replace(f'BOX_URL="{CATALOG}"\n', ""),
            "http catalog": ENV.replace("https://dasomel", "http://dasomel"),
            "other catalog": ENV.replace("ubuntu-26.04-xfs.json", "ubuntu-26.04-ext4.json"),
            "lock/env version drift": ENV.replace('"0.3.6"', '"0.3.7"'),
            "other box": ENV.replace(f'"{NAME}"', '"dasomel/ubuntu-26.04-ext4"'),
            "provider without a pinned box": ENV.replace('"vmware_desktop"', '"libvirt"'),
        }
        for label, text in bad.items():
            with self.subTest(label):
                self.env.write_text(text, encoding="utf-8")
                with self.assertRaises(pin_mod.PinError):
                    pin_mod.load_pin(self.root)
                self.assertTrue(pin_mod.static_errors(self.root))

    def test_lock_gaps_fail_closed(self):
        bad = {
            "no box": "\n".join(LOCK.splitlines()[:2]) + "\n",
            "stale version": LOCK + f"{'d' * 64}  {VMW.replace('0.3.6', '0.3.5')}\n",
            "unrecognized box url": LOCK + f"{'d' * 64}  https://example.org/x.box\n",
            "duplicate provider/arch": LOCK + f"{'d' * 64}  {VMW.replace('dasomel/kube-ready-box', 'other/repo')}\n",
            "malformed": LOCK + "nothex  " + VMW + "\n",
        }
        for label, text in bad.items():
            with self.subTest(label):
                self.lock.write_text(text, encoding="utf-8")
                with self.assertRaises(pin_mod.PinError):
                    pin_mod.load_pin(self.root)


class StaticGuard(Fixture):
    def vagrantfile(self, old, new):
        text = (ROOT / "Vagrantfile").read_text(encoding="utf-8")
        self.assertIn(old, text)
        return pin_mod.vagrantfile_errors(text.replace(old, new, 1))

    def test_vagrantfile_must_take_the_exact_pin(self):
        self.assertEqual(pin_mod.vagrantfile_errors((ROOT / "Vagrantfile").read_text(encoding="utf-8")), [])
        cases = {
            "no box_version": ("  config.vm.box_version = box_version", "  # unpinned"),
            "literal version": ("config.vm.box_version = box_version", 'config.vm.box_version = "0.3.6"'),
            "range": ("config.vm.box_version = box_version", 'config.vm.box_version = ">= 0.3"'),
            "literal box": ("config.vm.box = box_name", 'config.vm.box = "dasomel/ubuntu-26.04-xfs"'),
            "no catalog": ("  config.vm.box_url = box_url", "  # none"),
            "per-machine box": ("node_config.vm.hostname = node[:name]",
                                'node_config.vm.hostname = node[:name]\n      node_config.vm.box = "x/y"'),
            "checksum override": ("config.vm.box_url = box_url",
                                  'config.vm.box_url = box_url\n  config.vm.box_download_checksum = "x"'),
            "insecure": ("config.vm.box_url = box_url", "config.vm.box_url = box_url\n  config.vm.box_download_insecure = true"),
            "ENV override": ("value = env_vars[key].to_s", "value = (ENV['BOX_VERSION'] || env_vars[key]).to_s"),
            "default fallback": ("box_name, box_version, box_url = %w[BOX_NAME BOX_VERSION BOX_URL].map do |key|",
                                 "box_name = env_vars['BOX_NAME'] || 'dasomel/ubuntu-26.04-xfs'\nx = [].map do |key|"),
            "no exact-version check": (r"box_version.match?(/\A\d+\.\d+\.\d+\z/)", "true"),
        }
        for label, (old, new) in cases.items():
            with self.subTest(label):
                self.assertTrue(self.vagrantfile(old, new))

    def test_versions_row_must_match(self):
        pin = pin_mod.load_pin(self.root)
        self.assertEqual(pin_mod.versions_errors(VERSIONS, pin), [])
        for label, text in {"stale": VERSIONS.replace("0.3.6", "0.3.5"), "os version": VERSIONS.replace("0.3.6", "26.04"),
                            "other box": VERSIONS.replace(NAME, "dasomel/ubuntu-26.04-ext4"), "missing": ""}.items():
            with self.subTest(label):
                self.assertTrue(pin_mod.versions_errors(text, pin))


class CatalogPreflight(Fixture):
    def errors(self, doc, provider="vmware_desktop"):
        data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        return pin_mod.catalog_errors(pin_mod.load_pin(self.root), provider, data)

    def test_matching_catalog_passes_for_each_pinned_provider(self):
        self.assertEqual(self.errors(catalog()), [])
        self.assertEqual(self.errors(catalog(), "virtualbox"), [])
        upper = catalog()
        upper["versions"][1]["providers"][0]["checksum"] = "B" * 64
        upper["versions"][1]["providers"][0]["checksum_type"] = "SHA256"
        self.assertEqual(self.errors(upper), [])

    def test_catalog_drift_from_the_lock_fails(self):
        def mutate(fn):
            doc = catalog()
            fn(doc["versions"][1]["providers"][0], doc)
            return doc
        cases = {
            "checksum": mutate(lambda p, d: p.update(checksum="e" * 64)),
            "no checksum": mutate(lambda p, d: p.pop("checksum")),
            "checksum type": mutate(lambda p, d: p.update(checksum_type="sha1")),
            "url": mutate(lambda p, d: p.update(url=VMW.replace("dasomel/kube-ready-box", "evil/box"))),
            "unpinned extra arch": mutate(lambda p, d: d["versions"][1]["providers"].append(dict(p, architecture="amd64"))),
            "provider missing": mutate(lambda p, d: p.update(name="parallels")),
            "version missing": mutate(lambda p, d: d["versions"].pop(1)),
            "version twice": mutate(lambda p, d: d["versions"].append(d["versions"][1])),
            "other box": catalog(name="dasomel/ubuntu-26.04-ext4"),
            "not json": b"<html>moved</html>",
        }
        for label, doc in cases.items():
            with self.subTest(label):
                self.assertTrue(self.errors(doc))
        self.assertTrue(self.errors(catalog(), "libvirt"))

    def test_fetch_requires_https(self):
        with self.assertRaises(pin_mod.PinError):
            pin_mod.fetch_catalog("http://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json")
        with self.assertRaises(pin_mod.PinError):
            pin_mod.fetch_catalog("file:///etc/hosts")


if __name__ == "__main__":
    unittest.main()
