"""Bind every writable repository to one linked snapshot and one candidate."""

from .objects import digest, require
from .protocols import Failure


def resolve_targets(cfg, target):
    """All refs select the same root snapshot. Dependencies follow its pinned links."""
    repos = target.get("repos")
    allowed = cfg.snapshot_repositories or (cfg.repository,)
    require(
        set(target) == {"kind", "repos"}
        and isinstance(repos, list)
        and 0 < len(repos) <= len(allowed)
    )
    seen = set()
    rules = []
    for repo in repos:
        require(isinstance(repo, dict) and set(repo) == {"name", "ref", "allowlist"})
        name = repo["name"]
        paths = repo["allowlist"]
        require(
            isinstance(name, str)
            and name in allowed
            and name not in seen
            and isinstance(repo["ref"], str)
            and repo["ref"] == repos[0]["ref"]
            and isinstance(paths, list)
            and paths
            and all(isinstance(p, str) and p for p in paths),
            "invalid_repository_target",
        )
        seen.add(name)
        rules.extend(name + ":" + p for p in paths)
    cfg.validate_scope(rules)
    return repos[0]["ref"], tuple(rules)


def verified_patches(patches, frozen):
    """Check the whole set before dispatching any evaluation or delivery work."""
    require(
        isinstance(patches, list) and patches, "missing_candidate", Failure.CONFLICT
    )
    seen = set()
    for patch in patches:
        name = patch.get("repo") if isinstance(patch, dict) else None
        require(
            isinstance(name, str)
            and name not in seen
            and name in frozen
            and patch.get("base_sha") == frozen[name]["sha"]
            and isinstance(patch.get("unified_diff"), str)
            and patch["unified_diff"]
            and patch.get("bundle_sha256")
            == "sha256:" + digest(patch["unified_diff"].encode()),
            "candidate_changed",
            Failure.CONFLICT,
        )
        seen.add(name)
    return patches


def patch_view(patches):
    if len(patches) == 1:
        return {"diff": patches[0]["unified_diff"]}
    return {
        "patches": [
            {
                "repo": p["repo"],
                "base_sha": p["base_sha"],
                "diff": p["unified_diff"],
                "bundle_sha256": p["bundle_sha256"],
            }
            for p in patches
        ]
    }
