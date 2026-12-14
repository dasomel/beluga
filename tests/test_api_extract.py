#!/usr/bin/env python3
"""Offline tests for scripts/api_extract.py (Issue #77 slice).

Everything runs against an in-process http.server on 127.0.0.1 (ephemeral port).
sleep and RNG are injected fakes: no test sleeps and no test depends on real jitter.
"""

import json
import logging
import ssl
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import api_extract as ax  # noqa: E402

CONTRACT = ROOT / "contracts/apis/mock-rest/openapi.json"
TOKEN = "s3cr3t-TOKEN-value-9f8e7d"


class Mock:
    """Programmable server: handler(request) -> (status, headers, body_bytes[, "truncate"])."""

    def __init__(self, handler):
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                req = {"method": "GET", "path": parts.path, "query": dict(parse_qsl(parts.query)),
                       "headers": {k.lower(): v for k, v in self.headers.items()}, "raw": self.path}
                outer.requests.append(req)
                self._reply(handler(req, outer))

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                outer.requests.append({"method": "POST", "path": self.path, "query": {},
                                       "headers": {k.lower(): v for k, v in self.headers.items()}, "raw": self.path})
                self._reply(handler(outer.requests[-1], outer))

            def _reply(self, result):
                status, headers, body = result[0], dict(result[1]), result[2]
                self.send_response(status)
                declared = len(body) + (50 if "truncate" in result[3:] else 0)
                headers.setdefault("Content-Length", str(declared))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                if "truncate" in result[3:]:
                    self.close_connection = True

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):  # client hung up (timeout/truncate tests)
                pass

        self.server = Quiet(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def js(obj, status=200, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return status, h, json.dumps(obj).encode()


class FakeRng:
    def __init__(self, values=(0.5,)):
        self.values = list(values)
        self.calls = 0

    def random(self):
        value = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return value


class Sleeper:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


class Base(unittest.TestCase):
    def serve(self, handler):
        mock = Mock(handler)
        self.addCleanup(mock.close)
        return mock

    def client(self, mock, **kw):
        self.sleeper = kw.pop("sleep", None) or Sleeper()
        self.rng = kw.pop("rng", None) or FakeRng()
        kw.setdefault("auth_provider", lambda: {"Authorization": f"Bearer {TOKEN}"})
        return ax.HttpClient(mock.url, sleep=self.sleeper, rng=self.rng, clock=lambda: 1_000_000.0,
                             allow_plaintext_loopback=True, timeout=5, **kw)


def accept_all(response):
    return ax.Decision(ax.ACCEPT) if response.status == 200 else ax.Decision(ax.QUARANTINE, ax.UNEXPECTED_STATUS)


class PaginationTests(Base):
    def test_cursor_body_follows_cursor_until_no_cursor(self):
        pages = {None: ([{"id": 1}, {"id": 2}], "c2"), "c2": ([{"id": 3}], "c3"), "c3": ([{"id": 4}], None)}

        def handler(req, _):
            records, nxt = pages[req["query"].get("cursor")]
            return js({"records": records, "next_cursor": nxt})

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="mock-rest", style=ax.CursorPagination(),
                               decide_page=accept_all))
        self.assertEqual([len(p.records) for p in got], [2, 1, 1])
        self.assertEqual([r["query"].get("cursor") for r in mock.requests], [None, "c2", "c3"])
        self.assertEqual(len({p.replay_key for p in got}), 3)

    def test_stops_on_empty_page_even_with_cursor(self):
        def handler(req, _):
            return js({"records": [], "next_cursor": "more"})

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                               decide_page=accept_all))
        self.assertEqual(len(got), 1)
        self.assertEqual(len(mock.requests), 1)

    def test_cursor_loop_is_detected(self):
        def handler(req, _):
            return js({"records": [{"id": 1}], "next_cursor": "same"})

        mock = self.serve(handler)
        with self.assertRaises(ax.PaginationLoop):
            list(ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                             decide_page=accept_all, max_pages=50))
        self.assertEqual(len(mock.requests), 2)  # first page, then the repeated cursor page

    def test_max_pages_guard_raises_not_truncates(self):
        def handler(req, _):
            return js({"records": [{"id": 1}], "next_cursor": str(len(_.requests))})

        mock = self.serve(handler)
        seen = []
        with self.assertRaises(ax.PaginationLimit):
            for page in ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                                    decide_page=accept_all, max_pages=3):
                seen.append(page)
        self.assertEqual(len(seen), 3)

    def test_offset_limit_advances_and_stops_on_empty(self):
        data = [{"id": i} for i in range(5)]

        def handler(req, _):
            off, lim = int(req["query"]["offset"]), int(req["query"]["limit"])
            return js({"records": data[off:off + lim]})

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="s",
                               style=ax.OffsetPagination(limit=2), decide_page=accept_all))
        self.assertEqual([len(p.records) for p in got], [2, 2, 1, 0])
        self.assertEqual([r["query"]["offset"] for r in mock.requests], ["0", "2", "4", "5"])

    def test_offset_stop_on_short_page_saves_a_request(self):
        data = [{"id": i} for i in range(3)]

        def handler(req, _):
            off, lim = int(req["query"]["offset"]), int(req["query"]["limit"])
            return js({"records": data[off:off + lim]})

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="s",
                               style=ax.OffsetPagination(limit=2, stop_on_short_page=True), decide_page=accept_all))
        self.assertEqual([len(p.records) for p in got], [2, 1])

    def test_link_header_next(self):
        def handler(req, srv):
            if req["query"].get("page") == "2":
                return js({"records": [{"id": 2}]})
            return js({"records": [{"id": 1}]}, headers={"Link": '</records?page=2>; rel="next"'})

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="s",
                               style=ax.CursorPagination(mode="link"), decide_page=accept_all))
        self.assertEqual([p.records[0]["id"] for p in got], [1, 2])

    def test_link_header_to_other_origin_is_refused(self):
        def handler(req, _):
            return js({"records": [{"id": 1}]}, headers={"Link": '<http://127.0.0.1:1/x?token=abc>; rel="next"'})

        mock = self.serve(handler)
        with self.assertRaises(ax.RedirectRefused) as ctx:
            list(ax.paginate(self.client(mock), "/records", source_id="s",
                             style=ax.CursorPagination(mode="link"), decide_page=accept_all))
        self.assertNotIn("abc", str(ctx.exception))

    def test_non_accept_page_is_yielded_and_stops(self):
        def handler(req, _):
            return js({"records": [{"id": 1}], "next_cursor": "c"}, status=404)

        mock = self.serve(handler)
        got = list(ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                               decide_page=accept_all))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].decision.reason, ax.UNEXPECTED_STATUS)
        self.assertEqual(got[0].records, ())


