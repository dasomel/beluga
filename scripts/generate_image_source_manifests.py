#!/usr/bin/env python3
"""#777: regenerate the licence texts and source manifests of the Beluga images (needs network).

Reads each image at the digest VERSIONS.md pins, through the registry API, for amd64 and arm64:
apk (debezium-connect) or dpkg (flink, dbt) database. Output is deterministic for the same digests.
A source location that cannot be confirmed is written as 'GAP: <reason>'; a failed request is an error.
--apk-db PLATFORM=FILE reads the Debezium packages from a built image's database instead (see
scripts/ci/check-image-apk-coverage.py); the pin record then says so.

Run with `python3 -I`. Downloaded layers are only read in memory, never extracted.
"""
import argparse
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import image_source_manifests as lib  # noqa: E402

SPDX_VERSION = "v3.29.0"
SPDX_COMMIT = "31ba1a50e5397e00a304dbadc76531740e89ee48"
APORTS = "https://raw.githubusercontent.com/alpinelinux/aports"
DISCLAIMER = ["# Third-party locations that Beluga does not control; they can change or disappear.",
              "# Not a written source offer and not legal advice."]
ACCEPT = ("application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, "
          "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json")


def fetch(url, headers=None, method="GET"):
    """Body, or None when the server says the resource does not exist."""
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "image-source-manifests"})
    for key, value in (headers or {}).items():
        request.add_unredirected_header(key, value)  # never forward the token to a blob store
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if attempt == 3:
                raise lib.ManifestError(f"{url}: expected 200 or 404, got {error.code}") from error
        except OSError as error:
            if attempt == 3:
                raise lib.ManifestError(f"{url}: request failed: {error}") from error


def required(url):
    body = fetch(url)
    if body is None:
        raise lib.ManifestError(f"{url}: expected a file, got 404")
    return body


class Image:
    def __init__(self, name):
        self.digest = lib.pinned_digest(ROOT, name)
        path = lib.IMAGES[name][1].removeprefix("ghcr.io/")
        token = json.loads(required(f"https://ghcr.io/token?scope=repository:{path}:pull"))["token"]
        self.base = f"https://ghcr.io/v2/{path}"
        self.headers = {"Authorization": f"Bearer {token}", "Accept": ACCEPT}

    def blob(self, kind, digest):
        body = fetch(f"{self.base}/{kind}/{digest}", self.headers)
        if body is None or "sha256:" + hashlib.sha256(body).hexdigest() != digest:
            raise lib.ManifestError(f"{self.base}/{kind}/{digest}: expected content with that digest")
        return body

    def file(self, platform, wanted):
        """The named file from the topmost layer that holds it."""
        os_name, arch = platform.split("/")
        index = json.loads(self.blob("manifests", self.digest))
        found = [m["digest"] for m in index.get("manifests", [])
                 if (m.get("platform", {}).get("os"), m.get("platform", {}).get("architecture")) == (os_name, arch)]
        if len(found) != 1:
            raise lib.ManifestError(f"{self.base}@{self.digest}: {platform}: expected one manifest, got {found}")
        directory, _, base = wanted.rpartition("/")
        for layer in reversed(json.loads(self.blob("manifests", found[0]))["layers"]):
            data = io.BytesIO(self.blob("blobs", layer["digest"]))
            with tarfile.open(fileobj=data, mode="r:*") as tar:
                for member in tar:
                    name = member.name.removeprefix("./").removeprefix("/")
                    if name == wanted and member.isfile():
                        return tar.extractfile(member).read().decode()
                    if name in (wanted, f"{directory}/.wh.{base}", f"{directory}/.wh..wh..opq"):
                        raise lib.ManifestError(f"{self.base}@{self.digest}: {wanted}: unreadable entry {name}")
        raise lib.ManifestError(f"{self.base}@{self.digest}: {platform}: expected {wanted}, got none")


def merge(per_platform):
    """{platform: {package: fields}} -> rows, one per distinct (package, fields), with its platforms."""
    merged = {}
    for platform, packages in per_platform.items():
        for name, fields in packages.items():
            merged.setdefault((name, tuple(sorted(fields.items()))), []).append(platform)
    return [{"package": name, **dict(fields), "platforms": ",".join(sorted(platforms))}
            for (name, fields), platforms in sorted(merged.items())]


