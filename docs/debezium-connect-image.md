# Debezium Connect image

English | [한국어](debezium-connect-image-ko.md)

`ghcr.io/dasomel/beluga-debezium-connect` is Kafka Connect with the PostgreSQL Debezium connector only, built from
`images/debezium-connect/` (#777). Beluga runs only `PostgresConnector`, and quay.io deletes the pinned index of
`quay.io/debezium/connect:3.7.1.Final` within about a day of each re-push.

**Nothing is deployed from this image yet.** The chart and the image pin in `VERSIONS.md` are unchanged; adoption is a
separate PR.

## Inputs

| Input | Pin |
|---|---|
| `apache/kafka:4.3.2` (same Kafka version as the Strimzi brokers) | index digest in the `Dockerfile` and `VERSIONS.md` |
| `debezium-connector-postgres-3.7.1.Final-plugin.tar.gz` (Maven Central) | SHA-256, checked by `ADD --checksum`; its LICENSE, COPYRIGHT and third-party files stay in `/kafka/connect` |
| `curl`, `libcurl` 8.23.0-r0 (the liveness probe needs curl) | exact Alpine revision; their dependencies are not pinned, and a removed revision fails the build |

The plugin carries one JDBC driver, PostgreSQL (BSD-2-Clause). Debezium and Kafka are Apache-2.0; the base also holds
Alpine packages and a Temurin JRE under their own licences.

## Build, test, publish

`.github/workflows/debezium-connect-image.yml`: pull requests build on native amd64 and arm64 runners and run
`scripts/ci/smoke-debezium-connect.sh` (uid 1000, read-only root, the chart's plaintext environment and log4j file, a
throwaway single-node broker). `main` publishes with provenance and SBOM; adopt the digest from the job summary. A
newly published GHCR package is normally private, so the owner sets it to public once before adoption.

`tests/test_debezium_connect_image.py` (in `make validate`) covers the entrypoint offline.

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
| `LOG_LEVEL`, `CONNECT_LOG4J_*`, `KEY_CONVERTER`, `VALUE_CONVERTER`, `ENABLE_*`, `APICURIO_REGISTRY`, JMX/JFR variables | Start-up fails for these (JMX/JFR variables are not read) |
| Accepts any value bytes | Rejects control and non-ASCII characters in values |
| Container user `kafka` (1001) | uid 1000, the uid the chart sets |
| Image volumes `/kafka/*` | Inherits the base's unused volumes `/etc/kafka/secrets`, `/mnt/shared/config`, `/var/lib/kafka/data` |

## Not proven

- SCRAM-SHA-512 over TLS with the Strimzi CA.
- A real PostgreSQL replication slot, a registered `shop-cdc` connector, and change events.
- Resuming from the existing config, offset and status topics written by the upstream image.
- Behaviour on the cluster: DNS under musl, memory use, probes, and a pod restart.
