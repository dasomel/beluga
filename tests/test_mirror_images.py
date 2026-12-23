#!/usr/bin/env python3
"""Offline tests for scripts/ci/mirror_images.py (#777): fake registry and fake buildx, no network."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import mirror_images as mirror  # noqa: E402

INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
ENTRY = {"name": "debezium-connect", "source": "quay.io/debezium/connect", "tag": "3.7.1.Final",
         "target": "ghcr.io/dasomel/beluga-mirror-debezium-connect"}


def index(arches=("amd64", "arm64"), media=INDEX_TYPE, note=""):
    return json.dumps({"mediaType": media, "note": note, "manifests": [
        {"digest": "sha256:" + a, "platform": {"os": "linux", "architecture": a}} for a in arches]}).encode()


def digest_of(body):
    return "sha256:" + hashlib.sha256(body).hexdigest()


class Response:
    def __init__(self, body):
        self.status, self.headers, self.body = 200, Message(), body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeRegistry:
    """opener for pull_check.Registry: {(host, repo, reference): body | int status}."""

    def __init__(self, manifests):
        self.manifests, self.requests = dict(manifests), []

    def open(self, request: urllib.request.Request, timeout=None):
        url = request.full_url
        self.requests.append((url, request.unredirected_hdrs.get("Authorization")))
        host, _, path = url.removeprefix("https://").partition("/")
        if path.startswith("token?"):
            return Response(b'{"token": "t"}')
        if "Authorization" not in request.unredirected_hdrs:
            headers = Message()
            headers["WWW-Authenticate"] = f'Bearer realm="https://{host}/token",service="{host}"'
            raise urllib.error.HTTPError(url, 401, "auth", headers, io.BytesIO())
        repo, _, reference = path.removeprefix("v2/").partition("/manifests/")
        found = self.manifests.get((host, repo, reference), 404)
        if isinstance(found, int):
            raise urllib.error.HTTPError(url, found, "no", Message(), io.BytesIO())
        return Response(found)


class FakeBuildx:
    """Records calls; --dry-run prints `printed`; a real create stores `stored` under the target tag."""

    def __init__(self, registry, body, printed=None, stored=None, fail=False):
        self.registry, self.fail, self.calls = registry, fail, []
        self.printed = body + b"\n" if printed is None else printed
        self.stored = body if stored is None else stored

    def __call__(self, args):
        self.calls.append(args)
        if self.fail:
            raise mirror.MirrorError("buildx failed")
        if "--dry-run" in args:
            return self.printed
        ref = args[args.index("--tag") + 1]
        repo, _, tag = ref.partition(":")
        host, _, path = repo.partition("/")
        self.registry.manifests[(host, path, tag)] = self.stored
        return b""

    @property
    def pushes(self):
        return [c for c in self.calls if "--dry-run" not in c]


SRC = ("quay.io", "debezium/connect", "3.7.1.Final")


def target_key(body):
    return ("ghcr.io", "dasomel/beluga-mirror-debezium-connect", "3.7.1.Final-" + digest_of(body)[7:19])


def run(manifests, body=None, publish=True, **buildx):
    fake = FakeRegistry(manifests)
    tool = FakeBuildx(fake, index() if body is None else body, **buildx)
    registry = mirror.AuthRegistry(basic=("u", "secret"), opener=fake, sleep=lambda _: None)
    return mirror.mirror(ENTRY, registry, tool, publish=publish), fake, tool


class ListTest(unittest.TestCase):
    def load(self, doc):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "list.json"
            path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
            return mirror.load(path)

    def test_repository_list_is_valid(self):
        entries = mirror.load(mirror.LIST)
        self.assertIn("debezium-connect", [e["name"] for e in entries])

    def test_invalid_lists_fail_closed(self):
        bad = {
            "not json": "{", "not an object": [], "no images": {"images": []}, "extra top key": {"images": [ENTRY], "x": 1},
            "missing key": {"images": [{k: v for k, v in ENTRY.items() if k != "tag"}]},
            "extra key": {"images": [dict(ENTRY, digest="x")]},
            "other source registry": {"images": [dict(ENTRY, source="docker.io/debezium/connect")]},
            "source with tag": {"images": [dict(ENTRY, source="quay.io/debezium/connect:1")]},
            "target outside owner": {"images": [dict(ENTRY, target="ghcr.io/other/beluga-mirror-debezium-connect")]},
            "target overwrites own image": {"images": [dict(ENTRY, target="ghcr.io/dasomel/beluga-flink")]},
            "latest": {"images": [dict(ENTRY, tag="latest")]},
            "tag too long for suffix": {"images": [dict(ENTRY, tag="a" * 116)]},
            "non-string": {"images": [dict(ENTRY, tag=3)]},
            "duplicate": {"images": [ENTRY, ENTRY]},
        }
        for label, doc in bad.items():
            with self.subTest(label), self.assertRaises(mirror.MirrorError):
                self.load(doc)


class MirrorTest(unittest.TestCase):
    def test_publish_copies_by_digest_and_rereads_target(self):
        body = index()
        result, _, tool = run({SRC: body})
        self.assertEqual(result["digest"], digest_of(body))
        self.assertEqual(result["state"], "published")
        self.assertEqual(result["target"], f"{ENTRY['target']}:3.7.1.Final-{digest_of(body)[7:19]}")
        self.assertEqual(len(tool.pushes), 1)
        for call in tool.calls:
            self.assertEqual(call[-1], f"{ENTRY['source']}@{digest_of(body)}")

    def test_existing_same_digest_is_a_noop(self):
        body = index()
        result, _, tool = run({SRC: body, target_key(body): body})
        self.assertEqual(result["state"], "already mirrored")
        self.assertEqual(tool.pushes, [])

    def test_existing_other_digest_is_never_overwritten(self):
        body = index()
        fake = {SRC: body, target_key(body): index(note="other")}
        with self.assertRaisesRegex(mirror.MirrorError, "refusing to overwrite"):
            run(fake)

    def test_unreadable_target_does_not_push(self):
        body = index()
        for status in (403, 500):
            fake = FakeRegistry({SRC: body, target_key(body): status})
            tool = FakeBuildx(fake, body)
            with self.subTest(status), self.assertRaises(mirror.MirrorError):
                mirror.mirror(ENTRY, mirror.AuthRegistry(opener=fake, sleep=lambda _: None), tool, publish=True)
            self.assertEqual(tool.pushes, [])

    def test_non_verbatim_copy_is_rejected_before_push(self):
        body = index()
        fake = FakeRegistry({SRC: body})
        tool = FakeBuildx(fake, body, printed=index(note="rewritten") + b"\n")
        with self.assertRaisesRegex(mirror.MirrorError, "verbatim"):
            mirror.mirror(ENTRY, mirror.AuthRegistry(opener=fake), tool, publish=True)
        self.assertEqual(tool.pushes, [])

    def test_target_digest_mismatch_after_push_fails(self):
        with self.assertRaisesRegex(mirror.MirrorError, "after the copy"):
            run({SRC: index()}, stored=index(note="other"))

    def test_bad_upstream_fails(self):
        cases = {"missing tag": {}, "server error": {SRC: 500},
                 "amd64 only": {SRC: index(("amd64",))}, "not an index": {SRC: index(
                     media="application/vnd.oci.image.manifest.v1+json")}, "garbage": {SRC: b"<html>"}}
        for label, manifests in cases.items():
            with self.subTest(label), self.assertRaises(mirror.MirrorError):
                run(manifests)

    def test_verify_never_pushes_or_reads_the_target(self):
        result, fake, tool = run({SRC: index()}, publish=False)
        self.assertEqual(result["state"], "verified (not pushed)")
        self.assertEqual(tool.pushes, [])
        self.assertFalse([url for url, _ in fake.requests if "ghcr.io" in url])

    def test_credentials_go_only_to_the_target_token_endpoint(self):
        _, fake, _ = run({SRC: index()})
        basic = [url for url, auth in fake.requests if auth and auth.startswith("Basic ")]
        self.assertTrue(basic)
        self.assertTrue(all(url.startswith("https://ghcr.io/token?") for url in basic))


class WorkflowTest(unittest.TestCase):
    """Publishing only from main, least privilege, no schedule."""

    def test_publish_is_main_only_and_scoped(self):
        text = (ROOT / ".github/workflows/mirror-upstream-images.yml").read_text()
        head, _, jobs = text.partition("\njobs:\n")
        self.assertIn("permissions:\n  contents: read\n", head)
        self.assertNotIn("schedule:", head)
        verify, _, publish = jobs.partition("\n  publish:\n")
        self.assertNotIn("packages: write", verify)
        self.assertNotIn("secrets.", verify)
        self.assertNotIn("mirror_images.py publish", verify)
        self.assertIn("if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'", publish)
        self.assertIn("packages: write", publish)


if __name__ == "__main__":
    unittest.main()
