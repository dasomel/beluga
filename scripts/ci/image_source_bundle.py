#!/usr/bin/env python3
"""#777: download, verify, bundle and publish the sources of one Beluga image's distribution packages.

Input is the committed source list of the image. Which entries are taken:
- debezium-connect (Alpine): every package whose apk licence expression names a GPL, LGPL or AGPL identifier,
  including 'A OR GPL' dual licences. The source is the aports directory at the recorded commit and every file
  in the APKBUILD's sha512sums.
- flink (Ubuntu) and dbt (Debian): ALL listed source packages, Built-Using ones included, because the dpkg
  database holds no licence data per package. The source is the .dsc and every file it names.

Every file is checked against a checksum from the source's own metadata. A GAP entry, a missing file or a
mismatch fails the run; no partial bundle is written. PGP signatures are not verified. Downloaded files are
hashed and archived, never extracted or run. Stdlib only; run with `python3 -I`.

check-image compares the list with the package database of the pinned image (amd64 and arm64).
The bundle is a deterministic tar (INDEX.tsv, SHA256SUMS, sources/). 'publish' pushes it to the image's GHCR
repository under the tag source-sha256-<image index digest> and never replaces a tag that holds something else.
This is not a written source offer and not legal advice.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
import generate_image_source_manifests as generate  # noqa: E402  (stdlib only)
import image_source_manifests as lib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
USER_AGENT = "image-source-mirror"
SNAPSHOT = "https://snapshot.debian.org"
LAUNCHPAD = "https://api.launchpad.net/1.0/ubuntu/+archive/primary"
APORTS_API = "https://api.github.com/repos/alpinelinux/aports/git/trees"
APORTS_RAW = "https://raw.githubusercontent.com/alpinelinux/aports"
DISTFILES = "https://distfiles.alpinelinux.org/distfiles"
COPYLEFT = re.compile(r"^(A|L)?GPL-")
MAX_BUNDLE = 2 * 1024 ** 3
WORKERS = 3
ATTEMPTS = 5
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
ARTIFACT_TYPE = "application/vnd.beluga.image-source.v1"
BROKEN = (OSError, http.client.HTTPException)  # IncompleteRead and friends are not OSError
INDEX_COLUMNS = ("directory", "file", "size", "sha256", "url", "packages", "platforms")


def fail(message):
    raise lib.ManifestError(message)


class Net:
    """All network access. Tests replace `open`."""

    def open(self, request):
        return urllib.request.urlopen(request, timeout=600)

    def request(self, url, method="GET", headers=None, data=None, ok=(200,), missing=False):
        """An open response, or None for a 404 when `missing` is allowed. Retries 429, 5xx and broken connections."""
        for attempt in range(1, ATTEMPTS + 1):
            request = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT})
            for key, value in (headers or {}).items():
                request.add_unredirected_header(key, value)  # never forward a token to another host
            if data is not None and hasattr(data, "seek"):
                data.seek(0)
            try:
                response = self.open(request)
                if response.status not in ok:
                    fail(f"{method} {url}: expected {ok}, got {response.status}")
                return response
            except urllib.error.HTTPError as error:
                if error.code == 404 and missing:
                    error.close()
                    return None
                if attempt == ATTEMPTS or not (error.code == 429 or error.code >= 500):
                    fail(f"{method} {url}: expected {ok}, got {error.code}")
                error.close()
                delay = error.headers.get("Retry-After", "") if error.headers else ""
                self.sleep(int(delay) if delay.isdigit() else 5 * attempt)
            except BROKEN as error:
                if attempt == ATTEMPTS:
                    fail(f"{method} {url}: request failed: {error!r}")
                self.sleep(5 * attempt)

    def sleep(self, seconds):
        time.sleep(min(seconds, 120))

    def read(self, url, headers=None, missing=False):
        """The body, or None for a 404 when `missing` is allowed."""
        for attempt in range(1, ATTEMPTS + 1):
            try:
                response = self.request(url, headers=headers, missing=missing)
                if response is None:
                    return None
                with response:
                    return response.read()
            except BROKEN as error:
                if attempt == ATTEMPTS:
                    fail(f"GET {url}: read failed: {error!r}")
                self.sleep(5 * attempt)

    def json(self, url, headers=None):
        try:
            return json.loads(self.read(url, headers))
        except ValueError as error:
            fail(f"{url}: expected JSON: {error}")

    def size(self, url):
        with self.request(url, method="HEAD") as response:
            length = response.headers.get("Content-Length", "")
        if not length.isdigit():
            fail(f"HEAD {url}: expected a Content-Length, got {length!r}")
        return int(length)


def safe_name(name, where):
    """A single path component. Names come from third parties."""
    if not re.fullmatch(r"[A-Za-z0-9_+~%.,=@-]+", name) or name in (".", ".."):
        fail(f"{where}: unsafe file name {name!r}")
    return name


def source_file(name, url, size, checks):
    """checks: (hashlib algorithm or 'gitblob', hex digest) pairs; at least one."""
    return {"name": name, "url": url, "size": size, "checks": list(checks)}


def verify(path, item):
    size = path.stat().st_size
    if item["size"] is not None and size != item["size"]:
        fail(f"{item['url']}: size: expected {item['size']}, got {size}")
    hashes = {algo: hashlib.sha1(b"blob %d\0" % size) if algo == "gitblob" else hashlib.new(algo)
              for algo, _ in item["checks"]}
    if not hashes:
        fail(f"{item['url']}: no checksum to verify against")
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            for digest in hashes.values():
                digest.update(block)
    for algo, expected in item["checks"]:
        if hashes[algo].hexdigest() != expected:
            fail(f"{item['url']}: {algo}: expected {expected}, got {hashes[algo].hexdigest()}")


# --- selection (offline) ---------------------------------------------------------------------------------------

def selection(root, image):
    """Sorted source entries: {key, directory, packages, platforms, ...}. Validates every committed list first."""
    lib.check_repository(root)
    alpine = image == "debezium-connect"
    path = root / (lib.APK_MANIFEST if alpine else f"docs/image-sources/{image}.tsv")
    _, rows = lib.read_manifest(path, lib.APK_COLUMNS if alpine else lib.DPKG_COLUMNS)
    if alpine:
        release = {re.sub(r"^(\d+\.\d+)\..*", r"v\1", r["version"]) for r in rows if r["package"] == "alpine-release"}
        if len(release) != 1:
            fail(f"{path}: alpine-release: expected one Alpine branch, got {sorted(release)}")
        branch = release.pop()
        rows = [r for r in rows if any(COPYLEFT.match(i) for i in lib.license_ids(r["license"], r["package"]))]
    entries = {}
    for row in rows:
        if row["source_url"].startswith("GAP:"):
            fail(f"{path}: package {row['package']!r}: expected a source location, got {row['source_url']!r}")
        key = ((row["origin"], row["version"], row["aports_commit"]) if alpine
               else (row["source_package"], row["source_version"]))
        entry = entries.setdefault(key, {"key": key, "packages": set(), "platforms": set(), "listed": set()})
        entry["packages"].add(row["package"])
        entry["platforms"].update(row["platforms"].split(","))
        if alpine:
            entry["branch"] = branch
            entry["listed"].update(u for u in row["source_url"].split(" ") if u.startswith(DISTFILES + "/"))
    if not entries:
        fail(f"{path}: expected at least one source to mirror, got none")
    for key, entry in entries.items():
        parts = [key[0], key[1], *(c[:12] for c in key[2:])]
        entry["directory"] = safe_name("_".join(parts).replace(":", "%3a"), str(path))
    return [entries[k] for k in sorted(entries)]


def check_image(root, name):
    """The list must be what the pinned image holds, since the bundle is tagged with that image's digest.
    Offline checks cannot tell: a list may be regenerated for a newer build before the pin moves."""
    alpine = name == "debezium-connect"
    columns = [c for c in (lib.APK_COLUMNS if alpine else lib.DPKG_COLUMNS) if c not in ("apkbuild_url", "source_url")]
    path = root / (lib.APK_MANIFEST if alpine else f"docs/image-sources/{name}.tsv")
    _, rows = lib.read_manifest(path, lib.APK_COLUMNS if alpine else lib.DPKG_COLUMNS)
    image = generate.Image(name)
    if image.digest != lib.pinned_digest(root, name):
        fail(f"{name}: check-image reads the pins of {generate.ROOT}, not of {root}")
    database, parse = (("lib/apk/db/installed", lib.apk_packages) if alpine
                       else ("var/lib/dpkg/status", generate.dpkg_packages))
    held = generate.merge({p: parse(image.file(p, database), f"{name} {p}") for p in lib.PLATFORMS})
    want, got = ({tuple(r[c] for c in columns) for r in side} for side in (rows, held))
    if want != got:
        fail(f"{path}: expected the packages of {lib.IMAGES[name][1]}@{image.digest}; only in the list: "
             f"{sorted(want - got)[:5]}; only in the image: {sorted(got - want)[:5]}")
    return len(rows)


# --- resolution: the files of one source entry ------------------------------------------------------------------

def dsc_checksums(text, where):
    block = re.search(r"(?m)^Checksums-Sha256:[ \t]*\n((?:[ \t].*\n)+)", text)
    found = re.findall(r"(?m)^[ \t]+([0-9a-f]{64})[ \t]+(\d+)[ \t]+(\S+)[ \t]*$", block[1]) if block else []
    if not found:
        fail(f"{where}: expected a Checksums-Sha256 section")
    return {safe_name(name, where): (digest, int(size)) for digest, size, name in found}


def debian_files(net, entry):
    source, version = entry["key"]
    url = (f"{SNAPSHOT}/mr/package/{urllib.parse.quote(source, safe='+~.-')}/"
           f"{urllib.parse.quote(version, safe='+~.-:')}/srcfiles?fileinfo=1")
    listing = net.json(url)
    known = {}  # name -> [(archive is not debian, sha1, size)]
    for sha1, infos in listing.get("fileinfo", {}).items():
        if not re.fullmatch(r"[0-9a-f]{40}", sha1):
            fail(f"{url}: expected SHA-1 file ids, got {sha1!r}")
        for info in infos:
            known.setdefault(info["name"], []).append((info.get("archive_name") != "debian", sha1, info["size"]))
    wanted = f"{source}_{version.split(':', 1)[-1]}.dsc"
    if wanted not in known:
        fail(f"{url}: expected {wanted}, got {sorted(known)}")
    _, sha1, size = min(known[wanted])
    body = net.read(f"{SNAPSHOT}/file/{sha1}")
    if hashlib.sha1(body).hexdigest() != sha1:
        fail(f"{SNAPSHOT}/file/{sha1}: sha1 does not match its content")
    files = [source_file(safe_name(wanted, url), f"{SNAPSHOT}/file/{sha1}", size,
                         [("sha256", hashlib.sha256(body).hexdigest())])]
    for name, (sha256, length) in sorted(dsc_checksums(body.decode(errors="replace"), wanted).items()):
        candidates = sorted({c for c in known.get(name, []) if c[2] == length})
        if not candidates:
            fail(f"{url}: {name} of {length} bytes is named by {wanted} but snapshot.debian.org lists no such file")
        item = source_file(name, f"{SNAPSHOT}/file/{candidates[0][1]}", length, [("sha256", sha256)])
        item["alternatives"] = [f"{SNAPSHOT}/file/{c[1]}" for c in candidates[1:]]
        files.append(item)
    return files


def ubuntu_files(net, entry):
    source, version = entry["key"]
    query = urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": source, "version": version,
                                    "exact_match": "true"})
    published = net.json(f"{LAUNCHPAD}?{query}").get("entries")
    if not published:
        fail(f"{LAUNCHPAD}?{query}: expected a publication of {source} {version}, got none")
    url = f"{published[0]['self_link']}?ws.op=sourceFileUrls&include_meta=true"
    if not url.startswith(LAUNCHPAD + "/"):
        fail(f"{url}: expected a link below {LAUNCHPAD}")
    files = []
    for info in net.json(url):
        name = safe_name(urllib.parse.unquote(info["url"].rsplit("/", 1)[-1]), url)
        if not info["url"].startswith("https://launchpad.net/"):
            fail(f"{url}: {name}: expected a launchpad.net URL, got {info['url']!r}")
        files.append(source_file(name, info["url"], info["size"], [("sha256", info["sha256"])]))
    dsc = [f for f in files if f["name"] == f"{source}_{version.split(':', 1)[-1]}.dsc"]
    if len(dsc) != 1:
        fail(f"{url}: expected one .dsc, got {[f['name'] for f in files]}")
    body = net.read(dsc[0]["url"])
    if hashlib.sha256(body).hexdigest() != dsc[0]["checks"][0][1]:
        fail(f"{dsc[0]['url']}: sha256 does not match the Launchpad metadata")
    listed = {f["name"]: (f["checks"][0][1], f["size"]) for f in files}
    for name, expected in dsc_checksums(body.decode(errors="replace"), dsc[0]["name"]).items():
        if listed.get(name) != expected:
            fail(f"{url}: {name}: the .dsc says {expected}, Launchpad says {listed.get(name)}")
    return sorted(files, key=lambda f: f["name"])


def alpine_files(net, entry):
    origin, version, commit = entry["key"]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        fail(f"{origin}: aports commit: expected 40 hex, got {commit!r}")
    token = os.environ.get("GITHUB_TOKEN")
    directory = f"main/{safe_name(origin, origin)}"
    url = f"{APORTS_API}/{commit}:{directory}?recursive=1"
    tree = net.json(url, {"Authorization": f"Bearer {token}"} if token else None)
    if tree.get("truncated") or not tree.get("tree"):
        fail(f"{url}: expected a complete file listing")
    files, links = {}, {}
    for node in tree["tree"]:
        if node["type"] == "tree":
            continue
        if node["type"] != "blob" or node["mode"] not in ("100644", "100755", "120000"):
            fail(f"{url}: {node['path']}: expected a regular file, got mode {node['mode']}")
        name = "/".join(safe_name(p, url) for p in node["path"].split("/"))
        item = source_file(name, f"{APORTS_RAW}/{commit}/{directory}/{urllib.parse.quote(name)}",
                           node["size"], [("gitblob", node["sha"])])
        if node["mode"] == "120000":
            links[name] = node["sha"]
        else:
            files[name] = item
    # A symlink is stored as a copy of its target, so the bundle holds regular files only.
    for name, sha in links.items():
        url_of_link = f"{APORTS_RAW}/{commit}/{directory}/{urllib.parse.quote(name)}"
        body = net.read(url_of_link)
        if hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest() != sha:
            fail(f"{url_of_link}: content does not match the git blob")
        target = body.decode()
        if target not in files or target in links:
            fail(f"{url_of_link}: expected a link to a file in the same listing, got {target!r}")
        files[name] = dict(files[target], name=name, checks=list(files[target]["checks"]))
    if "APKBUILD" not in files:
        fail(f"{url}: expected an APKBUILD")
    body = net.read(files["APKBUILD"]["url"])
    if hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest() != files["APKBUILD"]["checks"][0][1]:
        fail(f"{files['APKBUILD']['url']}: content does not match the git blob")
    text = body.decode()
    pkgver = re.search(r"(?m)^pkgver=([\w.]+)\s*$", text)
    pkgrel = re.search(r"(?m)^pkgrel=(\d+)\s*$", text)
    if not (pkgver and pkgrel) or f"{pkgver[1]}-r{pkgrel[1]}" != version:
        fail(f"{files['APKBUILD']['url']}: pkgver-pkgrel: expected {version}")
    block = re.search(r'(?ms)^sha512sums="(.*?)"', text)
    sums = re.findall(r"(?m)^([0-9a-f]{128})\s+(\S+)\s*$", block[1]) if block else []
    if not sums and re.search(r"(?m)^source=", text) and not re.search(r"""(?m)^source=(""|'')?\s*$""", text):
        fail(f"{files['APKBUILD']['url']}: APKBUILD has source= but no readable sha512sums")
    remote = set()
    for digest, name in sums:
        safe_name(name, files["APKBUILD"]["url"])
        if name in files:
            files[name]["checks"].append(("sha512", digest))
            continue
        link = f"{DISTFILES}/{entry['branch']}/{urllib.parse.quote(name)}"
        remote.add(link)
        files[name] = source_file(name, link, None, [("sha512", digest)])
    if not entry["listed"] <= remote:
        fail(f"{origin} {version}: the manifest lists distfiles the APKBUILD does not: {sorted(entry['listed'] - remote)}")
    return [files[n] for n in sorted(files)]


RESOLVERS = {"debezium-connect": alpine_files, "flink": ubuntu_files, "dbt": debian_files}


def resolve(net, root, image, workers=WORKERS):
    entries = selection(root, image)
    with ThreadPoolExecutor(workers) as pool:
        for entry, files in zip(entries, pool.map(lambda e: RESOLVERS[image](net, e), entries)):
            entry["files"] = files
        unknown = [f for e in entries for f in e["files"] if f["size"] is None]
        for item, size in zip(unknown, pool.map(lambda f: net.size(f["url"]), unknown)):
            item["size"] = size
    total = sum(f["size"] for e in entries for f in e["files"])
    if total > MAX_BUNDLE:
        fail(f"{image}: sources are {total} bytes, over the {MAX_BUNDLE} byte limit of one bundle")
    return entries, total


# --- download and bundle ----------------------------------------------------------------------------------------

def download(net, item, target):
    """Verified copy of the file at `target`. An existing file is only kept when it verifies."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        try:
            verify(target, item)
            return
        except lib.ManifestError:
            target.unlink()
    partial = target.with_name(target.name + ".part")
    problem = None
    urls = [item["url"], *item.get("alternatives", [])]
    for attempt in range(ATTEMPTS):
        url = urls[attempt % len(urls)]
        try:
            with net.request(url) as response, partial.open("wb") as handle:
                written = 0
                for block in iter(lambda: response.read(1 << 20), b""):
                    written += len(block)
                    if written > item["size"]:
                        fail(f"{url}: size: expected {item['size']}, got more")
                    handle.write(block)
            verify(partial, dict(item, url=url))
            partial.replace(target)
            item["url"] = url
            return
        except (*BROKEN, lib.ManifestError) as error:
            problem = repr(error)
            net.sleep(5 * (attempt + 1))
    partial.unlink(missing_ok=True)
    fail(f"{item['url']}: {problem}")


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def add_member(tar, name, size, handle):
    member = tarfile.TarInfo(name)
    member.size, member.mode, member.mtime = size, 0o644, 0
    tar.addfile(member, handle)


