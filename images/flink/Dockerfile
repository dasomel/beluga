# D1: Bake the chart's verified connectors once; image builds require Maven access.
# Keep chart adoption separate; rebuild and pin a new index to change these bytes.
FROM flink:2.3.1-scala_2.12-java17@sha256:d2241f443a23b2283a8e95286cc604f48a6d6e3d721157c65f758e49d321bf11

ARG VCS_REF
LABEL org.opencontainers.image.source="https://github.com/dasomel/beluga" \
  org.opencontainers.image.revision="${VCS_REF}" \
  org.opencontainers.image.licenses="Apache-2.0"

USER root
RUN set -eu; \
  curl -fsSL -o /opt/flink/lib/flink-sql-connector-kafka-5.1.0-2.3.jar \
    https://repo1.maven.org/maven2/org/apache/flink/flink-sql-connector-kafka/5.1.0-2.3/flink-sql-connector-kafka-5.1.0-2.3.jar; \
  curl -fsSL -o /opt/flink/lib/iceberg-flink-runtime-2.3-1.12.0.jar \
    https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-flink-runtime-2.3/1.12.0/iceberg-flink-runtime-2.3-1.12.0.jar; \
  curl -fsSL -o /opt/flink/lib/iceberg-aws-bundle-1.12.0.jar \
    https://repo1.maven.org/maven2/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar; \
  curl -fsSL -o /opt/flink/lib/flink-shaded-hadoop-2-uber-2.8.3-10.0.jar \
    https://repo1.maven.org/maven2/org/apache/flink/flink-shaded-hadoop-2-uber/2.8.3-10.0/flink-shaded-hadoop-2-uber-2.8.3-10.0.jar; \
  printf '%s\n' \
    '08630bfc4bf1e82cf8d65fbdb04a97967216fc44acd4215708f9a5256fd2928a  /opt/flink/lib/flink-sql-connector-kafka-5.1.0-2.3.jar' \
    'c79bbee8792b1115c321e4be99fab3fb36db0bf8fa2bba24b481e6da14416de3  /opt/flink/lib/iceberg-flink-runtime-2.3-1.12.0.jar' \
    'dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957  /opt/flink/lib/iceberg-aws-bundle-1.12.0.jar' \
    '492b2a559f2a1dad3808b51d9a26a575dbb1202004c9f85f5059c520e0632127  /opt/flink/lib/flink-shaded-hadoop-2-uber-2.8.3-10.0.jar' \
    | sha256sum -c -; \
  chown flink:flink /opt/flink/lib/flink-sql-connector-kafka-5.1.0-2.3.jar /opt/flink/lib/iceberg-flink-runtime-2.3-1.12.0.jar /opt/flink/lib/iceberg-aws-bundle-1.12.0.jar /opt/flink/lib/flink-shaded-hadoop-2-uber-2.8.3-10.0.jar; \
  chmod 0644 /opt/flink/lib/flink-sql-connector-kafka-5.1.0-2.3.jar /opt/flink/lib/iceberg-flink-runtime-2.3-1.12.0.jar /opt/flink/lib/iceberg-aws-bundle-1.12.0.jar /opt/flink/lib/flink-shaded-hadoop-2-uber-2.8.3-10.0.jar

USER flink
