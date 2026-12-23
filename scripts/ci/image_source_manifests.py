"""#777: shared parsing and offline rules for the licence texts and source manifests of the Beluga images.

Stdlib only. Unknown or unreadable input raises ManifestError naming the file, field, expected and actual.
The manifests list third-party locations Beluga does not control; they are not a written source offer.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

LICENSES = "images/debezium-connect/licenses"
APK_MANIFEST = f"{LICENSES}/SOURCES.tsv"
PIN_RECORD = "docs/image-sources/debezium-connect.pin"
APK_COLUMNS = ("package", "version", "license", "origin", "platforms", "aports_commit", "apkbuild_url", "source_url")
DPKG_COLUMNS = ("package", "version", "source_package", "source_version", "platforms", "source_url")
PLATFORMS = ("linux/amd64", "linux/arm64")
# image key -> (VERSIONS.md row name, repository)
IMAGES = {name: (row, f"ghcr.io/dasomel/beluga-{name}") for name, row in
          (("debezium-connect", "Beluga Debezium Connect"), ("flink", "Beluga Flink"), ("dbt", "Beluga dbt"))}
PUBLIC_DOMAIN = ("Public Domain", "Public-Domain")
TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+-]+)")


class ManifestError(Exception):
    pass


def license_ids(expression: str, where: str) -> set[str]:
    """SPDX identifiers and exceptions in an apk licence expression. Public Domain has no identifier."""
    text = expression
    for name in PUBLIC_DOMAIN:
        text = text.replace(name, "PUBLICDOMAIN")
    tokens, pos = [], 0
    while pos < len(text.rstrip()):
        match = TOKEN.match(text, pos)
        if not match:
            raise ManifestError(f"{where}: license: expected an SPDX expression, got {expression!r}")
        tokens.append(match.group(1))
        pos = match.end()
    ids, operand, depth = set(), True, 0
    for token in tokens:
        if operand and token == "(":
            depth += 1
        elif operand and token not in (")", "AND", "OR", "WITH"):
            if token != "PUBLICDOMAIN":
                ids.add(token)
            operand = False
        elif not operand and token in ("AND", "OR", "WITH"):
            operand = True
        elif not operand and token == ")" and depth:
            depth -= 1
        else:
            raise ManifestError(f"{where}: license: expected an SPDX expression, got {expression!r}")
    if operand or depth:
        raise ManifestError(f"{where}: license: expected an SPDX expression, got {expression!r}")
    return ids


def apk_packages(database: str, where: str) -> dict[str, dict]:
    """package -> version, license, origin, aports_commit from /lib/apk/db/installed."""
    packages = {}
    for block in database.split("\n\n"):
        if not block.strip():
            continue
        fields = {line[0]: line[2:] for line in block.splitlines() if line[1:2] == ":"}
        for key in "PVLoc":
            if not fields.get(key):
                raise ManifestError(f"{where}: package {fields.get('P', '?')!r}: apk field {key}: expected a value")
        if fields["P"] in packages:
            raise ManifestError(f"{where}: package {fields['P']!r}: listed twice")
        packages[fields["P"]] = {"version": fields["V"], "license": fields["L"], "origin": fields["o"],
                                 "aports_commit": fields["c"]}
    if not packages:
        raise ManifestError(f"{where}: expected an apk database, got no packages")
    return packages


def read_manifest(path: Path, columns: tuple) -> tuple[list[str], list[dict]]:
    """(comment lines, rows). Every row has every column and a source line."""
    if not path.is_file():
        raise ManifestError(f"{path}: expected a manifest, got no file")
    comments, rows, header, seen = [], [], None, set()
    for number, line in enumerate(path.read_text().splitlines(), 1):
        where = f"{path}:{number}"
        if line.startswith("#"):
            comments.append(line)
            continue
        cells = line.split("\t")
        if header is None:
            header = tuple(cells)
            if header != columns:
                raise ManifestError(f"{where}: header: expected {list(columns)}, got {cells}")
            continue
        if len(cells) != len(columns) or not all(cells):
            raise ManifestError(f"{where}: expected {len(columns)} non-empty columns, got {cells}")
        row = dict(zip(columns, cells))
        source = row["source_url"]
        if not (source.startswith("GAP: ") or all(u.startswith("https://") for u in source.split(" "))):
            raise ManifestError(f"{where}: source_url: expected https URLs or 'GAP: <reason>', got {source!r}")
        platforms = row["platforms"].split(",")
        if not set(platforms) <= set(PLATFORMS):
            raise ManifestError(f"{where}: platforms: expected some of {PLATFORMS}, got {platforms}")
        for platform in platforms:
            key = (row["package"], platform)
            if key in seen:
                raise ManifestError(f"{where}: package {row['package']!r}: listed twice for {platform}")
            seen.add(key)
        rows.append(row)
    for platform in PLATFORMS:
        if not any(platform in r["platforms"].split(",") for r in rows):
            raise ManifestError(f"{path}: platforms: expected rows for {platform}, got none")
    return comments, rows


def check_texts(directory: Path, rows: list[dict]) -> int:
    """The committed SPDX texts are exactly those the manifest needs, with matching checksums."""
    needed = set()
    for row in rows:
        needed |= license_ids(row["license"], f"package {row['package']!r}")
    sums_file = directory / "SHA256SUMS"
    if not sums_file.is_file() or not (directory / "README.md").is_file():
        raise ManifestError(f"{directory}: expected SHA256SUMS and README.md")
    sums = {}
    for line in sums_file.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (spdx/[A-Za-z0-9.+-]+\.txt)", line)
        if not match:
            raise ManifestError(f"{sums_file}: expected '<sha256>  spdx/<id>.txt', got {line!r}")
        sums[match.group(2)] = match.group(1)
    files = {f"spdx/{p.name}" for p in (directory / "spdx").glob("*")}
    for identifier in sorted(needed):
        if f"spdx/{identifier}.txt" not in files:
            raise ManifestError(f"{directory}: license {identifier!r}: expected spdx/{identifier}.txt, got no file")
    expected = {f"spdx/{i}.txt" for i in needed}
    if files != expected or set(sums) != expected:
        raise ManifestError(f"{sums_file}: expected exactly the {len(expected)} needed texts, got extra or unlisted "
                            f"{sorted((files | set(sums)) - expected) + sorted(files ^ set(sums))}")
    for name, digest in sorted(sums.items()):
        actual = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        if actual != digest:
            raise ManifestError(f"{directory / name}: sha256: expected {digest}, got {actual}")
    return len(needed)


def pinned_digest(root: Path, name: str) -> str:
    """The one index digest VERSIONS.md pins for a Beluga image."""
    row_name, repository = IMAGES[name]
    rows = [line for line in (root / "VERSIONS.md").read_text().splitlines() if line.startswith(f"| {row_name} |")]
    found = {d for row in rows for d in re.findall(re.escape(repository) + r":[\w.-]+@(sha256:[0-9a-f]{64})", row)}
    if len(rows) != 1 or len(found) != 1:
        raise ManifestError(f"VERSIONS.md: row {row_name!r}: expected one row with one pinned digest, "
                            f"got {len(rows)} rows and {sorted(found)}")
    return found.pop()


def check_named_digest(root: Path, path: Path, comments: list[str], name: str) -> None:
    expected = f"# read-from: {IMAGES[name][1]}@{pinned_digest(root, name)}"
    named = [c for c in comments if c.startswith("# read-from: ")]
    if named != [expected]:
        raise ManifestError(f"{path}: read-from: expected {expected!r} (the VERSIONS.md pin), got {named}; "
                            "regenerate with scripts/generate_image_source_manifests.py")


def pin_record(digest: str, built: list[str], manifest_sha: str) -> str:
    """Text of the Debezium pin record. With built databases the pinned image was not read, so it says 'pinned'."""
    verb = "pinned" if built else "read-from"
    return "\n".join([
        f"# Which image {APK_MANIFEST} belongs to. Kept outside the image so a re-pin does not rebuild it.",
        f"# {verb}: {IMAGES['debezium-connect'][1]}@{digest}", *built,
        f"# manifest-sha256: {manifest_sha}"]) + "\n"


def check_pin_record(root: Path, record: Path, lines: list[str]) -> None:
    """Either 'read-from' the pin, or 'pinned' plus one built database per platform (--apk-db)."""
    if not any(x.startswith(("# pinned: ", "# built-db: ")) for x in lines):
        check_named_digest(root, record, lines, "debezium-connect")
        return
    expected = f"# pinned: {IMAGES['debezium-connect'][1]}@{pinned_digest(root, 'debezium-connect')}"
    named = [x for x in lines if x.startswith(("# pinned: ", "# read-from: "))]
    if named != [expected]:
        raise ManifestError(f"{record}: pinned: expected only {expected!r} (no read-from line), got {named}")
    built = [x for x in lines if x.startswith("# built-db: ")]
    matches = [re.fullmatch(r"# built-db: (\S+) sha256:[0-9a-f]{64}", x) for x in built]
    if sorted(m[1] for m in matches if m) != sorted(PLATFORMS) or len(built) != len(PLATFORMS):
        raise ManifestError(f"{record}: built-db: expected one sha256 line for each of {PLATFORMS}, got {built}")


def check_repository(root: Path) -> dict[str, int]:
    """Every offline rule. Returns coverage counts."""
    _, rows = read_manifest(root / APK_MANIFEST, APK_COLUMNS)
    counts = {"debezium-connect manifest rows": len(rows), "licence texts": check_texts(root / LICENSES, rows),
              "debezium-connect gaps": sum(r["source_url"].startswith("GAP:") for r in rows)}
    # The in-image manifest names no digest (a re-pin must not change the image); this record does.
    record = root / PIN_RECORD
    if not record.is_file():
        raise ManifestError(f"{record}: expected the pin record, got no file")
    lines = record.read_text().splitlines()
    check_pin_record(root, record, lines)
    actual = hashlib.sha256((root / APK_MANIFEST).read_bytes()).hexdigest()
    if f"# manifest-sha256: {actual}" not in lines:
        raise ManifestError(f"{record}: manifest-sha256: expected {actual} (of {APK_MANIFEST}), got "
                            f"{[c for c in lines if c.startswith('# manifest-sha256: ')]}; regenerate")
    for name in ("flink", "dbt"):
        path = root / f"docs/image-sources/{name}.tsv"
        comments, rows = read_manifest(path, DPKG_COLUMNS)
        check_named_digest(root, path, comments, name)
        used = sum("Built-Using: " in r["package"] for r in rows)
        counts[f"{name} package rows"] = len(rows) - used
        counts[f"{name} built-using source rows"] = used
        counts[f"{name} gaps"] = sum(r["source_url"].startswith("GAP:") for r in rows)
    return counts
