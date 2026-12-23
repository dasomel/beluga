#!/usr/bin/env python3
"""#777: a built debezium-connect image must match the committed SOURCES.tsv and licence texts.

usage: check-image-apk-coverage.py <image reference> --platform linux/amd64|linux/arm64
Reads the image with `docker run` (no network). --database and --licenses replace docker in tests.
Kept apart from smoke-debezium-connect.sh, which also runs against the previously pinned image.
"""
import argparse
import io
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import image_source_manifests as lib  # noqa: E402

IMAGE_DIR = "/usr/share/licenses/beluga"
REGENERATE = """The image and the committed manifest differ.
If <image> is the deployed pin (Debezium Connect Pin workflow), do not regenerate from it: the committed files are
normally newer than the pin, and regenerating would undo them. Pin the image that main published from them instead.
If <image> is a new build, regenerate the manifest from it (needs network):
  for each platform: docker run --rm --platform <platform> --entrypoint cat <image> /lib/apk/db/installed > <arch>.db
  python3 scripts/generate_image_source_manifests.py --only debezium-connect \\
    --apk-db linux/amd64=amd64.db --apk-db linux/arm64=arm64.db"""


def from_image(reference: str, platform: str, work: Path) -> tuple[str, Path]:
    run = ["docker", "run", "--rm", "--network", "none", "--platform", platform, "--entrypoint"]
    database = subprocess.run([*run, "cat", reference, "/lib/apk/db/installed"],
                              capture_output=True, check=True).stdout.decode()
    archive = subprocess.run([*run, "tar", reference, "-C", IMAGE_DIR, "-cf", "-", "."],
                             capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if member.isfile() and ".." not in Path(member.name).parts and not member.name.startswith("/"):
                target = work / member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(member).read())
    return database, work


def compare(root: Path, platform: str, database: str, shipped: Path) -> int:
    _, rows = lib.read_manifest(root / lib.APK_MANIFEST, lib.APK_COLUMNS)
    listed = {r["package"]: r for r in rows if platform in r["platforms"].split(",")}
    built = lib.apk_packages(database, "image apk database")
    for name, package in built.items():
        for identifier in sorted(lib.license_ids(package["license"], f"image package {name!r}")):
            if not (shipped / "spdx" / f"{identifier}.txt").is_file():
                raise lib.ManifestError(f"image package {name!r}: license {identifier!r}: expected "
                                        f"{IMAGE_DIR}/spdx/{identifier}.txt, got no file")
    problems = [f"package {n!r}: in the image, not in the manifest" for n in sorted(built.keys() - listed.keys())]
    problems += [f"package {n!r}: in the manifest, not in the image" for n in sorted(listed.keys() - built.keys())]
    for name in sorted(built.keys() & listed.keys()):
        problems += [f"package {name!r}: {field}: expected {listed[name][field]!r}, got {value!r}"
                     for field, value in built[name].items() if listed[name][field] != value]
    if problems:
        raise lib.ManifestError(f"{lib.APK_MANIFEST} ({platform}): " + "; ".join(problems))
    committed = root / lib.LICENSES
    want = {p.relative_to(committed): p.read_bytes() for p in committed.rglob("*") if p.is_file()}
    got = {p.relative_to(shipped): p.read_bytes() for p in shipped.rglob("*") if p.is_file()}
    differing = sorted(str(k) for k in want.keys() | got.keys() if want.get(k) != got.get(k))
    if differing:
        raise lib.ManifestError(f"{IMAGE_DIR}: expected the files of {lib.LICENSES}, differs in {differing}")
    return len(built)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", nargs="?")
    parser.add_argument("--platform", required=True, choices=lib.PLATFORMS)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--licenses", type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    if bool(args.image) == bool(args.database) or bool(args.database) != bool(args.licenses):
        parser.error("give either an image reference or both --database and --licenses")
    try:
        with tempfile.TemporaryDirectory() as work:
            database, shipped = (from_image(args.image, args.platform, Path(work)) if args.image
                                 else (args.database.read_text(), args.licenses))
            count = compare(args.root, args.platform, database, shipped)
    except subprocess.CalledProcessError as error:
        print(f"apk coverage FAIL: {' '.join(error.cmd)}: {error.stderr.decode(errors='replace')}", file=sys.stderr)
        return 1
    except (lib.ManifestError, OSError, UnicodeDecodeError, tarfile.TarError) as error:
        print(f"apk coverage FAIL: {error}\n{REGENERATE}", file=sys.stderr)
        return 1
    print(f"apk coverage OK: {count} packages on {args.platform}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
