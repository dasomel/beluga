#!/usr/bin/env python3
"""Issue #777: copy upstream multi-arch images to GHCR unchanged, so a digest pin stays pullable.

`configs/mirror-images.json` lists what to mirror. For each entry the upstream tag is resolved to a digest once
and copied by that digest to `<target>:<tag>-<first 12 hex>`. `docker buildx imagetools create` can rewrite an
index in some cases, so its `--dry-run` output must hash to the source digest before anything is pushed, and the
target is read back after the push. An existing target tag is never pointed at another digest.

  check    validate the list (offline)
  verify   resolve upstream and prove the copy would be verbatim (no push, anonymous)
  publish  the same, then push and read back; needs `docker login` and GHCR_USER / GHCR_TOKEN

Exit status: 0 success; 1 anything invalid, unreadable or different from what is expected. Stdlib only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "release"))
import pull_check  # noqa: E402

LIST = ROOT / "configs" / "mirror-images.json"
FIELDS = {
    "name": re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"),
    # quay.io only: the workflow's egress allow-list covers no other source registry.
    "source": re.compile(r"quay\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+"),
    # 115 = the 128-character tag limit minus "-<12 hex>".
    "tag": re.compile(r"(?!latest$)[A-Za-z0-9_][A-Za-z0-9._-]{0,114}"),
    # beluga-mirror-* only, so an entry cannot write into an image this repository builds itself.
    "target": re.compile(r"ghcr\.io/dasomel/beluga-mirror-[a-z0-9]+(?:-[a-z0-9]+)*"),
}
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json",
               "application/vnd.docker.distribution.manifest.list.v2+json")
PLATFORMS = ("linux/amd64", "linux/arm64")


class MirrorError(Exception):
    pass


def load(path: Path) -> list[dict[str, str]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MirrorError(f"{path.name}: unreadable or not JSON ({type(exc).__name__})") from None
    if not isinstance(doc, dict) or set(doc) != {"images"} or not isinstance(doc["images"], list) or not doc["images"]:
        raise MirrorError(f"{path.name}: expected exactly one non-empty `images` list")
    seen: set[str] = set()
    for number, entry in enumerate(doc["images"]):
        where = f"{path.name}: images[{number}]"
        if not isinstance(entry, dict) or set(entry) != set(FIELDS):
            raise MirrorError(f"{where}: expected exactly the fields {sorted(FIELDS)}")
        for field, pattern in FIELDS.items():
            value = entry[field]
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise MirrorError(f"{where}.{field}: expected /{pattern.pattern}/, got {value!r}")
        for key in (f"name {entry['name']}", f"target {entry['target']}:{entry['tag']}"):
            if key in seen:
                raise MirrorError(f"{where}: duplicate {key}")
            seen.add(key)
    return doc["images"]


class AuthRegistry(pull_check.Registry):
    """pull_check's client, plus GHCR credentials: a new package is private, so anonymous reads cannot see it."""

    def __init__(self, basic: tuple[str, str] | None = None, **kwargs):
        super().__init__(**kwargs)
        self.basic = basic and "Basic " + base64.b64encode(":".join(basic).encode()).decode()

    def _open(self, url, method, headers, token=None):
        if self.basic and token is None and url.startswith("https://ghcr.io/token?"):
            # The push scope (what `docker push` asks for) also covers a package that does not exist yet.
            url, token = url.replace("%3Apull", "%3Apull%2Cpush"), self.basic
        return super()._open(url, method, headers, token)

    def manifest(self, repository: str, reference: str) -> bytes | None:
        """Raw manifest bytes; None only for HTTP 404. Anything else that is not 200 raises."""
        host, repo = pull_check.registry_and_repo(repository)
        url = f"https://{host}/v2/{repo}/manifests/{reference}"
        headers = {"Accept": pull_check.ACCEPT, "User-Agent": "beluga-image-mirror"}
        try:
            status, received, body = self._open(url, "GET", headers, self.tokens.get((host, repo)))
            if status == 401:
                token = self._token(received.get("WWW-Authenticate", ""), repo)
                if not token:
                    raise MirrorError(f"{repository}: no registry token")
                self.tokens[(host, repo)] = token
                status, received, body = self._open(url, "GET", headers, token)
        except MirrorError:
            raise
        except Exception as exc:  # only the type: URLs, headers and bodies may carry credentials
            raise MirrorError(f"{repository}:{reference}: request failed ({type(exc).__name__})") from None
        if status == 404:
            return None
        if status != 200:
            raise MirrorError(f"{repository}:{reference}: HTTP {status}, expected 200 or 404")
        return body


