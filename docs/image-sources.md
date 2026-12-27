# Sources of the distribution packages in the Beluga images

English | [한국어](image-sources-ko.md)

Beluga hosts a copy of the sources of distribution packages in three of its images, on GHCR in the same repository as the
image. This page says where they are, how to fetch them and what they do not cover. It is not a written source offer and
not legal advice, and it has not been assessed whether this meets the conditions of the GPL, the LGPL or any other
licence.

## Where

`ghcr.io/dasomel/beluga-<image>:source-sha256-<hex>`, where `<hex>` is the index digest of the image the sources belong
to (the digest in [VERSIONS.md](../VERSIONS.md)). One OCI artifact with one layer, `<image>-sources.tar`.

A bundle exists for an image digest only after the [Image Source Mirror](../.github/workflows/image-source-mirror.yml)
workflow has run on `main` for it. Digests that were pinned before that workflow existed, or published but never pinned,
have no bundle.

## Fetch

With [ORAS](https://oras.land):

```bash
digest=sha256:<hex>   # the image index digest in VERSIONS.md
oras pull "ghcr.io/dasomel/beluga-dbt:source-${digest/:/-}"
mkdir sources && tar -xf dbt-sources.tar -C sources
(cd sources && sha256sum -c SHA256SUMS)
```

With `curl` and `jq` only:

```bash
digest=sha256:<hex>   # the image index digest in VERSIONS.md
repo=dasomel/beluga-dbt
token=$(curl -fsS "https://ghcr.io/token?scope=repository:$repo:pull" | jq -r .token)
layer=$(curl -fsS -H "Authorization: Bearer $token" -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
  "https://ghcr.io/v2/$repo/manifests/source-${digest/:/-}" | jq -r '.layers[0].digest')
curl -fsSL -H "Authorization: Bearer $token" -o dbt-sources.tar "https://ghcr.io/v2/$repo/blobs/$layer"
```

Inside: `INDEX.tsv` (directory, file, size, sha256, upstream URL, binary packages, platforms), `SHA256SUMS` and
`sources/<source package>_<version>[_<aports commit>]/`.

## What is in it

| Image | Selection | Files per source | Checked against | Measured bundle size |
|---|---|---|---|---|
| `beluga-debezium-connect` (Alpine) | packages whose apk licence expression names a GPL, LGPL or AGPL identifier, dual licences included (30 sources) | the `aports` directory at the recorded commit and every file in the APKBUILD's `sha512sums` (distfiles.alpinelinux.org) | git blob ids, APKBUILD SHA-512 | 81,100,800 bytes |
| `beluga-flink` (Ubuntu) | **all** listed source packages (93) | the `.dsc` and every file Launchpad lists for the publication | Launchpad SHA-256, `.dsc` | 383,354,880 bytes |
| `beluga-dbt` (Debian) | **all** listed source packages, `Built-Using` sources included (126) | the `.dsc` and every file it names (snapshot.debian.org) | `.dsc` SHA-256 | 408,893,440 bytes |

Sizes are of local builds on 2026-12-27 from the lists committed then.

The dpkg database holds no licence data per package, so the Ubuntu and Debian bundles take every source rather than
guess. A symlink in an `aports` directory is stored as a copy of its target.

## What is not in it

- Anything that is not a distribution package: the Java runtime (Temurin, GPL-2.0 with Classpath Exception) in the Flink
  and Debezium Connect images, Java libraries (jars) and native libraries inside them, the Python interpreter and Python
  wheels in the dbt image, and other files copied into the upstream base images.
- `beluga-manager-web`, `beluga-manager-domain-api` and every third-party image the platform pulls.
- Alpine packages whose licence expression names no GPL-family identifier.

One sentence elsewhere is out of date. `/usr/share/licenses/beluga/README.md` in the Debezium Connect image
([repository copy](../images/debezium-connect/licenses/README.md)) still says Beluga "ships and mirrors no source code".
Beluga now mirrors the sources described here. The file is compared byte for byte with the pinned image, so it is
corrected at the next Debezium Connect image change, together with the re-pin.
- PGP signatures are **not verified**. `.asc` files that a `.dsc` names are included as data. The checksums come from the
  same upstream services as the files, fetched over TLS.

## How it is built

`scripts/ci/image_source_bundle.py` (stdlib only):

```bash
python3 -I scripts/ci/image_source_bundle.py select --image dbt        # offline
python3 -I scripts/ci/image_source_bundle.py check-image --image dbt   # list equals the pinned image (network)
python3 -I scripts/ci/image_source_bundle.py build --image dbt --out /tmp/sources
```

For `debezium-connect`, set `GITHUB_TOKEN` to avoid the anonymous rate limit of the GitHub API.

- A missing file, a `GAP:` entry, a wrong checksum or size, or a total over 2 GiB fails the run; nothing is published.
- The tar is deterministic (sorted names, zero timestamps) and the manifest has no timestamp, so the same list gives the
  same artifact. A run that finds the same artifact does nothing.
- A tag that holds other content is **not overwritten**; the run fails. This happens if the list or the script changes
  the bundle for an image digest that already has one. A maintainer then has to delete that package version on GHCR
  and run the workflow again. Two commits that change the list for one image digest in quick succession end the same way:
  the run that publishes first wins.
- Before publishing, `check-image` compares the list with the package database of the pinned image on amd64 and arm64.
  After a Debezium Connect manifest has been regenerated for a newer build (`--apk-db`), this fails until the chart pins
  that build.
- Pull requests only check the lists offline. The workflow publishes from `main` only. A read-only job builds the bundle;
  a second job, the only one with `packages: write`, verifies its checksum and publishes it. Publishing runs are
  serialised per image and image digest.

If upstream removes a file before the first publication of a bundle, the run fails and the source has to be found
elsewhere. Once published, the copy does not depend on upstream. Do not delete old `source-*` versions while the image
with that digest is still distributed.
