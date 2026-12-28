#!/usr/bin/env python3
"""Offline reference extractor library for external HTTP APIs (Issue #77 slice).

Stdlib only. Location follows the repo convention for importable pipeline helpers
that are not CI gates: a flat module under scripts/ (like scripts/intake_reconcile.py),
imported by tests via sys.path. docs/source-onboarding-and-intake.md section 4.3.4
lists what exists and what does not. This is a library: it has no CLI, reads no
secrets, no clock-driven side effects (sleep, RNG and clock are injected), and
contacts only the single origin it is constructed with.

Contents
  redact_url / is_sensitive_name   credential redaction helpers
  HttpClient                       timeouts, size cap, TLS verification, same-origin
                                   redirects, bounded retry with injected sleep/RNG
  paginate                         cursor (body field or Link header) and offset/limit
  replay_key                       deterministic idempotent replay key (see its docstring)
  load_contract / decide           pure accept / quarantine / fail decision
  DriftReport                      undeclared field names seen in the records of one run
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import logging
import random
import re
import ipaddress
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
DRIFT_SCRIPT = ROOT / "scripts/ci/check-api-contract-drift.py"
LOG = logging.getLogger("api_extract")

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE", "TRACE"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
REDACTED = "REDACTED"
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
KEY_VERSION = 2
MAX_JSON_DEPTH = 64
MAX_INT_DIGITS = 100


# ---------------------------------------------------------------- errors -------

class ExtractError(Exception):
    """Base class. Messages never contain headers, tokens or unredacted query values."""


class ConnectionFailed(ExtractError):
    pass


class TlsFailure(ExtractError):
    """TLS/certificate failure (ssl.SSLError incl. SSLCertVerificationError). Never retried."""


class DeadlineExceeded(ExtractError):
    """The overall deadline of one request() call (retries, sleeps, redirects) ran out."""


class RetryExhausted(ExtractError):
    pass


class ResponseTooLarge(ExtractError):
    pass


class RedirectRefused(ExtractError):
    pass


class AuthProviderError(ExtractError):
    pass


class PaginationError(ExtractError):
    pass


class PaginationLoop(PaginationError):
    pass


class PaginationLimit(PaginationError):
    pass


# ------------------------------------------------------------ redaction --------

_SENSITIVE_PARTS = ("token", "secret", "password", "passwd", "passphrase", "apikey", "accesskey",
                    "auth", "credential", "signature", "session", "bearer", "privatekey", "clientsecret")
_SENSITIVE_EXACT = {"key", "sig", "code", "pwd", "pass", "jwt", "sas", "sid", "otp", "ak", "sk",
                    "tok", "pat", "cred", "creds", "sign", "hmac", "psk"}


def is_sensitive_name(name: str) -> bool:
    """True for header/query/param names that plausibly carry a credential (heuristic:
    a name list, not a guarantee; see docs/source-onboarding-and-intake.md 4.3.4)."""
    flat = re.sub(r"[-_.\s]", "", str(name)).lower()
    return flat in _SENSITIVE_EXACT or any(part in flat for part in _SENSITIVE_PARTS)


def redact_url(url: str) -> str:
    """Return `url` with userinfo removed, no fragment, and query values redacted.

    Values of credential-like names become REDACTED; a bare query item without `=`
    (e.g. `?eyJhbGci...`) is replaced entirely. Query parameter names are kept so the
    request stays diagnosable. NOT covered: secrets embedded in the URL path
    (e.g. `/bot<id>:<secret>/...`) and credentials under names the heuristic does not
    know. Safe for logs and exception messages only within those limits.
    """
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = host + (f":{parts.port}" if parts.port else "")
        items = []
        for item in parts.query.split("&") if parts.query else []:
            name, eq, value = item.partition("=")
            if not eq:
                items.append(REDACTED)
            else:
                items.append(f"{name}={REDACTED if is_sensitive_name(name) else value}")
        return urlunsplit((parts.scheme, netloc, parts.path, "&".join(items), ""))
    except ValueError:
        return "<unparseable url>"


# ----------------------------------------------------------- retry policy ------

@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries. max_retries=5 matches docs/source-onboarding-and-intake.md 4.3.2."""
    max_retries: int = 5
    base_delay: float = 0.5
    max_delay: float = 30.0
    max_retry_after: float = 120.0

    def __post_init__(self):
        if self.max_retries < 0 or self.base_delay < 0 or self.max_delay < 0 or self.max_retry_after < 0:
            raise ValueError("retry policy values must be non-negative")


def retryable_status(status: int) -> bool:
    return status == 429 or 500 <= status <= 599


def parse_retry_after(value: Optional[str], now: float) -> Optional[float]:
    """Seconds from a Retry-After header (delta-seconds or HTTP-date); None if absent/invalid."""
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - now)


