# 현행 배포는 차트 13-clickstream-gen.yaml(ConfigMap 방식) — 이 Dockerfile은 레지스트리 도입 시 대안 (빌드: docker build -f demo/clickstream-gen/Dockerfile .)
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

WORKDIR /app
COPY demo/clickstream-gen/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY gitops/charts/beluga-data/files/clickstream-producer.py /app/producer.py

CMD ["python", "producer.py"]

