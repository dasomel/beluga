#!/usr/bin/env python3
"""Offline tests for scripts/release/pull_check.py (Issue #777): a fake registry opener, no network."""
import email.message
import hashlib
import importlib.util
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_pull_check", ROOT / "scripts/release/pull_check.py")
pc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pc)

BODY = b'{"schemaVersion": 2}'
GOOD = "sha256:" + hashlib.sha256(BODY).hexdigest()
OTHER = "sha256:" + "b" * 64
TOKEN = "secret-anonymous-token"
CHALLENGE = 'Bearer realm="https://auth.example/token",service="reg.example",scope="x"'


def headers(**values):
    message = email.message.Message()
    for key, value in values.items():
        message[key.replace("_", "-")] = value
    return message


class Response:
    def __init__(self, body=b"", **values):
        self.status, self.body, self.headers = 200, body, headers(**values)

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, **values):
    return urllib.error.HTTPError("https://reg.example/", code, "x", headers(**values), io.BytesIO())


class Opener:
    def __init__(self, handler):
        self.handler, self.requests = handler, []

    def open(self, request, timeout):
        self.requests.append(request)
        result = self.handler(request)
        if isinstance(result, BaseException):
            raise result
        return result


def check(handler, digest=GOOD):
    opener = Opener(handler)
    return pc.Registry(opener, sleep=lambda _: None).check("reg.example", "a/b", digest), opener.requests


def authed(result):
    def handler(request):
        if "/token" in request.full_url:
            return Response(b'{"token": "%s"}' % TOKEN.encode())
        if not request.get_header("Authorization"):
            return http_error(401, WWW_Authenticate=CHALLENGE)
        return result

    return handler


