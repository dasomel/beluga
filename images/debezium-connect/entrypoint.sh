#!/usr/bin/env bash
# #777: starts Kafka Connect distributed for the Debezium Connect Deployment. Covers the chart's contract only:
# BOOTSTRAP_SERVERS, GROUP_ID, *_STORAGE_TOPIC, ADVERTISED_HOST_NAME, HEAP_OPTS and CONNECT_* (lower-cased, "_"
# becomes "."; so CONNECT_PRODUCER_X is producer.x). Values are written literally and never printed.
set +x  # an inherited SHELLOPTS=xtrace would print secret values
set -eu

[ "${1:-start}" = start ] || exec "$@"

die() {
  printf 'entrypoint: %s\n' "$*" >&2
  exit 1
}

for name in BOOTSTRAP_SERVERS GROUP_ID CONFIG_STORAGE_TOPIC OFFSET_STORAGE_TOPIC; do
  [ -n "${!name:-}" ] || die "$name must be set"
done
# Switches of the upstream debezium/connect entrypoint that this image does not implement.
for name in LOG_LEVEL KEY_CONVERTER VALUE_CONVERTER APICURIO_REGISTRY ENABLE_APICURIO_CONVERTERS \
  ENABLE_DEBEZIUM_SCRIPTING ENABLE_JOLOKIA ENABLE_OTEL ENABLE_JMX_EXPORTER; do
  [ -z "${!name:-}" ] || die "$name is not supported by this image"
done

kafka_home=${KAFKA_HOME:-/opt/kafka}
config=${TMPDIR:-/tmp}/connect-distributed.properties

# One property line, escaped for java.util.Properties. Later lines win.
property() {
  local LC_ALL=C key=$1 value=$2 source=$3
  # Properties files are read as ISO-8859-1, so anything outside ASCII would silently change.
  if [[ $value =~ [^[:print:][:space:]] || $value == *[$'\f\v']* ]]; then
    die "$source holds a control or non-ASCII character"
  fi
  value=${value//\\/\\\\}
  value=${value//$'\n'/\\n}
  value=${value//$'\r'/\\r}
  value=${value//$'\t'/\\t}
  case $value in ' '*) value="\\$value" ;; esac
  printf '%s=%s\n' "$key" "$value"
}

connect_names=$(awk 'BEGIN { for (name in ENVIRON) if (index(name, "CONNECT_") == 1) print name }' </dev/null |
  LC_ALL=C sort)

rm -f "$config"
umask 077
{
  cat "$kafka_home/config/connect-distributed.properties"
  printf '\n'
  # Defaults of the upstream debezium/connect 3.7 entrypoint.
  property key.converter org.apache.kafka.connect.json.JsonConverter default
  property value.converter org.apache.kafka.connect.json.JsonConverter default
  property offset.flush.interval.ms 60000 default
  property offset.flush.timeout.ms 5000 default
  property task.shutdown.graceful.timeout.ms 10000 default
  property rest.advertised.port 8083 default
  property plugin.path /kafka/connect default
  for name in $connect_names; do
    [[ $name =~ ^CONNECT_[A-Za-z0-9_]+$ ]] || die "unsupported variable name $name"
    case $name in CONNECT_LOG4J_*) die "$name is not supported: mount /kafka/config/log4j.properties" ;; esac
    key=$(printf '%s' "${name#CONNECT_}" | tr '[:upper:]_' '[:lower:].')
    property "$key" "${!name}" "$name"
    printf 'Setting property %s from %s\n' "$key" "$name" >&3
  done
  # The short names win over CONNECT_*, as upstream.
  property bootstrap.servers "$BOOTSTRAP_SERVERS" BOOTSTRAP_SERVERS
  property group.id "$GROUP_ID" GROUP_ID
  property config.storage.topic "$CONFIG_STORAGE_TOPIC" CONFIG_STORAGE_TOPIC
  property offset.storage.topic "$OFFSET_STORAGE_TOPIC" OFFSET_STORAGE_TOPIC
  [ -z "${STATUS_STORAGE_TOPIC:-}" ] || property status.storage.topic "$STATUS_STORAGE_TOPIC" STATUS_STORAGE_TOPIC
  if [ -n "${ADVERTISED_HOST_NAME:-}" ]; then
    property rest.advertised.host.name "$ADVERTISED_HOST_NAME" ADVERTISED_HOST_NAME
  fi
} 3>&1 >"$config"

if [ -n "${HEAP_OPTS:-}" ]; then
  export KAFKA_HEAP_OPTS="$HEAP_OPTS"
fi
export LOG_DIR=/kafka/logs
# A log4j 1.x properties file: kafka-run-class.sh turns on Log4j 2's compatibility mode for this option.
export KAFKA_LOG4J_OPTS="-Dlog4j.configuration=file:/kafka/config/log4j.properties"

exec "$kafka_home/bin/connect-distributed.sh" "$config"
