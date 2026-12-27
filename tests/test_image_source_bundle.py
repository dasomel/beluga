#!/usr/bin/env python3
"""#777: source bundle of the Beluga images, offline, with a fake network and negative cases."""
import hashlib
import io
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import image_source_bundle as bundle  # noqa: E402
import image_source_manifests as lib  # noqa: E402

COMMIT = "a" * 40


def sha(data, algo="sha256"):
    return hashlib.new(algo, data).hexdigest()


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Response(io.BytesIO):
    def __init__(self, body=b"", status=200, headers=None):
        super().__init__(body)
        self.status, self.headers = status, headers or {}


class FakeNet(bundle.Net):
    """url -> bytes. A missing URL is a 404."""

    def __init__(self, pages):
        self.pages, self.seen = dict(pages), []

    def sleep(self, seconds):
        pass

    def open(self, request):
        url, method = request.full_url, request.get_method()
        self.seen.append((method, url))
        if url not in self.pages:
            raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO())
        body = self.pages[url]
        if method == "HEAD":
            return Response(headers={"Content-Length": str(len(body))})
        return Response(body)


def debian_pages(source="hello", version="1:2.0-1", tar=b"orig bytes"):
    stem = f"{source}_2.0-1"
    dsc = (f"-----BEGIN PGP SIGNED MESSAGE-----\n\nSource: {source}\nChecksums-Sha256:\n"
           f" {sha(tar)} {len(tar)} {stem}.tar.xz\nFiles:\n x {len(tar)} {stem}.tar.xz\n").encode()
    info = {sha(body, "sha1"): [{"name": name, "size": len(body), "archive_name": "debian"}]
            for name, body in ((f"{stem}.dsc", dsc), (f"{stem}.tar.xz", tar))}
    listing = f"{bundle.SNAPSHOT}/mr/package/{source}/{version}/srcfiles?fileinfo=1"
    return {listing: __import__("json").dumps({"fileinfo": info}).encode(),
            f"{bundle.SNAPSHOT}/file/{sha(dsc, 'sha1')}": dsc, f"{bundle.SNAPSHOT}/file/{sha(tar, 'sha1')}": tar}


def alpine_pages(sums_of=None, link=True):
    remote, patch = b"upstream tarball", b"a patch\n"
    named = sums_of or {"thing-1.0.tar.gz": remote, "fix.patch": patch}
    block = "".join(f"{sha(body, 'sha512')}  {name}\n" for name, body in named.items())
    apkbuild = f'pkgver=1.0\npkgrel=0\nsource="https://x/thing-1.0.tar.gz\nfix.patch"\nsha512sums="\n{block}"\n'.encode()
    local = {"APKBUILD": ("100644", apkbuild), "fix.patch": ("100644", patch)}
    if link:
        local["thing.post-upgrade"] = ("120000", b"fix.patch")
    tree = [{"path": n, "type": "blob", "mode": m, "size": len(b), "sha": blob(b)} for n, (m, b) in local.items()]
    pages = {f"{bundle.APORTS_RAW}/{COMMIT}/main/thing/{n}": b for n, (_, b) in local.items()}
    pages[f"{bundle.APORTS_API}/{COMMIT}:main/thing?recursive=1"] = __import__("json").dumps({"tree": tree}).encode()
    pages[f"{bundle.DISTFILES}/v3.24/thing-1.0.tar.gz"] = remote
    return pages


DEBIAN = {"key": ("hello", "1:2.0-1"), "directory": "hello_1%3a2.0-1", "packages": {"hello"},
          "platforms": {"linux/amd64"}}
ALPINE = {"key": ("thing", "1.0-r0", COMMIT), "directory": "thing_1.0-r0_aaaaaaaaaaaa", "packages": {"thing"},
          "platforms": {"linux/amd64"}, "branch": "v3.24", "listed": set()}