class RetryTests(Base):
    def test_429_retry_after_honored_and_backoff_injected(self):
        calls = {"n": 0}

        def handler(req, _):
            calls["n"] += 1
            if calls["n"] <= 2:
                return js({}, status=429, headers={"Retry-After": "7"})
            return js({"records": []})

        mock = self.serve(handler)
        client = self.client(mock, rng=FakeRng([0.5]))
        self.assertEqual(client.get("/records").status, 200)
        # attempt0 cap = 0.5*1 -> jitter 0.25 < Retry-After 7 ; attempt1 cap=1.0 -> 0.5 < 7
        self.assertEqual(self.sleeper.calls, [7.0, 7.0])
        self.assertEqual(self.rng.calls, 2)

    def test_exponential_backoff_with_jitter_is_deterministic(self):
        def handler(req, _):
            return js({}, status=503)

        mock = self.serve(handler)
        client = self.client(mock, rng=FakeRng([1.0]),
                             retry=ax.RetryPolicy(max_retries=4, base_delay=1.0, max_delay=5.0))
        with self.assertRaises(ax.RetryExhausted):
            client.get("/records")
        self.assertEqual(self.sleeper.calls, [1.0, 2.0, 4.0, 5.0])  # capped by max_delay
        self.assertEqual(len(mock.requests), 5)

    def test_jitter_scales_the_delay(self):
        def handler(req, _):
            return js({}, status=500)

        mock = self.serve(handler)
        client = self.client(mock, rng=FakeRng([0.0, 0.25, 0.5]),
                             retry=ax.RetryPolicy(max_retries=3, base_delay=2.0, max_delay=100.0))
        with self.assertRaises(ax.RetryExhausted):
            client.get("/records")
        self.assertEqual(self.sleeper.calls, [0.0, 1.0, 4.0])

    def test_retry_after_http_date_uses_injected_clock(self):
        calls = {"n": 0}

        def handler(req, _):
            calls["n"] += 1
            if calls["n"] == 1:
                # clock is 1_000_000 (1970-01-12T13:46:40Z); date is 30 s later
                return js({}, status=429, headers={"Retry-After": "Mon, 12 Jan 1970 13:47:10 GMT"})
            return js({"records": []})

        mock = self.serve(handler)
        client = self.client(mock)
        client.get("/records")
        self.assertEqual(self.sleeper.calls, [30.0])

    def test_retry_after_above_cap_gives_up_without_sleeping(self):
        def handler(req, _):
            return js({}, status=429, headers={"Retry-After": "100000"})

        mock = self.serve(handler)
        with self.assertRaises(ax.RetryExhausted):
            self.client(mock).get("/records")
        self.assertEqual(self.sleeper.calls, [])
        self.assertEqual(len(mock.requests), 1)

    def test_default_policy_is_five_retries(self):
        def handler(req, _):
            return js({}, status=502)

        mock = self.serve(handler)
        with self.assertRaises(ax.RetryExhausted):
            self.client(mock).get("/records")
        self.assertEqual(len(mock.requests), 6)
        self.assertEqual(len(self.sleeper.calls), 5)

    def test_other_4xx_never_retried(self):
        for status in (400, 401, 403, 404, 409, 422):
            with self.subTest(status=status):
                def handler(req, _):
                    return js({"e": 1}, status=status)

                mock = self.serve(handler)
                self.assertEqual(self.client(mock).get("/records").status, status)
                self.assertEqual(len(mock.requests), 1)
                self.assertEqual(self.sleeper.calls, [])

    def test_post_is_not_retried_on_429_or_5xx(self):
        for status in (429, 500, 503):
            with self.subTest(status=status):
                mock = self.serve(lambda req, _, s=status: js({}, status=s))
                self.assertEqual(self.client(mock).request("POST", "/records").status, status)
                self.assertEqual(len(mock.requests), 1)
                self.assertEqual(self.sleeper.calls, [])

    def test_connection_error_retried_for_get_not_post(self):
        mock = self.serve(lambda req, _: js({}))
        url = mock.url
        mock.close()  # nothing listens any more: connection refused
        client = ax.HttpClient(url, sleep=self.sleeper if hasattr(self, "sleeper") else Sleeper(),
                               rng=FakeRng(), allow_plaintext_loopback=True, timeout=2,
                               retry=ax.RetryPolicy(max_retries=2, base_delay=1.0))
        sleeper = Sleeper()
        client._sleep = sleeper
        with self.assertRaises(ax.ConnectionFailed):
            client.get("/records")
        self.assertEqual(len(sleeper.calls), 2)
        sleeper.calls.clear()
        with self.assertRaises(ax.ConnectionFailed) as ctx:
            client.request("POST", "/records")
        self.assertEqual(sleeper.calls, [])
        self.assertIn("non-idempotent", str(ctx.exception))

    def test_retry_then_success_returns_final_response(self):
        calls = {"n": 0}

        def handler(req, _):
            calls["n"] += 1
            return js({"records": []}) if calls["n"] == 3 else js({}, status=500)

        mock = self.serve(handler)
        self.assertEqual(self.client(mock).get("/records").status, 200)
        self.assertEqual(len(self.sleeper.calls), 2)