def write(path, comments, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [*comments, "\t".join(columns), *("\t".join(r[c] for c in columns) for r in rows)]
    path.write_text("\n".join(lines) + "\n")


def alpine_sources(key, branch):
    """(origin, commit, version) -> APKBUILD URL and source_url cell."""
    origin, commit, version = key
    directory = f"{APORTS}/{commit}/main/{origin}"
    apkbuild = fetch(f"{directory}/APKBUILD")
    if apkbuild is None:
        return "GAP: no APKBUILD in aports main at this commit", "GAP: no APKBUILD in aports main at this commit"
    text = apkbuild.decode()
    pkgver = re.search(r"(?m)^pkgver=([\w.]+)\s*$", text)
    pkgrel = re.search(r"(?m)^pkgrel=(\d+)\s*$", text)
    if not (pkgver and pkgrel) or f"{pkgver[1]}-r{pkgrel[1]}" != version:
        raise lib.ManifestError(f"{directory}/APKBUILD: pkgver-pkgrel: expected {version}, got "
                                f"{pkgver and pkgver[1]}-r{pkgrel and pkgrel[1]}")
    block = re.search(r'(?ms)^sha512sums="(.*?)"', text)
    names = re.findall(r"(?m)^[0-9a-f]{128}\s+(\S+)\s*$", block[1]) if block else []
    tree = f"https://github.com/alpinelinux/aports/tree/{commit}/main/{origin}"
    if not names:
        if re.search(r"(?m)^source=", text) and not re.search(r"""(?m)^source=(""|'')?\s*$""", text):
            return f"{directory}/APKBUILD", "GAP: APKBUILD has source= but no readable sha512sums"
        return f"{directory}/APKBUILD", tree
    urls, missing, local = [], [], False
    for name in names:
        quoted = urllib.parse.quote(name)
        if fetch(f"{directory}/{quoted}", method="HEAD") is not None:
            local = True
            continue
        url = f"https://distfiles.alpinelinux.org/distfiles/{branch}/{quoted}"
        if fetch(url, method="HEAD") is None:
            missing.append(name)
        else:
            urls.append(url)
    if missing:
        return f"{directory}/APKBUILD", f"GAP: not on Alpine distfiles {branch}: {', '.join(missing)}"
    return f"{directory}/APKBUILD", " ".join(urls + ([tree] if local or not urls else []))


def debezium(overrides):
    built = []
    if overrides:
        databases = {}
        for platform, path in overrides.items():
            databases[platform] = Path(path).read_text()
            built.append(f"# built-db: {platform} sha256:{hashlib.sha256(Path(path).read_bytes()).hexdigest()}")
        digest = lib.pinned_digest(ROOT, "debezium-connect")
    else:
        image = Image("debezium-connect")
        digest = image.digest
        databases = {p: image.file(p, "lib/apk/db/installed") for p in lib.PLATFORMS}
    packages = {p: lib.apk_packages(text, f"{p} apk database") for p, text in databases.items()}
    release = {p: re.fullmatch(r"(\d+\.\d+)\.\d+-r\d+", packages[p].get("alpine-release", {}).get("version", ""))
               for p in packages}
    branches = {m[1] for m in release.values() if m}
    if len(branches) != 1 or not all(release.values()):
        raise lib.ManifestError(f"apk database: alpine-release: expected one Alpine branch, got {branches}")
    branch = f"v{branches.pop()}"
    rows = merge(packages)
    keys = sorted({(r["origin"], r["aports_commit"], r["version"]) for r in rows})
    with ThreadPoolExecutor(8) as pool:
        sources = dict(zip(keys, pool.map(lambda k: alpine_sources(k, branch), keys)))
    for row in rows:
        row["apkbuild_url"], row["source_url"] = sources[(row["origin"], row["aports_commit"], row["version"])]

    texts = ROOT / lib.LICENSES / "spdx"
    needed = sorted(set().union(*(lib.license_ids(r["license"], r["package"]) for r in rows)))
    with ThreadPoolExecutor(8) as pool:
        bodies = list(pool.map(lambda i: required(
            f"https://raw.githubusercontent.com/spdx/license-list-data/{SPDX_COMMIT}/text/{i}.txt"), needed))
    texts.mkdir(parents=True, exist_ok=True)
    for stale in texts.glob("*.txt"):
        stale.unlink()
    sums = []
    for identifier, body in zip(needed, bodies):
        (texts / f"{identifier}.txt").write_bytes(body)
        sums.append(f"{hashlib.sha256(body).hexdigest()}  spdx/{identifier}.txt\n")
    (ROOT / lib.LICENSES / "SHA256SUMS").write_text("".join(sums))

    manifest = ROOT / lib.APK_MANIFEST
    write(manifest, ["# Alpine packages of beluga-debezium-connect, from its apk database.", *DISCLAIMER,
                     f"# Licence texts: spdx/ (SPDX license-list-data {SPDX_VERSION}, commit {SPDX_COMMIT})."],
          lib.APK_COLUMNS, rows)
    record = ROOT / lib.PIN_RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("\n".join([
        f"# Which image {lib.APK_MANIFEST} was read from. Kept outside the image so a re-pin does not rebuild it.",
        f"# read-from: {lib.IMAGES['debezium-connect'][1]}@{digest}", *built,
        f"# manifest-sha256: {hashlib.sha256(manifest.read_bytes()).hexdigest()}"]) + "\n")


def dpkg_packages(status, where):
    packages = {}
    for block in status.split("\n\n"):
        fields = dict(re.findall(r"(?m)^([A-Za-z-]+): (.*)$", block))
        if not fields or fields.get("Status", "").split()[-1:] != ["installed"]:
            continue
        name, version = fields.get("Package"), fields.get("Version")
        source = re.fullmatch(r"(\S+)(?: \((\S+)\))?", fields.get("Source", name or ""))
        if not (name and version and source):
            raise lib.ManifestError(f"{where}: package {name!r}: expected Package, Version and Source")
        key = name if name not in packages else f"{name}:{fields.get('Architecture')}"
        packages[key] = {"version": version, "source_package": source[1], "source_version": source[2] or version}
        # Sources that went into the binary besides its own (static linking and the like) get their own rows.
        for field in ("Built-Using", "Static-Built-Using"):
            for entry in filter(None, (e.strip() for e in fields.get(field, "").split(","))):
                used = re.fullmatch(r"(\S+) \(= (\S+)\)", entry)
                if not used:
                    raise lib.ManifestError(f"{where}: package {name!r}: {field}: expected 'name (= version)', "
                                            f"got {entry!r}")
                packages[f"{key} ({field}: {used[1]} {used[2]})"] = {
                    "version": version, "source_package": used[1], "source_version": used[2]}
    if not packages:
        raise lib.ManifestError(f"{where}: expected a dpkg database, got no installed packages")
    return packages


def quote(value):
    return urllib.parse.quote(value, safe="+~.-:")


def debian_source(key):
    source, version = key
    path = f"{quote(source)}/{quote(version)}"
    body = fetch(f"https://snapshot.debian.org/mr/package/{path}/srcfiles")
    if body is None or not json.loads(body).get("result"):
        return "GAP: snapshot.debian.org lists no source files for this version"
    return f"https://snapshot.debian.org/package/{path}/"


def ubuntu_source(key):
    source, version = key
    query = urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": source, "version": version,
                                    "exact_match": "true"})
    body = fetch(f"https://api.launchpad.net/1.0/ubuntu/+archive/primary?{query}")
    if body is None or not json.loads(body).get("entries"):
        return "GAP: Launchpad lists no Ubuntu publication of this source version"
    return f"https://launchpad.net/ubuntu/+source/{quote(source)}/{quote(version)}"


