"""Bind approved linked or independent repository snapshots to one candidate."""

import fnmatch
import re

from .objects import digest, require
from .protocols import Failure


def independent(target):
    repos = target.get("repos")
    return isinstance(repos, list) and any(
        isinstance(row, dict) and "repository" in row for row in repos
    )


def valid_target_rule(path):
    """Exact file, last-component wildcard, or a recursive directory."""
    if not isinstance(path, str) or not 0 < len(path) <= 512:
        return False
    parts = path.split("/")
    return (
        all(
            part.casefold() not in {"", ".", "..", ".git"}
            and re.fullmatch(r"[\w.+@*-]+", part)
            for part in parts
        )
        and all("*" not in part for part in parts[:-1])
        and ("**" not in parts[-1] or parts[-1] == "**")
    )


def _covered(path, allowed):
    return any(
        rule == path
        or rule == "**"
        or (rule.endswith("/**") and path.startswith(rule[:-2]))
        or (
            "*" not in path
            and path.count("/") == rule.count("/")
            and fnmatch.fnmatchcase(path, rule)
        )
        for rule in allowed
    )


def resolve_independent(sources, target):
    """Compare each user restriction with the ceiling for this exact URL and ref."""
    repos = target.get("repos")
    require(
        set(target) == {"kind", "repos"}
        and target["kind"] == "repo"
        and isinstance(repos, list)
        and 0 < len(repos) <= 32,
        "invalid_repository_target",
    )
    rows, rules = [], []
    names, origins = set(), set()
    for repo in repos:
        require(
            isinstance(repo, dict)
            and set(repo) == {"name", "repository", "ref", "allowlist"},
            "invalid_repository_target",
        )
        name, url, ref = repo["name"], repo["repository"], repo["ref"]
        paths = repo["allowlist"]
        require(
            isinstance(name, str)
            and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name)
            and name.casefold() not in names
            and isinstance(url, str)
            and isinstance(ref, str)
            and (url, ref) not in origins
            and isinstance(paths, list)
            and 0 < len(paths) <= 512 - len(rules)
            and all(valid_target_rule(path) for path in paths),
            "invalid_repository_target",
        )
        allowed = next(
            (ruleset for u, r, ruleset in sources if (url, ref) == (u, r)), ()
        )
        require(
            allowed and all(_covered(path, allowed) for path in paths),
            "target_not_authorized",
        )
        names.add(name.casefold())
        origins.add((url, ref))
        rows.append({"name": name, "repository": url, "ref": ref})
        rules.extend(name + ":" + path for path in paths)
    return {"targets": rows}, rules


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
