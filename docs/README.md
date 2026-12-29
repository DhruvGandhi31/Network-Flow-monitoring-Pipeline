# netflow-sentry documentation

Detailed documentation of what's been built, why it's built that way, and
what's been verified to actually work. The top-level `README.md` is the
quick-start; this folder is the deep dive.

## Contents

1. [architecture.md](architecture.md) — system design, data flow, why bidirectional
   gRPC streaming and a connection-table snapshot rather than packet capture.
2. [protocol.md](protocol.md) — the `flow.proto` schema, field by field, and the codegen process.
3. [components.md](components.md) — the agent and collector implementations, module by module.
4. [observability.md](observability.md) — every Prometheus metric emitted and every Grafana panel, with the PromQL behind each.
5. [deployment.md](deployment.md) — Dockerfiles, Compose stack, Kubernetes manifests, and the CI and deploy workflows.
6. [gcp-deployment-guide.md](gcp-deployment-guide.md) — Google Cloud from scratch: every step, cost, teardown, troubleshooting, decisions and known issues.
7. [configuration.md](configuration.md) — every environment variable, its default, and what reads it.
8. [verification-log.md](verification-log.md) — the actual commands run and real output observed while building this, session by session.
9. [roadmap.md](roadmap.md) — what is built, what is still unconfirmed, and possible next steps.

## One-paragraph summary

Agents observe the host's connections on an interval (from the OS connection
table, or from captured packets in pcap mode), wrap the results in a protobuf
`FlowBatch`, and push it down a long-lived bidirectional gRPC stream to a
collector, reconnecting if it drops. The collector updates in-process
Prometheus metrics per batch, scores the batch against that agent's baseline,
optionally archives the raw records to GCS, and acks over the same stream. Prometheus scrapes the
collector's `/metrics` endpoint; Grafana queries Prometheus and renders a
pre-provisioned dashboard. Everything is containerized and wired together
with Docker Compose for local development; a GitHub Actions workflow lints,
tests, and builds the two service images, and a second one can push them and
deploy the collector to GKE once a GCP project is configured.
