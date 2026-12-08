#!/bin/sh
# Verify the built image, before registry credentials enter the CI job.
# Run from a trusted checkout with the matching Avernet SDK on PATH.
set -eu
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo 'usage: check_persona_image.sh strategy|evaluator LOCAL_IMAGE [persona|meeting]' >&2
    exit 2
fi
case "$1" in
    strategy) stages=strategy ;;
    evaluator) stages='parent candidate' ;;
    *) echo 'expected strategy or evaluator' >&2; exit 2 ;;
esac
case "${3:-persona}" in
    persona) probe=avernet_evolution.plugins.persona_probe ;;
    meeting) probe=avernet_evolution.plugins.meeting_probe ;;
    *) exit 2 ;;
esac
image=$2
case "$image" in ''|-*) echo 'invalid image reference' >&2; exit 2 ;; esac
result=$(mktemp)
trap 'rm -f "$result"' EXIT
invoke() {
    docker run --rm --pull never --network none --read-only --tmpfs /tmp:size=32m \
        --cpus 1 --memory 512m --pids-limit 64 --cap-drop ALL --security-opt no-new-privileges=true -e RSI_INPUT \
        --entrypoint /opt/venv/bin/python "$image" -m avernet_evolution.plugins.offline_step >"$result"
}
for stage in $stages; do
    RSI_INPUT=$(python -m "$probe" input --stage "$stage")
    export RSI_INPUT
    invoke
    if [ "${3:-persona}" = meeting ]; then
        RSI_INPUT=$(python -m "$probe" continue --job "$RSI_INPUT" --result "$result")
        invoke
    fi
    python -m "$probe" check --job "$RSI_INPUT" --result "$result"
    printf 'verified %s fixture for %s\n' "$stage" "$image"
done
