#!/usr/bin/env bash
# Trusted verification runner with the matching SDK and read-only registry access. stdout = descriptor only.
set -euo pipefail
unit=${1:?unit}; image=${2:?target digest}; sha=${3:?gitlink SHA}
[[ -z ${PUBLISHER_TOKEN:-} ]] || { echo 'publisher credential forbidden in verification job' >&2; exit 1; }
[[ $sha =~ ^[a-f0-9]{40}$ && $(git rev-parse HEAD) == "$sha" ]] || exit 1
python -c 'from avernet_evolution.image_identity import pinned_image; import sys; pinned_image(sys.argv[1])' "$image"
case "$unit" in
  persona-strategy) dir=image-strategies/persona-heading ;;
  persona-evaluator) dir=image-evaluators/persona-heading ;;
  meeting-strategy) dir=image-strategies/meeting-llm ;;
  meeting-evaluator) dir=image-evaluators/meeting-ifeval ;;
  *) exit 2 ;;
esac
kind=${unit#*-}
module=strategy_release; [[ $kind == strategy ]] || module=evaluation_release
tmp=$(mktemp -d); cid=
trap 'if [[ -n $cid ]]; then docker rm "$cid" >/dev/null; fi; rm -rf "$tmp"' EXIT
git show "$sha:apps/evolution/examples/$dir/$kind.json" > "$tmp/manifest.json"
docker pull --platform linux/amd64 "$image" >&2
[[ $(docker inspect --type image -f '{{.Os}}/{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$image") == "linux/amd64 $sha" ]] || { echo 'unexpected target platform or revision' >&2; exit 1; }
cid=$(docker create --platform linux/amd64 --entrypoint /bin/false "$image")
docker cp "$cid:/opt/$kind/$kind.json" - | tar -xOf - | cmp "$tmp/manifest.json" -
sh apps/evolution/scripts/check_persona_image.sh "$kind" "$image" "${unit%-*}" >&2
python -m "avernet_evolution.$module" "$tmp/manifest.json" --commit "$sha" --image "$image"
