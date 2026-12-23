# #777: Kafka Connect with the PostgreSQL Debezium connector only, built from immutable inputs.
# Chart adoption is a separate change; rebuild and pin a new index to change these bytes.
# Kafka matches the broker version (Strimzi, VERSIONS.md); upstream debezium/connect 3.7.1.Final has 4.3.1.
FROM apache/kafka:4.3.2@sha256:852a0d49fc4e656b022e7f23785411802c9a088c78a7c5e39f33969de9c227a7

ARG VCS_REF
LABEL org.opencontainers.image.source="https://github.com/dasomel/beluga" \
  org.opencontainers.image.revision="${VCS_REF}" \
  org.opencontainers.image.licenses="Apache-2.0"

USER root
ADD --checksum=sha256:0b2ec2bb5b84dacf4501773aca754bba05c299ca2ae278985f1af260460af955 \
  https://repo1.maven.org/maven2/io/debezium/debezium-connector-postgres/3.7.1.Final/debezium-connector-postgres-3.7.1.Final-plugin.tar.gz \
  /tmp/plugin.tar.gz
# The chart's liveness probe needs curl. Exact versions; a removed Alpine revision fails the build.
RUN apk add --no-cache curl=8.23.0-r0 libcurl=8.23.0-r0
RUN set -eu; \
  mkdir -p /kafka/connect /kafka/config /kafka/logs; \
  tar -xzf /tmp/plugin.tar.gz -C /kafka/connect; \
  rm /tmp/plugin.tar.gz; \
  chmod -R a+rX,go-w /kafka/connect; \
  chown 1000:1000 /kafka/logs

# Licence texts for the Alpine packages and the source manifest (docs/debezium-connect-image.md).
COPY licenses /usr/share/licenses/beluga/
COPY --chmod=0644 log4j.properties /kafka/config/log4j.properties
COPY --chmod=0755 entrypoint.sh /docker-entrypoint.sh

ENV KAFKA_HOME=/opt/kafka
USER 1000:1000
WORKDIR /kafka
EXPOSE 8083
ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["start"]