# ---------------------------------------------------------------- client -------

@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str] = field(repr=False)   # lower-cased names; may hold Link URLs
    body: bytes = field(repr=False)
    truncated: bool = False      # body ended before Content-Length / the last chunk
    url: str = ""                # redacted


def _tls_context() -> ssl.SSLContext:
    """Default verifying context (CERT_REQUIRED, hostname checked). There is no way to
    disable verification through this module's API."""
    return ssl.create_default_context()


def _is_loopback(host: str) -> bool:
    """Exact name `localhost` or a parsed loopback IP literal. Nothing else: no prefix
    matching, so `127.0.0.1.evil.com` and `127.evil.com` are not loopback."""
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    # IPv4-mapped IPv6 (::ffff:127.0.0.1) is refused: Python versions disagree on it.
    return address.is_loopback and getattr(address, "ipv4_mapped", None) is None


class HttpClient:
    """Single-origin HTTP client with bounded, deterministic resilience.

    Time limits (all documented in docs/source-onboarding-and-intake.md 4.3.4):
      timeout           per socket operation (connect, each recv), seconds.
      request_deadline  default 3 * timeout. Wall-clock cap for ONE HTTP attempt: connect + headers + whole
                        body. A watchdog shuts the socket at the deadline, so a server
                        that drips bytes cannot outlive it (timeout alone would not).
      total_deadline    default 10 * request_deadline. Cap for ONE request() call: all attempts, all backoff
                        sleeps and all redirect hops. A planned sleep that would cross it
                        raises DeadlineExceeded instead of sleeping.
    Worst case is therefore about total_deadline (+ one socket timeout of slack), not
    max_retries * max_retry_after.
    sleep / rng / clock / monotonic are injected (defaults: time.sleep, random.Random(),
    time.time, time.monotonic): `clock` only interprets Retry-After HTTP-dates, `monotonic`
    measures deadlines. Tests pass fakes so nothing sleeps and jitter is reproducible.
    auth_provider() -> {header: value} is called for every request attempt (so rotated
    credentials are picked up) and its result is never stored, logged or put in an error.
    Protection scope: headers from auth_provider are never logged; request(params=...)
    can still send ANY query parameter, including credentials, and only redact_url()
    (log/exception text) and replay_key() (refuses credential-like names) guard them.
    """

    def __init__(self, base_url: str, *, timeout: float = 10.0,
                 max_bytes: int = DEFAULT_MAX_BYTES,
                 auth_provider: Optional[Callable[[], Mapping[str, str]]] = None,
                 retry: Optional[RetryPolicy] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 rng: Optional[Any] = None,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 request_deadline: Optional[float] = None,
                 total_deadline: Optional[float] = None,
                 max_redirects: int = 3,
                 allow_plaintext_loopback: bool = False,
                 user_agent: str = "beluga-api-extract/1"):
        parts = urlsplit(base_url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not contain userinfo, query or fragment")
        if parts.scheme == "http" and not (allow_plaintext_loopback and _is_loopback(parts.hostname)):
            raise ValueError("plaintext http is refused (https required; http only to "
                             "localhost or a loopback IP literal with allow_plaintext_loopback=True)")
        if request_deadline is None:
            request_deadline = 3 * timeout if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else None
        if total_deadline is None and isinstance(request_deadline, (int, float)):
            total_deadline = 10 * request_deadline
        for name, value in (("timeout", timeout), ("request_deadline", request_deadline),
                            ("total_deadline", total_deadline)):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not value > 0:
                raise ValueError(f"{name} must be a positive number of seconds")
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        if not isinstance(max_redirects, int) or isinstance(max_redirects, bool) or max_redirects < 0:
            raise ValueError("max_redirects must be a non-negative integer")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or (443 if parts.scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._timeout = float(timeout)
        self._request_deadline = float(request_deadline)
        self._total_deadline = float(total_deadline)
        self._max_bytes = max_bytes
        self._auth = auth_provider
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock
        self._mono = monotonic
        self._max_redirects = max_redirects
        self._user_agent = user_agent

    def __repr__(self) -> str:
        return f"HttpClient({self._scheme}://{self._host}:{self._port}{self._prefix})"

    # -- URL handling

    def _origin(self) -> Tuple[str, str, int]:
        return (self._scheme, self._host, self._port)

    def _resolve(self, target: str, params: Optional[Mapping[str, Any]]) -> str:
        """Turn a path (relative to base_url) or an absolute same-origin URL into a URL."""
        if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
            parts = urlsplit(target)
            origin = (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
            if origin != self._origin() or parts.username or parts.password:
                raise RedirectRefused(f"refusing URL outside the configured origin: {redact_url(target)}")
            url = urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, parts.query, ""))
        else:
            path = target if target.startswith("/") else "/" + target
            netloc = self._host if ":" not in self._host else f"[{self._host}]"
            default = 443 if self._scheme == "https" else 80
            if self._port != default:
                netloc += f":{self._port}"
            url = f"{self._scheme}://{netloc}{self._prefix}{path}"
        if params:
            query = urlencode([(k, str(v)) for k, v in params.items()], doseq=False)
            url += ("&" if "?" in url else "?") + query
        return url

    # -- one HTTP exchange

    def _headers(self) -> Dict[str, str]:
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        if self._auth is not None:
            failure = None
            try:
                extra = dict(self._auth())
            except Exception as exc:  # message may hold a secret: keep the type name only
                failure = type(exc).__name__
            if failure is not None:  # raised outside the except block: no __context__ link
                raise AuthProviderError(f"auth provider failed ({failure})")
            for name, value in extra.items():
                if (not isinstance(name, str) or not isinstance(value, str)
                        or re.search(r"[\r\n]", name + value)):
                    raise AuthProviderError("auth provider returned an invalid header")
                headers[name] = value
        return headers

    def _once(self, method: str, url: str, budget: float) -> Response:
        """One attempt, at most `budget` seconds of wall clock (see class docstring)."""
        started = self._mono()
        parts = urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        headers = self._headers()
        per_op = min(self._timeout, budget)
        if self._scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self._host, self._port, timeout=per_op, context=_tls_context())
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=per_op)
        fired = threading.Event()
        timer: Optional[threading.Timer] = None
        shown = redact_url(url)
        try:
            conn.connect()  # DNS, TCP and the TLS handshake (certificate/hostname verification)
            sock = conn.sock

            def abort() -> None:
                fired.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            remaining = max(0.001, budget - (self._mono() - started))
            timer = threading.Timer(remaining, abort)
            timer.daemon = True
            timer.start()
            conn.request(method, target or "/", headers=headers)
            raw = conn.getresponse()
            declared = raw.getheader("Content-Length")
            length = int(declared) if declared and re.fullmatch(r"[0-9]{1,15}", declared) else None
            if length is not None and length > self._max_bytes and method != "HEAD":
                raise ResponseTooLarge(f"declared body of {length} bytes exceeds cap {self._max_bytes}: {shown}")
            truncated = False
            try:
                body = b"" if method == "HEAD" else raw.read(self._max_bytes + 1)
            except http.client.IncompleteRead as exc:
                body, truncated = exc.partial, True
            if fired.is_set() or self._mono() - started > budget:
                raise ConnectionFailed(f"{method} {shown} exceeded the {budget:.1f}s attempt deadline")
            if len(body) > self._max_bytes:
                raise ResponseTooLarge(f"body exceeds cap {self._max_bytes}: {shown}")
            if length is not None and method != "HEAD" and len(body) < length:
                truncated = True
            return Response(raw.status, {k.lower(): v for k, v in raw.getheaders()}, body, truncated, shown)
        except ExtractError:
            raise
        except ssl.SSLError as exc:
            # Certificate, hostname or protocol failure: fail closed, never retried.
            raise TlsFailure(f"{method} {shown} TLS failure ({type(exc).__name__})") from None
        except (OSError, http.client.HTTPException) as exc:
            # Only the exception class is reported: it never carries request headers.
            reason = "attempt deadline" if fired.is_set() else type(exc).__name__
            raise ConnectionFailed(f"{method} {shown} failed ({reason})") from None
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    # -- retry

    def _backoff(self, attempt: int, retry_after: Optional[float]) -> float:
        cap = min(self._retry.max_delay, self._retry.base_delay * (2 ** attempt))
        delay = self._rng.random() * cap  # full jitter
        if retry_after is not None:
            delay = max(delay, retry_after)
        return delay

    def _left(self, deadline_at: float, shown: str) -> float:
        left = deadline_at - self._mono()
        if left <= 0:
            raise DeadlineExceeded(f"total deadline {self._total_deadline:.0f}s exceeded: {shown}")
        return left

    def _pause(self, delay: float, deadline_at: float, shown: str) -> None:
        if delay >= self._left(deadline_at, shown):
            raise DeadlineExceeded(
                f"total deadline {self._total_deadline:.0f}s would be exceeded by a {delay:.1f}s backoff: {shown}")
        self._sleep(delay)

    def _send(self, method: str, url: str, deadline_at: float) -> Response:
        idempotent = method in IDEMPOTENT_METHODS
        policy = self._retry
        shown = redact_url(url)
        for attempt in range(policy.max_retries + 1):
            last = attempt == policy.max_retries
            budget = min(self._request_deadline, self._left(deadline_at, shown))
            try:
                response = self._once(method, url, budget)
            except ConnectionFailed as exc:
                if not idempotent or last:
                    raise ConnectionFailed(
                        f"{exc} (attempt {attempt + 1}, "
                        f"{'not retried: non-idempotent method' if not idempotent else 'retries exhausted'})"
                    ) from None
                LOG.info("retrying %s %s after connection failure (attempt %d)", method, shown, attempt + 1)
                self._pause(self._backoff(attempt, None), deadline_at, shown)
                continue
            if idempotent and retryable_status(response.status):
                retry_after = parse_retry_after(response.headers.get("retry-after"), self._clock())
                if retry_after is not None and retry_after > policy.max_retry_after:
                    raise RetryExhausted(
                        f"{method} {shown}: Retry-After {retry_after:.0f}s exceeds cap "
                        f"{policy.max_retry_after:.0f}s (status {response.status})")
                if last:
                    raise RetryExhausted(f"{method} {shown}: status {response.status} after {attempt + 1} attempts")
                LOG.info("retrying %s %s after status %d (attempt %d)", method, shown, response.status, attempt + 1)
                self._pause(self._backoff(attempt, retry_after), deadline_at, shown)
                continue
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    def request(self, method: str, target: str, params: Optional[Mapping[str, Any]] = None) -> Response:
        """Send a request; follow only same-origin redirects of GET/HEAD (bounded).

        Returns the final Response for any non-retryable status (including 4xx) so the
        caller's quarantine decision can classify it. 429/5xx/connection errors on
        idempotent methods are retried; when retries run out RetryExhausted/ConnectionFailed
        is raised. Other 4xx are never retried. TLS failures raise TlsFailure at once.
        Everything is bounded by total_deadline (DeadlineExceeded).
        """
        method = method.upper()
        url = self._resolve(target, params)
        deadline_at = self._mono() + self._total_deadline
        for _hop in range(self._max_redirects + 1):
            response = self._send(method, url, deadline_at)
            location = response.headers.get("location")
            if response.status in REDIRECT_STATUSES and location and method in ("GET", "HEAD"):
                nxt = urljoin(url, location)
                try:
                    url = self._resolve(nxt, None)
                except RedirectRefused:
                    raise RedirectRefused(
                        f"redirect to a different origin refused: {redact_url(url)} -> {redact_url(nxt)}"
                    ) from None
                continue
            return response
        raise RedirectRefused(f"more than {self._max_redirects} redirects: {redact_url(url)}")

    def get(self, target: str, params: Optional[Mapping[str, Any]] = None) -> Response:
        return self.request("GET", target, params)


