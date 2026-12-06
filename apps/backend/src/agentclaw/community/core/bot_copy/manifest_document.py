"""The manifest document a bot's copyable configuration serializes into.

One emitter, two callers: the copy route builds this document and persists it
under a *destination* bot's key, and the export route builds the same document
and returns it without creating anything. Keeping one emitter is what makes the
two surfaces unable to describe the same bot differently — the failure mode this
codebase has already paid for once, when three places answered "what is
supported" and drifted.

**The document is a reference, not a snapshot.** Its ``sources.from_bot`` entry
names the source bot and its owner, and the workspace rides that reference: a
``protocol: bot`` entry converges through a per-engine workspace sync at apply
time rather than carrying bytes in the document. A consumer therefore depends on
the source bot still existing, running the same engine, in the same environment,
with a device binding. That is copy's contract, and export inherits it
deliberately — a self-contained document would need a git or object-store source
this surface does not have.

**What is deliberately absent.** ``mcp``, ``engine_config`` and ``cli_tools`` are
not serialized from the source at all: MCP is a passport grant rather than only a
config row, ``engine_config`` has no materialiser (so a document declaring it is
refused), and ``cli_tools`` are platform-installed per-bot rows. A caller that
needs to know what was left out reads the warnings the export surface derives
from the source — never from this document, which omits those sections by
construction and so can never be evidence that they were omitted.

Pure by design: every input arrives as an argument, and this module reads no
store, so both callers and their unit tests drive it without a fixture graph.
"""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

import yaml

if TYPE_CHECKING:  # pragma: no cover - typing only
    # Typed only for the serializer's signature; the runtime values come from
    # DI, and the caller already holds one.
    from agentclaw.community.core.skill_center.skill_set_apply import (
        SkillSetApplySnapshot,
    )

__all__ = [
    "FILE_SYNC_PATH",
    "build_manifest_document",
    "derive_skill_sets_from_snapshot",
    "derive_direct_cli_codes",
]

#: The literal ``path`` the serializer writes on the file-sync resources entry.
#: A constant, not resolved from either bot: a per-engine sync strategy builds
#: the real source/target workspace paths at sync time, and the manifest's job
#: is to declare *that a workspace sync happens* and *which source bot to read
#: from*. The trailing slash marks it a directory tree.
FILE_SYNC_PATH = "workspace/"


def build_manifest_document(
    *,
    script_body: str,
    source_bot_id: str,
    source_owner_id: str,
    excludes: tuple[str, ...] = (),
    render_screen_rows: tuple[dict[str, str], ...] = (),
    skill_sets: list[dict[str, Any]] | None = None,
    task_nav: bool = True,
    direct_cli_codes: tuple[str, ...] | None = None,
) -> str:
    """Serialize a source bot's configuration into a manifest config document.

    The document is what the copy route stores under the destination bot's key
    and what ManifestCompiler compiles; for export it is the response body. It
    declares a top-level ``sources.from_bot`` (``protocol: bot`` plus the source
    bot's ``bot_id`` and ``owner_id`` — a ``bot_id`` is not globally unique, so
    the owner disambiguates the row the sync reads) and one ``resources`` entry
    that uses it with the literal ``workspace/`` path. ``excludes`` is written
    into that entry so the compiler and the sync read one source of truth rather
    than reaching back across modules for the copy ledger.

    ``render_screen_rows`` carries the source's render-screen set as the
    ``bot_config.render_screen`` kind, each ``(name, cdn_url)`` row serialized
    verbatim. An empty tuple omits the key entirely, so a source with no screens
    leaves that kind undeclared (untouched) rather than as an overwrite-to-empty.

    ``task_nav`` controls the ``bot_config.task_nav`` entry. A copy emits it
    (the default) because every copy converges the destination's
    workflow-permission grants from the source, and the clawweb clone endpoint
    handles a grant-less source gracefully, so always-emit needs no probe. An
    export passes ``False``: it emits a document meant to be reusable by a bot
    that is not a clone of the source, and a live cross-bot grant clone is the
    one thing in copy's output that cannot be so reused.

    ``skill_sets`` is the declared segment, or ``None`` to omit it (which reads
    as a brand-new bot's baseline). The caller derives it with
    :func:`derive_skill_sets_from_snapshot`; this function never reads a store.
    """
    resources_entry: dict[str, Any] = {"path": FILE_SYNC_PATH, "from": "from_bot"}
    if excludes:
        resources_entry["excludes"] = list(excludes)
    bot_config: dict[str, Any] = {}
    if task_nav:
        bot_config["task_nav"] = [
            {
                "type": "bot",
                "source_bot_id": source_bot_id,
                "source_owner_id": source_owner_id,
            }
        ]
    if render_screen_rows:
        bot_config["render_screen"] = [dict(row) for row in render_screen_rows]
    manifest: dict[str, Any] = {
        "resources": [resources_entry],
        "bot_config": bot_config,
    }
    if direct_cli_codes is not None:
        manifest["capabilities"] = {
            "clis": [{"cli_code": code} for code in direct_cli_codes],
            "skill_sets": [
                row if row["name"] == "default" else {"clis": [], **row}
                for row in skill_sets or ()
            ],
        }
    elif skill_sets is not None:
        manifest["skill_sets"] = skill_sets
    sources: dict[str, Any] = {
        "from_bot": {
            "protocol": "bot",
            "bot_id": source_bot_id,
            "owner_id": source_owner_id,
        },
    }
    document: dict[str, Any] = {
        "schema_version": 1,
        "script": {"body": script_body},
        "sources": sources,
        "manifest": manifest,
    }
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


