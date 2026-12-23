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

The image label `org.opencontainers.image.licenses="Apache-2.0"` describes Kafka and Debezium only, not the whole
image; the label changes with the next image build. Besides the Apache-2.0 parts the image holds the PostgreSQL JDBC
driver (BSD-2-Clause), a Temurin JRE (GPL-2.0 with Classpath Exception) and Alpine packages, several under the GPL:
busybox and apk-tools (GPL-2.0), bash, coreutils and gnupg (GPL-3.0-or-later) among them (from the base's apk
database; musl is MIT). They come unchanged from the upstream `apache/kafka` image, and publishing makes Beluga a
distributor of them too. Not legal advice.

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

## Not proven

- SCRAM-SHA-512 over TLS with the Strimzi CA.
- A real PostgreSQL replication slot, a registered `shop-cdc` connector, and change events.
- Resuming from the existing config, offset and status topics written by the upstream image.
- Behaviour on the cluster: DNS under musl, memory use, probes, and a pod restart.
