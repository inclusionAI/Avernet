#!/usr/bin/env bash
# Run from a clean CI checkout of OCB. No workspace, credentials or .git in build context.
set -euo pipefail
unit=${1:?base|agent|persona-strategy|persona-evaluator|meeting-strategy|meeting-evaluator}
out=${2:?new context directory}
repo=submodules/avernet
sha=$(git rev-parse "HEAD:$repo")
[[ $(git ls-tree HEAD -- "$repo") == "160000 commit "* && $(git -C "$repo" rev-parse HEAD) == "$sha" ]] || { echo 'wrong Avernet gitlink' >&2; exit 1; }
[[ -z $(git -C "$repo" status --porcelain --untracked-files=normal) ]] || { echo 'dirty Avernet checkout' >&2; exit 1; }
mkdir "$out" # deliberately fail on reuse
app=apps/evolution
export_paths() { git -C "$repo" archive "$sha" "$@" | tar -xf - -C "$out"; }
pin() {
  [[ $2 =~ ^[a-z0-9][a-z0-9.:-]*(/[a-z0-9][a-z0-9._-]*)+@sha256:[a-f0-9]{64}$ ]] || { echo "expected immutable $1" >&2; exit 1; }
  printf 'ARG %s=%s\n' "$1" "$2"
}
case "$unit" in
  base|agent)
    export_paths packages/genome-contracts "$app/pyproject.toml" "$app/uv.lock" "$app/src"
    pin UV_BASE "${UV_BASE:?}" > "$out/Dockerfile"
    if [[ $unit == base ]]; then
      pin ARCA_TERMINAL_BASE "${ARCA_TERMINAL_BASE:?}" >> "$out/Dockerfile"
      file=$app/deploy/arca/Dockerfile
    else
      pin PYTHON_BASE "${PYTHON_BASE:?}" >> "$out/Dockerfile"
      file=$app/Dockerfile
    fi
    git -C "$repo" show "$sha:$file" | awk '!/^ARG (PYTHON_BASE|UV_BASE|ARCA_TERMINAL_BASE)(=|$)/' >> "$out/Dockerfile"
    if [[ $unit == agent ]]; then printf '\nFROM execution-agent\n' >> "$out/Dockerfile"; fi
    ;;
  persona-strategy|persona-evaluator|meeting-strategy|meeting-evaluator)
    case "$unit" in
      persona-strategy) dir=image-strategies/persona-heading ;;
      persona-evaluator) dir=image-evaluators/persona-heading ;;
      meeting-strategy) dir=image-strategies/meeting-llm ;;
      meeting-evaluator) dir=image-evaluators/meeting-ifeval ;;
    esac
    git -C "$repo" archive "$sha:$app/examples/$dir" | tar -xf - -C "$out"
    pin RSI_ARCA_BASE "${RSI_ARCA_BASE:?}" > "$out/Dockerfile"
    sed '/^ARG RSI_ARCA_BASE$/d' "$out/Dockerfile.arca" >> "$out/Dockerfile"
    if [[ $unit == meeting-evaluator ]]; then
      cp "${IFEVAL_INPUT:?supply pinned dataset from trusted artifact storage}" "$out/input_data.jsonl"
      (cd "$out" && printf '%s  input_data.jsonl\n' 67ffeee0fcb87c317c5b08a2de85557b4a7e96ada6178aa645b4954fe4b53d49 | sha256sum -c -)
    fi
    ;;
  *) echo 'unknown release unit' >&2; exit 2 ;;
esac
printf '\nLABEL org.opencontainers.image.revision="%s"\n' "$sha" >> "$out/Dockerfile"
printf 'unit=%s ocb=%s avernet=%s\n' "$unit" "$(git rev-parse HEAD)" "$sha"
