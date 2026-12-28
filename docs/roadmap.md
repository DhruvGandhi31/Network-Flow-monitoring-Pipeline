# Roadmap

## Status

| Area | State |
|---|---|
| Archival to Cloud Storage | Built. Tested with the real client library against a GCS emulator, not against a real bucket |
| Terraform for GCP | Built. Validated and planned, never applied |
| Kubernetes manifests | Built. Deployed to a local k3s cluster, not to GKE |
| Deploy workflow | Built. Linted, and its settings script was used for the k3s deployment. The workflow itself has never run |
| Anomaly detection | Built and verified live |
| Byte and packet counters (pcap) | Built and verified live on Linux (container) and Windows |

## What remains to be confirmed on GCP

This needs a project with billing enabled, and costs money while it runs:

1. `terraform apply -var create_cluster=true` in `infra/terraform`.
2. Set the repository variables listed at the top of
   `.github/workflows/deploy.yml` from `terraform output`, and run the workflow.
3. Confirm the rollout, that an agent outside the cluster can stream through the
   load balancer, and that objects arrive in the bucket. That exercises Workload
   Identity, which nothing local can.
4. `kubectl delete -k deploy/k8s`, then `terraform destroy`.

Record the result in `verification-log.md`.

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

- **TLS and agent authentication** on the gRPC port. This should come before any
  deployment that accepts agents over the internet.
- **More than one collector**, which needs per-pod scraping.
- **Alert delivery** through Alertmanager or Grafana.
- **Anomaly detection on destinations or traffic volume**, not only on the
  number of connections.