def build(net, root, image, out, workers=WORKERS):
    """out/files/ holds the downloads, out/<image>-sources.tar the bundle. Returns (bundle, entries, source bytes)."""
    entries, total = resolve(net, root, image, workers)
    jobs = [(item, out / "files" / e["directory"] / item["name"]) for e in entries for item in e["files"]]
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(lambda job: download(net, *job), jobs))
    members, lines = [], ["\t".join(INDEX_COLUMNS)]
    for entry in entries:
        for item in entry["files"]:
            path = out / "files" / entry["directory"] / item["name"]
            name = f"sources/{entry['directory']}/{item['name']}"
            digest = sha256_file(path)
            members.append((name, path, digest))
            lines.append("\t".join((entry["directory"], item["name"], str(path.stat().st_size), digest, item["url"],
                                    ",".join(sorted(entry["packages"])), ",".join(sorted(entry["platforms"])))))
    index = ("\n".join(lines) + "\n").encode()
    sums = "".join(f"{digest}  {name}\n" for name, digest in
                   sorted([("INDEX.tsv", hashlib.sha256(index).hexdigest()), *((n, d) for n, _, d in members)])).encode()
    bundle = out / f"{image}-sources.tar"
    partial = bundle.with_name(bundle.name + ".part")
    with tarfile.open(partial, "w", format=tarfile.GNU_FORMAT) as tar:
        add_member(tar, "INDEX.tsv", len(index), io.BytesIO(index))
        add_member(tar, "SHA256SUMS", len(sums), io.BytesIO(sums))
        for name, path, _ in sorted(members):
            with path.open("rb") as handle:
                add_member(tar, name, path.stat().st_size, handle)
    partial.replace(bundle)
    return bundle, entries, total


