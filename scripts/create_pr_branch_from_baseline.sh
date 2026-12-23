#!/usr/bin/env bash
set -euo pipefail

# Create a PR branch from a baseline release branch and replay the current
# branch's authored commits that are not already reachable from the baseline.
# Usage: scripts/create_pr_branch_from_baseline.sh <baseline> [pr-branch]

baseline=${1:?usage: $0 <baseline-branch> [pr-branch]}
current=$(git branch --show-current)
[[ -n "$current" ]] || { echo "detached HEAD is not supported" >&2; exit 2; }
pr_branch=${2:-codex/${current##*/}-pr-$(date +%Y%m%d)}

if [[ "$current" == "$pr_branch" ]]; then
  echo "PR branch must differ from the source branch: $current" >&2
  exit 2
fi

git fetch origin "$baseline"
base_ref="origin/$baseline"

# Preserve author-owned non-merge commits in chronological order. The optional
# author filter prevents unrelated commits from the same release branch from
# being copied into the PR.
mapfile -t commits < <(
  git log --no-merges --reverse --format='%H' --author="$(git config user.email)" "$base_ref..$current"
)
if (( ${#commits[@]} == 0 )); then
  echo "No commits by $(git config user.email) found after $base_ref" >&2
  exit 1
fi

git worktree add -b "$pr_branch" "${PR_WORKTREE:-$HOME/.codex/worktrees/${pr_branch//\//-}/Avernet}" "$base_ref"
worktree=$(git worktree list --porcelain | awk -v b="refs/heads/$pr_branch" '
  $1 == "worktree" { path=$2 }
  $1 == "branch" && $2 == b { print path; exit }
')
cd "$worktree"
for commit in "${commits[@]}"; do
  git cherry-pick "$commit"
done

echo "Created $pr_branch from $base_ref"
git log --oneline "$base_ref..HEAD"