# ------------------------------------------------------------ replay key -------

def _tag(value: Any) -> list:
    if value is None:
        return ["none", ""]
    if isinstance(value, bool):  # before int: bool is an int subclass
        return ["bool", "true" if value else "false"]
    for kind, name in ((int, "int"), (float, "float"), (str, "str")):
        if isinstance(value, kind):
            return [name, repr(value) if kind is float else str(value)]
    raise ValueError(f"unsupported replay-key parameter value type {type(value).__name__}")


def replay_key(source_id: str, endpoint: str, params: Optional[Mapping[str, Any]] = None,
               cursor: Optional[str] = None,
               window: Optional[Tuple[str, str]] = None) -> str:
    """Deterministic idempotent replay key: "sha256:<hex>".

    Derivation: SHA-256 over the canonical JSON (sorted keys, no whitespace, ASCII-escaped)
    of {"v": 2, "source_id", "endpoint", "params", "cursor", "window"} where
      - endpoint is the request path (no scheme, host, userinfo or query), so the same
        extraction against a different environment host replays to the same key;
      - params are the request query parameters, names sorted, each value type-tagged as
        [type, text] (`1` -> ["int","1"], `"1"` -> ["str","1"], `None`, `True`, floats,
        lists elementwise), so 1 / "1" / None / "None" / True / "True" never collide.
        Consequence: the same wire request built from differently typed Python values gets
        different keys, so callers must pass consistent types between runs. Other value
        types raise ValueError. A credential-like parameter name is REFUSED (ValueError) instead of being hashed,
        so a token can never influence or leak through the key;
      - cursor is the page position: the opaque cursor value, the offset for offset/limit
        paging, or for Link paging "link:<page index>:<sha256 of the raw link path+query>"
        (no scheme or host, no stored or redacted URL); None for the first page;
      - window is the (start, end) extraction window strings (e.g. ISO-8601), or None.
    The same inputs always give the same key; changing any field changes it. The key says
    nothing about response content (a changed upstream response for the same key is the
    reconciliation comparator's concern, see scripts/intake_reconcile.py).
    """
    for name, value in (("source_id", source_id), ("endpoint", endpoint)):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")
    if urlsplit(endpoint).scheme or "?" in endpoint or "@" in endpoint:
        raise ValueError("endpoint must be a bare path (no scheme, userinfo or query)")
    clean: Dict[str, Any] = {}
    for name, value in sorted((params or {}).items()):
        if is_sensitive_name(name):
            raise ValueError(f"credential-like parameter {name!r} must not be part of a replay key")
        clean[str(name)] = ([_tag(v) for v in value] if isinstance(value, (list, tuple)) else _tag(value))
    if window is not None:
        if len(window) != 2 or not all(isinstance(w, str) for w in window):
            raise ValueError("window must be a (start, end) pair of strings")
        window = (window[0], window[1])
    payload = {"v": KEY_VERSION, "source_id": source_id, "endpoint": endpoint, "params": clean,
               "cursor": None if cursor is None else str(cursor),
               "window": list(window) if window else None}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(canonical.encode("ascii")).hexdigest()


