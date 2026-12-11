#!/usr/bin/env bash
# Use the same local model variables as Singlebox, including ordinary shell assignments.
set -e
example_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$example_dir/../../../.."
if [ -f singlebox/.env.local ]; then
    set -a
    . ./singlebox/.env.local
    set +a
fi
exec python3 "$example_dir/practice_join.py" --table-model "$@"