class SelectionTest(unittest.TestCase):
    def test_alpine_takes_every_copyleft_expression_and_nothing_else(self):
        _, rows = lib.read_manifest(ROOT / lib.APK_MANIFEST, lib.APK_COLUMNS)
        chosen = {p for e in bundle.selection(ROOT, "debezium-connect") for p in e["packages"]}
        for row in rows:
            copyleft = "GPL-" in row["license"]
            self.assertEqual(row["package"] in chosen, copyleft, (row["package"], row["license"]))
        for name in ("busybox", "gnutls", "zstd-libs", "musl-obstack"):  # includes a dual 'BSD OR GPL' one
            self.assertIn(name, chosen)
        self.assertNotIn("zlib", chosen)

    def test_dpkg_images_take_every_listed_source(self):
        for image in ("flink", "dbt"):
            _, rows = lib.read_manifest(ROOT / f"docs/image-sources/{image}.tsv", lib.DPKG_COLUMNS)
            entries = bundle.selection(ROOT, image)
            self.assertEqual({e["key"] for e in entries}, {(r["source_package"], r["source_version"]) for r in rows})
            self.assertEqual({p for e in entries for p in e["packages"]}, {r["package"] for r in rows})
            self.assertEqual(len({e["directory"] for e in entries}), len(entries))