# ------------------------------------------------------------- contract --------

def _drift_module():
    # Reuse the contract schema profile of scripts/ci/check-api-contract-drift.py. Its
    # file name has a hyphen, so it is loaded by path (as check-source-onboarding.py does);
    # its main() is guarded by __name__, so importing has no side effects.
    spec = importlib.util.spec_from_file_location("api_contract_drift", DRIFT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Contract:
    """Normalized responses of one operation: {status: {media type: schema profile}}."""
    operation_id: str
    responses: Mapping[str, Mapping[str, Any]]

    def item_schema(self, status: str = "200", media: str = "application/json",
                    records_field: str = "records") -> Optional[Mapping[str, Any]]:
        schema = self.responses.get(status, {}).get(media)
        return (schema or {}).get("properties", {}).get(records_field, {}).get("items")


def load_contract(path: Path, operation_id: str) -> Contract:
    """Load an OpenAPI-JSON or registered contract with the drift checker's validator."""
    drift = _drift_module()
    inventory = drift.inventory(drift.load(Path(path)))
    for entry in inventory.values():
        if entry["operationId"] == operation_id:
            return Contract(operation_id, entry["responses"])
    raise ValueError(f"operationId {operation_id!r} not found in {path}")


def schema_violations(value: Any, schema: Mapping[str, Any], where: str = "$",
                      limit: int = 20) -> list:
    """Violations of the normalized schema profile. Paths and type names only, never values.

    Checks type, required, declared properties and array items. Undeclared extra
    properties are allowed (an additive provider change is NON_BREAKING in the drift policy).
    """
    out: list = []

    def kind(v: Any) -> str:
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "boolean"
        if isinstance(v, int):
            return "integer"
        if isinstance(v, float):
            return "number"
        return {str: "string", list: "array", dict: "object"}.get(type(v), type(v).__name__)

    def walk(v: Any, s: Mapping[str, Any], path: str) -> None:
        if len(out) >= limit:
            return
        k = kind(v)
        if k not in s["type"] and not (k == "integer" and "number" in s["type"]):
            out.append(f"{path}: type {k} not in {s['type']}")
            return
        if isinstance(v, dict):
            for name in s["required"]:
                if name not in v:
                    out.append(f"{path}.{name}: required field missing")
            for name, child in s["properties"].items():
                if name in v:
                    walk(v[name], child, f"{path}.{name}")
        elif isinstance(v, list) and "items" in s:
            for i, item in enumerate(v):
                walk(item, s["items"], f"{path}[{i}]")

    walk(value, schema, where)
    return out


# ------------------------------------------------------ quarantine decision ----

ACCEPT, QUARANTINE, FAIL = "accept", "quarantine", "fail"
# Named reasons (stable strings, usable as metric labels / quarantine reason codes).
TRUNCATED_BODY = "truncated_body"
CONTENT_TYPE_MISMATCH = "content_type_mismatch"
MALFORMED_JSON = "malformed_json"
SCHEMA_VIOLATION = "schema_violation"
UNEXPECTED_STATUS = "unexpected_status"
AUTH_FAILURE = "auth_failure"
UPSTREAM_ERROR = "upstream_error"
RECORDS_FIELD_INVALID = "records_field_invalid"   # records_field missing or not a list
EMPTY_PAGE_WITH_CURSOR = "empty_page_with_cursor"  # empty page although the source offered a next cursor/link


@dataclass(frozen=True)
class Decision:
    kind: str                 # accept | quarantine | fail
    reason: Optional[str] = None
    detail: Tuple[str, ...] = field(default_factory=tuple)


def decide(response: Response, contract: Contract, *, expected_status: str = "200") -> Decision:
    """Pure function: Response + Contract -> Decision. No I/O, no clock.

    Order (first match wins):
      1. status 401/403                     -> fail(auth_failure)      (even if the body is truncated)
      2. status 429/5xx still present       -> fail(upstream_error)    (retries are the client's job)
      3. truncated body                     -> quarantine(truncated_body)
      4. status other than expected_status  -> quarantine(unexpected_status)
      5. media type not declared in contract-> quarantine(content_type_mismatch)
      6. body not UTF-8 JSON                -> quarantine(malformed_json)
      7. schema violation vs contract       -> quarantine(schema_violation, paths)
      8. otherwise                          -> accept
    `fail` means the run cannot trust the source (credentials/outage) and should stop;
    `quarantine` means the payload is preserved aside and the run may continue.
    """
    if response.status in (401, 403):
        return Decision(FAIL, AUTH_FAILURE, (f"status {response.status}",))
    if retryable_status(response.status):
        return Decision(FAIL, UPSTREAM_ERROR, (f"status {response.status}",))
    if response.truncated:
        return Decision(QUARANTINE, TRUNCATED_BODY)
    if str(response.status) != expected_status:
        return Decision(QUARANTINE, UNEXPECTED_STATUS, (f"status {response.status}",))
    declared = contract.responses.get(expected_status)
    if not declared:
        return Decision(QUARANTINE, UNEXPECTED_STATUS, (f"status {expected_status} not declared in contract",))
    media = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if media not in declared:
        return Decision(QUARANTINE, CONTENT_TYPE_MISMATCH, (f"got {media or '<none>'}",))
    try:
        payload = parse_json(response.body)
    except ValueError:
        return Decision(QUARANTINE, MALFORMED_JSON)
    problems = schema_violations(payload, declared[media])
    if problems:
        return Decision(QUARANTINE, SCHEMA_VIOLATION, tuple(problems))
    return Decision(ACCEPT)


def decide_record(record: Any, item_schema: Mapping[str, Any]) -> Decision:
    """Pure per-record decision: a record violating the item schema is quarantined."""
    problems = schema_violations(record, item_schema, "$record")
    return Decision(QUARANTINE, SCHEMA_VIOLATION, tuple(problems)) if problems else Decision(ACCEPT)


def _json_depth_ok(text: str) -> bool:
    """Cheap O(n) nesting-depth scan (string aware) so deep input never recurses."""
    depth, in_str, esc = 0, False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return False
        elif ch in "]}":
            depth -= 1
    return True


def parse_json(body: bytes) -> Any:
    """Strict UTF-8 JSON. ValueError (never RecursionError) for: empty/invalid/non-UTF-8
    input, nesting deeper than MAX_JSON_DEPTH, duplicate keys, NaN/Infinity and any number
    that parses to a non-finite float (e.g. 1e999), integers over MAX_INT_DIGITS digits."""
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate JSON key")
            out[k] = v
        return out

    def no_constants(name):
        raise ValueError("non-finite number")

    def finite_float(text):
        value = float(text)
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite number")
        return value

    def bounded_int(text):
        if len(text.lstrip("-")) > MAX_INT_DIGITS:
            raise ValueError("integer too large")
        return int(text)

    try:
        text = body.decode("utf-8")
        if not _json_depth_ok(text):
            raise ValueError("JSON nesting too deep")
        return json.loads(text, object_pairs_hook=unique, parse_constant=no_constants,
                          parse_float=finite_float, parse_int=bounded_int)
    except UnicodeDecodeError as exc:
        raise ValueError("body is not UTF-8") from exc
    except RecursionError as exc:
        raise ValueError("JSON nesting too deep") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("body is not JSON") from exc


# ------------------------------------------------------------ observed drift ---

MAX_DRIFT_PATHS = 50
MAX_DRIFT_NAME = 64


def _safe_name(name: str) -> Tuple[str, bool]:
    """(printable, bounded field name, was it cut). Field names are provider input:
    non-printable characters (controls, bidi/zero-width, surrogates) and the path
    syntax characters are escaped, so a name cannot forge a line or a nesting level.
    A literal "..." therefore only ever marks a cut name."""
    out, size = [], 0
    for ch in name:
        if not ch.isprintable() or ch in "\\.[]":
            ch = f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}"
        size += len(ch)
        if size > MAX_DRIFT_NAME:
            return "".join(out) + "...", True
        out.append(ch)
    return "".join(out), False


