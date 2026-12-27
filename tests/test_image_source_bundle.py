#!/usr/bin/env python3
"""#777: source bundle of the Beluga images, offline, with a fake network and negative cases."""
import hashlib
import http.client
import http.server
import io
import json
import re
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "scripts"))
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


class Loopback(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.headers.get("Authorization"))
        self.send_response(302 if self.server.target else 200)
        if self.server.target:
            self.send_header("Location", self.server.target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class Broken(Response):
    def read(self, *args):
        raise http.client.IncompleteRead(b"par")


class Flaky(FakeNet):
    """The first `broken` responses end early."""

    def __init__(self, pages, broken):
        super().__init__(pages)
        self.broken = broken

    def open(self, request):
        response = super().open(request)
        if self.broken:
            self.broken -= 1
            return Broken()
        return response


class NetTest(unittest.TestCase):
    def serve(self, target):
        server = http.server.HTTPServer(("127.0.0.1", 0), Loopback)
        server.seen, server.target = [], target
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}/x"

    def test_authorization_is_not_forwarded_on_a_redirect(self):
        other, target = self.serve(None)
        first, url = self.serve(target)
        with mock.patch.dict("os.environ", {"no_proxy": "*"}):
            bundle.Net().request(url, headers={"Authorization": "Bearer t"}).close()
        self.assertEqual((first.seen, other.seen), (["Bearer t"], [None]))

    def test_incomplete_read_is_retried(self):
        self.assertEqual(Flaky({"https://x/a": b"abc"}, 2).read("https://x/a"), b"abc")
        with tempfile.TemporaryDirectory() as tmp:
            item = bundle.source_file("a", "https://x/a", 3, [("sha256", sha(b"abc"))])
            bundle.download(Flaky({"https://x/a": b"abc"}, 2), item, Path(tmp) / "a")
            self.assertEqual((Path(tmp) / "a").read_bytes(), b"abc")

    def test_incomplete_read_that_persists_is_a_clean_error(self):
        with self.assertRaisesRegex(lib.ManifestError, "IncompleteRead"):
            Flaky({"https://x/a": b"abc"}, 99).read("https://x/a")

    def test_list_check_retries_an_incomplete_read(self):
        import generate_image_source_manifests as generate
        replies = [Broken(), Response(b"abc")]
        with mock.patch.object(generate.urllib.request, "urlopen", lambda *a, **k: replies.pop(0)):
            self.assertEqual(generate.fetch("https://x/a"), b"abc")

    def test_download_stops_at_the_expected_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = bundle.source_file("a", "https://x/a", 3, [("sha256", sha(b"abc"))])
            with self.assertRaisesRegex(lib.ManifestError, "got more"):
                bundle.download(FakeNet({"https://x/a": b"abcd"}), item, Path(tmp) / "a")
            self.assertEqual(list(Path(tmp).iterdir()), [])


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

    def test_gap_entry_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / "VERSIONS.md", root)
            shutil.copytree(ROOT / lib.LICENSES, root / lib.LICENSES)
            shutil.copytree(ROOT / "docs/image-sources", root / "docs/image-sources")
            path = root / "docs/image-sources/dbt.tsv"
            path.write_text(re.sub(r"https://snapshot\S+adduser\S+", "GAP: gone", path.read_text()))
            with self.assertRaisesRegex(lib.ManifestError, "adduser.*GAP: gone"):
                bundle.selection(root, "dbt")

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


    def test_name_in_the_dsc_may_not_leave_its_directory(self):
        pages = debian_pages()
        listing = next(u for u in pages if "srcfiles" in u)
        data = json.loads(pages[listing])
        old = next(u for u in pages if pages[u].startswith(b"-----BEGIN"))
        dsc = pages.pop(old).replace(b"hello_2.0-1.tar.xz\nFiles", b"../evil.tar.xz\nFiles")
        del data["fileinfo"][old.rsplit("/", 1)[1]]
        data["fileinfo"][sha(dsc, "sha1")] = [{"name": "hello_2.0-1.dsc", "size": len(dsc), "archive_name": "debian"}]
        for infos in data["fileinfo"].values():
            if infos[0]["name"].endswith(".tar.xz"):
                infos[0]["name"] = "../evil.tar.xz"
        pages[listing] = json.dumps(data).encode()
        pages[f"{bundle.SNAPSHOT}/file/{sha(dsc, 'sha1')}"] = dsc
        with self.assertRaisesRegex(lib.ManifestError, "unsafe file name"):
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


    def rewritten(self, old, new):
        """The same pages served under another URL too, so that only the check can refuse them."""
        pages = {}
        for url, body in self.pages().items():
            pages[url] = body.replace(old.encode(), new.encode())
            pages[url.replace(old, new)] = pages[url]
        return FakeNet(pages)

    def test_links_must_stay_on_launchpad(self):
        entry = dict(DEBIAN, key=("hello", "2.0-1"))
        with self.assertRaisesRegex(lib.ManifestError, "expected a link below"):
            bundle.ubuntu_files(self.rewritten(f"{bundle.LAUNCHPAD}/+sourcepub", "https://evil.example/pub"), entry)
        with self.assertRaisesRegex(lib.ManifestError, "expected a launchpad.net URL"):
            bundle.ubuntu_files(self.rewritten("https://launchpad.net/", "https://launchpad.net.evil.example/"), entry)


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


    def test_link_target_must_be_a_regular_file_of_the_listing(self):
        for links in ({"l": b"missing"}, {"l": b"../x"}, {"a": b"fix.patch", "b": b"a"}):
            pages = alpine_pages(link=False)
            url = f"{bundle.APORTS_API}/{COMMIT}:main/thing?recursive=1"
            tree = json.loads(pages[url])
            for name, target in links.items():
                tree["tree"].append({"path": name, "type": "blob", "mode": "120000", "size": len(target),
                                     "sha": blob(target)})
                pages[f"{bundle.APORTS_RAW}/{COMMIT}/main/thing/{name}"] = target
            pages[url] = json.dumps(tree).encode()
            with self.subTest(links), self.assertRaisesRegex(lib.ManifestError, "expected a link to a file"):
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

    def test_sha512_covers_aports_files_and_distfiles(self):
        good = {"thing-1.0.tar.gz": b"upstream tarball", "fix.patch": b"a patch\n"}
        for name in good:
            with self.subTest(name):
                pages = alpine_pages(sums_of=dict(good, **{name: b"something else"}))
                self.assert_no_bundle(pages, "sha512: expected", image="debezium-connect", entry=ALPINE)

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
        self.location = "/v2/dasomel/beluga-dbt/blobs/uploads/1?state=s"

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
            body = self.manifests[path]
            # Like GHCR: a tag holding a type the client does not accept is a 404.
            if json.loads(body)["mediaType"] not in (request.get_header("Accept") or ""):
                raise missing
            return Response(body)
        if method == "POST":
            return Response(status=202, headers={"Location": self.location})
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


    def test_tag_holding_an_index_or_docker_manifest_is_not_overwritten(self):
        for kind in ("application/vnd.oci.image.index.v1+json",
                     "application/vnd.docker.distribution.manifest.list.v2+json",
                     "application/vnd.docker.distribution.manifest.v2+json"):
            with self.subTest(kind):
                other = json.dumps({"mediaType": kind}).encode()
                self.registry.manifests[self.tag] = other
                with self.assertRaisesRegex(lib.ManifestError, "not overwritten"):
                    self.publish()
                self.assertEqual(self.registry.manifests[self.tag], other)
                self.assertNotIn("PUT", [m for m, _ in self.registry.seen])

    def test_upload_location_must_be_on_ghcr(self):
        for location in ("https://evil.example/u", "https://ghcr.io.evil.example/u", "http://ghcr.io/u"):
            with self.subTest(location):
                self.registry.location = location
                with self.assertRaisesRegex(lib.ManifestError, "upload location on ghcr.io"):
                    self.publish()
                self.assertNotIn("PUT", [m for m, _ in self.registry.seen])

    def test_tag_that_appears_during_the_upload_is_kept(self):
        other = json.dumps({"mediaType": bundle.OCI_MANIFEST}).encode()
        original = self.registry.open

        def racing(request):
            response = original(request)
            if request.get_method() == "PUT" and "/blobs/" in request.full_url:
                self.registry.manifests[self.tag] = other
            return response

        self.registry.open = racing
        with self.assertRaisesRegex(lib.ManifestError, "appeared during the upload"):
            self.publish()
        self.assertEqual(self.registry.manifests[self.tag], other)

    def test_manifest_is_read_back(self):
        original = self.registry.open

        def dropping(request):
            response = original(request)
            if request.get_method() == "PUT" and "/manifests/" in request.full_url:
                self.registry.manifests.clear()
            return response

        self.registry.open = dropping
        with self.assertRaisesRegex(lib.ManifestError, "when read back"):
            self.publish()


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github/workflows/image-source-mirror.yml").read_text()

    def job(self, name):
        found = re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  [a-z]+:\n|\Z)", self.workflow)
        self.assertIsNotNone(found, name)
        return found[1]

    def test_no_privileged_trigger_and_read_only_by_default(self):
        self.assertNotIn("pull_request_target", self.workflow)
        self.assertNotIn("write-all", self.workflow)
        self.assertEqual(re.findall(r"(?m)^permissions:.*\n(?:  .*\n)*", self.workflow),
                         ["permissions:\n  contents: read\n"])

    def test_only_the_publish_job_can_write_and_only_from_main(self):
        self.assertEqual(self.workflow.count(": write"), 1)
        publish = self.job("publish")
        self.assertIn("packages: write", publish)
        for name in ("build", "publish"):
            self.assertIn("github.event_name != 'pull_request' && github.ref == 'refs/heads/main'", self.job(name))
        for unwanted in ("image_source_bundle.py build", "image_source_bundle.py check-image", "snapshot.debian.org"):
            self.assertNotIn(unwanted, publish)
        self.assertLess(publish.index("sha256sum -c"), publish.index("image_source_bundle.py publish"))
        build = self.job("build")
        self.assertLess(build.index("image_source_bundle.py check-image"), build.index("upload-artifact@"))

    def test_a_later_pin_cannot_cancel_a_pending_publish(self):
        self.assertIn("github.event.pull_request.number || github.run_id", self.workflow.partition("\njobs:\n")[0])
        self.assertIn("group: image-source-${{ matrix.image }}-${{ needs.verify.outputs[matrix.image] }}\n"
                      "      cancel-in-progress: false\n", self.job("publish"))

    def test_paths_and_validate(self):
        for needs in (lib.APK_MANIFEST, "docs/image-sources/**", "scripts/ci/image_source_bundle.py"):
            self.assertEqual(self.workflow.count(f"      - '{needs}'\n"), 2, needs)
        self.assertIn("tests/test_image_source_bundle.py", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