class CheckImageTest(unittest.TestCase):
    def fake_image(self, name, edit=lambda text: text):
        import generate_image_source_manifests as generate
        _, rows = lib.read_manifest(ROOT / f"docs/image-sources/{name}.tsv", lib.DPKG_COLUMNS)

        def status(platform):
            blocks, used = {}, {}
            for row in rows:
                if platform not in row["platforms"].split(","):
                    continue
                package, _, extra = row["package"].partition(" (")
                if extra:
                    used.setdefault(package, {}).setdefault(extra.split(":")[0], []).append(
                        f"{row['source_package']} (= {row['source_version']})")
                else:
                    blocks[package] = (f"Package: {package}\nStatus: install ok installed\nVersion: {row['version']}\n"
                                       f"Source: {row['source_package']} ({row['source_version']})\n")
            for package, fields in used.items():
                blocks[package] += "".join(f"{f}: {', '.join(v)}\n" for f, v in fields.items())
            return edit("\n".join(blocks.values()))

        class Image:
            digest = lib.pinned_digest(ROOT, name)

            def __init__(self, _):
                pass

            def file(self, platform, wanted):
                return status(platform)

        return mock.patch.object(generate, "Image", Image)

    def test_list_must_match_the_pinned_image(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        for name in ("flink", "dbt"):
            with self.fake_image(name):
                self.assertGreater(bundle.check_image(ROOT, name), 100)
        with self.fake_image("dbt", lambda t: t.replace("Version: 3.152\n", "Version: 9.9\n")):
            with self.assertRaisesRegex(lib.ManifestError, "only in the image"):
                bundle.check_image(ROOT, "dbt")


class DebianTest(unittest.TestCase):
    def test_files_come_from_the_dsc(self):
        files = bundle.debian_files(FakeNet(debian_pages()), DEBIAN)
        self.assertEqual([f["name"] for f in files], ["hello_2.0-1.dsc", "hello_2.0-1.tar.xz"])

    def test_file_named_by_dsc_but_not_listed(self):
        pages = debian_pages()
        listing = next(u for u in pages if "srcfiles" in u)
        pages[listing] = pages[listing].replace(b"hello_2.0-1.tar.xz", b"other.tar.xz")
        with self.assertRaisesRegex(lib.ManifestError, "lists no such file"):
            bundle.debian_files(FakeNet(pages), DEBIAN)


class UbuntuTest(unittest.TestCase):
    def pages(self, meta_sha=None):
        tar = b"ubuntu tar"
        dsc = f"Checksums-Sha256:\n {sha(tar)} {len(tar)} hello_2.0-1.tar.xz\n".encode()
        base = "https://launchpad.net/ubuntu/+archive/primary/+sourcefiles/hello/2.0-1"
        link = f"{bundle.LAUNCHPAD}/+sourcepub/1"
        files = [{"url": f"{base}/hello_2.0-1.dsc", "size": len(dsc), "sha256": sha(dsc)},
                 {"url": f"{base}/hello_2.0-1.tar.xz", "size": len(tar), "sha256": meta_sha or sha(tar)}]
        query = f"{bundle.LAUNCHPAD}?ws.op=getPublishedSources&source_name=hello&version=2.0-1&exact_match=true"
        dumps = __import__("json").dumps
        return {query: dumps({"entries": [{"self_link": link}]}).encode(),
                f"{link}?ws.op=sourceFileUrls&include_meta=true": dumps(files).encode(),
                f"{base}/hello_2.0-1.dsc": dsc, f"{base}/hello_2.0-1.tar.xz": tar}

    def test_dsc_and_metadata_agree(self):
        entry = dict(DEBIAN, key=("hello", "2.0-1"))
        self.assertEqual(len(bundle.ubuntu_files(FakeNet(self.pages()), entry)), 2)
        with self.assertRaisesRegex(lib.ManifestError, "Launchpad says"):
            bundle.ubuntu_files(FakeNet(self.pages(meta_sha="0" * 64)), entry)


class AlpineTest(unittest.TestCase):
    def test_aports_files_distfiles_and_links(self):
        files = {f["name"]: f for f in bundle.alpine_files(FakeNet(alpine_pages()), ALPINE)}
        self.assertEqual(sorted(files), ["APKBUILD", "fix.patch", "thing-1.0.tar.gz", "thing.post-upgrade"])
        self.assertEqual(files["thing.post-upgrade"]["url"], files["fix.patch"]["url"])

    def test_listed_distfile_must_be_in_the_apkbuild(self):
        entry = dict(ALPINE, listed={f"{bundle.DISTFILES}/v3.24/other.tar.gz"})
        with self.assertRaisesRegex(lib.ManifestError, "does not"):
            bundle.alpine_files(FakeNet(alpine_pages()), entry)

    def test_changed_apkbuild(self):
        pages = alpine_pages()
        pages[f"{bundle.APORTS_RAW}/{COMMIT}/main/thing/APKBUILD"] += b"# x\n"
        with self.assertRaisesRegex(lib.ManifestError, "git blob"):
            bundle.alpine_files(FakeNet(pages), ALPINE)


class BuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def build(self, pages, image="dbt", entry=DEBIAN, out="a"):
        with mock.patch.object(bundle, "selection", lambda root, name: [dict(entry)]):
            return bundle.build(FakeNet(pages), ROOT, image, self.out / out, workers=1)[0]

    def test_bundle_is_deterministic_and_self_checking(self):
        first, second = self.build(debian_pages()), self.build(debian_pages(), out="b")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first) as tar:
            members = {m.name: (m, tar.extractfile(m).read()) for m in tar}
        self.assertEqual(list(members)[:2], ["INDEX.tsv", "SHA256SUMS"])
        self.assertEqual({(m.mtime, m.uid, m.gid, m.mode) for m, _ in members.values()}, {(0, 0, 0, 0o644)})
        sums = dict(reversed(line.split("  ", 1)) for line in members["SHA256SUMS"][1].decode().splitlines())
        self.assertEqual(sums, {n: sha(b) for n, (_, b) in members.items() if n != "SHA256SUMS"})
        self.assertIn("sources/hello_1%3a2.0-1/hello_2.0-1.tar.xz", members)

    def assert_no_bundle(self, pages, pattern, **kwargs):
        with self.assertRaisesRegex(lib.ManifestError, pattern):
            self.build(pages, **kwargs)
        self.assertEqual(list(self.out.rglob("*.tar")), [])

    def test_mismatching_file_fails_closed(self):
        pages = debian_pages()
        pages[f"{bundle.SNAPSHOT}/file/{sha(b'orig bytes', 'sha1')}"] = b"orig bytez"
        self.assert_no_bundle(pages, "sha256: expected")

    def test_missing_file_fails_closed(self):
        pages = debian_pages()
        del pages[f"{bundle.SNAPSHOT}/file/{sha(b'orig bytes', 'sha1')}"]
        self.assert_no_bundle(pages, "got 404")

    def test_missing_distfile_fails_closed(self):
        pages = alpine_pages()
        del pages[f"{bundle.DISTFILES}/v3.24/thing-1.0.tar.gz"]
        self.assert_no_bundle(pages, "got 404", image="debezium-connect", entry=ALPINE)

    def test_oversized_bundle_is_refused(self):
        with mock.patch.object(bundle, "MAX_BUNDLE", 10):
            self.assert_no_bundle(debian_pages(), "over the 10 byte limit")

    def test_unsafe_name(self):
        for name in ("../x", "a/b", "..", ".", ""):
            with self.assertRaises(lib.ManifestError):
                bundle.safe_name(name, "t")


