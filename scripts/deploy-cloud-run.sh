#!/usr/bin/env bash
set -euo pipefail

PROJECT=snsgrowup
REGION=asia-northeast3
BUCKET=snsgrowup_cloudbuild
SERVICE=snsgrowup
SHA="$(git rev-parse HEAD)"
IMAGE="$REGION-docker.pkg.dev/$PROJECT/snsgrowup/web:$SHA"
BUILDER="projects/$PROJECT/serviceAccounts/801285688245-compute@developer.gserviceaccount.com"
API="https://cloudbuild.googleapis.com/v1/projects/$PROJECT/locations/$REGION"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
OBJECT="source/github-$SHA-${GITHUB_RUN_ID:-manual}-${GITHUB_RUN_ATTEMPT:-1}.tar.gz"
OBJECT_ENCODED="$(jq -rn --arg value "$OBJECT" '$value|@uri')"

# The deploy principal has object access; avoid gcloud's bucket metadata preflight.
# The official JSON API only requires object creation for this unique name.
git archive --format=tar.gz -o "$TMP/source.tar.gz" HEAD
TOKEN="$(gcloud auth print-access-token)"
curl --silent --show-error --fail-with-body \
  -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/gzip' \
  --data-binary @"$TMP/source.tar.gz" \
  "https://storage.googleapis.com/upload/storage/v1/b/$BUCKET/o?uploadType=media&name=$OBJECT_ENCODED&ifGenerationMatch=0" \
  > "$TMP/upload.json" || { cat "$TMP/upload.json"; exit 1; }
GENERATION="$(jq -er '.generation' "$TMP/upload.json")"
echo "Uploaded source: $OBJECT generation $GENERATION"

jq -n --arg bucket "$BUCKET" --arg object "$OBJECT" --arg generation "$GENERATION" \
  --arg image "$IMAGE" --arg builder "$BUILDER" '{
    source:{storageSource:{bucket:$bucket,object:$object,generation:$generation}},
    steps:[{name:"gcr.io/cloud-builders/docker",args:["build","-t",$image,"."]}],
    images:[$image],serviceAccount:$builder,options:{logging:"CLOUD_LOGGING_ONLY"},
    timeout:"900s"
  }' > "$TMP/build.json"
curl --silent --show-error --fail-with-body \
  -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  --data-binary @"$TMP/build.json" "$API/builds?projectId=$PROJECT" > "$TMP/operation.json" \
  || { cat "$TMP/operation.json"; exit 1; }
BUILD_ID="$(jq -er '.metadata.build.id // .response.id' "$TMP/operation.json")"
echo "Cloud Build: $BUILD_ID"

for ((attempt=1;attempt<=150;attempt++)); do
  TOKEN="$(gcloud auth print-access-token)"
  curl --silent --show-error --fail-with-body --retry 2 \
    -H "Authorization: Bearer $TOKEN" "$API/builds/$BUILD_ID" > "$TMP/status.json"
  STATUS="$(jq -er '.status' "$TMP/status.json")"
  echo "Cloud Build: $STATUS"
  case "$STATUS" in
    SUCCESS) break ;;
    FAILURE|INTERNAL_ERROR|TIMEOUT|CANCELLED|EXPIRED)
      jq '{status,statusDetail,logUrl}' "$TMP/status.json"; exit 1 ;;
    QUEUED|WORKING|PENDING|STATUS_UNKNOWN) sleep 6 ;;
    *) echo "Unexpected build status: $STATUS"; exit 1 ;;
  esac
done
[[ "$STATUS" == SUCCESS ]] || { echo "Cloud Build polling timed out"; exit 1; }
DIGEST="$(jq -er '.results.images[0].digest' "$TMP/status.json")"
DEPLOY_IMAGE="${IMAGE%:*}@$DIGEST"

# Record the actual live split for rollback; do not print the service environment.
gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" --format=json > "$TMP/old.json"
OLD="$(jq -er '[.status.traffic[] | select((.percent // 0)>0) | "\(.revisionName)=\(.percent)"] | join(",") | select(length>0)' "$TMP/old.json")"
URL="$(jq -er '.status.url' "$TMP/old.json")"
TAG="ci-${SHA:0:12}"
gcloud run deploy "$SERVICE" --project="$PROJECT" --region="$REGION" \
  --image="$DEPLOY_IMAGE" --timeout=900 --command=sh --args=scripts/start-production.sh --no-traffic --tag="$TAG" --quiet
# Tagged revision is tested before any production traffic is moved.
gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" --format=json > "$TMP/new.json"
REVISION="$(jq -er --arg tag "$TAG" '.status.traffic[] | select(.tag==$tag) | .revisionName' "$TMP/new.json")"
CANDIDATE_URL="$(jq -er --arg tag "$TAG" '.status.traffic[] | select(.tag==$tag) | .url' "$TMP/new.json")"
smoke() {
  local base="$1"
  curl --fail --silent --show-error --location --retry 3 --retry-all-errors --max-time 30 "$base/" -o /dev/null &&
  curl --fail --silent --show-error --location --retry 3 --retry-all-errors --max-time 30 "$base/channels/" -o /dev/null
}
cleanup_tag() {
  gcloud run services update-traffic "$SERVICE" --project="$PROJECT" --region="$REGION" --remove-tags="$TAG" --quiet
}
if ! smoke "$CANDIDATE_URL"; then
  cleanup_tag || true
  echo "Candidate smoke check failed; live revision unchanged"
  exit 1
fi
gcloud run services update-traffic "$SERVICE" --project="$PROJECT" --region="$REGION" \
  --to-revisions="$REVISION=100" --quiet
if ! smoke "$URL"; then
  gcloud run services update-traffic "$SERVICE" --project="$PROJECT" --region="$REGION" \
    --to-revisions="$OLD" --quiet
  cleanup_tag || true
  echo "Production smoke check failed; traffic rolled back"
  exit 1
fi
cleanup_tag || echo "Warning: candidate tag cleanup failed"
echo "SNSGROWUP deployed $SHA to $REVISION"
echo "$URL"
