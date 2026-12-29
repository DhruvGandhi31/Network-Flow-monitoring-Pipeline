# Roadmap

## Status

| Area | State |
|---|---|
| Archival to Cloud Storage | Built and verified on a real bucket. Limited to about 830 records a second by default (see below) |
| Terraform for GCP | Built and applied to a real project. `destroy` not run yet |
| Kubernetes manifests | Built and verified on GKE Autopilot |
| Deploy workflow | Built. Linted, and its settings script was used for the GKE deployment. The workflow itself has never run |
| Anomaly detection | Built and verified live |
| Byte and packet counters (pcap) | Built and verified live on Linux (container) and Windows |

## What remains to be confirmed on GCP

1. **The deploy workflow.** Set the repository variables listed in
   [gcp-deployment-guide.md](gcp-deployment-guide.md#automatic-deploys-from-github)
   and run it.
2. **Teardown**: `kubectl delete -k`, then `terraform destroy`.

Record the results in `verification-log.md`.

## Decisions

**Direct upload rather than Pub/Sub and Dataflow.** The collector writes to GCS
itself. Going through Pub/Sub would decouple it from storage latency, but the
in-memory buffer already does that, and the extra infrastructure isn't justified
at this scale.

**GKE Autopilot rather than Cloud Run.** Agents hold streams open indefinitely
and metrics live in process memory, so the collector should be one long-running
instance. Cloud Run ends requests after at most an hour and scales instances up
and down. A single Compute Engine VM would also work, but would need its own
deployment and restart handling.

**Agents aren't deployed to the cluster.** They belong on the hosts being
monitored. The Compose `agent` service is a demonstration.

## Possible next steps

Found by the first cloud deployment
([details](gcp-deployment-guide.md#known-issues)):

- **Upload the archive buffer when it fills**, not only on a timer.
- **Log to stdout or as JSON**, so Cloud Logging shows the right severity, and
  summarise dropped-record warnings.
- **A dedicated network in Terraform** instead of the project's default one.

Larger:

- **TLS and agent authentication** on the gRPC port. This should come before any
  deployment that accepts agents over the internet.
- **More than one collector**, which needs per-pod scraping.
- **Alert delivery** through Alertmanager or Grafana.
- **Anomaly detection on destinations or traffic volume**, not only on the
  number of connections.
