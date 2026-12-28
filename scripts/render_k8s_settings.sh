#!/usr/bin/env bash
# Print deploy/k8s/settings.yaml filled in from environment variables. Used by the
# deploy workflow, so that project values never have to be committed.
set -euo pipefail

cat <<YAML
apiVersion: v1
kind: ConfigMap
metadata:
  name: deploy-settings
  annotations:
    config.kubernetes.io/local-config: "true"
data:
  collectorImage: "${COLLECTOR_IMAGE:?is not set}"
  collectorGcpServiceAccount: "${COLLECTOR_SERVICE_ACCOUNT:?is not set}"
  archiveBucket: "${ARCHIVE_BUCKET:?is not set}"
  agentSourceRange: "${AGENT_SOURCE_RANGE:?is not set}"
YAML
