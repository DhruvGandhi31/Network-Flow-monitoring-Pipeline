# Deploying to Google Cloud, from scratch

Every step to go from an empty Google account to a collector running on GKE, what
each step does, what it costs, and how to remove it all. This is the path used for
the first real deployment on 2026-12-29; the tests and their results are in
[verification-log.md](verification-log.md).

Two things here were *not* run as written: `kubectl` was given a token directly instead
of using the login plugin and `get-credentials` (step 7), and the teardown.

Contents: [What you end up with](#what-you-end-up-with) ·
[Cost](#cost) · [Before you start](#before-you-start) · [Deploy](#deploy) ·
[Check it works](#check-it-works) · [Day to day](#day-to-day) ·
[Automatic deploys](#automatic-deploys-from-github) · [Tear down](#tear-down) ·
[Troubleshooting](#troubleshooting) · [Decisions](#decisions) ·
[Known issues](#known-issues)

## What you end up with

```mermaid
flowchart LR
    A[Agent on your machine] -->|gRPC, port 50051| LB[Load balancer<br/>admits only your IP]
    subgraph gke[GKE Autopilot]
        C[Collector pod]
    end
    LB --> C
    C -->|Workload Identity, no key| S[(Cloud Storage<br/>raw records, 30 days)]
    R[Artifact Registry] -->|image| C
    Y[You] -.->|kubectl port-forward| C
```

| Piece | What it's for |
|---|---|
| GKE Autopilot cluster | Runs the collector. Google manages the machines |
| Load balancer | Public address for agents, restricted to the IP range you give |
| Artifact Registry | Holds the two container images |
| Cloud Storage bucket | Archive of raw records. Private; objects are deleted after 30 days |
| Service accounts | One each for the collector, the cluster's nodes and GitHub Actions, with only the access each needs |
| Workload Identity pool | Lets GitHub Actions log in without a stored key |

Prometheus and Grafana are **not** deployed to the cloud. The collector's metrics stay
private inside the cluster, and you reach them through a tunnel
([below](#see-the-dashboard)).

## Cost

Rough figures at list price, for one collector:

| Item | Per hour |
|---|---|
| Cluster management fee | $0.10, usually covered by GKE's monthly free-tier credit (one cluster per billing account) |
| Collector pod (0.25 vCPU, 0.5 GiB) | about $0.014 |
| Load balancer rule | $0.025 |
| Images, storage, builds | next to nothing at this size |

That is **about $1 a day with the free-tier credit, or $3.30 without it**. It bills
whether or not any agent is connected, until you [tear it down](#tear-down). Check
the current [GKE](https://cloud.google.com/kubernetes-engine/pricing) and
[load balancing](https://cloud.google.com/load-balancing/pricing) prices, and set a
budget alert under *Billing > Budgets & alerts*. An alert only sends email; it does
not stop spending.

## Before you start

You need:

- A Google account with an open billing account (free credits are fine).
- [`gcloud`](https://cloud.google.com/sdk/docs/install),
  [Terraform](https://developer.hashicorp.com/terraform/install) 1.6 or newer, and
  `kubectl`.
- The GKE login plugin for `kubectl`: `gcloud components install gke-gcloud-auth-plugin`
- This repository with its Python environment set up (see the main README).

Docker isn't needed: Google builds the images in step 5.

The commands are for Bash. On Windows use Git Bash, from the repository root. Keep
one terminal open throughout, because later steps use variables set in earlier ones.

## Deploy

### 1. Log in and check the account

```bash
gcloud auth login
gcloud auth list          # the starred account is the one that will be used
```

### 2. Create a project of its own

A separate project keeps costs visible and can be deleted in one go. Project IDs are
unique across all of Google Cloud, so add some digits.

```bash
export PROJECT_ID=netflow-sentry-12345       # choose your own
gcloud projects create "$PROJECT_ID" --name="netflow-sentry-live"
gcloud billing accounts list                 # copy the ACCOUNT_ID
gcloud billing projects link "$PROJECT_ID" --billing-account=YOUR_ACCOUNT_ID
```

`gcloud` still has its old default project. The commands here name the project every
time, so nothing can land in the wrong one.

### 3. Create the infrastructure

```bash
cd infra/terraform
echo "project_id = \"$PROJECT_ID\"" > terraform.tfvars     # ignored by git
export GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)
terraform init
terraform plan -var create_cluster=true -out=live.tfplan
```

Read the plan before going on. In a new project it should end with **25 to add, 0 to
change, 0 to destroy**. Then:

```bash
terraform apply live.tfplan && rm live.tfplan
cd ../..
```

This took about 8 minutes, 6.5 of them for the cluster.

- **Billing starts here.** Without `-var create_cluster=true`, only the cheap parts
  are created.
- **Pass that flag every time.** A later `terraform apply` without it *deletes the
  cluster*, because the default is off.
- **Keep `terraform.tfstate`.** This file in `infra/terraform` is Terraform's only
  record of what it created. It isn't in git. If it's lost, `terraform destroy`
  can't clean up and you have to delete the project instead.
- **The access token lasts an hour.** If Terraform reports an authentication error,
  run the `export` line again.

### 4. Allow Cloud Build

Terraform doesn't manage this one, because only manual builds need it.

```bash
gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID"
```

### 5. Build and push the images

```bash
export TAG=$(git rev-parse HEAD)
git archive --format=tar.gz -o ../netflow-src.tgz HEAD
gcloud builds submit ../netflow-src.tgz --project "$PROJECT_ID" \
  --config deploy/cloudbuild.yaml --substitutions=_TAG="$TAG"
```

About a minute and a half. `git archive` packs only what is committed, so local files
such as `terraform.tfvars` are never uploaded, and the image matches the commit it is
tagged with.

### 6. Fill in the Kubernetes settings

Work on a copy, so project values and your IP address never end up in a commit.

```bash
export MY_IP=$(curl -s https://checkip.amazonaws.com)
cp -r deploy/k8s ../netflow-k8s

COLLECTOR_IMAGE="us-central1-docker.pkg.dev/$PROJECT_ID/netflow-sentry/collector:$TAG" \
COLLECTOR_SERVICE_ACCOUNT="netflow-sentry-collector@$PROJECT_ID.iam.gserviceaccount.com" \
ARCHIVE_BUCKET="netflow-sentry-archive-$PROJECT_ID" \
AGENT_SOURCE_RANGE="$MY_IP/32" \
  bash scripts/render_k8s_settings.sh > ../netflow-k8s/settings.yaml
```

`AGENT_SOURCE_RANGE` decides who may connect. Agents on other networks need their
public addresses covered too. **Never set it to `0.0.0.0/0`**: the port has no
encryption or login yet, so anyone could send data to it.

### 7. Deploy the collector

```bash
gcloud container clusters get-credentials netflow-sentry \
  --region us-central1 --project "$PROJECT_ID"
kubectl apply -k ../netflow-k8s
kubectl -n netflow-sentry rollout status deployment/collector --timeout=10m
```

The first rollout took 2 minutes 25 seconds. Autopilot starts with no machines, so
messages like `no nodes available`, `cannot EnsureLoadBalancer() with no hosts` and
one failed readiness probe are normal during that time.

### 8. Connect an agent

```bash
kubectl -n netflow-sentry get service collector-grpc      # wait for EXTERNAL-IP
COLLECTOR_ADDRESS=THAT_IP:50051 .venv/Scripts/python -m netflow_sentry.agent.main
```

(On Linux and macOS: `.venv/bin/python`.) Expect lines like
`ack: success=True records_received=557`. The address starts working about a minute
after it appears; the agent keeps retrying by itself.

## Check it works

```bash
# Is it archiving with the right identity? Expect "archiving to gs://..." and, after
# a minute with an agent connected, "archived N records to flows/..."
kubectl -n netflow-sentry logs deployment/collector

# Are records arriving?
gcloud storage ls -r "gs://netflow-sentry-archive-$PROJECT_ID/flows/**"

# Does the real infrastructure still match the code? Expect "No changes".
(cd infra/terraform && terraform plan -var create_cluster=true)

# How does it cope with 50 agents?
.venv/Scripts/python scripts/load_test.py THAT_IP:50051 --agents 50 --records 50 --seconds 60
```

The load test's records are made up, but they do go into the archive and metrics,
under agent names starting with `load-`.

### See the dashboard

Open a tunnel to the private metrics port and leave it running:

```bash
kubectl -n netflow-sentry port-forward service/collector-metrics 19100:9100
```

The raw metrics are now at http://localhost:19100/metrics. For the dashboard, run
Prometheus and Grafana locally with Docker Desktop, pointed at the tunnel. In
`deploy/prometheus/prometheus.yml`, temporarily change the target `collector:9100` to
`host.docker.internal:19100`, then:

```bash
cd deploy && docker compose up -d --no-deps prometheus grafana
```

Open http://localhost:3000/d/netflow-sentry-overview. Afterwards run
`docker compose down` and undo the change to the target.

![Grafana showing a Windows host reporting to the collector on GKE](images/gcp-dashboard.png)

The tunnel closes whenever the collector pod is replaced. Just start it again.

## Day to day

**Your IP address changed** (common on home internet), and agents now time out.
Update the allowed range:

```bash
sed -i "s|agentSourceRange:.*|agentSourceRange: \"$(curl -s https://checkip.amazonaws.com)/32\"|" ../netflow-k8s/settings.yaml
kubectl apply -k ../netflow-k8s
```

**Deploy a new version.** Commit, then repeat steps 5 to 7. The switch interrupts
agents for a few seconds; they reconnect by themselves.

**Pause without deleting.** `kubectl -n netflow-sentry scale deployment/collector --replicas=0`
stops the pod charge, but the cluster fee and the load balancer keep billing.

**Read the logs** in the console under *Logging*, or with `kubectl logs`. Go by the
level written in the text: Google labels every collector line `ERROR`
([why](#known-issues)).

**Read an archived file.** Each is gzipped, with one JSON record per line:

```bash
gcloud storage cat gs://BUCKET/flows/dt=.../FILE.ndjson.gz | gunzip | head
```

**Keep the data private.** Archived records list the addresses each host talks to and
the programs doing it. The bucket is closed to the public; keep it that way.

## Automatic deploys from GitHub

`.github/workflows/deploy.yml` does steps 5 to 7 after CI passes on `main`. It is off
until you add these under *Settings > Secrets and variables > Actions > Variables*
(they aren't secrets, since GitHub logs in with a short-lived token):

| Variable | Value |
|---|---|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `terraform output -raw workload_identity_provider` |
| `GCP_SERVICE_ACCOUNT` | `terraform output -raw ci_service_account` |
| `ARTIFACT_REGISTRY_REPO` | `terraform output -raw artifact_registry_repo` |
| `GKE_CLUSTER` | `netflow-sentry` |
| `GCP_REGION` | `us-central1` |
| `GCP_PROJECT_ID` | your project ID |
| `ARCHIVE_BUCKET` | `terraform output -raw archive_bucket` |
| `COLLECTOR_SERVICE_ACCOUNT` | `terraform output -raw collector_service_account` |

On the *Secrets* tab of the same page, add one secret, `AGENT_SOURCE_NAME`: your IP
followed by `/32`. It isn't a credential, but on a public repository the workflow logs
are public, and a secret is hidden in them. Update it when your IP changes, then run the
workflow again.

Then run *Actions > Deploy > Run workflow*, or push to `main`. Before destroying the
cluster, delete `GKE_CLUSTER`, or the next push fails trying to deploy to it.

A run takes about a minute and a half. If you forget the secret, the images are still
pushed but the deploy job stops with `AGENT_SOURCE_RANGE: is not set`, and the running
collector is left alone.

## Tear down

```bash
kubectl delete -k ../netflow-k8s                 # first: removes the load balancer
cd infra/terraform
export GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)
terraform destroy                                # also deletes the archived records
```

The order matters. Kubernetes created the load balancer, so Terraform doesn't know
about it, and it can be left behind and keep billing if the cluster goes first.

To be certain that nothing is left, delete the project too. This is the simplest
option if you are finished, and it also removes the Cloud Build upload bucket, which
Terraform doesn't manage:

```bash
gcloud projects delete "$PROJECT_ID"             # can be undone for 30 days
```

If you keep the project and deploy again within 30 days, add
`-var wif_pool_id=github-actions-2`, because Google reserves the old pool's name.

**Teardown has not been run yet**; the first deployment was still up when this was
written.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| Agent: `UNAVAILABLE ... tcp handshaker shutdown` | Within a minute or so of the address appearing, wait. Otherwise your IP isn't in the allowed range: see [Day to day](#day-to-day) |
| Agent: `RESOURCE_EXHAUSTED: Concurrent RPC limit exceeded!` | More than 64 agents. Raise `MAX_AGENT_STREAMS` in `deployment.yaml` |
| `EXTERNAL-IP` stays `<pending>` | Normal until the first machine starts. After 10 minutes, look at `kubectl -n netflow-sentry describe service collector-grpc` |
| Pod restarts and the log mentions credentials | The service account in `settings.yaml` doesn't match the one Terraform created |
| `ImagePullBackOff` | The tag in `settings.yaml` was never pushed. Repeat step 5 with the same `TAG` |
| `kubectl`: `gke-gcloud-auth-plugin not found` | Install the plugin (see [Before you start](#before-you-start)) and open a new terminal |
| `netflow_archive_records_dropped_total` rises | More records than the archive buffer holds: see [Known issues](#known-issues) |
| Deploy workflow: `AGENT_SOURCE_RANGE: is not set` | GitHub found no repository secret called exactly `AGENT_SOURCE_NAME`. Check that it's on the *Secrets* tab, under *Actions*. In a working run its value shows as `***` |
| Terraform: `Error 403 ... API has not been used` | The API was only just enabled. Wait a minute and run it again |

## Decisions

**A new project.** The account already had others, including one with a different
app. A separate project avoids touching them and can be deleted whole.

**Cloud Build rather than local Docker.** Docker was unavailable on the machine at
the time. It also means deploying by hand needs no Docker, so the build file was kept
as `deploy/cloudbuild.yaml`.

**Images tagged with the commit, not `latest`.** You can always tell which code is
running, and it matches what the deploy workflow does.

**Terraform uses a short-lived token.** The usual alternative,
`gcloud auth application-default login`, leaves a long-lived credential on disk.

**Settings filled in on a copy.** It keeps the project ID and home IP address out of a
public repository.

**Metrics stay private.** They reveal host names and activity, and have no login.

**Prometheus and Grafana stay local.** Running them in the cluster would add cost and
need logins and storage, which one collector doesn't justify.

## Known issues

Found during the deployment. None is fixed in the code yet.

**1. The archive drops records above about 830 a second.** The buffer holds 50,000
records and is only uploaded every 60 seconds, however full it is. The Windows machine
used for testing normally sent 110 to 160 records a second, so five to seven similar
hosts would reach the limit. Metrics are unaffected, drops are counted, and the `ArchiveUnhealthy`
alert fires. An acknowledged batch is therefore not always an archived one.

*Workaround, tested:* upload more often, by adding this under `env:` in
`deployment.yaml`. With it, 2,000 records a second were archived with none lost.

```yaml
- name: ARCHIVE_FLUSH_SECONDS
  value: "10"
```

*Proper fix:* also upload when the buffer is, say, half full.

**2. Dropping floods the log.** The collector writes one warning for every batch that
loses records: 538 lines in about two minutes of overload. It should summarise.

**3. Google labels every log line `ERROR`.** Python writes its log to stderr, which
Cloud Logging treats as errors, so filtering or alerting on severity is useless. The
fix is to log to stdout, or as JSON with a `severity` field.

**4. The default network allows SSH and RDP from anywhere.** Google adds these firewall
rules (`default-allow-ssh`, `default-allow-rdp`) to the default network of a new
project. Nothing here needs them. Safe to delete if the project is used for nothing
else, though a dedicated network in Terraform would be the better answer.

**5. No encryption or login on the agent port.** The IP restriction is the only
protection, and records cross the internet unencrypted. Fine for a test; add TLS and
agent authentication before real use.
