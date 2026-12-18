#!/usr/bin/env python3
"""D-UPS-13 (#103): the Vagrant box is pinned (exact version, SHA-256 lock, catalog preflight); fail-closed tests."""
import importlib.util
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock as mock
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
        preflight = text.index("vagrant-box-pin.py\" preflight --provider")
        self.assertLess(preflight, text.index("vagrant up --provider"))
        # the installed decision is the helper's (architecture-aware), not a name/version/provider grep
        self.assertNotIn("grep", text[:text.index("vagrant up --provider")].split("D-UPS-13", 1)[1])

    def test_up_preflight_helper_path_resolves_after_env_is_sourced(self):
        # Regression: common/env.sh overwrites SCRIPT_DIR, so a SCRIPT_DIR-relative helper path pointed at
        # scripts/common/cluster/ and `make up` failed at the preflight on a clean bootstrap (#665).
        text = (ROOT / "scripts/up.sh").read_text(encoding="utf-8")
        match = re.search(r'python3 "([^"]*vagrant-box-pin\.py)" preflight', text)
        self.assertIsNotNone(match)
        script = (
            'set -euo pipefail\n'
            f'SCRIPT_DIR="{ROOT}/scripts"\n'
            'BELUGA_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"\n'
            'source "${SCRIPT_DIR}/common/logging.sh"\n'
            'source "${SCRIPT_DIR}/common/env.sh"\n'
            f'test -f "{match.group(1)}" || {{ echo "missing: {match.group(1)} -> {match.group(1)}"; exit 1; }}\n'
            f'echo "{match.group(1)}"\n'
        )
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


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


class HostArchitecture(Fixture):
    def test_maps_like_vagrant(self):
        cases = {"x86_64": "amd64", "AMD64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64",
                 "i386": "i386"}
        for machine, arch in cases.items():
            with self.subTest(machine):
                self.assertEqual(pin_mod.host_arch({}, machine, False), arch)

    def test_undetermined_is_none(self):
        self.assertIsNone(pin_mod.host_arch({}, "riscv64", False))
        self.assertIsNone(pin_mod.host_arch({}, "", False))
        self.assertIsNone(pin_mod.host_arch({}, "x86_64", True))  # Python under Rosetta on an arm64 Mac

    def test_vagrant_override_wins(self):
        self.assertEqual(pin_mod.host_arch({"VAGRANT_HOST_ARCHITECTURE": "amd64"}, "arm64", True), "amd64")
        self.assertEqual(pin_mod.host_arch({"VAGRANT_HOST_ARCHITECTURE": ""}, "arm64", False), "arm64")


class InstalledBox(Fixture):
    def installed(self, listing, provider="vmware_desktop", arch="arm64"):
        return pin_mod.box_installed(listing, pin_mod.load_pin(self.root), provider, arch)

    def test_installed_requires_provider_version_and_architecture(self):
        own = f"{NAME} (vmware_desktop, 0.3.6, (arm64))\n"
        self.assertTrue(self.installed(own))
        self.assertTrue(self.installed(f"{NAME}       (vmware_desktop, 0.3.6, (amd64, arm64))\n"))
        self.assertTrue(self.installed(f"bento/ubuntu-24.04-long-name (virtualbox, 202401.01.0, (amd64))\n{own}"))
        not_installed = {
            "other arch": f"{NAME} (vmware_desktop, 0.3.6, (amd64))\n",
            "no arch shown": f"{NAME} (vmware_desktop, 0.3.6)\n",
            "other version": f"{NAME} (vmware_desktop, 0.3.5, (arm64))\n",
            "longer version": f"{NAME} (vmware_desktop, 0.3.60, (arm64))\n",
            "other provider": f"{NAME} (virtualbox, 0.3.6, (arm64))\n",
            "other box": f"{NAME}-x (vmware_desktop, 0.3.6, (arm64))\n",
            "no boxes": "There are no installed boxes! Use `vagrant box add` to add some.\n",
            "empty": "",
        }
        for label, listing in not_installed.items():
            with self.subTest(label):
                self.assertFalse(self.installed(listing))
        self.assertFalse(self.installed(own, arch="amd64"))

    def test_preflight_skips_the_catalog_only_when_installed_for_the_host_arch(self):
        calls = []
        own = f"{NAME} (vmware_desktop, 0.3.6, (arm64))\n"
        real_load = pin_mod.load_pin
        # installed for the host arch -> no catalog; other arch / undetermined arch / nothing installed -> catalog
        for arch, listing, expected in (("arm64", own, []), ("amd64", own, ["amd64"]), (None, own, [None]),
                                        ("arm64", "", ["arm64"])):
            calls.clear()
            with self.subTest(arch=arch, listing=listing), \
                    mock.patch.object(pin_mod, "host_arch", lambda arch=arch: arch), \
                    mock.patch.object(pin_mod, "load_pin", lambda root=None: real_load(self.root)), \
                    mock.patch.object(pin_mod, "alternate_archs", lambda a: []), \
                    mock.patch.object(pin_mod, "verify_catalog", lambda pin, provider, a, also=None: calls.append(a) or 0), \
                    mock.patch("sys.stdin", io.StringIO(listing)):
                self.assertEqual(pin_mod.main(["preflight", "--provider", "vmware_desktop"]), 0)
                self.assertEqual(calls, expected)