# --- publish ----------------------------------------------------------------------------------------------------

def tag_for(digest):
    return "source-" + digest.replace(":", "-")


def oci_manifest(image, digest, layer_digest, layer_size):
    """Deterministic: no timestamp and no commit, so an unchanged bundle gives the same manifest."""
    empty = b"{}"
    body = {
        "schemaVersion": 2, "mediaType": OCI_MANIFEST, "artifactType": ARTIFACT_TYPE,
        "config": {"mediaType": "application/vnd.oci.empty.v1+json", "digest":
                   "sha256:" + hashlib.sha256(empty).hexdigest(), "size": len(empty)},
        "layers": [{"mediaType": "application/x-tar", "digest": layer_digest, "size": layer_size,
                    "annotations": {"org.opencontainers.image.title": f"{image}-sources.tar"}}],
        "annotations": {"org.opencontainers.image.source": "https://github.com/dasomel/beluga",
                        "org.opencontainers.image.description":
                        f"Sources of distribution packages in {lib.IMAGES[image][1]}@{digest}"},
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def publish(net, root, image, bundle, user, password):
    """'published' or 'unchanged'. Fails when the tag holds other content."""
    digest = lib.pinned_digest(root, image)
    repository = lib.IMAGES[image][1].removeprefix("ghcr.io/")
    tag = tag_for(digest)
    basic = base64.b64encode(f"{user}:{password}".encode()).decode()
    token = net.json(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{repository}:pull,push",
                     {"Authorization": f"Basic {basic}"})["token"]
    auth = {"Authorization": f"Bearer {token}"}
    base = f"https://ghcr.io/v2/{repository}"
    layer_digest, layer_size = "sha256:" + sha256_file(bundle), bundle.stat().st_size
    manifest = oci_manifest(image, digest, layer_digest, layer_size)

    def current():
        # Every manifest and index type: GHCR answers 404 for a tag holding a type that is not accepted,
        # which would read as "tag absent". Whatever comes back and is not our manifest counts as different.
        return net.read(f"{base}/manifests/{tag}", headers=dict(auth, Accept=generate.ACCEPT), missing=True)

    existing = current()
    if existing is not None:
        if existing != manifest:
            fail(f"{base}/manifests/{tag}: the tag exists with other content (sha256:"
                 f"{hashlib.sha256(existing).hexdigest()}, this build sha256:{hashlib.sha256(manifest).hexdigest()}); "
                 "not overwritten. A maintainer must delete that package version first if it has to be replaced")
        return "unchanged"

    def push_blob(blob_digest, size, data):
        found = net.request(f"{base}/blobs/{blob_digest}", method="HEAD", headers=auth, missing=True)
        if found is not None:
            found.close()
            return
        with net.request(f"{base}/blobs/uploads/", method="POST", headers=auth, data=b"", ok=(202,)) as response:
            location = urllib.parse.urljoin("https://ghcr.io", response.headers["Location"])
        if not location.startswith("https://ghcr.io/"):
            fail(f"{base}/blobs/uploads/: expected an upload location on ghcr.io, got {location!r}")
        joiner = "&" if "?" in location else "?"
        net.request(f"{location}{joiner}digest={urllib.parse.quote(blob_digest)}", method="PUT", data=data, ok=(201,),
                    headers=dict(auth, **{"Content-Type": "application/octet-stream",
                                          "Content-Length": str(size)})).close()

    push_blob("sha256:" + hashlib.sha256(b"{}").hexdigest(), 2, b"{}")
    with bundle.open("rb") as handle:
        push_blob(layer_digest, layer_size, handle)
    if current() is not None:
        fail(f"{base}/manifests/{tag}: the tag appeared during the upload; not overwritten")
    net.request(f"{base}/manifests/{tag}", method="PUT", data=manifest, ok=(201,),
                headers=dict(auth, **{"Content-Type": OCI_MANIFEST})).close()
    if current() != manifest:
        fail(f"{base}/manifests/{tag}: expected the pushed manifest when read back")
    return "published"


def main(argv=None, net=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("digest", "select", "check-image", "estimate", "build", "publish"))
    parser.add_argument("--image", choices=sorted(lib.IMAGES), required=True)
    parser.add_argument("--out", type=Path, help="build: work directory; publish: the directory build wrote")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    net = net or Net()
    try:
        if args.command in ("build", "publish") and not args.out:
            parser.error("--out is required")
        if args.command == "digest":
            print(lib.pinned_digest(args.root, args.image).split(":", 1)[1])
        elif args.command == "select":
            entries = selection(args.root, args.image)
            for entry in entries:
                print(entry["directory"])
            print(f"{args.image}: {len(entries)} sources selected")
        elif args.command == "check-image":
            print(f"{args.image}: {check_image(args.root, args.image)} list rows match the pinned image")
        elif args.command == "estimate":
            entries, total = resolve(net, args.root, args.image)
            print(f"{args.image}: {len(entries)} sources, {sum(len(e['files']) for e in entries)} files, "
                  f"{total} bytes by metadata")
        elif args.command == "build":
            bundle, entries, total = build(net, args.root, args.image, args.out)
            print(f"{args.image}: {len(entries)} sources, {sum(len(e['files']) for e in entries)} files, "
                  f"{total} source bytes; {bundle} {bundle.stat().st_size} bytes sha256:{sha256_file(bundle)}")
        else:
            user, password = os.environ.get("GITHUB_ACTOR"), os.environ.get("GITHUB_TOKEN")
            if not (user and password):
                fail("publish: GITHUB_ACTOR and GITHUB_TOKEN are required")
            result = publish(net, args.root, args.image, args.out / f"{args.image}-sources.tar", user, password)
            reference = f"{lib.IMAGES[args.image][1]}:{tag_for(lib.pinned_digest(args.root, args.image))}"
            print(f"{result}: {reference}")
    except (lib.ManifestError, *BROKEN, KeyError, TypeError, UnicodeDecodeError, tarfile.TarError) as error:
        print(f"image source bundle FAIL: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