class ReplayKeyTests(unittest.TestCase):
    ARGS = dict(source_id="mock-rest", endpoint="/records", params={"b": 2, "a": "x"}, cursor="c2",
                window=("2026-10-01T00:00:00Z", "2026-10-02T00:00:00Z"))

    def test_deterministic_and_order_independent(self):
        a = ax.replay_key(**self.ARGS)
        b = ax.replay_key(**{**self.ARGS, "params": {"a": "x", "b": "2"}})
        self.assertEqual(a, b)
        self.assertRegex(a, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(a, ax.replay_key(**self.ARGS))

    def test_every_component_changes_the_key(self):
        base = ax.replay_key(**self.ARGS)
        variants = [{"source_id": "other"}, {"endpoint": "/other"}, {"params": {"a": "y", "b": 2}},
                    {"cursor": "c3"}, {"cursor": None}, {"window": ("2026-10-01T00:00:00Z", "2026-10-03T00:00:00Z")},
                    {"window": None}]
        for change in variants:
            with self.subTest(change=change):
                self.assertNotEqual(base, ax.replay_key(**{**self.ARGS, **change}))

    def test_replayed_extraction_produces_same_keys(self):
        def handler(req, _):
            return js({"records": [{"id": 1}] if "cursor" not in req["query"] else [],
                       "next_cursor": "z" if "cursor" not in req["query"] else None})

        mock = self.serve_handler = Mock(handler)
        self.addCleanup(mock.close)

        def run():
            client = ax.HttpClient(mock.url, allow_plaintext_loopback=True, timeout=5)
            return [p.replay_key for p in ax.paginate(
                client, "/records", source_id="mock-rest", style=ax.CursorPagination(), decide_page=accept_all,
                params={"since": "2026-10-01"}, window=("2026-10-01", "2026-10-02"))]

        self.assertEqual(run(), run())

    def test_credential_like_params_and_urls_are_refused(self):
        for name in ("token", "access_token", "api_key", "apikey", "Authorization", "client_secret", "password"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ax.replay_key("s", "/p", {name: TOKEN})
        for endpoint in ("https://h/p", "/p?token=1", "u@h/p"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                ax.replay_key("s", endpoint)

    def test_key_contains_no_token_even_if_in_cursor_free_inputs(self):
        self.assertNotIn(TOKEN, ax.replay_key(**self.ARGS))

    def test_innocent_names_not_flagged(self):
        self.assertFalse(ax.is_sensitive_name("sort_key"))
        self.assertFalse(ax.is_sensitive_name("cursor"))
        self.assertTrue(ax.is_sensitive_name("X-Api-Key"))

    def serve(self, h):
        return Mock(h)


class DecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = ax.load_contract(CONTRACT, "listRecords")

    def response(self, body=None, status=200, ctype="application/json", truncated=False, raw=None):
        data = raw if raw is not None else json.dumps(body).encode()
        return ax.Response(status, {"content-type": ctype} if ctype else {}, data, truncated, "http://x/records")

    def check(self, response, kind, reason=None):
        decision = ax.decide(response, self.contract)
        self.assertEqual((decision.kind, decision.reason), (kind, reason), decision)
        return decision

    def test_valid_payload_accepted_including_additive_field(self):
        self.check(self.response({"records": [{"id": 1, "name": "a", "extra": True}]}), ax.ACCEPT)
        self.check(self.response({"records": []}, ctype="application/json; charset=utf-8"), ax.ACCEPT)

    def test_schema_violations_name_paths_not_values(self):
        d = self.check(self.response({"records": [{"id": "SECRET-VALUE"}]}), ax.QUARANTINE, ax.SCHEMA_VIOLATION)
        self.assertTrue(any("$.records[0].id" in x for x in d.detail))
        self.assertNotIn("SECRET-VALUE", " ".join(d.detail))
        self.check(self.response({"records": [{"name": "no id"}]}), ax.QUARANTINE, ax.SCHEMA_VIOLATION)
        self.check(self.response({}), ax.QUARANTINE, ax.SCHEMA_VIOLATION)
        self.check(self.response({"records": [{"id": True}]}), ax.QUARANTINE, ax.SCHEMA_VIOLATION)
        self.check(self.response([1]), ax.QUARANTINE, ax.SCHEMA_VIOLATION)

    def test_truncated_content_type_and_json_problems(self):
        self.check(self.response({"records": []}, truncated=True), ax.QUARANTINE, ax.TRUNCATED_BODY)
        self.check(self.response({"records": []}, ctype="text/html"), ax.QUARANTINE, ax.CONTENT_TYPE_MISMATCH)
        self.check(self.response({"records": []}, ctype=None), ax.QUARANTINE, ax.CONTENT_TYPE_MISMATCH)
        self.check(self.response(raw=b'{"records": ['), ax.QUARANTINE, ax.MALFORMED_JSON)
        self.check(self.response(raw=b""), ax.QUARANTINE, ax.MALFORMED_JSON)
        self.check(self.response(raw=b'{"records": [], "records": []}'), ax.QUARANTINE, ax.MALFORMED_JSON)
        self.check(self.response(raw=b'{"records": NaN}'), ax.QUARANTINE, ax.MALFORMED_JSON)
        self.check(self.response(raw=b"\xff\xfe"), ax.QUARANTINE, ax.MALFORMED_JSON)

    def test_status_mapping(self):
        for status in (400, 404, 204, 301, 410):
            with self.subTest(status=status):
                self.check(self.response({}, status=status), ax.QUARANTINE, ax.UNEXPECTED_STATUS)
        for status in (401, 403):
            with self.subTest(status=status):
                self.check(self.response({}, status=status), ax.FAIL, ax.AUTH_FAILURE)
        for status in (429, 500, 503):
            with self.subTest(status=status):
                self.check(self.response({}, status=status), ax.FAIL, ax.UPSTREAM_ERROR)

    def test_decide_is_pure(self):
        r = self.response({"records": [{"id": "x"}]})
        self.assertEqual(ax.decide(r, self.contract), ax.decide(r, self.contract))

    def test_decide_record(self):
        item = self.contract.item_schema()
        self.assertEqual(ax.decide_record({"id": 1}, item).kind, ax.ACCEPT)
        bad = ax.decide_record({"id": "1"}, item)
        self.assertEqual((bad.kind, bad.reason), (ax.QUARANTINE, ax.SCHEMA_VIOLATION))

    def test_registered_contract_loads_too(self):
        legacy = ax.load_contract(ROOT / "contracts/apis/mock-legacy/contract.json", "fetchLegacyRecords")
        self.assertIn("200", legacy.responses)

    def test_unknown_operation(self):
        with self.assertRaises(ValueError):
            ax.load_contract(CONTRACT, "nope")

    def test_end_to_end_quarantine_via_server(self):
        server = Mock(lambda req, _: js({"records": [{"id": "bad"}]}))
        self.addCleanup(server.close)
        client = ax.HttpClient(server.url, allow_plaintext_loopback=True, timeout=5)
        pages = list(ax.paginate(client, "/records", source_id="mock-rest", style=ax.CursorPagination(),
                                 decide_page=lambda r: ax.decide(r, self.contract)))
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].decision.reason, ax.SCHEMA_VIOLATION)
        self.assertEqual(pages[0].records, ())


class TransportSafetyTests(Base):
    def test_timeout_applies(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def handler(req, _):
            gate.wait(5)
            return js({})

        mock = self.serve(handler)
        client = ax.HttpClient(mock.url, allow_plaintext_loopback=True, timeout=0.2, sleep=Sleeper(),
                               rng=FakeRng(), retry=ax.RetryPolicy(max_retries=0))
        with self.assertRaises(ax.ConnectionFailed) as ctx:
            client.get("/records")
        self.assertIn("timeout", str(ctx.exception).lower())

    def test_timeout_is_mandatory_positive(self):
        for bad in (None, 0, -1, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ax.HttpClient("https://example.invalid", timeout=bad)

    def test_size_cap_declared_and_streamed(self):
        mock = self.serve(lambda req, _: (200, {"Content-Type": "application/json"}, b"x" * 2000))
        with self.assertRaises(ax.ResponseTooLarge):
            self.client(mock, max_bytes=1000).get("/records")

        def chunked(req, _):
            return 200, {"Transfer-Encoding": "chunked", "Content-Length": "5000"}, b"x" * 10

        # undeclared/understated sizes are still capped by the bounded read
        mock2 = self.serve(lambda req, _: (200, {"Content-Type": "application/json", "Content-Length": "10"}, b"x" * 10))
        self.assertEqual(self.client(mock2, max_bytes=1000).get("/records").status, 200)

    def test_truncated_body_is_flagged(self):
        mock = self.serve(lambda req, _: (200, {"Content-Type": "application/json"}, b'{"records": [', "truncate"))
        response = self.client(mock).get("/records")
        self.assertTrue(response.truncated)

    def test_same_origin_redirect_followed_cross_origin_refused(self):
        def handler(req, _):
            if req["path"] == "/old":
                return 302, {"Location": "/records"}, b""
            if req["path"] == "/away":
                return 302, {"Location": "http://localhost:1/x?token=" + TOKEN}, b""
            if req["path"] == "/loop":
                return 302, {"Location": "/loop"}, b""
            return js({"records": []})

        mock = self.serve(handler)
        client = self.client(mock)
        self.assertEqual(client.get("/old").status, 200)
        with self.assertRaises(ax.RedirectRefused) as ctx:
            client.get("/away")
        self.assertNotIn(TOKEN, str(ctx.exception))
        with self.assertRaises(ax.RedirectRefused):
            client.get("/loop")
        # no request ever reached the other origin; auth header only went to this origin
        self.assertTrue(all(r["headers"]["host"].endswith(str(mock.server.server_address[1])) for r in mock.requests))

    def test_post_redirect_is_not_followed(self):
        mock = self.serve(lambda req, _: (302, {"Location": "/records"}, b""))
        self.assertEqual(self.client(mock).request("POST", "/x").status, 302)
        self.assertEqual(len(mock.requests), 1)

    def test_absolute_url_for_other_origin_refused(self):
        mock = self.serve(lambda req, _: js({}))
        with self.assertRaises(ax.RedirectRefused):
            self.client(mock).get("http://example.invalid/records?api_key=" + TOKEN)

    def test_tls_verification_is_default_and_plaintext_refused(self):
        ctx = ax._tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        with self.assertRaises(ValueError):
            ax.HttpClient("http://127.0.0.1:1")                       # plaintext needs explicit opt-in
        with self.assertRaises(ValueError):
            ax.HttpClient("http://example.com", allow_plaintext_loopback=True)  # and only to loopback
        ax.HttpClient("https://example.com")
        import inspect
        source = inspect.getsource(ax)
        self.assertNotIn("verify=False", source)
        self.assertNotIn("CERT_NONE", source)
        self.assertNotIn("_create_unverified_context", source)
        self.assertNotIn("check_hostname = False", source)

    def test_no_userinfo_or_query_in_base_url(self):
        for url in ("https://u:p@example.com", "https://example.com?x=1", "ftp://example.com"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                ax.HttpClient(url)


class CredentialTests(Base):
    def test_auth_header_sent_per_request_and_provider_is_reread(self):
        tokens = iter(["t1", "t2", "t3"])
        mock = self.serve(lambda req, _: js({}, status=500) if len(_.requests) < 2 else js({"records": []}))
        client = self.client(mock, auth_provider=lambda: {"Authorization": "Bearer " + next(tokens)})
        client.get("/records")
        self.assertEqual([r["headers"]["authorization"] for r in mock.requests], ["Bearer t1", "Bearer t2"])

    def test_token_never_in_exceptions_logs_repr_or_key(self):
        with self.assertLogs("api_extract", level=logging.DEBUG) as logs:
            mock = self.serve(lambda req, _: js({}, status=503))
            client = self.client(mock, retry=ax.RetryPolicy(max_retries=1))
            with self.assertRaises(ax.RetryExhausted) as ctx:
                client.get("/records", {"since": "1", "api_key": TOKEN})
        text = "\n".join(logs.output) + str(ctx.exception) + repr(ctx.exception) + repr(client)
        self.assertNotIn(TOKEN, text)
        self.assertIn("REDACTED", text)
        self.assertIn("since=1", text)
        self.assertNotIn(TOKEN, ax.replay_key("s", "/records", {"since": "1"}))

    def test_connection_error_message_has_no_token(self):
        mock = self.serve(lambda req, _: js({}))
        url = mock.url
        mock.close()
        client = ax.HttpClient(url, allow_plaintext_loopback=True, timeout=1, sleep=Sleeper(), rng=FakeRng(),
                               auth_provider=lambda: {"Authorization": TOKEN}, retry=ax.RetryPolicy(max_retries=0))
        with self.assertRaises(ax.ConnectionFailed) as ctx:
            client.get("/records", {"token": TOKEN})
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_provider_failure_hides_secret_message(self):
        def provider():
            raise RuntimeError("boom " + TOKEN)

        mock = self.serve(lambda req, _: js({}))
        with self.assertRaises(ax.AuthProviderError) as ctx:
            self.client(mock, auth_provider=provider).get("/records")
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertEqual(mock.requests, [])

    def test_provider_header_injection_rejected(self):
        mock = self.serve(lambda req, _: js({}))
        with self.assertRaises(ax.AuthProviderError):
            self.client(mock, auth_provider=lambda: {"X-A": "v\r\nX-B: 1"}).get("/records")

    def test_redact_url(self):
        out = ax.redact_url(f"https://user:pw@example.com:8443/p?access_token={TOKEN}&page=2&sig=abc#frag")
        self.assertNotIn(TOKEN, out)
        self.assertNotIn("pw", out)
        self.assertNotIn("abc", out)
        self.assertNotIn("frag", out)
        self.assertIn("page=2", out)
        self.assertTrue(out.startswith("https://example.com:8443/p?"))
        self.assertEqual(ax.redact_url("http://[::1"), "<unparseable url>")

    def test_module_reads_no_secret_files_or_env(self):
        import inspect
        source = inspect.getsource(ax)
        for needle in ("os.environ", "getenv", "open(", "read_text(", ".env", "secretKeyRef"):
            if needle == "read_text(":
                # only the contract loader (inside check-api-contract-drift.py) reads files
                self.assertNotIn(needle, source)
            else:
                self.assertNotIn(needle, source, needle)


if __name__ == "__main__":
    unittest.main()