@dataclass(frozen=True)
class DriftSummary:
    operation_id: str
    records_inspected: int
    pages_not_inspected: int
    undeclared: Tuple[Tuple[str, int], ...]   # (path, number of records), sorted by path
    truncated: bool          # True: the list is incomplete or a name in it was cut


class DriftReport:
    """Field paths the contract does not declare, for one contract and one run.

    Feed it every Page of the run, then call summary(). Report only: it changes no
    decision. Names and counts are kept, never values. Only records are walked (not the
    page envelope); an undeclared object or array is reported once at its own path, and
    an object the contract declares without any property is free-form (its keys may be
    data, so they are not listed). At most MAX_DRIFT_PATHS paths are kept, the smallest
    in sort order, so kept counts are exact and do not depend on record order.
    """

    def __init__(self, contract: Contract, *, records_field: str = "records"):
        schema = contract.item_schema(records_field=records_field)
        if schema is None:
            raise ValueError(f"contract {contract.operation_id!r} declares no {records_field!r} items")
        self._operation_id = contract.operation_id
        self._schema = schema
        self._records_field = records_field
        self._counts: Dict[str, int] = {}
        self._records = 0
        self._skipped = 0
        self._truncated = False

    def add(self, page: "Page") -> None:
        """Inspect accepted pages and pages quarantined for a schema violation (a renamed
        field shows up there). Other pages have no trustworthy body and are counted."""
        records: Any = page.records
        if page.decision.reason == SCHEMA_VIOLATION:
            payload = parse_json(page.response.body)   # decide() already parsed this body
            records = payload.get(self._records_field) if isinstance(payload, dict) else None
        elif page.decision.kind != ACCEPT:
            records = None
        if not isinstance(records, (list, tuple)):
            self._skipped += 1
            return
        for record in records:
            self._records += 1
            found: set = set()
            self._walk(record, self._schema, "$record", found)
            for path in found:
                self._count(path)

    def _walk(self, value: Any, schema: Mapping[str, Any], path: str, found: set) -> None:
        if isinstance(value, dict) and schema["properties"]:
            for name, child in value.items():
                if name in schema["properties"]:
                    self._walk(child, schema["properties"][name], f"{path}.{_safe_name(name)[0]}", found)
                else:
                    shown, cut = _safe_name(name)
                    self._truncated = self._truncated or cut
                    found.add(f"{path}.{shown}")
        elif isinstance(value, list) and "items" in schema:
            for item in value:
                self._walk(item, schema["items"], f"{path}[]", found)

    def _count(self, path: str) -> None:
        if path in self._counts:
            self._counts[path] += 1
            return
        if len(self._counts) >= MAX_DRIFT_PATHS:
            self._truncated = True
            largest = max(self._counts)   # a dropped path can never re-enter: the max only falls
            if path > largest:
                return
            del self._counts[largest]
        self._counts[path] = 1

    def summary(self) -> DriftSummary:
        return DriftSummary(self._operation_id, self._records, self._skipped,
                            tuple(sorted(self._counts.items())),
                            # a cut declared parent name shows only in the path; "..." never occurs otherwise
                            self._truncated or any("..." in path for path in self._counts))