def dpkg_image(name, distribution, lookup):
    image = Image(name)
    rows = merge({p: dpkg_packages(image.file(p, "var/lib/dpkg/status"), f"{name} {p}") for p in lib.PLATFORMS})
    keys = sorted({(r["source_package"], r["source_version"]) for r in rows})
    with ThreadPoolExecutor(8) as pool:
        sources = dict(zip(keys, pool.map(lookup, keys)))
    for row in rows:
        row["source_url"] = sources[(row["source_package"], row["source_version"])]
    write(ROOT / f"docs/image-sources/{name}.tsv",
          [f"# {distribution} packages of beluga-{name}, from its dpkg database. Nothing else in the image is listed.",
           *DISCLAIMER, f"# read-from: {lib.IMAGES[name][1]}@{image.digest}"], lib.DPKG_COLUMNS, rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=sorted(lib.IMAGES), action="append")
    parser.add_argument("--apk-db", action="append", default=[], metavar="PLATFORM=FILE")
    args = parser.parse_args()
    overrides = dict(item.split("=", 1) for item in args.apk_db if "=" in item)
    if args.apk_db and sorted(overrides) != sorted(lib.PLATFORMS):
        parser.error(f"--apk-db needs PLATFORM=FILE once for each of {lib.PLATFORMS}")
    selected = args.only or list(lib.IMAGES)
    try:
        if "debezium-connect" in selected:
            debezium(overrides)
        if "flink" in selected:
            dpkg_image("flink", "Ubuntu", ubuntu_source)
        if "dbt" in selected:
            dpkg_image("dbt", "Debian", debian_source)
    except (lib.ManifestError, OSError, tarfile.TarError, ValueError) as error:
        print(f"generate FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
