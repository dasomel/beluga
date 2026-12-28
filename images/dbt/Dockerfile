# D-DBT-5: install reviewed Core/Trino hashes, never the dbt v2 download shim.
# Cost: explicit lock updates; revisit v2 only with OSI-licensed hash-pinnable sources.
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

ARG VCS_REF=unknown
LABEL org.opencontainers.image.source="https://github.com/dasomel/beluga" \
  org.opencontainers.image.revision="${VCS_REF}" \
  org.opencontainers.image.licenses="Apache-2.0"

COPY images/dbt/requirements.txt /tmp/requirements.txt
# D-DBT-20: no orjson (#780: open advisories, no fixed release). trino 0.341.0 no longer requires it, so the
# lock is a complete closure: any pip check finding fails the build, and so does an importable orjson.
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/requirements.txt \
  && pip check \
  && ! python -c 'import orjson' 2>/dev/null \
  && useradd --create-home --user-group --uid 10001 dbt \
  && install -d -o dbt -g dbt /opt/beluga/dbt

WORKDIR /opt/beluga/dbt
COPY --chown=dbt:dbt dbt/ /opt/beluga/dbt/
ENV DBT_PROFILES_DIR=/opt/beluga/dbt \
  BELUGA_DBT_GIT_SHA=${VCS_REF} \
  DBT_TARGET=trino \
  DBT_SEND_ANONYMOUS_USAGE_STATS=False
USER dbt
ENTRYPOINT ["dbt"]