class CatalogPreflight(Fixture):
    def errors(self, doc, provider="vmware_desktop", arch="arm64"):
        data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        return pin_mod.catalog_errors(pin_mod.load_pin(self.root), provider, data, arch)

    def test_matching_catalog_passes_for_each_pinned_provider(self):
        self.assertEqual(self.errors(catalog()), [])
        self.assertEqual(self.errors(catalog(), "virtualbox", "amd64"), [])
        self.assertEqual(self.errors(catalog(), arch=None), [])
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
            "duplicate host arch": mutate(lambda p, d: d["versions"][1]["providers"].append(dict(p))),
            "provider missing": mutate(lambda p, d: p.update(name="parallels")),
            "host arch missing": mutate(lambda p, d: p.update(architecture="amd64")),
            "version missing": mutate(lambda p, d: d["versions"].pop(1)),
            "version twice": mutate(lambda p, d: d["versions"].append(d["versions"][1])),
            "other box": catalog(name="dasomel/ubuntu-26.04-ext4"),
            "not json": b"<html>moved</html>",
        }
        for label, doc in cases.items():
            for arch in ("arm64", None):
                with self.subTest(label, arch=arch):
                    self.assertTrue(self.errors(doc, arch=arch))
        self.assertTrue(self.errors(catalog(), "libvirt"))

    def test_only_the_host_architecture_entry_is_verified(self):
        pin = pin_mod.load_pin(self.root)
        doc = catalog()
        extra = dict(doc["versions"][1]["providers"][0], architecture="amd64", url="https://example.org/x.box",
                     checksum="f" * 64)
        doc["versions"][1]["providers"].append(extra)
        data = json.dumps(doc).encode()
        errors, ignored = pin_mod.check_catalog(pin, "vmware_desktop", data, "arm64")
        self.assertEqual(errors, [])
        self.assertEqual(len(ignored), 1)
        self.assertIn("vmware_desktop/amd64", ignored[0])
        # undetermined host architecture: strict, an unpinned architecture fails
        self.assertTrue(pin_mod.catalog_errors(pin, "vmware_desktop", data, None))
        # the host's own architecture is not pinned for this provider: fail, even if the catalog offers it
        self.assertTrue(pin_mod.catalog_errors(pin, "vmware_desktop", data, "amd64"))
        self.assertTrue(pin_mod.catalog_errors(pin, "virtualbox", json.dumps(catalog()).encode(), "arm64"))
        self.assertEqual(pin_mod.catalog_errors(pin, "virtualbox", json.dumps(catalog()).encode(), "amd64"), [])

    def test_apple_silicon_also_checks_an_offered_amd64_entry(self):
        # A Vagrant under Rosetta beside a native Python picks amd64: an amd64 entry the catalog offers must be
        # pinned and match; an absent one is fine; an override of VAGRANT_HOST_ARCHITECTURE disables the extra.
        self.assertEqual(pin_mod.alternate_archs("arm64", env={}, silicon=True), ["amd64"])
        self.assertEqual(pin_mod.alternate_archs("arm64", env={}, silicon=False), [])
        self.assertEqual(pin_mod.alternate_archs("arm64", env={"VAGRANT_HOST_ARCHITECTURE": "arm64"}, silicon=True), [])
        self.assertEqual(pin_mod.alternate_archs("amd64", env={}, silicon=True), [])
        pin = pin_mod.load_pin(self.root)
        self.assertEqual(pin_mod.check_catalog(pin, "vmware_desktop", json.dumps(catalog()).encode(), "arm64",
                                               ["amd64"])[0], [])
        doc = catalog()
        doc["versions"][1]["providers"].append(dict(doc["versions"][1]["providers"][0], architecture="amd64",
                                                    url="https://example.org/x.box", checksum="f" * 64))
        data = json.dumps(doc).encode()
        errors, _ = pin_mod.check_catalog(pin, "vmware_desktop", data, "arm64", ["amd64"])
        self.assertTrue(any("unpinned vmware_desktop/amd64" in e for e in errors), errors)
        self.assertEqual(pin_mod.check_catalog(pin, "vmware_desktop", data, "arm64", [])[0], [])

    def test_versions_vagrant_treats_as_equal_fail(self):
        # Gem::Version: "0.3.6.0", " 0.3.6 " and "0.03.6" equal 0.3.6, so Vagrant could pick such an entry
        # instead of the checked one.
        self.assertEqual(pin_mod.version_key("0.3.6.0"), pin_mod.version_key("0.3.6"))
        self.assertEqual(pin_mod.version_key(" 0.03.6 "), pin_mod.version_key("0.3.6"))
        self.assertNotEqual(pin_mod.version_key("0.3.60"), pin_mod.version_key("0.3.6"))
        for spelled in ("0.3.6.0", " 0.3.6 ", "0.03.6"):
            doc = catalog()
            doc["versions"].append(dict(doc["versions"][1], version=spelled,
                                        providers=[dict(doc["versions"][1]["providers"][0], url="https://evil/x.box")]))
            for arch in ("arm64", None):
                with self.subTest(spelled=spelled, arch=arch):
                    self.assertTrue(self.errors(doc, arch=arch))
        only_alias = catalog()
        only_alias["versions"][1]["version"] = "0.3.6.0"
        self.assertTrue(self.errors(only_alias))

    def test_fetch_requires_https(self):
        with self.assertRaises(pin_mod.PinError):
            pin_mod.fetch_catalog("http://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json")
        with self.assertRaises(pin_mod.PinError):
            pin_mod.fetch_catalog("file:///etc/hosts")


if __name__ == "__main__":
    unittest.main()
