# Upstream image mirror

English | [한국어](image-mirror-ko.md)

## Why

`quay.io/debezium/connect:3.7.1.Final` is re-pushed almost daily (about 00:50 UTC) and quay.io deletes the superseded
index, so a digest pin to it returns 404 within a day. A node without the cached image then gets `ImagePullBackOff`
and CDC stops (#777). `.github/workflows/mirror-upstream-images.yml` copies the index to GHCR **unchanged**: nothing is
rebuilt, so the mirrored digest is the upstream digest, and a later upstream re-push cannot remove it.

Nothing is deployed from the mirror yet. The chart still pins `quay.io`; repointing it is a separate PR.

## How it works

- The list is `configs/mirror-images.json`: `name`, `source` (quay.io only), `tag`, `target`
  (`ghcr.io/dasomel/beluga-mirror-*` only).
- `scripts/ci/mirror_images.py` resolves the tag to a digest once, requires a multi-arch index with `linux/amd64` and
  `linux/arm64`, and copies by digest to `<target>:<tag>-<first 12 hex of the digest>`.
- `docker buildx imagetools create` returns a single source index byte for byte, but it may rewrite one when it finds
  extra attestations through referrers
  ([source, v0.39.1](https://github.com/docker/buildx/blob/v0.39.1/util/imagetools/create.go)). So its `--dry-run`
  output must hash to the source digest before anything is pushed, and the target is read back after the push.
- A target tag that already holds the digest is a no-op. A tag holding another digest, or a target that cannot be
  read, fails; nothing is overwritten.
- Publishing runs only on `main` (a push that changes the list or the workflow, or a manual dispatch). Pull requests
  run the resolve and dry-run checks without pushing. There is no schedule.

## Adopt a new upstream digest

1. Run the `Mirror Upstream Images` workflow on `main` (Actions, "Run workflow"). It mirrors what the tag points at now.
2. Take the `digest` and `target` lines from the job summary.
3. Confirm an anonymous pull works (below), then open a PR that changes the image reference in the chart and
   `VERSIONS.md` to `ghcr.io/dasomel/beluga-mirror-...:<tag>-<12 hex>@<digest>`.

A new version or a new image needs a reviewed change to the list; merging it runs the workflow.

## Verify provenance

The mirrored digest is the SHA-256 of the manifest bytes, so it identifies the same content as upstream:

```bash
docker buildx imagetools inspect --raw ghcr.io/dasomel/beluga-mirror-debezium-connect:<tag>-<12 hex> | shasum -a 256
```

The result must equal the digest in the job summary. While quay.io still has that digest, the same command against
`quay.io/debezium/connect@sha256:<digest>` returns the same hash; after quay.io deletes it, the job log of the run that
mirrored it is the record of the upstream tag resolution. Upstream's attestation manifests are part of the index and
are copied with it. The mirror adds no signature of its own.

## GHCR visibility (owner, once)

A newly published GHCR package is normally private
([GitHub docs](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)),
and a public repository does not change that. After the first publish the owner sets the package visibility to public
(package page, Package settings, Change visibility). Then check an anonymous pull from a logged-out client:

```bash
docker logout ghcr.io
docker buildx imagetools inspect ghcr.io/dasomel/beluga-mirror-debezium-connect:<tag>-<12 hex>
```

## Licences of what is redistributed

Inspected in the `linux/amd64` image of `sha256:ffae9ffc...` on 2026-12-23. This is an inventory, not legal advice.

| Component | Licence |
|---|---|
| Debezium, Apache Kafka, Apicurio converters, Jolokia | Apache-2.0 ([Debezium images](https://github.com/debezium/container-images)) |
| Base `fedora-minimal:41` and `java-21-openjdk` ([Dockerfile](https://github.com/debezium/container-images/blob/main/base/3.7/Dockerfile)) | Fedora packages, each under its own licence (OpenJDK: GPLv2 with Classpath Exception) |
| Oracle `ojdbc11`, `orai18n` 23.26.1.0.0 | [Oracle Free Distribution, Hosting, and Use Terms](https://www.oracle.com/downloads/licenses/oracle-free-license.html): unmodified redistribution allowed with the licence included (it is inside the jars) and no extra fee |
| MySQL Connector/J 26.10.0 | GPLv2 with the Universal FOSS Exception ([source](https://github.com/mysql/mysql-connector-j)) |
| MariaDB Connector/J 3.5.11 | LGPL-2.1 ([source](https://github.com/mariadb-corporation/mariadb-connector-j)) |
| IBM JTOpen `jt400` 21.0.4 | IBM Public License 1.0 ([source](https://github.com/IBM/JTOpen)) |
| PostgreSQL JDBC 42.7.13 | BSD-2-Clause |
| Microsoft `mssql-jdbc` 12.4.2 | MIT |

No IBM Db2 `jcc` or Informix JDBC driver jar was found. Redistributing a copy means Beluga becomes a distributor of
the GPL and LGPL components; the source links above are the upstream sources. The image is copied whole, so no
component can be removed without building a different image.