def derive_direct_cli_codes(snapshot: "SkillSetApplySnapshot | None") -> tuple[str, ...] | None:
    """Select aggregate serialization for a snapshot with market CLI configuration."""
    if snapshot is None:
        return None
    direct = snapshot.direct_cli_codes
    if direct or snapshot.cli_exclusions or any(group.cli_codes for group in snapshot.sets):
        return tuple(sorted(direct))
    return None


def derive_skill_sets_from_snapshot(
    snapshot: "SkillSetApplySnapshot | None",
) -> list[dict[str, Any]] | None:
    """Derive the ``skill_sets`` segment from a snapshot.

    The snapshot is the apply engine's source of truth and covers
    manifest-managed and legacy bots alike. Its ``sets`` tuple carries the
    ordinary sets and (optionally) one default set row. A persisted Default
    or applicable platform policy can supply the Default reference. Skill
    members are serialized by origin from the snapshot's
    ``skills`` catalog: center → ``{name, origin: center, skill_uuid}``, repo →
    ``{name, origin: repo, repo_path}``, local → ``{name, origin: local, from:
    from_bot}``; MCP members become ``{server_code}`` rows.

    Local members reference the top-level ``sources.from_bot`` named source this
    document emits for the file-sync entry: the ``(SKILLS, BOT)`` support-matrix
    cell is open so the declaration validates, and the resolve step
    reverse-looks-up the source bot's ``ac_skill`` row and registers the
    destination row without uploading — the physical package rides the
    workspace file-sync.

    ``None`` is returned when the snapshot has no sets at all: the source is a
    brand-new bot and the destination inherits the same baseline.
    """
    if snapshot is None:
        return None
    if not snapshot.sets:
        return [{"name": "default"}] if snapshot.scope.platform_default_clis and snapshot.direct_cli_codes else None
    catalog = {int(item["id"]): item for item in snapshot.skills}
    by_uuid = {
        item["skill_uuid"]: item
        for item in snapshot.skills
        if item.get("skill_uuid")
    }
    defaults = [item for item in snapshot.sets if item.is_default]
    default_clis = snapshot.scope.platform_default_clis
    # Before a Default row exists, the resolver still supplies policy CLIs
    # and MCPs. Omitting Default from an explicit list asks it to exclude them.
    default_present = bool(defaults or default_clis or snapshot.platform_default_codes)
    if default_clis:
        # A declaration that re-enables Default would collide with a regular
        # Set holding a code the source has excluded from the platform policy.
        set_clis = {code for item in snapshot.sets if not item.is_default for code in item.cli_codes}
        exclude_codes = {code for _, code in snapshot.cli_exclusions}
        has_skill_or_mcp = any(
            any((item.id, sid) not in snapshot.skill_exclusions for sid in item.skill_ids)
            or any((item.id, code) not in snapshot.mcp_exclusions
                   for code in set(item.mcp_codes) | snapshot.platform_default_codes)
            for item in defaults
        )
        if default_clis & set_clis or (default_clis <= exclude_codes and not has_skill_or_mcp):
            default_present = False
    result: list[dict[str, Any]] = []
    if default_present:
        # The default entry carries only ``{name}``. Its presence is the
        # destination's default switch; listing its members would be rejected by
        # ``validate_capabilities`` (``unknown_field``).
        result.append({"name": "default"})
    for group in snapshot.sets:
        if group.is_default:
            continue
        skills: list[dict[str, Any]] = []
        references = dict(group.skill_references)
        for raw_id in group.skill_ids:
            uuid = references.get(raw_id)
            asset = by_uuid.get(uuid) if uuid else catalog.get(raw_id)
            if asset is None:
                # The snapshot is the live source of truth; a member id with no
                # backing asset is a legacy row no longer resolvable. Skipping
                # keeps the copy from failing on a stale reference the source
                # itself no longer resolves — apply reports a ``ResolveFailure``
                # when center/repo is re-resolved.
                continue
            skill_entry: dict[str, Any] = {"name": asset.get("name")}
            git_path = str(asset.get("git_path", "") or "")
            if git_path.startswith("center://"):
                skill_entry["origin"] = "center"
                skill_entry["skill_uuid"] = asset.get("skill_uuid")
            elif git_path.startswith("local://"):
                # Local members reference the top-level ``sources.from_bot``
                # named source; the package arrives via the workspace sync and
                # the destination row is registered without uploading. The name
                # is taken verbatim from the snapshot asset row (the same field
                # the source declared).
                skill_entry["origin"] = "local"
                skill_entry["from"] = "from_bot"
            else:
                # Git-sourced skills store their location as
                # ``git://<scope>/<path>``: a logical path the platform's
                # registry resolves, not a fetchable URL. The manifest's
                # ``repo_path`` is that bare path — ``RepoSkillPath`` accepts
                # only the ``[A-Za-z0-9._/-]`` vocabulary — so the ``git://``
                # scheme is stripped here and the scope stays as the leading
                # segment. The destination's resolve re-prefixes ``git://``
                # before its lookup, so the bare path round-trips.
                skill_entry["origin"] = "repo"
                skill_entry["repo_path"] = (
                    git_path[len("git://"):] if git_path.startswith("git://") else git_path
                )
            skills.append(skill_entry)
        mcp_entries = [{"server_code": code} for code in group.mcp_codes]
        row: dict[str, Any] = {
            "name": group.name,
            "is_active": bool(group.is_active),
            "skills": skills,
            "mcp": mcp_entries,
        }
        if group.cli_codes:
            row["clis"] = [{"cli_code": code} for code in group.cli_codes]
        if group.description:
            row["description"] = group.description
        result.append(row)
    # The snapshot carried no default set and no ordinary set is unreachable
    # here (``not snapshot.sets`` returns ``None`` above), but the branch does
    # not by itself express "explicit empty", so a truly empty snapshot reads as
    # a brand-new destination.
    return result
