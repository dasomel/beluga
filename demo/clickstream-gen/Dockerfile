# 현행 배포는 차트 13-clickstream-gen.yaml(ConfigMap 방식) — 이 Dockerfile은 레지스트리 도입 시 대안 (빌드: docker build -f demo/clickstream-gen/Dockerfile .)
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app
COPY demo/clickstream-gen/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY gitops/charts/beluga-data/files/clickstream-producer.py /app/producer.py

CMD ["python", "producer.py"]

