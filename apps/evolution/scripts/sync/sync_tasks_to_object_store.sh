#!/usr/bin/env bash
# Sync a task-archive Git checkout into an object-store read-only prefix and refresh tasks-index.json.
# Required env:
#   ARCHIVE_REPO_DIR   Local cached checkout of the task archive repository
#   RSI_OSS_TASKS_URI  Destination object-store prefix, e.g. oss://your-bucket/rsi/shared/aicoding
# Optional env:
#   ARCHIVE_BRANCH     Branch to fetch/reset (default: master)
#   OSSUTIL_BIN        Object-store CLI binary (default: ossutil)
#   PYTHON_BIN         Python 3.10+ interpreter (default: python3)
#   SKIP_GIT_FETCH     Set to 1 to skip git fetch/reset (e.g. local dry-run)
set -euo pipefail

: "${ARCHIVE_REPO_DIR:?set ARCHIVE_REPO_DIR to the local archive repository path}"
: "${RSI_OSS_TASKS_URI:?set RSI_OSS_TASKS_URI to the destination object-store prefix}"

ARCHIVE_BRANCH="${ARCHIVE_BRANCH:-master}"
OSSUTIL_BIN="${OSSUTIL_BIN:-ossutil}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${SKIP_GIT_FETCH:-0}" != "1" ]]; then
  git -C "$ARCHIVE_REPO_DIR" fetch --quiet origin "$ARCHIVE_BRANCH"
  git -C "$ARCHIVE_REPO_DIR" reset --hard --quiet "origin/${ARCHIVE_BRANCH}"
fi

ARCHIVE_SHA="$(git -C "$ARCHIVE_REPO_DIR" rev-parse HEAD)"
TMP_INDEX="$(mktemp)"
trap 'rm -f "$TMP_INDEX"' EXIT

"$PYTHON_BIN" "${SCRIPT_DIR}/build_tasks_index.py" \
  "${ARCHIVE_REPO_DIR}/tasks" \
  --archive-sha "$ARCHIVE_SHA" \
  --output "$TMP_INDEX"

DEST="${RSI_OSS_TASKS_URI%/}"
"$OSSUTIL_BIN" cp -r -u "${ARCHIVE_REPO_DIR}/tasks/" "${DEST}/tasks/"
"$OSSUTIL_BIN" cp -f "$TMP_INDEX" "${DEST}/tasks-index.json"
printf 'synced archive_sha=%s -> %s\n' "$ARCHIVE_SHA" "$DEST"
