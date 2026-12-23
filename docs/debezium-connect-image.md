# Debezium Connect image

English | [한국어](debezium-connect-image-ko.md)

`ghcr.io/dasomel/beluga-debezium-connect` is Kafka Connect with the PostgreSQL Debezium connector only, built from
`images/debezium-connect/` (#777). Beluga runs only `PostgresConnector`, and quay.io deletes the pinned index of
`quay.io/debezium/connect:3.7.1.Final` within about a day of each re-push.

The chart pins this image by digest (`VERSIONS.md`). Until a live switch confirms them, the items under "Not proven" stand.

## Inputs

| Input | Pin |
|---|---|
| `apache/kafka:4.3.2` (same Kafka version as the Strimzi brokers) | index digest in the `Dockerfile` and `VERSIONS.md` |
| `debezium-connector-postgres-3.7.1.Final-plugin.tar.gz` (Maven Central) | SHA-256, checked by `ADD --checksum`; its LICENSE, COPYRIGHT and third-party files stay in `/kafka/connect` |
| `curl`, `libcurl` 8.23.0-r0 (the liveness probe needs curl) | exact Alpine revision; their dependencies are not pinned, and a removed revision fails the build |

The plugin carries one JDBC driver, PostgreSQL (BSD-2-Clause). Debezium and Kafka are Apache-2.0; the base also holds
Alpine packages and a Temurin JRE under their own licences.

## Licences

The image label `org.opencontainers.image.licenses="Apache-2.0"` describes Kafka and Debezium only, not the whole image.
The list below was read from the published index
`sha256:74742ba7…` by anonymous registry access: its SPDX attestations (85 Alpine packages, 120 Java artifacts, the JDK)
and the licence files and apk database in its layers. amd64 and arm64 have the same packages, jars and licence files.
It records what those sources say; it is not legal advice and was not checked against upstream source code.

| Licence | Components | Comes from | Read from |
|---|---|---|---|
| Apache-2.0 | Apache Kafka 4.3.2, Scala, Jackson, Jetty (SPDX: Apache-2.0 and EPL-2.0), Log4j and the other jars in the Apache list | Kafka base | `/opt/kafka/LICENSE`, SPDX |
| Apache-2.0 | Debezium 3.7.1.Final (7 jars) | plugin | `LICENSE.txt` in the plugin directory; SPDX has none |
| EPL-2.0 (SPDX: or GPL-2.0 with Classpath Exception) | Jersey (6 jars; SPDX also lists Apache-2.0, BSD, MIT, CC0, W3C and jQuery licences for parts of them), HK2, osgi-resource-locator, aopalliance-repackaged, jakarta.ws.rs-api, jakarta.annotation-api | Kafka base | `/opt/kafka/LICENSE`, SPDX |
| CDDL 1.1 + GPL-2.0 with Classpath Exception | jaxb-api, javax.activation-api, jakarta.servlet-api, jakarta.activation-api, jakarta.xml.bind-api. SPDX differs: EPL-2.0 or GPL-2.0 with exception for servlet-api, BSD-3-Clause for activation-api and xml.bind-api | Kafka base | `/opt/kafka/LICENSE`, SPDX |
| Two statements, both recorded: CDDL 1.0 (jar and POM); CDDL 1.1 + GPL-2.0 with Classpath Exception (Kafka, file `licenses/CDDL+GPL-1.1`) | activation 1.1.1 | Kafka base | jar `META-INF/LICENSE.txt`, [POM](https://repo1.maven.org/maven2/javax/activation/activation/1.1.1/activation-1.1.1.pom); `/opt/kafka/LICENSE` |
| Apache-2.0, LGPL-2.1, MPL-1.1 (all three named) | javassist (Kafka lists it under Apache-2.0) | Kafka base | jar manifest, SPDX |
| MIT | argparse4j, classgraph, jopt-simple, slf4j-api, pcollections | Kafka base | `/opt/kafka/LICENSE` |
| BSD-2-Clause | zstd-jni, HdrHistogram (SPDX also CC0) | Kafka base | `/opt/kafka/LICENSE` |
| BSD-3-Clause | jline (3 jars), protobuf-java, jakarta.activation | Kafka base | `/opt/kafka/LICENSE` |
| Go licence | re2j | Kafka base | `/opt/kafka/LICENSE` |
| BSD-2-Clause | PostgreSQL JDBC driver, with OnGres SCRAM and StringPrep classes under their own licence files | plugin | SPDX, `META-INF/` in the jar |
| BSD-3-Clause | protobuf-java (second copy) | plugin | SPDX, `LICENSE-3rd-PARTIES.txt` |
| Apache-2.0 | sketches-java 0.8.2; neither the SPDX document nor any file in the image states it | plugin | [POM](https://repo1.maven.org/maven2/com/datadoghq/sketches-java/0.8.2/sketches-java-0.8.2.pom) on Maven Central |
| GPL-2.0 with Classpath Exception, plus third-party parts under their own terms | Eclipse Temurin JRE 21.0.12.1 and its `jrt-fs.jar` | Kafka base | `/opt/java/openjdk/NOTICE` and `legal/`; SPDX has none |
| BSD-3-Clause OR GPL-2.0-or-later | zstd-libs | Kafka base: Alpine package | apk database (SPDX agrees) |
| FTL OR GPL-2.0-or-later | freetype | Kafka base: Alpine package | apk database (SPDX agrees) |
| GPL-2.0-only | alpine-baselayout, alpine-baselayout-data, apk-tools, busybox, busybox-binsh, libapk, scanelf, ssl_client | Kafka base: Alpine package | apk database (SPDX agrees) |
| GPL-2.0-or-later | musl-obstack, pinentry | Kafka base: Alpine package | apk database (SPDX agrees) |
| GPL-2.0-or-later AND LGPL-2.1-or-later | libgpg-error, libproc2, procps-ng | Kafka base: Alpine package | apk database (SPDX agrees) |
| GPL-2.0-or-later OR LGPL-3.0-or-later | libidn2, libunistring, nettle | Kafka base: Alpine package | apk database (SPDX agrees) |
| GPL-3.0-or-later | bash, coreutils, coreutils-env, coreutils-fmt, coreutils-sha512sum, gdbm, gnupg, gnupg-dirmngr, gnupg-gpgconf, gnupg-keyboxd, gnupg-utils, gnupg-wks-client, gpg, gpg-agent, gpg-wks-server, gpgsm, gpgv, readline | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-2.1-or-later AND GPL-2.0-or-later | acl-libs, libgcrypt | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-3.0-only AND GPL-2.0-only AND GPL-3.0-only | libksba | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-3.0-or-later OR GPL-2.0-or-later | gmp | Kafka base: Alpine package | apk database (SPDX agrees) |
| MIT AND BSD-2-Clause AND GPL-2.0-or-later | musl-utils | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-2.0-or-later | npth | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-2.1-or-later | gnutls, libassuan, libattr, libintl, libtasn1 | Kafka base: Alpine package | apk database (SPDX agrees) |
| LGPL-3.0-only | musl-locales | Kafka base: Alpine package | apk database (SPDX agrees) |
| MPL-2.0 AND MIT | ca-certificates, ca-certificates-bundle | Kafka base: Alpine package | apk database (SPDX agrees) |
| Apache-2.0 | libcrypto3, libssl3, openssl | Kafka base: Alpine package | apk database (SPDX agrees) |
| BSD-3-Clause | p11-kit, p11-kit-trust | Kafka base: Alpine package | apk database (SPDX agrees) |
| BSD-3-Clause-Attribution AND BSD-4-Clause | libsasl | Kafka base: Alpine package | apk database (SPDX agrees) |
| Bitstream-Vera | font-dejavu | Kafka base: Alpine package | apk database (SPDX agrees) |
| ISC | libucontext, skalibs-libs, utmps-libs | Kafka base: Alpine package | apk database (SPDX agrees) |
| Libpng | libpng | Kafka base: Alpine package | apk database (SPDX agrees) |
| MIT | alpine-keys, alpine-release, brotli-libs, fontconfig, libexpat, libffi, libfontenc, mkfontscale, musl, musl-locales-lang | Kafka base: Alpine package | apk database (SPDX agrees) |
| NCSA | gcompat | Kafka base: Alpine package | apk database (SPDX agrees) |
| OLDAP-2.8 | libldap | Kafka base: Alpine package | apk database (SPDX agrees) |
| Public Domain | encodings | Kafka base: Alpine package | apk database (SPDX agrees) |
| Public-Domain | tzdata | Kafka base: Alpine package | apk database (SPDX agrees) |
| X11 | libncursesw, ncurses-terminfo-base | Kafka base: Alpine package | apk database (SPDX agrees) |
| Zlib | zlib | Kafka base: Alpine package | apk database (SPDX agrees) |
| blessing | sqlite-libs | Kafka base: Alpine package | apk database (SPDX agrees) |
| bzip2-1.0.6 | libbz2 | Kafka base: Alpine package | apk database (SPDX agrees) |
| MIT | c-ares, libpsl, nghttp2-libs | Beluga `apk add` layer | apk database (SPDX agrees) |
| curl | curl, libcurl | Beluga `apk add` layer | apk database (SPDX agrees) |

The SPDX documents leave 17 entries without a licence: the 7 Debezium jars, hash4j, metrics-core, opentelemetry-proto,
rocksdbjni, pcollections, slf4j-api, re2j, sketches-java, `jrt-fs.jar` and the JDK. The table gives the file that
names each one; for sketches-java it is the POM, outside the image. Native libraries packed inside jars (rocksdbjni, snappy-java, zstd-jni,
jline-native) were not analysed separately.

Licence texts and copyright files inside the image:

- Kafka: `/opt/kafka/LICENSE`, `/opt/kafka/NOTICE`, `/opt/kafka/licenses/`.
- Plugin: `LICENSE.txt`, `COPYRIGHT.txt`, `LICENSE-3rd-PARTIES.txt` in `/kafka/connect/debezium-connector-postgres/`
  (the last one is written for all Debezium connectors and names things this image does not hold), and `META-INF/` in the
  PostgreSQL JDBC jar.
- JRE: `/opt/java/openjdk/NOTICE` and `/opt/java/openjdk/legal/`.
- Alpine packages: the Kafka base has **no licence texts and no copyright files** for them.

### Alpine licence texts and source pointers

`images/debezium-connect/licenses/` is copied to `/usr/share/licenses/beluga/` by every build from this change on. The
digest the chart pins today was built earlier and **does not contain it** until the re-pin.

- `spdx/`: the generic SPDX text (license-list-data v3.29.0) of each of the 26 identifiers in the apk database, with
  `SHA256SUMS`. `README.md` says what generic texts lack: no text for the public-domain entries (`encodings`,
  `tzdata`), and no per-project copyright lines.
- `SOURCES.tsv`: for each of the 85 packages the version, licence expression, origin, `aports` commit, APKBUILD URL and
  source URLs (Alpine distfiles, and the `aports` directory where it holds patches or local files). URLs were
  confirmed to answer when generated; the files were not downloaded or checked against the APKBUILD checksums.
- `docs/image-sources/debezium-connect.pin` names the image digest the manifest was read from.
  `docs/image-sources/flink.tsv` (Ubuntu packages, Launchpad) and `dbt.tsv` (Debian packages and their `Built-Using`
  sources, snapshot.debian.org) do the same for the Flink and dbt images. Those two are in the repository only; the
  images are unchanged.

`scripts/generate_image_source_manifests.py` writes all of these from the digests in `VERSIONS.md` (network needed).
`make validate` checks them offline: every identifier has a text, checksums match, the named digests equal the pins and
every row has a source entry. The image workflow compares the built image's apk database and texts with them on amd64
and arm64, both on pull requests and on the `main` publish. `curl` and `libcurl` are pinned exactly; `c-ares`, `libpsl`
and `nghttp2-libs` are resolved at build time, so a newer revision fails that comparison and the manifest has to be
regenerated (`--apk-db`, see `scripts/ci/check-image-apk-coverage.py`).

Corresponding source: the images contain no source code, Beluga publishes and mirrors none and makes no written offer
for it, for the GPL and LGPL parts included. The URLs above are third-party locations that Beluga does not control;
they can change or disappear. Whether such pointers meet the GPL or LGPL conditions has not been assessed, and this is
not legal advice. Temurin source is published by Eclipse Adoptium (see `/opt/java/openjdk/release`). The Alpine packages
and the JRE in the Kafka base come from the `apache/kafka` image unchanged; the five packages in the Beluga layer (curl,
libcurl, c-ares, libpsl, nghttp2-libs) are added by this repository.

Not covered by these texts or manifests: jars (including native code inside them) in all three images, the JRE, Python
wheels and CPython in the dbt image, and anything else installed outside the package databases.

## Build, test, publish

`.github/workflows/debezium-connect-image.yml`: pull requests build on native amd64 and arm64 runners and run
`scripts/ci/smoke-debezium-connect.sh` (uid 1000, read-only root, the chart's plaintext environment and log4j file, a
throwaway single-node broker). `main` publishes with provenance and SBOM; adopt the digest from the job summary. A
newly published GHCR package is normally private, so the owner sets it to public once before adoption.

`tests/test_debezium_connect_image.py` (in `make validate`) covers the entrypoint offline.

`.github/workflows/debezium-connect-pin.yml` runs the same smoke test on the digest the chart pins, on amd64 and arm64,
whenever that pin changes (no publishing). A `main` publish is a rebuild, not the bytes a PR tested, so this job is what
checks the adopted digest.

## Logging

The chart mounts a Log4j 1.x file at `/kafka/config/log4j.properties`. Kafka 4 runs Log4j 2; `kafka-run-class.sh`
turns on its 1.x compatibility mode when `KAFKA_LOG4J_OPTS` names a `log4j.configuration` properties file (it prints a
deprecation notice). Upstream works the same way. `/kafka/logs` stays the log directory.

## Deliberate differences from upstream

| Upstream `debezium/connect` 3.7.1.Final | This image |
|---|---|
| All Debezium connectors, converters, Jolokia, OTel, scripting | PostgreSQL connector 3.7.1.Final only (same files as upstream's plugin directory); Kafka's JSON converter and `DirectoryConfigProvider` |
| Kafka 4.3.1 on Fedora 41 (glibc), OpenJDK 21 | Kafka 4.3.2 on `apache/kafka` Alpine (musl), Temurin JRE 21 |
| Writes worker properties into the image volume `/kafka/config` | Writes `/tmp/connect-distributed.properties`, mode 0600 |
| Values pass through `sed` and then the properties parser (`&`, `\`, `@` change them) | Values are written literally |
| Prints values except a fixed list of secret names | Prints property and variable names only |
| Defaults override `CONNECT_*` for flush intervals, converters, shutdown timeout | `CONNECT_*` overrides those defaults; the short names (`BOOTSTRAP_SERVERS`, `GROUP_ID`, `*_STORAGE_TOPIC`, `ADVERTISED_HOST_NAME`) still win |
| `BOOTSTRAP_SERVERS` and `GROUP_ID` have fallbacks | Required, as are the config and offset storage topics |
| `ADVERTISED_HOST_NAME` guessed from `ip addr` | Not set unless given (Kafka then uses the host name) |
| Sets `rest.port` and `rest.host.name` | Not set: Kafka 4 ignores both, REST listens on 8083 |
| `LOG_LEVEL`, `CONNECT_LOG4J_*`, `KEY_CONVERTER`, `VALUE_CONVERTER`, `APICURIO_REGISTRY`, `ENABLE_APICURIO_CONVERTERS`, `ENABLE_DEBEZIUM_SCRIPTING`, `ENABLE_JOLOKIA`, `ENABLE_OTEL`, `ENABLE_JMX_EXPORTER` | Start-up fails when the value is non-empty (including `false`) |
| `ENABLE_DEBEZIUM_KC_REST_EXTENSION`, `ENABLE_CHRONICLE_QUEUE`, `OFFSET_FLUSH_INTERVAL_MS`, `OFFSET_FLUSH_TIMEOUT_MS`, `SHUTDOWN_TIMEOUT`, `ADVERTISED_PORT`, `REST_PORT`, `REST_HOST_NAME`, `HOST_NAME`, `SENSITIVE_PROPERTIES`, JMX/JFR variables | Silently ignored; set worker properties with `CONNECT_*` |
| Accepts any value bytes | Rejects control and non-ASCII characters in values |
| Container user `kafka` (1001) | uid 1000, the uid the chart sets |
| Image volumes `/kafka/*` | Inherits the base's unused volumes `/etc/kafka/secrets`, `/mnt/shared/config`, `/var/lib/kafka/data` |

## Rollback

The previous `quay.io/debezium/connect:3.7.1.Final@sha256:6b01dc39…` is gone from quay.io. Reverting the adoption works
only on a node that still caches it (reported 2026-12-23 for worker-3 of the current Vagrant cluster, not rechecked here; image garbage
collection can remove it). The realistic rollback is an earlier Beluga image digest (there is none for this first
adoption) or a freshly resolved upstream digest (which can be deleted within about a day). Going back to the upstream
image after this one has written to the storage topics is not tested either.

A plain revert of the adoption is therefore not enough. The same change must also pin the Connect pod to a node that
still caches the old digest (check with `crictl images --digests` on the node), or the pod cannot pull the image.

## Not proven

- SCRAM-SHA-512 over TLS with the Strimzi CA.
- A real PostgreSQL replication slot, a registered `shop-cdc` connector, and change events.
- Resuming from the existing config, offset and status topics written by the upstream image.
- Behaviour on the cluster: DNS under musl, memory use, probes, and a pod restart.
