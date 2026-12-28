#!/usr/bin/env python3
"""Offline tests for scripts/api_extract.py (Issue #77 slice).

Everything runs against an in-process http.server on 127.0.0.1 (ephemeral port).
sleep and RNG are injected fakes: no test sleeps and no test depends on real jitter.
"""

import json
import logging
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock as umock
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
                chunked = headers.get("Transfer-Encoding") == "chunked"
                if not chunked:
                    declared = len(body) + (50 if "truncate" in result[3:] else 0)
                    headers.setdefault("Content-Length", str(declared))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                if chunked:  # no Content-Length: oversize can only be caught while streaming
                    for i in range(0, len(body), 100):
                        piece = body[i:i + 100]
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                    self.wfile.write(b"0\r\n\r\n")
                else:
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
        # an empty page that still offers a cursor is a named anomaly, not a silent end
        self.assertEqual((got[0].decision.kind, got[0].decision.reason), (ax.QUARANTINE, ax.EMPTY_PAGE_WITH_CURSOR))

    def test_plain_empty_page_without_cursor_ends_normally(self):
        mock = self.serve(lambda req, _: js({"records": [], "next_cursor": None}))
        got = list(ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                               decide_page=accept_all))
        self.assertEqual([p.decision.kind for p in got], [ax.ACCEPT])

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
        b = ax.replay_key(**{**self.ARGS, "params": {"b": 2, "a": "x"}})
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


