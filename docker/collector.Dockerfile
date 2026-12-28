# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build

WORKDIR /app
RUN python -m venv /venv
ENV PATH="/venv/bin:$PATH"

# Dependencies first, so code changes don't invalidate this layer. grpcio-tools
# goes in the system Python: it is only needed to generate the stubs.
COPY requirements.txt ./
RUN /usr/local/bin/pip install --no-cache-dir grpcio-tools \
 && pip install --no-cache-dir -r requirements.txt "google-cloud-storage>=2.18"

COPY pyproject.toml ./
COPY proto ./proto
COPY scripts ./scripts
COPY src ./src
RUN /usr/local/bin/python scripts/generate_proto.py \
 && pip install --no-cache-dir ".[gcp]"


FROM python:3.12-slim

COPY --from=build /venv /venv
ENV PATH="/venv/bin:$PATH" PYTHONUNBUFFERED=1

# Fail the build, not the deploy, if the generated stubs don't match the runtime.
RUN python -c "import netflow_sentry.collector.main, google.cloud.storage"

USER 10001:10001
EXPOSE 50051 9100
CMD ["python", "-m", "netflow_sentry.collector.main"]