class RegistryTest(unittest.TestCase):
    def test_token_flow_then_ok(self):
        (state, _), requests = check(authed(Response(Docker_Content_Digest=GOOD)))
        self.assertEqual(state, pc.OK)
        self.assertEqual([r.get_method() for r in requests], ["HEAD", "GET", "HEAD"])
        self.assertIn("scope=repository%3Aa%2Fb%3Apull", requests[1].full_url)
        self.assertEqual(requests[2].unredirected_hdrs["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("Authorization", requests[2].headers)  # not forwarded on a redirect

    def test_404_is_missing(self):
        (state, _), _ = check(authed(http_error(404)))
        self.assertEqual(state, pc.MISSING)

    def test_could_not_check_is_neither_ok_nor_missing(self):
        cases = [lambda _: http_error(500), lambda _: http_error(429), lambda _: http_error(403),
                 lambda _: urllib.error.URLError(OSError("x")), lambda _: TimeoutError(),
                 lambda _: http_error(401),
                 lambda _: http_error(401, WWW_Authenticate='Bearer realm="http://plain/token"'),
                 lambda r: http_error(403) if "/token" in r.full_url else http_error(401, WWW_Authenticate=CHALLENGE),
                 lambda r: Response(b"not json") if "/token" in r.full_url
                 else http_error(401, WWW_Authenticate=CHALLENGE),
                 authed(http_error(401, WWW_Authenticate=CHALLENGE))]
        for handler in cases:
            (state, detail), _ = check(handler)
            self.assertEqual(state, pc.UNCHECKED, detail)

    def test_server_error_is_retried(self):
        answers = [http_error(503), Response(Docker_Content_Digest=GOOD)]
        (state, _), requests = check(lambda _: answers.pop(0))
        self.assertEqual((state, len(requests)), (pc.OK, 2))

    def test_200_without_digest_header_hashes_the_body(self):
        (state, _), _ = check(lambda r: Response(BODY))
        self.assertEqual(state, pc.OK)
        (state, _), _ = check(lambda r: Response(b"<html>portal</html>"))
        self.assertEqual(state, pc.UNCHECKED)


class CollectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return rel

    def test_references(self):
        files = [self.write("gitops/a.yaml", f"image: trinodb/trino:1@{GOOD}\nimage: docker.io/trinodb/trino:1@{GOOD}\n"
                                             f"x: ${{X:-busybox:1@{GOOD}}}\nFROM quay.io/o/i@{OTHER}\n"),
                 self.write("docs/old.yaml", f"image: a/b:1@{OTHER}\n"),
                 self.write("README.md", f"a/b:1@{OTHER}\n"),
                 self.write("tests/test_x.py", f"a/b:1@{OTHER}\n")]
        pins, unresolved = pc.collect(self.root, files)
        self.assertEqual(unresolved, [])
        self.assertEqual(sorted(pins), [("quay.io", "o/i", OTHER),
                                        ("registry-1.docker.io", "library/busybox", GOOD),
                                        ("registry-1.docker.io", "trinodb/trino", GOOD)])
        self.assertEqual(len(pins[("registry-1.docker.io", "trinodb/trino", GOOD)]["where"]), 2)

    def test_unresolvable_pins_are_reported(self):
        rel = self.write("gitops/v.yaml", f'tag: "1.2@{GOOD}"\nimage: {{{{ .Values.r }}}}@{GOOD}\n'
                                          f"image: {{{{ .Values.r }}}}/x:1@{GOOD}\ndigest: {GOOD}\n")
        pins, unresolved = pc.collect(self.root, [rel, "gitops/absent.yaml"])
        self.assertEqual(pins, {})
        self.assertEqual(len(unresolved), 5, unresolved)

    def test_every_digest_spelling_is_reported_not_dropped(self):
        hexa = GOOD[len("sha256:"):]
        spellings = [f"imageDigest: {GOOD}", f"IMAGE_DIGEST={GOOD}", f"image_digest: '{GOOD}'",
                     f'"imageDigest": "{GOOD}"', f"sha: {GOOD}", f"imageSha={GOOD}",
                     f"digest: >-\n  {GOOD}", f"digest:\n  - \"{GOOD}\"",
                     f"image: a/b:1@sha256:{hexa[:63]}", f"image: a/b:1@sha256:{hexa.upper()}",
                     f"image: a/b:1@SHA256:{hexa}", f"image: a/b:1@sha256:{hexa}0",
                     f"image: $REG/a@{GOOD}", f"image: $REG:5000/a:1@{GOOD}", f"image: ${{REG}}/a:1@{GOOD}"]
        for text in spellings:
            with self.subTest(text=text):
                pins, unresolved = pc.collect(self.root, [self.write("gitops/s.yaml", text + "\n")])
                self.assertEqual(pins, {})
                self.assertEqual(len(unresolved), 1, unresolved)

    def test_non_pins_and_lock_files_stay_quiet(self):
        files = [self.write("src/a.ts", f'contentHash: "{GOOD}", "version":"{GOOD}"\n'),
                 self.write("ci.sh", 'refs+=("${IMAGE}@sha256:${digest}")\n# repo@sha256:<64 hex> @sha256:[0-9a-f]\n'),
                 self.write("requirements.txt", f"    --hash={GOOD}\n"),
                 self.write("a.lock", f"{GOOD}\n"), self.write("package-lock.json", f"digest: {GOOD}\n")]
        self.assertEqual(pc.collect(self.root, files), ({}, []))

    def run_check(self, handler, text, minimum=1):
        out = io.StringIO()
        registry = pc.Registry(Opener(handler), sleep=lambda _: None)
        return pc.run(self.root, [self.write("v.yaml", text)], registry, minimum, out), out.getvalue()

    def test_exit_status(self):
        two = f"a: a/ok:1@{GOOD}\nb: a/gone:1@{OTHER}\n"

        def handler(request):
            if "/gone/" in request.full_url:
                return http_error(404)
            return Response(Docker_Content_Digest=GOOD)

        code, text = self.run_check(handler, two)
        self.assertEqual(code, 1)
        self.assertIn("MISSING   a/gone:1@", text)
        self.assertIn("pinned at v.yaml:2", text)
        self.assertEqual(self.run_check(handler, f"a: a/ok:1@{GOOD}\n")[0], 0)
        self.assertEqual(self.run_check(handler, f"a: a/ok:1@{GOOD}\ndigest: {GOOD}\n")[0], 2)
        self.assertEqual(self.run_check(handler, f"a: a/ok:1@{GOOD}\n", minimum=2)[0], 2)
        self.assertEqual(self.run_check(handler, "nothing\n")[0], 2)
        self.assertEqual(self.run_check(lambda _: http_error(500), two)[0], 2)

    def test_token_is_never_printed(self):
        code, text = self.run_check(authed(http_error(500)), f"a: a/b:1@{GOOD}\n")
        self.assertEqual(code, 2)
        self.assertNotIn(TOKEN, text)

    def test_wired_into_make_but_the_live_check_stays_out_of_validate(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        validate = text.split("\nvalidate:", 1)[1].split("\nrelease-evidence:", 1)[0]
        self.assertIn("\tpython3 tests/test_release_pull_check.py\n", validate)
        self.assertNotIn("pull_check.py\n", validate.replace("test_release_pull_check.py\n", ""))
        self.assertIn("\nrelease-pull-check:\n\tpython3 scripts/release/pull_check.py\n", text)


if __name__ == "__main__":
    unittest.main()
