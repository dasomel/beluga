#!/usr/bin/env python3
"""Issue #777: check that every digest-pinned container image in the repository is still pullable.

A digest pin does not keep the manifest alive: an upstream that re-pushes a tag can let the registry
delete the superseded manifest (quay.io/debezium/connect), and no static gate sees that. This is a
release-time step (RELEASING.md, `make release-pull-check`); it needs the public registries, so it is
deliberately not part of `make validate` or CI.

Pins are read from the Git-tracked files as literal `repo[:tag]@sha256:<64 hex>` text. Each unique
repository+digest gets a manifest HEAD (GET when the response carries no digest) with anonymous token
auth. Only the top-level manifest is checked, not platform children or layer blobs.

Exit status: 0 every pin is present; 1 at least one is MISSING (registry answered 404); 2 nothing is
known to be missing but something could not be checked. Neither 1 nor 2 is a pass. Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Fewer unique pins than this means the scan lost coverage, not that the repository shed its images.
MIN_PINS = 20
ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))
ATTEMPTS = 3
TIMEOUT = 30
OK, MISSING, UNCHECKED = "OK", "MISSING", "UNCHECKED"

PIN = re.compile(r"@(sha256:[0-9a-f]{64})(?![0-9A-Za-z])")
REF_TAIL = re.compile(r"[A-Za-z0-9._/:-]*$")
REF = re.compile(
    r"(?P<name>(?:[A-Za-z0-9.-]+(?::\d+)?/)?[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*)"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]*))?")
# `@sha256:` followed by something literal that is not 64 lowercase hex: a typo, not a variable or placeholder.
MALFORMED = re.compile(r"@(?i:sha256):(?=[0-9A-Za-z])(?!(?<=@sha256:)[0-9a-f]{64}(?![0-9A-Za-z]))")
# A digest given apart from its repository is a pin this scan cannot resolve: under a key naming a digest or
# sha (`imageDigest:`, `IMAGE_DIGEST=`, `sha:`), or alone on its line (the value of a multi-line `digest: >-`).
SPLIT_DIGEST = re.compile(
    r"(?i)(?:digest|sha)[\w.-]*[\"']?\s*[:=]\s*[\"']?sha256:[0-9a-f]{64}"
    r"|^\s*(?:-\s+)?[\"']?sha256:[0-9a-f]{64}[\"']?\s*,?\s*$")
# Lock files record package hashes, not image pins.
LOCK_FILE = re.compile(r".*\.lock|package-lock\.json|pylock(\..+)?\.toml|requirements.*\.txt")


def scanned(rel: str) -> bool:
    """Prose, test fixtures and checker sources may cite old or made-up digests; they are not pins."""
    name = rel.rsplit("/", 1)[-1]
    if rel == "VERSIONS.md":
        return True
    return not (name.endswith(".md") or LOCK_FILE.fullmatch(name) or rel.startswith(("docs/", "tests/fixtures/"))
                or (rel.startswith("tests/") and name.startswith("test_"))
                or (rel.startswith("scripts/ci/") and name.endswith(".py"))
                or rel == "policies/quarantine.yaml" or ".test." in name)


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return sorted(p for p in out.decode("utf-8").split("\0") if p)


def registry_and_repo(name: str) -> tuple[str, str]:
    head, _, rest = name.partition("/")
    if not rest or not ("." in head or ":" in head or head == "localhost"):
        head, rest = "docker.io", name
    if head in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        return "registry-1.docker.io", rest if "/" in rest else "library/" + rest
    return head, rest


def collect(root: Path, files: list[str]) -> tuple[dict[tuple[str, str, str], dict], list[str]]:
    """Return ({(registry, repository, digest): {"ref": str, "where": [..]}}, unresolved pin locations)."""
    pins: dict[tuple[str, str, str], dict] = {}
    unresolved: list[str] = []
    for rel in files:
        path = root / rel
        if not scanned(rel) or path.is_symlink() or path.is_dir():
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            unresolved.append(f"{rel}: unreadable ({type(exc).__name__})")
            continue
        if b"sha256:" not in data.lower():
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            where = f"{rel}:{number}"
            if SPLIT_DIGEST.search(line):
                unresolved.append(f"{where}: digest given apart from its image reference")
            if MALFORMED.search(line):
                unresolved.append(f"{where}: malformed digest after @sha256:")
            for match in PIN.finditer(line):
                before = line[:match.start()]
                word = REF_TAIL.search(before).group(0)
                lead = before[:len(before) - len(word)]
                word = word.rsplit(":-", 1)[-1]  # shell default: ${X:-repo:tag@sha256:...}
                if word.startswith("docker://"):
                    word = word[len("docker://"):]
                ref = REF.fullmatch(word)
                # A bare word is most likely a split `tag: "1.2@sha256:..."`; `$REG/a`, `}repo` are built-up.
                if not ref or not (":" in word or "/" in word) or lead.endswith(("$", "}")):
                    unresolved.append(f"{where}: cannot resolve the image reference before @{match.group(1)[:19]}")
                    continue
                key = (*registry_and_repo(ref.group("name")), match.group(1))
                pins.setdefault(key, {"ref": f"{word}@{match.group(1)}", "where": []})["where"].append(where)
    return pins, unresolved


class Registry:
    """Manifest lookups with anonymous bearer tokens. `opener` is injectable for offline tests."""

    def __init__(self, opener=None, sleep=time.sleep):
        self.opener = opener or urllib.request.build_opener()
        self.sleep = sleep
        self.tokens: dict[tuple[str, str], str] = {}

    def _open(self, url: str, method: str, headers: dict[str, str], token: str | None = None):
        """Return (status, headers, body). Network failures and 429/5xx are retried."""
        for attempt in range(1, ATTEMPTS + 1):
            request = urllib.request.Request(url, headers=headers, method=method)
            if token:
                request.add_unredirected_header(  # never follows a redirect
                    "Authorization", token if token.startswith("Basic ") else "Bearer " + token)
            try:
                with self.opener.open(request, timeout=TIMEOUT) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as exc:
                if (exc.code != 429 and exc.code < 500) or attempt == ATTEMPTS:
                    return exc.code, exc.headers, b""
            except Exception:
                if attempt == ATTEMPTS:
                    raise
            self.sleep(2 ** attempt)

    def _token(self, challenge: str, repo: str) -> str | None:
        if not challenge.lower().startswith("bearer "):
            return None
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = params.get("realm", "")
        if not realm.startswith("https://"):
            return None
        query = {"scope": f"repository:{repo}:pull"}
        if params.get("service"):
            query["service"] = params["service"]
        sep = "&" if "?" in realm else "?"
        status, _, body = self._open(realm + sep + urllib.parse.urlencode(query), "GET", {})
        if status != 200:
            return None
        doc = json.loads(body)
        return doc.get("token") or doc.get("access_token")

    def check(self, registry: str, repo: str, digest: str) -> tuple[str, str]:
        try:
            return self._check(registry, repo, digest)
        except Exception as exc:  # fail closed; only the type is printed, never a URL, header or body
            reason = getattr(exc, "reason", None)
            detail = type(reason if isinstance(reason, BaseException) else exc).__name__
            return UNCHECKED, f"request failed ({detail})"

    def _check(self, registry: str, repo: str, digest: str) -> tuple[str, str]:
        url = f"https://{registry}/v2/{repo}/manifests/{digest}"
        headers = {"Accept": ACCEPT, "User-Agent": "release-pull-check"}
        key = (registry, repo)
        status, received, _ = self._open(url, "HEAD", headers, self.tokens.get(key))
        if status == 401:
            token = self._token(received.get("WWW-Authenticate", ""), repo)
            if not token:
                return UNCHECKED, "no anonymous token"
            self.tokens[key] = token
            status, received, _ = self._open(url, "HEAD", headers, token)
        if status == 200 and received.get("Docker-Content-Digest") != digest:
            status, received, body = self._open(url, "GET", headers, self.tokens.get(key))
            if status == 200 and "sha256:" + hashlib.sha256(body).hexdigest() != digest:
                return UNCHECKED, "HTTP 200 but the content is not the pinned manifest"
        if status == 200:
            return OK, "HTTP 200"
        if status == 404:
            return MISSING, "HTTP 404"
        return UNCHECKED, f"HTTP {status}"


def run(root: Path, files: list[str], registry: Registry, minimum: int = MIN_PINS, out=None) -> int:
    out = out or sys.stdout
    pins, unresolved = collect(root, files)
    counts = {OK: 0, MISSING: 0, UNCHECKED: 0}
    for key, pin in sorted(pins.items(), key=lambda item: item[1]["ref"]):
        state, detail = registry.check(*key)
        counts[state] += 1
        print(f"{state:9} {pin['ref']} ({detail})", file=out, flush=True)
        if state != OK:
            for where in pin["where"]:
                print(f"            pinned at {where}", file=out)
    for item in unresolved:
        print(f"{UNCHECKED:9} {item}", file=out)
    if len(pins) < minimum:
        print(f"{UNCHECKED:9} only {len(pins)} pin(s) found, expected at least {minimum}: scan lost coverage", file=out)
    unchecked = counts[UNCHECKED] + len(unresolved) + (len(pins) < minimum)
    print(f"pull check: {len(pins)} unique pin(s): {counts[OK]} ok, {counts[MISSING]} missing, "
          f"{unchecked} could not be checked", file=out)
    return 1 if counts[MISSING] else 2 if unchecked else 0


def main(argv: list[str]) -> int:
    if argv:
        print("usage: pull_check.py (no arguments)", file=sys.stderr)
        return 2
    try:
        files = tracked_files(ROOT)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"{UNCHECKED} git could not list the repository ({type(exc).__name__})", file=sys.stderr)
        return 2
    return run(ROOT, files, Registry())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