def digest_of(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def require_multi_arch(body: bytes, where: str) -> None:
    try:
        doc = json.loads(body)
        media = doc["mediaType"]
        found = {f"{m['platform']['os']}/{m['platform']['architecture']}" for m in doc["manifests"]}
    except (ValueError, KeyError, TypeError):
        raise MirrorError(f"{where}: not an image index with platforms") from None
    if media not in INDEX_TYPES:
        raise MirrorError(f"{where}: mediaType {media!r}, expected an image index")
    missing = [p for p in PLATFORMS if p not in found]
    if missing:
        raise MirrorError(f"{where}: missing platform(s) {', '.join(missing)}, found {sorted(found)}")


def buildx(args: list[str]) -> bytes:
    command = ["docker", "buildx", "imagetools", "create", *args]
    result = subprocess.run(command, capture_output=True, timeout=1500)
    if result.returncode:
        sys.stderr.write(result.stderr.decode("utf-8", errors="replace"))
        raise MirrorError(f"docker buildx imagetools create exited {result.returncode}")
    return result.stdout


def mirror(entry: dict[str, str], registry: AuthRegistry, tool, publish: bool) -> dict[str, str]:
    source, tag = entry["source"], entry["tag"]
    body = registry.manifest(source, tag)
    if body is None:
        raise MirrorError(f"{source}:{tag}: upstream tag not found")
    digest = digest_of(body)
    require_multi_arch(body, f"{source}:{tag}")
    target_tag = f"{tag}-{digest[7:19]}"
    target = f"{entry['target']}:{target_tag}"
    result = {"source": f"{source}:{tag}", "digest": digest, "target": target}

    if publish:
        present = registry.manifest(entry["target"], target_tag)
        if present is not None:
            if digest_of(present) != digest:
                raise MirrorError(f"{target}: holds {digest_of(present)}, expected {digest}; refusing to overwrite")
            require_multi_arch(present, target)
            return {**result, "state": "already mirrored"}

    copy = ["--tag", target, f"{source}@{digest}"]
    printed = tool(["--dry-run", *copy]).removesuffix(b"\n")
    if digest_of(printed) != digest:
        raise MirrorError(f"{source}@{digest}: buildx would not copy it verbatim (got {digest_of(printed)})")
    if not publish:
        return {**result, "state": "verified (not pushed)"}

    tool(copy)
    pushed = registry.manifest(entry["target"], target_tag)
    if pushed is None or digest_of(pushed) != digest:
        got = "nothing" if pushed is None else digest_of(pushed)
        raise MirrorError(f"{target}: after the copy it holds {got}, expected {digest}")
    require_multi_arch(pushed, target)
    return {**result, "state": "published"}


def main(argv: list[str]) -> int:
    if argv not in (["check"], ["verify"], ["publish"]):
        print("usage: mirror_images.py check|verify|publish", file=sys.stderr)
        return 1
    try:
        entries = load(LIST)
        if argv == ["check"]:
            print(f"mirror list OK: {len(entries)} image(s)")
            return 0
        publish = argv == ["publish"]
        basic = None
        if publish:
            basic = (os.environ.get("GHCR_USER", ""), os.environ.get("GHCR_TOKEN", ""))
            if not all(basic):
                raise MirrorError("publish needs GHCR_USER and GHCR_TOKEN")
        registry = AuthRegistry(basic)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        for entry in entries:
            result = mirror(entry, registry, buildx, publish)
            lines = [f"### {entry['name']}: {result['state']}", "", f"- source: `{result['source']}`",
                     f"- digest: `{result['digest']}`", f"- target: `{result['target']}`", ""]
            print("\n".join(lines), flush=True)
            if summary:
                with open(summary, "a", encoding="utf-8") as handle:
                    handle.write("\n".join(lines) + "\n")
    except (MirrorError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"mirror FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