# ------------------------------------------------------------ pagination -------

@dataclass(frozen=True)
class CursorPagination:
    """mode="body": next cursor is payload[cursor_field], sent back as ?cursor_param=...
    mode="link": next URL is the Link header rel="next" (RFC 8288, obsoletes 5988);
    the URL must be same-origin (HttpClient refuses anything else)."""
    mode: str = "body"
    cursor_param: str = "cursor"
    cursor_field: str = "next_cursor"
    records_field: str = "records"


@dataclass(frozen=True)
class OffsetPagination:
    """?offset=N&limit=L, offset advancing by the number of records received.
    Stops on an empty page; with stop_on_short_page also when fewer than `limit` arrive."""
    limit: int = 100
    offset_param: str = "offset"
    limit_param: str = "limit"
    records_field: str = "records"
    stop_on_short_page: bool = False


@dataclass(frozen=True)
class Page:
    index: int
    position: Optional[str]         # opaque request position (cursor, offset or "link:<n>:<hash>"); never a URL
    response: Response = field(repr=False)
    decision: Decision
    records: Tuple[Any, ...] = field(repr=False)
    replay_key: str

    def __repr__(self) -> str:
        return (f"Page(index={self.index}, position={self.position!r}, status={self.response.status}, "
                f"decision={self.decision.kind}/{self.decision.reason}, records={len(self.records)}, "
                f"replay_key={self.replay_key[:19]}...)")


