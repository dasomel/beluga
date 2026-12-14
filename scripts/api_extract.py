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
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import logging
import random
import re
import ssl
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
DRIFT_SCRIPT = ROOT / "scripts/ci/check-api-contract-drift.py"
LOG = logging.getLogger("api_extract")

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE", "TRACE"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
REDACTED = "REDACTED"
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
KEY_VERSION = 1


# ---------------------------------------------------------------- errors -------

class ExtractError(Exception):
    """Base class. Messages never contain headers, tokens or unredacted query values."""


class ConnectionFailed(ExtractError):
    pass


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

_SENSITIVE_PARTS = ("token", "secret", "password", "passwd", "apikey", "accesskey",
                    "auth", "credential", "signature", "sessionid", "bearer", "privatekey")
_SENSITIVE_EXACT = {"key", "sig", "code", "pwd", "jwt", "sas"}


def is_sensitive_name(name: str) -> bool:
    """True for header/query/param names that plausibly carry a credential."""
    flat = re.sub(r"[-_.\s]", "", str(name)).lower()
    return flat in _SENSITIVE_EXACT or any(part in flat for part in _SENSITIVE_PARTS)


def redact_url(url: str) -> str:
    """Return `url` with userinfo removed, sensitive query values replaced and no fragment.

    Safe to put in logs and exception messages. Query parameter names are kept so the
    request stays diagnosable; only values of credential-like names are replaced.
    """
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = host + (f":{parts.port}" if parts.port else "")
        pairs = [(k, REDACTED if is_sensitive_name(k) else v)
                 for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        return urlunsplit((parts.scheme, netloc, parts.path, urlencode(pairs), ""))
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
    headers: Mapping[str, str]   # lower-cased names
    body: bytes
    truncated: bool = False      # body ended before Content-Length / the last chunk
    url: str = ""                # redacted


def _tls_context() -> ssl.SSLContext:
    """Default verifying context (CERT_REQUIRED, hostname checked). There is no way to
    disable verification through this module's API."""
    return ssl.create_default_context()


def _is_loopback(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


class HttpClient:
    """Single-origin HTTP client with bounded, deterministic resilience.

    sleep / rng / clock are injected (defaults: time.sleep, random.Random(), time.time);
    tests pass fakes so nothing sleeps and jitter is reproducible.
    auth_provider() -> {header: value} is called for every request attempt (so rotated
    credentials are picked up) and its result is never stored, logged or put in an error.
    """

    def __init__(self, base_url: str, *, timeout: float = 10.0,
                 max_bytes: int = DEFAULT_MAX_BYTES,
                 auth_provider: Optional[Callable[[], Mapping[str, str]]] = None,
                 retry: Optional[RetryPolicy] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 rng: Optional[Any] = None,
                 clock: Callable[[], float] = time.time,
                 max_redirects: int = 3,
                 allow_plaintext_loopback: bool = False,
                 user_agent: str = "beluga-api-extract/1"):
        parts = urlsplit(base_url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not contain userinfo, query or fragment")
        if parts.scheme == "http" and not (allow_plaintext_loopback and _is_loopback(parts.hostname)):
            raise ValueError("plaintext http is refused (https required; "
                             "http only to a loopback host with allow_plaintext_loopback=True)")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or (443 if parts.scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._timeout = float(timeout)
        self._max_bytes = max_bytes
        self._auth = auth_provider
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock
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
            try:
                extra = self._auth()
            except Exception as exc:  # message may hold a secret: report the type only
                raise AuthProviderError(f"auth provider failed ({type(exc).__name__})") from None
            for name, value in dict(extra).items():
                if (not isinstance(name, str) or not isinstance(value, str)
                        or re.search(r"[\r\n]", name + value)):
                    raise AuthProviderError("auth provider returned an invalid header")
                headers[name] = value
        return headers

    def _once(self, method: str, url: str) -> Response:
        parts = urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        if self._scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self._host, self._port, timeout=self._timeout, context=_tls_context())
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
        try:
            conn.request(method, target or "/", headers=self._headers())
            raw = conn.getresponse()
            declared = raw.getheader("Content-Length")
            length = int(declared) if declared and declared.isdigit() else None
            if length is not None and length > self._max_bytes and method != "HEAD":
                raise ResponseTooLarge(
                    f"declared body of {length} bytes exceeds cap {self._max_bytes}: {redact_url(url)}")
            truncated = False
            try:
                body = b"" if method == "HEAD" else raw.read(self._max_bytes + 1)
            except http.client.IncompleteRead as exc:
                body, truncated = exc.partial, True
            if len(body) > self._max_bytes:
                raise ResponseTooLarge(f"body exceeds cap {self._max_bytes}: {redact_url(url)}")
            if length is not None and method != "HEAD" and len(body) < length:
                truncated = True
            headers = {k.lower(): v for k, v in raw.getheaders()}
            return Response(raw.status, headers, body, truncated, redact_url(url))
        except ExtractError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            # Only the exception class is reported: it never carries request headers.
            raise ConnectionFailed(f"{method} {redact_url(url)} failed ({type(exc).__name__})") from None
        finally:
            conn.close()

    # -- retry

    def _backoff(self, attempt: int, retry_after: Optional[float]) -> float:
        cap = min(self._retry.max_delay, self._retry.base_delay * (2 ** attempt))
        delay = self._rng.random() * cap  # full jitter
        if retry_after is not None:
            delay = max(delay, retry_after)
        return delay

    def _send(self, method: str, url: str) -> Response:
        idempotent = method in IDEMPOTENT_METHODS
        policy = self._retry
        for attempt in range(policy.max_retries + 1):
            last = attempt == policy.max_retries
            try:
                response = self._once(method, url)
            except ConnectionFailed as exc:
                if not idempotent or last:
                    raise ConnectionFailed(
                        f"{exc} (attempt {attempt + 1}, "
                        f"{'not retried: non-idempotent method' if not idempotent else 'retries exhausted'})"
                    ) from None
                LOG.info("retrying %s %s after connection failure (attempt %d)", method, redact_url(url), attempt + 1)
                self._sleep(self._backoff(attempt, None))
                continue
            if idempotent and retryable_status(response.status):
                retry_after = parse_retry_after(response.headers.get("retry-after"), self._clock())
                if retry_after is not None and retry_after > policy.max_retry_after:
                    raise RetryExhausted(
                        f"{method} {redact_url(url)}: Retry-After {retry_after:.0f}s exceeds cap "
                        f"{policy.max_retry_after:.0f}s (status {response.status})")
                if last:
                    raise RetryExhausted(
                        f"{method} {redact_url(url)}: status {response.status} after {attempt + 1} attempts")
                LOG.info("retrying %s %s after status %d (attempt %d)", method, redact_url(url),
                         response.status, attempt + 1)
                self._sleep(self._backoff(attempt, retry_after))
                continue
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    def request(self, method: str, target: str, params: Optional[Mapping[str, Any]] = None) -> Response:
        """Send a request; follow only same-origin redirects of GET/HEAD (bounded).

        Returns the final Response for any non-retryable status (including 4xx) so the
        caller's quarantine decision can classify it. 429/5xx/connection errors on
        idempotent methods are retried; when retries run out RetryExhausted/ConnectionFailed
        is raised. Other 4xx are never retried.
        """
        method = method.upper()
        url = self._resolve(target, params)
        for _hop in range(self._max_redirects + 1):
            response = self._send(method, url)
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

def replay_key(source_id: str, endpoint: str, params: Optional[Mapping[str, Any]] = None,
               cursor: Optional[str] = None,
               window: Optional[Tuple[str, str]] = None) -> str:
    """Deterministic idempotent replay key: "sha256:<hex>".

    Derivation: SHA-256 over the canonical JSON (sorted keys, no whitespace, ASCII-escaped)
    of {"v": 1, "source_id", "endpoint", "params", "cursor", "window"} where
      - endpoint is the request path (no scheme, host, userinfo or query), so the same
        extraction against a different environment host replays to the same key;
      - params are the request query parameters, values coerced with str(), names sorted;
        a credential-like parameter name is REFUSED (ValueError) instead of being hashed,
        so a token can never influence or leak through the key;
      - cursor is the page position: the opaque cursor / next-link, or the offset for
        offset/limit paging; None for the first page;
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
        clean[str(name)] = [str(v) for v in value] if isinstance(value, (list, tuple)) else str(value)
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


@dataclass(frozen=True)
class Decision:
    kind: str                 # accept | quarantine | fail
    reason: Optional[str] = None
    detail: Tuple[str, ...] = field(default_factory=tuple)


def decide(response: Response, contract: Contract, *, expected_status: str = "200") -> Decision:
    """Pure function: Response + Contract -> Decision. No I/O, no clock.

    Order (first match wins):
      1. truncated body                     -> quarantine(truncated_body)
      2. status 401/403                     -> fail(auth_failure)
      3. status 429/5xx still present       -> fail(upstream_error)   (retries are the client's job)
      4. status other than expected_status  -> quarantine(unexpected_status)
      5. media type not declared in contract-> quarantine(content_type_mismatch)
      6. body not UTF-8 JSON                -> quarantine(malformed_json)
      7. schema violation vs contract       -> quarantine(schema_violation, paths)
      8. otherwise                          -> accept
    `fail` means the run cannot trust the source (credentials/outage) and should stop;
    `quarantine` means the payload is preserved aside and the run may continue.
    """
    if response.truncated:
        return Decision(QUARANTINE, TRUNCATED_BODY)
    if response.status in (401, 403):
        return Decision(FAIL, AUTH_FAILURE, (f"status {response.status}",))
    if retryable_status(response.status):
        return Decision(FAIL, UPSTREAM_ERROR, (f"status {response.status}",))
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


def parse_json(body: bytes) -> Any:
    """Strict UTF-8 JSON; duplicate keys, NaN/Infinity and empty bodies are ValueError."""
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate JSON key")
            out[k] = v
        return out

    def no_constants(name):
        raise ValueError("non-finite number")

    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=no_constants)
    except UnicodeDecodeError as exc:
        raise ValueError("body is not UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("body is not JSON") from exc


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
    position: Optional[str]         # cursor / link / offset this page was requested with
    response: Response
    decision: Decision
    records: Tuple[Any, ...]
    replay_key: str


_LINK_NEXT = re.compile(r'<([^>]*)>\s*((?:;\s*[^;,]+)*)')


def link_next(header: Optional[str]) -> Optional[str]:
    for target, attrs in _LINK_NEXT.findall(header or ""):
        for attr in attrs.split(";"):
            name, _, value = attr.strip().partition("=")
            if name.lower() == "rel" and "next" in value.strip('"').lower().split():
                return target
    return None


def paginate(client: HttpClient, endpoint: str, *, source_id: str, style: Any,
             decide_page: Callable[[Response], Decision],
             params: Optional[Mapping[str, Any]] = None,
             window: Optional[Tuple[str, str]] = None, max_pages: int = 100) -> Iterator[Page]:
    """Yield pages until an empty page, no next cursor/link, or a non-accept decision.

    A non-accept page is yielded (with its decision) and iteration stops: without a
    trustworthy body there is no trustworthy next cursor. Guards: a next cursor/link
    seen before raises PaginationLoop; needing more than max_pages raises PaginationLimit
    (never a silent truncation). Every page carries its replay key.
    """
    if max_pages < 1:
        raise ValueError("max_pages must be >= 1")
    base = dict(params or {})
    seen: set = set()
    position: Optional[str] = None
    offset = 0
    for index in range(max_pages):
        query = dict(base)
        target = endpoint
        key_cursor = position
        if isinstance(style, OffsetPagination):
            query.update({style.offset_param: offset, style.limit_param: style.limit})
            key_cursor = str(offset)
        elif style.mode == "body":
            if position is not None:
                query[style.cursor_param] = position
        elif position is not None:
            target, query = position, {}
            key_cursor = redact_url(position)
        response = client.get(target, query or None)
        decision = decide_page(response)
        records: Tuple[Any, ...] = ()
        payload: Any = None
        if decision.kind == ACCEPT:
            try:
                payload = parse_json(response.body)
            except ValueError:
                decision = Decision(QUARANTINE, MALFORMED_JSON)
        if decision.kind == ACCEPT and isinstance(payload, dict):
            found = payload.get(style.records_field)
            records = tuple(found) if isinstance(found, list) else ()
        key = replay_key(source_id, endpoint, base, key_cursor, window)
        yield Page(index, position if position is not None else (str(offset) if isinstance(style, OffsetPagination) else None),
                   response, decision, records, key)
        if decision.kind != ACCEPT or not records:
            return
        if isinstance(style, OffsetPagination):
            offset += len(records)
            if style.stop_on_short_page and len(records) < style.limit:
                return
            nxt = str(offset)
            continue
        if style.mode == "body":
            raw = payload.get(style.cursor_field) if isinstance(payload, dict) else None
            if raw is None or raw == "":
                return
            if isinstance(raw, bool) or not isinstance(raw, (str, int)):
                raise PaginationError(f"{style.cursor_field} must be a string or integer")
            nxt = str(raw)
        else:
            nxt = link_next(response.headers.get("link"))
            if not nxt:
                return
            nxt = urljoin(client._resolve(endpoint, None), nxt)
        if nxt in seen:
            raise PaginationLoop(f"pagination cursor repeated: {redact_url(nxt)}")
        seen.add(nxt)
        position = nxt
    raise PaginationLimit(f"more than max_pages={max_pages} pages for {source_id} {endpoint}")