class Registry(FakeNet):
    """Just enough of the OCI distribution API."""

    def __init__(self):
        super().__init__({})
        self.manifests, self.blobs = {}, {}

    def open(self, request):
        url, method = request.full_url, request.get_method()
        self.seen.append((method, url))
        if url.startswith("https://ghcr.io/token?"):
            return Response(b'{"token": "t"}')
        path = url.split("/v2/dasomel/beluga-dbt/", 1)[1]
        missing = urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO())
        if path.startswith("manifests/"):
            if method == "PUT":
                self.manifests[path] = request.data
                return Response(status=201)
            if path not in self.manifests:
                raise missing
            return Response(self.manifests[path])
        if method == "POST":
            return Response(status=202, headers={"Location": "/v2/dasomel/beluga-dbt/blobs/uploads/1?state=s"})
        if method == "PUT":
            data = request.data if isinstance(request.data, bytes) else request.data.read()
            digest = url.rsplit("digest=", 1)[1].replace("%3A", ":")
            assert digest == "sha256:" + sha(data)
            self.blobs[digest] = data
            return Response(status=201)
        if path.removeprefix("blobs/") not in self.blobs:
            raise missing
        return Response()


class PublishTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "dbt-sources.tar"
        self.file.write_bytes(b"bundle")
        self.registry = Registry()
        self.tag = "manifests/source-" + lib.pinned_digest(ROOT, "dbt").replace(":", "-")

    def publish(self):
        return bundle.publish(self.registry, ROOT, "dbt", self.file, "u", "p")

    def test_push_then_unchanged_then_refuse_other_content(self):
        self.assertEqual(self.publish(), "published")
        self.assertIn(self.tag, self.registry.manifests)
        self.assertIn(b"bundle", self.registry.blobs.values())
        first = self.registry.manifests[self.tag]
        self.registry.seen.clear()
        self.assertEqual(self.publish(), "unchanged")
        self.assertEqual([m for m, u in self.registry.seen if m != "GET"], [])
        self.file.write_bytes(b"different")
        with self.assertRaisesRegex(lib.ManifestError, "not overwritten"):
            self.publish()
        self.assertEqual(self.registry.manifests[self.tag], first)


class WiringTest(unittest.TestCase):
    def test_pull_requests_cannot_publish(self):
        workflow = (ROOT / ".github/workflows/image-source-mirror.yml").read_text()
        verify, _, publish = workflow.partition("\n  publish:\n")
        self.assertNotIn("packages: write", verify)
        self.assertNotIn("image_source_bundle.py publish", verify)
        self.assertLess(publish.index("image_source_bundle.py check-image"),
                        publish.index("image_source_bundle.py publish"))
        self.assertIn("if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'", publish)
        for needs in (lib.APK_MANIFEST, "docs/image-sources/**", "scripts/ci/image_source_bundle.py"):
            self.assertEqual(workflow.count(f"      - '{needs}'\n"), 2, needs)
        self.assertIn("tests/test_image_source_bundle.py", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
