# 현행 배포는 차트 13-clickstream-gen.yaml(ConfigMap 방식) — 이 Dockerfile은 레지스트리 도입 시 대안 (빌드: docker build -f demo/clickstream-gen/Dockerfile .)
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

WORKDIR /app
COPY demo/clickstream-gen/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY gitops/charts/beluga-data/files/clickstream-producer.py /app/producer.py

CMD ["python", "producer.py"]