_LINK_NEXT = re.compile(r'<([^>]*)>\s*((?:;\s*[^;,]+)*)')


def link_next(header: Optional[str]) -> Optional[str]:
    for target, attrs in _LINK_NEXT.findall(header or ""):
        for attr in attrs.split(";"):
            name, _, value = attr.strip().partition("=")
            if name.lower() == "rel" and "next" in value.strip('"').lower().split():
                return target
    return None


def _link_token(index: int, url: str) -> str:
    """Opaque position for a Link page: sequence index + hash of the raw path+query."""
    parts = urlsplit(url)
    raw = parts.path + ("?" + parts.query if parts.query else "")
    return f"link:{index}:{hashlib.sha256(raw.encode('utf-8', 'surrogatepass')).hexdigest()}"


def paginate(client: HttpClient, endpoint: str, *, source_id: str, style: Any,
             decide_page: Callable[[Response], Decision],
             params: Optional[Mapping[str, Any]] = None,
             window: Optional[Tuple[str, str]] = None, max_pages: int = 100) -> Iterator[Page]:
    """Yield pages until an empty page, no next cursor/link, or a non-accept decision.

    Arguments are validated EAGERLY, before any request is sent and before the first
    next(): bad max_pages, style, source_id/endpoint/window or a credential-like name in
    `params` raise ValueError at call time (the replay-key rules apply to params).
    A non-accept page is yielded (with its decision) and iteration stops: without a
    trustworthy body there is no trustworthy next cursor. Anomalies are named, never
    silent: an accepted body whose records_field is missing or not a list is
    quarantine(records_field_invalid); an empty page that still offers a next cursor/link
    is quarantine(empty_page_with_cursor). A plain empty page (offset style) or an empty
    page without a next cursor ends iteration normally. Guards: a next cursor/link seen
    before raises PaginationLoop; needing more than max_pages raises PaginationLimit.
    Every page carries its replay key.
    """
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be an integer >= 1")
    if not isinstance(style, (CursorPagination, OffsetPagination)):
        raise ValueError("style must be CursorPagination or OffsetPagination")
    if isinstance(style, CursorPagination) and style.mode not in ("body", "link"):
        raise ValueError("CursorPagination.mode must be 'body' or 'link'")
    if isinstance(style, OffsetPagination) and (not isinstance(style.limit, int) or style.limit < 1):
        raise ValueError("OffsetPagination.limit must be an integer >= 1")
    base = dict(params or {})
    replay_key(source_id, endpoint, base, None, window)  # validates ids, endpoint, window, param names/types
    return _pages(client, endpoint, source_id, style, decide_page, base, window, max_pages)