class DriftReportTests(Base):
    """Observed-payload drift (Issue #78): undeclared field names, against the mock API."""

    SCHEMA = {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "integer"},
        "owner": {"type": "object", "properties": {"name": {"type": "string"}}},
        "tags": {"type": "array", "items": {"type": "object", "properties": {"k": {"type": "string"}}}},
        "labels": {"type": "object"}}}

    def contract(self, item=None):
        doc = {"beluga-contract": "json-schema/v1", "info": {"title": "drift", "version": "1.0.0"},
               "operations": {"listRecords": {"responses": {"200": {"description": "d", "schema": {
                   "type": "object", "required": ["records"],
                   "properties": {"records": {"type": "array", "items": item or self.SCHEMA}}}}}}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contract.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            return ax.load_contract(path, "listRecords")

    def run_drift(self, *pages, contract=None):
        contract = contract or self.contract()

        def handler(req, _):
            i = int(req["query"].get("cursor", "0"))
            return js({"records": pages[i], "next_cursor": str(i + 1) if i + 1 < len(pages) else None})

        client = self.client(self.serve(handler))
        report = ax.DriftReport(contract)
        decisions = []
        for page in ax.paginate(client, "/records", source_id="mock-rest", style=ax.CursorPagination(),
                                decide_page=lambda r: ax.decide(r, contract)):
            report.add(page)
            decisions.append(page.decision.kind)
        return report.summary(), decisions

    def test_cut_name_of_a_declared_parent_marks_the_summary_truncated(self):
        name = "p" * 100
        item = {"type": "object", "properties": {name: {"type": "object", "properties": {"a": {"type": "string"}}}}}
        report = ax.DriftReport(self.contract(item))
        found = set()
        report._walk({name: {"b": 1}}, report._schema, "$record", found)
        for path in found:
            report._count(path)
        summary = report.summary()
        self.assertEqual(summary.undeclared, (("$record." + "p" * 64 + "....b", 1),))
        self.assertTrue(summary.truncated)

    def test_no_drift(self):
        summary, decisions = self.run_drift([{"id": 1, "owner": {"name": "a"}, "tags": [{"k": "x"}]}])
        self.assertEqual(summary, ax.DriftSummary("listRecords", 1, 0, (), False))
        self.assertEqual(decisions, [ax.ACCEPT])

    def test_one_field_counted_per_record_across_pages_and_not_rejected(self):
        summary, decisions = self.run_drift([{"id": 1, "email": "SECRET-VALUE"}, {"id": 2}],
                                            [{"id": 3, "email": "SECRET-VALUE"}])
        self.assertEqual(summary.undeclared, (("$record.email", 2),))
        self.assertEqual((summary.records_inspected, summary.truncated), (3, False))
        self.assertEqual(decisions, [ax.ACCEPT, ax.ACCEPT])
        self.assertNotIn("SECRET-VALUE", repr(summary))

    def test_nested_and_free_form_objects(self):
        summary, _ = self.run_drift([{"id": 1, "owner": {"name": "a", "phone": "1", "extra": {"deep": 1}},
                                      "labels": {"person@example.com": 1}}])
        self.assertEqual(summary.undeclared, (("$record.owner.extra", 1), ("$record.owner.phone", 1)))

    def test_inside_arrays_counts_records_not_elements(self):
        summary, _ = self.run_drift([{"id": 1, "tags": [{"k": "a", "w": 1}, {"w": 2}]}, {"id": 2, "tags": [{"w": 3}]}])
        self.assertEqual(summary.undeclared, (("$record.tags[].w", 2),))

    def test_schema_violating_page_is_still_inspected(self):
        summary, decisions = self.run_drift([{"identifier": 1}])
        self.assertEqual(decisions, [ax.QUARANTINE])
        self.assertEqual(summary.undeclared, (("$record.identifier", 1),))

    def test_untrustworthy_page_is_counted_not_inspected(self):
        report = ax.DriftReport(self.contract())
        client = self.client(self.serve(lambda req, _: js({}, status=404)))
        for page in ax.paginate(client, "/records", source_id="s", style=ax.CursorPagination(),
                                decide_page=lambda r: ax.decide(r, self.contract())):
            report.add(page)
        self.assertEqual((report.summary().pages_not_inspected, report.summary().records_inspected), (1, 0))

    def test_many_fields_are_bounded_order_independent_and_flagged(self):
        names = [f"f{i:03d}" for i in range(ax.MAX_DRIFT_PATHS + 25)]
        records = [{"id": 1, **{n: 0 for n in reversed(names)}}, {"id": 2, **{n: 0 for n in names}}]
        summary, _ = self.run_drift(records)
        flipped, _ = self.run_drift(records[::-1])
        self.assertEqual(summary, flipped)
        self.assertTrue(summary.truncated)
        self.assertEqual(summary.undeclared, tuple((f"$record.{n}", 2) for n in names[:ax.MAX_DRIFT_PATHS]))
        exact, _ = self.run_drift([{"id": 1, **{n: 0 for n in names[:ax.MAX_DRIFT_PATHS]}}])
        self.assertFalse(exact.truncated)

    def test_hostile_names_are_escaped_and_cut(self):
        hostile = ["a\nERROR forged", "\x1b[2J", "a.b", "x\u202ey", "\ud800", "이름"]
        summary, _ = self.run_drift([{"id": 1, **{n: 0 for n in hostile}}])
        paths = [p for p, _count in summary.undeclared]
        self.assertEqual(sorted(paths), sorted([
            "$record.a\\u000aERROR forged", "$record.\\u001b\\u005b2J", "$record.a\\u002eb",
            "$record.x\\u202ey", "$record.\\ud800", "$record.이름"]))
        self.assertTrue(all(p.isprintable() for p in paths))
        self.assertFalse(summary.truncated)
        long, _ = self.run_drift([{"id": 1, "n" * 10_000: 0}])
        self.assertEqual(long.undeclared, (("$record." + "n" * ax.MAX_DRIFT_NAME + "...", 1),))
        self.assertTrue(long.truncated)

    def test_additional_properties_false_is_still_refused_at_load(self):
        with self.assertRaisesRegex(ValueError, "additionalProperties"):
            self.contract({**self.SCHEMA, "additionalProperties": False})
        summary, _ = self.run_drift([{"id": 1, "extra": 0}])   # same contract without it
        self.assertEqual(summary.undeclared, (("$record.extra", 1),))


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

    def test_size_cap_declared_content_length(self):
        mock = self.serve(lambda req, _: (200, {"Content-Type": "application/json"}, b"x" * 2000))
        with self.assertRaises(ax.ResponseTooLarge):
            self.client(mock, max_bytes=1000).get("/records")

    def test_size_cap_streamed_chunked_without_content_length(self):
        mock = self.serve(lambda req, _: (200, {"Content-Type": "application/json",
                                                 "Transfer-Encoding": "chunked"}, b"x" * 5000))
        client = self.client(mock, max_bytes=1000)
        with self.assertRaises(ax.ResponseTooLarge) as ctx:
            client.get("/records")
        self.assertNotIn("declared", str(ctx.exception))  # caught by the streaming read, not the header
        self.assertEqual(self.client(mock, max_bytes=10000).get("/records").body, b"x" * 5000)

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

    def test_extraction_opens_no_files(self):
        """Behavioural: a full paginated run with a retry never calls open()."""
        mock = self.serve(lambda req, _: js({"records": [{"id": 1}]}) if req["query"].get("cursor") else
                          js({"records": [{"id": 1}], "next_cursor": "z"}))
        client = self.client(mock)
        with umock.patch("builtins.open", side_effect=AssertionError("file access")):
            pages = list(ax.paginate(client, "/records", source_id="s", style=ax.CursorPagination(),
                                     decide_page=accept_all))
        self.assertEqual(len(pages), 2)

    def test_static_smoke_no_env_access_in_source(self):
        """Static smoke check only (grep-like); the behavioural proof is test_extraction_opens_no_files."""
        import inspect
        source = inspect.getsource(ax)
        for needle in ("os.environ", "getenv", "secretKeyRef"):
            self.assertNotIn(needle, source, needle)

    def test_auth_provider_error_has_no_context(self):
        def provider():
            raise KeyError(TOKEN)

        mock = self.serve(lambda req, _: js({}))
        with self.assertRaises(ax.AuthProviderError) as ctx:
            self.client(mock, auth_provider=provider).get("/records")
        self.assertIsNone(ctx.exception.__context__)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertNotIn(TOKEN, repr(ctx.exception))

    def test_sensitive_names_and_bare_tokens(self):
        for name in ("pass", "passwd", "session", "sessionid", "sid", "otp", "ak", "sig", "X-Amz-Signature",
                     "access_token", "refresh-token", "idToken", "client_secret", "Authorization"):
            self.assertTrue(ax.is_sensitive_name(name), name)
        for name in ("cursor", "page", "limit", "sort_key", "since", "offset"):
            self.assertFalse(ax.is_sensitive_name(name), name)
        out = ax.redact_url("https://h/p?eyJSECRETJWT&pass=S1&session=S2&sid=S3&otp=S4&ak=S5&page=2")
        for secret in ("SECRETJWT", "S1", "S2", "S3", "S4", "S5"):
            self.assertNotIn(secret, out)
        self.assertIn("page=2", out)
        # documented limitation: path-embedded secrets are NOT redacted
        self.assertIn("SECRETPATH", ax.redact_url("https://h/bot123:SECRETPATH/x"))


class HardeningTests(Base):
    """Regression tests for the independent security review (PR #684)."""

    @staticmethod
    def raw_server(fn):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)

        def run():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=fn, args=(conn,), daemon=True).start()

        threading.Thread(target=run, daemon=True).start()
        return srv, srv.getsockname()[1]

    def test_loopback_must_be_a_parsed_loopback_literal_or_localhost(self):
        for host in ("127.0.0.1.evil.com", "127.evil.com", "localhost.evil.com", "evil-localhost", "0.0.0.0", "[::ffff:127.0.0.1]",
                     "10.0.0.1", "127.0.0.1.nip.io", "example.com"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                ax.HttpClient(f"http://{host}", allow_plaintext_loopback=True)
        for host in ("localhost", "LOCALHOST", "127.0.0.1", "127.1.2.3", "[::1]"):
            with self.subTest(host=host):
                ax.HttpClient(f"http://{host}", allow_plaintext_loopback=True)

    def test_slow_drip_body_is_cut_by_the_request_deadline(self):
        def drip(conn):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 60\r\n\r\n")
            try:
                for _ in range(60):
                    conn.sendall(b" ")
                    time.sleep(0.2)
            except OSError:
                pass

        srv, port = self.raw_server(drip)
        self.addCleanup(srv.close)
        # only `timeout` is given: request_deadline defaults to 3 * timeout, so the drip is cut
        client = ax.HttpClient(f"http://127.0.0.1:{port}", allow_plaintext_loopback=True, timeout=0.4,
                               retry=ax.RetryPolicy(max_retries=0))
        started = time.monotonic()
        with self.assertRaises(ax.ConnectionFailed) as ctx:
            client.get("/x")
        self.assertLess(time.monotonic() - started, 4.0)  # unbounded (~12s) before the fix
        self.assertIn("deadline", str(ctx.exception))

    def test_total_deadline_bounds_retries_and_sleeps(self):
        now = {"t": 0.0}

        def sleep(seconds):
            now["t"] += seconds

        mock = self.serve(lambda req, _: js({}, status=429, headers={"Retry-After": "7"}))
        client = ax.HttpClient(mock.url, allow_plaintext_loopback=True, timeout=5, sleep=sleep, rng=FakeRng(),
                               clock=lambda: 0.0, monotonic=lambda: now["t"], total_deadline=10.0)
        with self.assertRaises(ax.DeadlineExceeded):
            client.get("/records")
        self.assertEqual(now["t"], 7.0)           # the second 7s sleep would cross 10s, so it never ran
        self.assertEqual(len(mock.requests), 2)

    def test_deadline_parameters_validated(self):
        for kw in ({"request_deadline": 0}, {"total_deadline": -1}, {"max_redirects": -1},
                   {"max_redirects": True}, {"request_deadline": True}, {"timeout": None}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                ax.HttpClient("https://example.com", **kw)

    def test_deep_nesting_and_nonfinite_numbers_are_malformed_json(self):
        deep = b"[" * 100000 + b"]" * 100000
        for body in (deep, b'{"a":' * 5000 + b"1" + b"}" * 5000, b'{"records": NaN}', b'{"records": Infinity}',
                     b'{"records": [1e999]}', b'{"records": [-1e999]}', b"1e999", b"9" * 500):
            with self.subTest(body=body[:20]):
                with self.assertRaises(ValueError):
                    ax.parse_json(body)
                response = ax.Response(200, {"content-type": "application/json"}, body, False, "")
                contract = ax.load_contract(CONTRACT, "listRecords")
                decision = ax.decide(response, contract)
                self.assertEqual((decision.kind, decision.reason), (ax.QUARANTINE, ax.MALFORMED_JSON))
        self.assertEqual(ax.parse_json(b'{"a": "[[[[" }'), {"a": "[[[["})  # brackets inside strings do not count

    def test_deep_nesting_quarantines_in_paginate(self):
        mock = self.serve(lambda req, _: (200, {"Content-Type": "application/json"}, b"[" * 50000 + b"]" * 50000))
        contract = ax.load_contract(CONTRACT, "listRecords")
        pages = list(ax.paginate(self.client(mock), "/records", source_id="s", style=ax.CursorPagination(),
                                 decide_page=lambda r: ax.decide(r, contract)))
        self.assertEqual(pages[0].decision.reason, ax.MALFORMED_JSON)

    def test_link_mode_keys_do_not_collide_and_hold_no_host(self):
        def handler(req, _):
            nxt = {None: "2", "2": "3", "3": None}[req["query"].get("page_token")]
            return js({"records": [{"id": 1}]}, headers={"Link": f'</r?page_token={nxt}>; rel="next"'} if nxt else {})

        mock = self.serve(handler)
        pages = list(ax.paginate(self.client(mock), "/r", source_id="s", style=ax.CursorPagination(mode="link"),
                                 decide_page=accept_all))
        self.assertEqual(len(pages), 3)
        self.assertEqual(len({p.replay_key for p in pages}), 3)  # 2 before the fix (redaction merged them)
        for page in pages[1:]:
            self.assertRegex(page.position, r"^link:\d+:[0-9a-f]{64}$")
            self.assertNotIn("127.0.0.1", page.position + repr(page))
        # same walk, same keys (deterministic across hosts/ports: the server port is not in the key)
        mock2 = self.serve(handler)
        again = list(ax.paginate(self.client(mock2), "/r", source_id="s", style=ax.CursorPagination(mode="link"),
                                 decide_page=accept_all))
        self.assertEqual([p.replay_key for p in pages], [p.replay_key for p in again])

    def test_page_and_response_repr_do_not_leak_link_or_headers(self):
        def handler(req, _):
            if req["query"].get("page_token"):
                return js({"records": [{"id": 2}]})
            return js({"records": [{"id": 1}]}, headers={"Link": f'</r?page_token={TOKEN}>; rel="next"'})

        mock = self.serve(handler)
        pages = list(ax.paginate(self.client(mock), "/r", source_id="s", style=ax.CursorPagination(mode="link"),
                                 decide_page=accept_all))
        for page in pages:
            text = repr(page) + repr(page.response) + str(page)
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("link", page.response.__repr__().lower().replace("link:", ""))
        self.assertNotIn(TOKEN, " ".join(p.position or "" for p in pages))

    def test_paginate_validates_eagerly_before_any_request(self):
        mock = self.serve(lambda req, _: js({"records": []}))
        client = self.client(mock)
        bad = [dict(max_pages=0), dict(max_pages=True), dict(params={"api_key": "K"}), dict(params={"sid": "1"}),
               dict(params={"x": object()}), dict(style=object()), dict(window=("a",))]
        for kw in bad:
            args = dict(source_id="s", style=ax.CursorPagination(), decide_page=accept_all)
            args.update(kw)
            with self.subTest(kw=list(kw)), self.assertRaises(ValueError):
                ax.paginate(client, "/r", **args)   # raises at call time, no next() needed
        self.assertEqual(mock.requests, [])

    def test_records_field_missing_or_wrong_type_is_named(self):
        for body in ({"data": [{"id": 1}], "next_cursor": "x"}, {"records": None}, {"records": {"id": 1}}, [1]):
            with self.subTest(body=body):
                mock = self.serve(lambda req, _, b=body: js(b))
                pages = list(ax.paginate(self.client(mock), "/r", source_id="s", style=ax.CursorPagination(),
                                         decide_page=accept_all))
                self.assertEqual(len(pages), 1)
                self.assertEqual((pages[0].decision.kind, pages[0].decision.reason),
                                 (ax.QUARANTINE, ax.RECORDS_FIELD_INVALID))

    def test_tls_failures_are_not_retried(self):
        def garbage(conn):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            conn.close()

        srv, port = self.raw_server(garbage)
        self.addCleanup(srv.close)
        sleeper = Sleeper()
        client = ax.HttpClient(f"https://127.0.0.1:{port}", timeout=2, sleep=sleeper, rng=FakeRng())
        with self.assertRaises(ax.TlsFailure):
            client.get("/x")
        self.assertEqual(sleeper.calls, [])

    def test_certificate_verification_error_is_not_retried(self):
        sleeper = Sleeper()
        client = ax.HttpClient("https://example.invalid", sleep=sleeper, rng=FakeRng())
        failure = ssl.SSLCertVerificationError("certificate verify failed: " + TOKEN)
        with umock.patch.object(ax.http.client.HTTPSConnection, "connect", side_effect=failure):
            with self.assertRaises(ax.TlsFailure) as ctx:
                client.get("/x")
        self.assertEqual(sleeper.calls, [])
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIn("SSLCertVerificationError", str(ctx.exception))

    def test_replay_key_does_not_collide_across_types(self):
        pairs = [(1, "1"), (None, "None"), (True, "True"), (True, 1), (1.0, "1.0"), (None, ""), ([1], ["1"])]
        for a, b in pairs:
            with self.subTest(a=a, b=b):
                self.assertNotEqual(ax.replay_key("s", "/p", {"a": a}), ax.replay_key("s", "/p", {"a": b}))
        self.assertEqual(ax.replay_key("s", "/p", {"a": 1}), ax.replay_key("s", "/p", {"a": 1}))
        with self.assertRaises(ValueError):
            ax.replay_key("s", "/p", {"a": object()})

    def test_truncated_auth_and_upstream_errors_fail_not_quarantine(self):
        contract = ax.load_contract(CONTRACT, "listRecords")
        for status, reason in ((401, ax.AUTH_FAILURE), (403, ax.AUTH_FAILURE), (503, ax.UPSTREAM_ERROR),
                               (429, ax.UPSTREAM_ERROR)):
            with self.subTest(status=status):
                decision = ax.decide(ax.Response(status, {}, b"", True, ""), contract)
                self.assertEqual((decision.kind, decision.reason), (ax.FAIL, reason))
        self.assertEqual(ax.decide(ax.Response(200, {"content-type": "application/json"}, b"{", True, ""),
                                   contract).reason, ax.TRUNCATED_BODY)


if __name__ == "__main__":
    unittest.main()
