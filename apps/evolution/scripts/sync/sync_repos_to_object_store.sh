#!/usr/bin/env bash
# Package pinned Git repositories into immutable <sha>.bundle files in object storage and refresh latest.json.
# Required env:
#   REPO_SPECS         Space-separated "<name>:<local_repo_dir>:<ref>" entries,
#                      e.g. "ocb:/cache/ocb:origin/dev avernet:/cache/ocb/submodules/avernet:HEAD"
#   RSI_OSS_REPOS_URI  Destination object-store prefix, e.g. oss://your-bucket/rsi/shared/repos
# Optional env:
#   OSSUTIL_BIN        Object-store CLI binary (default: ossutil)
#   PYTHON_BIN         Python 3.10+ interpreter (default: python3)
#   SKIP_GIT_FETCH     Set to 1 to skip git fetch (e.g. local dry-run)
set -euo pipefail

: "${REPO_SPECS:?set REPO_SPECS to space-separated name:dir:ref items}"
: "${RSI_OSS_REPOS_URI:?set RSI_OSS_REPOS_URI to the destination object-store prefix}"

OSSUTIL_BIN="${OSSUTIL_BIN:-ossutil}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
DEST="${RSI_OSS_REPOS_URI%/}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
MANIFEST_LINES="${TMP_DIR}/manifest.tsv"
: > "$MANIFEST_LINES"

for spec in $REPO_SPECS; do
  IFS=':' read -r name repo_dir ref <<< "$spec"
  if [[ -z "$name" || -z "$repo_dir" || -z "$ref" ]]; then
    echo "invalid REPO_SPECS entry: $spec (expected name:dir:ref)" >&2
    exit 2
  fi
  if [[ "${SKIP_GIT_FETCH:-0}" != "1" && "$ref" == origin/* ]]; then
    git -C "$repo_dir" fetch --quiet origin "${ref#origin/}"
  fi
  sha="$(git -C "$repo_dir" rev-parse "$ref")"
  bundle_rel="${name}/${sha}.bundle"
  bundle_file="${TMP_DIR}/${name}-${sha}.bundle"
  git -C "$repo_dir" bundle create "$bundle_file" "$ref"
  "$OSSUTIL_BIN" cp -u "$bundle_file" "${DEST}/${bundle_rel}"
  printf '%s\t%s\t%s\n' "$name" "$sha" "$bundle_rel" >> "$MANIFEST_LINES"
done

LATEST_JSON="${TMP_DIR}/latest.json"
"$PYTHON_BIN" - "$MANIFEST_LINES" "$LATEST_JSON" <<'PY'
import json
import sys
from pathlib import Path

manifest = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    name, sha, rel = line.split("\t")
    manifest[name] = {"sha": sha, "bundle": rel}
Path(sys.argv[2]).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY

"$OSSUTIL_BIN" cp -f "$LATEST_JSON" "${DEST}/latest.json"
cat "$LATEST_JSON"
