# Kubernetes manifests: collector on GKE Autopilot

Plain manifests plus a Kustomize file. They need nothing beyond `kubectl`,
which has Kustomize built in. Only the collector runs in the cluster. Agents
run on the hosts they monitor and connect from outside (see "Agents" below).

| File | What it creates |
|---|---|
| `namespace.yaml` | `netflow-sentry` namespace |
| `serviceaccount.yaml` | `collector` Kubernetes SA, annotated for Workload Identity so the pod writes to the archive bucket as the collector GCP service account, with no key |
| `deployment.yaml` | One collector replica: non-root, read-only root filesystem, all capabilities dropped, Guaranteed QoS (requests = limits, which Autopilot enforces anyway) |
| `service-grpc.yaml` | `LoadBalancer` on 50051 for agents, restricted to `agentSourceRange` |
| `service-metrics.yaml` | `ClusterIP` on 9100. `/metrics` is never exposed publicly |
| `settings.yaml` | The per-project values. Not deployed itself; Kustomize copies them into the manifests above |

The namespace and SA names must match `k8s_namespace` / `k8s_service_account`
in `infra/terraform`, which creates the Workload Identity binding for exactly
`netflow-sentry/collector`.

## Deploy

The short version. [docs/gcp-deployment-guide.md](../../docs/gcp-deployment-guide.md) explains
every step from an empty Google account.

```bash
# 1. Infra (from infra/terraform), with the cluster switched on
terraform apply -var create_cluster=true
eval "$(terraform output -raw get_credentials_command)"

# 2. Fill settings.yaml from the Terraform outputs
terraform output -raw artifact_registry_repo      # + /collector:<tag>
terraform output -raw collector_service_account
terraform output -raw archive_bucket
curl -s https://ifconfig.me                       # agents' egress IP, as <ip>/32

# 3. Push an image the cluster can pull
gcloud auth configure-docker us-central1-docker.pkg.dev
docker build -f docker/collector.Dockerfile -t <repo>/collector:<tag> .
docker push <repo>/collector:<tag>

# 4. Apply and check
kubectl kustomize deploy/k8s          # review what will be applied
kubectl apply -k deploy/k8s
kubectl -n netflow-sentry rollout status deploy/collector
kubectl -n netflow-sentry get svc collector-grpc   # EXTERNAL-IP for agents
kubectl -n netflow-sentry logs deploy/collector    # expect "archiving to gs://..."

# 5. Metrics stay internal; reach them with
kubectl -n netflow-sentry port-forward svc/collector-metrics 9100:9100

# 6. Tear down: the load balancer and cluster bill while they exist
kubectl delete -k deploy/k8s      # releases the load balancer first
terraform destroy
```

Don't commit real project values into `settings.yaml`. Keep them local, or let
`.github/workflows/deploy.yml` set them: it does steps 2 to 4 on every push to
`main` once its repository variables are configured.

## Agents

Point agents at the load balancer from the host being monitored:

```bash
COLLECTOR_ADDRESS=<EXTERNAL-IP>:50051 python -m netflow_sentry.agent.main
```

The gRPC endpoint has no TLS or authentication yet. That's why the Service
only admits `agentSourceRange`, and why its default is a reserved
documentation range (`203.0.113.0/32`) that admits nobody until it's set.

## Design notes and limits

- **One replica.** Prometheus counters live in process memory, and each agent
  holds one long-lived stream. Two replicas behind one Service would split the
  metrics, and a scrape through the Service would see only one pod. Scaling
  out needs per-pod scraping first (for example Google Managed Prometheus
  `PodMonitoring`, which Autopilot supports out of the box).
- **Rollouts interrupt agents briefly.** Agents reconnect by themselves, with
  backoff, once the new pod is ready.
- **Probes.** Readiness is a TCP check on the gRPC port. Liveness is
  `GET /metrics`. There's no gRPC health service in the collector yet.
- **Shutdown.** The collector handles SIGTERM by stopping gRPC with a 1s grace
  and then flushing the archive buffer. `terminationGracePeriodSeconds: 30`
  leaves room for that final GCS upload.
- **Archival needs Workload Identity.** If `ARCHIVE_BUCKET` is set and the
  pod can't get credentials, the GCS client fails at startup and the pod
  crash-loops. On GKE that usually means the SA annotation or the
  Terraform binding doesn't match.

## Verified so far

On a throwaway k3s cluster (`rancher/k3s:v1.31.4-k3s1` in
Docker), with the real collector and agent images:

- `kubectl kustomize` renders all four replacements (no `SET_BY_KUSTOMIZE`
  left) and leaves the `deploy-settings` ConfigMap out of the output.
- The image runs under the pod's security context (UID 10001, read-only root,
  no capabilities). The pod went Ready with QoS `Guaranteed`.
- With the default source range, an agent outside the cluster was refused at
  the load balancer. After setting `agentSourceRange` to the agent's network
  in `settings.yaml` and re-applying, the same agent streamed through the
  LoadBalancer and got `ack: success=True`. Port-forwarded `/metrics` showed
  `netflow_batches_received_total{agent_id="outside-agent"}` and
  `netflow_active_agents 1`.
- `kubectl delete pod` finished in about 2s, with the collector logging the
  stream close, so SIGTERM is handled rather than killed at the 30s timeout.

- After `kubectl delete pod`, an agent outside the cluster reconnected to the
  replacement pod by itself.
- `scripts/render_k8s_settings.sh`, which the deploy workflow uses, produced a
  `settings.yaml` that applied and rolled out.

On GKE Autopilot (2026-12-29): the pod was admitted with its security settings
unchanged, the load balancer admitted only `agentSourceRange`, Workload Identity gave
the pod write-only access to the bucket, and every record acknowledged before a pod was
deleted was found in the archive. Results are in
[docs/verification-log.md](../../docs/verification-log.md).