def _pages(client, endpoint, source_id, style, decide_page, base, window, max_pages):
    seen: set = set()
    next_url: Optional[str] = None     # request target for link mode (never exposed)
    cursor: Optional[str] = None       # body-cursor value
    token: Optional[str] = None        # opaque position of the page about to be requested
    offset = 0
    is_offset = isinstance(style, OffsetPagination)
    for index in range(max_pages):
        query = dict(base)
        target = endpoint
        if is_offset:
            query.update({style.offset_param: offset, style.limit_param: style.limit})
            token = str(offset)
        elif style.mode == "body":
            if cursor is not None:
                query[style.cursor_param] = cursor
            token = cursor
        elif next_url is not None:
            target, query = next_url, {}
        response = client.get(target, query or None)
        decision = decide_page(response)
        payload: Any = None
        records: Tuple[Any, ...] = ()
        if decision.kind == ACCEPT:
            try:
                payload = parse_json(response.body)
            except ValueError:
                decision = Decision(QUARANTINE, MALFORMED_JSON)
        nxt: Optional[str] = None
        if decision.kind == ACCEPT:
            found = payload.get(style.records_field) if isinstance(payload, dict) else None
            if not isinstance(found, list):
                decision = Decision(QUARANTINE, RECORDS_FIELD_INVALID, (style.records_field,))
            else:
                records = tuple(found)
        if decision.kind == ACCEPT and not is_offset:
            if style.mode == "body":
                raw = payload.get(style.cursor_field)
                if raw is None or raw == "":
                    nxt = None
                elif isinstance(raw, bool) or not isinstance(raw, (str, int)):
                    raise PaginationError(f"{style.cursor_field} must be a string or integer")
                else:
                    nxt = str(raw)
            else:
                link = link_next(response.headers.get("link"))
                nxt = urljoin(client._resolve(endpoint, None), link) if link else None
            if not records and nxt:
                decision = Decision(QUARANTINE, EMPTY_PAGE_WITH_CURSOR)
        key_cursor = token
        if not is_offset and style.mode == "link":
            key_cursor = _link_token(index, target) if next_url is not None else None
            token = key_cursor
        key = replay_key(source_id, endpoint, base, key_cursor, window)
        yield Page(index, token, response, decision, records, key)
        if decision.kind != ACCEPT or not records:
            return
        if is_offset:
            offset += len(records)
            if style.stop_on_short_page and len(records) < style.limit:
                return
            continue
        if not nxt:
            return
        if nxt in seen:
            raise PaginationLoop(f"pagination cursor repeated at page {index + 1}")
        seen.add(nxt)
        if style.mode == "body":
            cursor = nxt
        else:
            next_url = nxt
    raise PaginationLimit(f"more than max_pages={max_pages} pages for {source_id} {endpoint}")
