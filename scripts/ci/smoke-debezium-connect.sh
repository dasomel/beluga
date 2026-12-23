#!/usr/bin/env bash
# #777: smoke test of a built debezium-connect image: uid 1000, read-only root, the chart's plaintext env and
# mounted files, against a throwaway single-node broker from the same base. No TLS, SCRAM or replication slot.
# usage: scripts/ci/smoke-debezium-connect.sh <built image reference>
set -euo pipefail

built=$1
root=$(cd "$(dirname "$0")/../.." && pwd)
broker_base=$(awk '/^FROM /{print $2}' "$root/images/debezium-connect/Dockerfile")
suffix=$$
net=dbz-smoke-$suffix
broker=dbz-smoke-broker-$suffix
worker=dbz-smoke-worker-$suffix
marker=smoke-secret-marker
secrets=$(mktemp -d)
printf 'unused' >"$secrets/password"
chmod 0755 "$secrets"
chmod 0644 "$secrets/password"

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    docker logs --tail 80 "$broker" 2>&1 || true
    docker logs --tail 150 "$worker" 2>&1 | sed "s/$marker/[LEAKED]/g" || true
  fi
  docker rm -f -v "$worker" "$broker" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$secrets"
}
trap cleanup EXIT

docker network create "$net" >/dev/null
docker run -d --name "$broker" --network "$net" --network-alias kafka \
  -e KAFKA_NODE_ID=1 -e KAFKA_PROCESS_ROLES=broker,controller \
  -e KAFKA_LISTENERS=PLAINTEXT://:9092,CONTROLLER://:9093 \
  -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://kafka:9092 \
  -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
  -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \
  -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093 \
  -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 \
  "$broker_base" >/dev/null

docker run -d --name "$worker" --network "$net" --network-alias connect \
  --user 1000 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,mode=1777 --tmpfs /kafka/logs:rw,uid=1000,gid=1000 \
  -v "$root/gitops/charts/beluga-data/files/connect-log4j.properties:/kafka/config/log4j.properties:ro" \
  -v "$root/gitops/charts/beluga-data/files/connect-liveness.sh:/probe/connect-liveness.sh:ro" \
  -v "$secrets:/pg-cdc:ro" \
  -e HEAP_OPTS="-Xms256M -Xmx1024M" -e ADVERTISED_HOST_NAME=connect \
  -e BOOTSTRAP_SERVERS=kafka:9092 -e GROUP_ID=debezium-cluster \
  -e CONFIG_STORAGE_TOPIC=debezium-cluster-configs -e OFFSET_STORAGE_TOPIC=debezium-cluster-offsets \
  -e STATUS_STORAGE_TOPIC=debezium-cluster-status \
  -e CONNECT_CONFIG_STORAGE_REPLICATION_FACTOR=1 -e CONNECT_OFFSET_STORAGE_REPLICATION_FACTOR=1 \
  -e CONNECT_STATUS_STORAGE_REPLICATION_FACTOR=1 \
  -e CONNECT_KEY_CONVERTER_SCHEMAS_ENABLE=false -e CONNECT_VALUE_CONVERTER_SCHEMAS_ENABLE=false \
  -e CONNECT_CONFIG_PROVIDERS=dir \
  -e CONNECT_CONFIG_PROVIDERS_DIR_CLASS=org.apache.kafka.common.config.provider.DirectoryConfigProvider \
  -e CONNECT_CONFIG_PROVIDERS_DIR_PARAM_ALLOWED_PATHS=/pg-cdc \
  -e CONNECT_SASL_JAAS_CONFIG="$marker" \
  "$built" >/dev/null

rest() { docker exec "$worker" curl -fsS --max-time 5 "http://localhost:8083$1"; }

ready=
for _ in $(seq 1 60); do
  if plugins=$(rest /connector-plugins 2>/dev/null) &&
    grep -q 'io.debezium.connector.postgresql.PostgresConnector' <<<"$plugins"; then
    ready=1
    break
  fi
  [ "$(docker inspect -f '{{.State.Running}}' "$worker")" = true ] || break
  sleep 3
done
[ -n "$ready" ] || { echo "smoke FAIL: PostgresConnector not listed" >&2; exit 1; }
rest /connectors
echo
docker exec "$worker" sh /probe/connect-liveness.sh shop-cdc

logs=$(docker logs "$worker" 2>&1)
if grep -q "$marker" <<<"$logs"; then
  echo "smoke FAIL: a secret property value reached the log" >&2
  exit 1
fi
grep -Eq 'config\.providers = \[dir\]' <<<"$logs" || { echo "smoke FAIL: config.providers not loaded" >&2; exit 1; }
# The chart's log4j 1.x pattern (three "|"-separated MDC fields) must be the one in effect.
grep -Eq ' INFO +[^ |]*\|[^ |]*\|[^ ]* .*\[org\.apache\.kafka\.' <<<"$logs" ||
  { echo "smoke FAIL: the mounted log4j.properties is not in effect" >&2; exit 1; }
echo "smoke OK"
