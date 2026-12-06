#!/usr/bin/env bash
# Wiring check only: actual OpenClaw, fixed local responses, no external inference.
set -euo pipefail
: "${IMAGE_ID:?set IMAGE_ID to the local sha256 image ID of a reviewed OpenClaw image}"
[[ $IMAGE_ID =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
: "${1:?usage: probe.sh PINNED_DATASET_JSONL NEW_OUTPUT_DIR}"
: "${2:?provide a new private output directory}"
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
network="ifeval-probe-$(basename "$work" | tr '[:upper:]' '[:lower:]')"
docker network create --internal "$network" >/dev/null
cleanup() {
  docker rm -f "${network}-provider" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null
  rm -f "$work/parent.md" "$work/candidate.md"; rmdir "$work"
}
trap cleanup EXIT
printf '%s\n' IFEVAL_PARENT_PROBE > "$work/parent.md"
printf '%s\n' IFEVAL_CANDIDATE_PROBE > "$work/candidate.md"
docker run --pull=never --rm -d --network "$network" --network-alias model-proxy \
  --name "${network}-provider" --read-only --user 1000:1000 --cap-drop ALL \
  --security-opt no-new-privileges --entrypoint node "$IMAGE_ID" -e "$(cat "$here/probe-model.cjs")" >/dev/null
"${PYTHON:-python3}" -m avernet_evolution.plugins.verifiers.ifeval \
  --dataset "$1" --output "$2" --parent "$work/parent.md" --candidate "$work/candidate.md" \
  --image "$IMAGE_ID" --network "$network" --model probe-model
"${PYTHON:-python3}" - "$2/verdict.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1]))
if report['status'] != 'accept' or report['splits']['validation']['mean_delta'] != 1.0:
    raise SystemExit('unexpected probe result: check paired evidence')
PY
