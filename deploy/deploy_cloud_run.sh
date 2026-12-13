#!/usr/bin/env bash
# Deploy the trip agent to Google Cloud Run (Assignment 6).
# Usage:  PROJECT_ID=my-project ./deploy/deploy_cloud_run.sh
# Needs:  gcloud CLI logged in; the Anthropic key in Secret Manager as "anthropic-api-key"
#         (omit it to deploy in demo mode, which needs no key).
set -euo pipefail
PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-us-east1}"
SERVICE="${SERVICE:-trip-agent}"
GIT_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo manual)"

gcloud config set project "$PROJECT_ID"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
    secretmanager.googleapis.com logging.googleapis.com monitoring.googleapis.com

# One-time:  printf '%s' "$ANTHROPIC_API_KEY" | gcloud secrets create anthropic-api-key --data-file=-
#            printf '%s' "$ADMIN_PASSWORD"   | gcloud secrets create trip-agent-admin --data-file=-
SECRETS="ADMIN_PASSWORD=trip-agent-admin:latest"
if gcloud secrets describe anthropic-api-key >/dev/null 2>&1; then
  SECRETS="ANTHROPIC_API_KEY=anthropic-api-key:latest,$SECRETS"
fi

# Concurrency 20 per 1-vCPU instance: with the long-lived MCP servers a turn costs about 0.12 CPU-s
# of app work (ops/load_test.py), so 20 concurrent sessions keep the app's own p95 near 3 s; the rest
# of a turn is waiting on the Claude API. (With per-turn stdio servers it was 2.2 CPU-s and 45 s.)
# Builds the Dockerfile with Cloud Build (the build runs the offline tests), pushes the image,
# and rolls out a new revision. The startup probe calls Streamlit's /_stcore/health (Cloud Run
# ignores the Dockerfile HEALTHCHECK); traffic moves only once the new revision passes it, so a
# revision that fails to start never serves. Roll back with:
#   gcloud run services update-traffic $SERVICE --to-revisions=<old>=100
gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --allow-unauthenticated \
  --port 8080 \
  --cpu 1 --memory 1Gi \
  --concurrency 20 \
  --min-instances 1 --max-instances 5 \
  --timeout 3600 \
  --session-affinity \
  --startup-probe "httpGet.path=/_stcore/health,httpGet.port=8080,periodSeconds=5,timeoutSeconds=4,failureThreshold=24" \
  --set-env-vars "APP_VERSION=$GIT_SHA,MCP_TRANSPORT=http,AGENT_MODEL=claude-sonnet-5-5,ROUTER_MODEL=claude-haiku-5-5,FALLBACK_MODEL=claude-haiku-5-5,MAX_TURNS_PER_SESSION=40" \
  --set-secrets "$SECRETS" \
  --labels "app=trip-agent,course=info7375,group=8"

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')"
echo "Deployed $GIT_SHA to $URL"
curl -fsS "$URL/_stcore/health" && echo "  <- smoke test through the public URL (the probe already gated traffic)"

# Log-based metrics for alerting (idempotent: errors if they already exist, which is fine).
gcloud logging metrics create trip_agent_degraded_turns \
  --description="Turns that errored or used the degraded reply" \
  --log-filter='resource.type="cloud_run_revision" AND jsonPayload.type="turn" AND (jsonPayload.outcome="error" OR jsonPayload.outcome="degraded")' || true
gcloud logging metrics create trip_agent_validator_sendbacks \
  --description="Replies the output check sent back" \
  --log-filter='resource.type="cloud_run_revision" AND jsonPayload.type="turn" AND jsonPayload.validator.send_backs>0' || true
gcloud logging metrics create trip_agent_thumbs_down \
  --description="Thumbs-down feedback" \
  --log-filter='resource.type="cloud_run_revision" AND jsonPayload.type="feedback" AND jsonPayload.score=0' || true
echo "Optional: route turn logs to BigQuery for long-term metrics:"
echo "  gcloud logging sinks create trip-agent-bq bigquery.googleapis.com/projects/$PROJECT_ID/datasets/trip_agent_logs --log-filter='jsonPayload.type=(\"turn\" OR \"feedback\")'"
