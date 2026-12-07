"""``ArcaSnapshotProducer`` — produce one versioned ARCA build snapshot.

Wraps ``bot_build_service.build()`` (host-side rsync of the engine root into the
versioned target + regenerated ``mcporter.json``) and maps its result dict onto
a :class:`DeployArtifact`. The exact deployable pointers the build phase pins
(``migration_path`` / ``build_target_path``) are carried through unchanged on
``ext`` so the downstream verify/online deploy path — which reads them off
``BotPublishRecord.ext`` — is untouched.

This is the ARCA branch of the provider-keyed producer selection wired in
Task 12; external bots take :class:`TeclawComposeProducer` instead.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from tempfile import TemporaryDirectory
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
    ArtifactBuildRequest,
    ServiceArtifactBuildError,
    ServiceArtifactBuildErrorCode,
)
from agentclaw.community.core.service_bot.services.deploy.producer import (
    DeployArtifact,
    DeployArtifactProducer,
)
from agentclaw.community.core.service_bot.services.deploy.service_skills_manifest import (
    CapturedServiceSkillsLayout,
    CenterLinksMismatchError,
    ServiceSkillsManifestBuilder,
    ServiceSkillsManifestError,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from agentclaw.community.core.service_bot.services.bot_build_service import (
        BotBuildService,
    )


_MAX_CLI_BUNDLE_BYTES = 500 * 1024 * 1024


class ArcaSnapshotProducer(DeployArtifactProducer):
    """Wraps the existing ARCA build (rsync + mcporter snapshot), behavior-equivalent."""

    requires_runtime_layout_observation = True

    def __init__(
        self,
        build_service: "BotBuildService",
        skills_manifest_builder: ServiceSkillsManifestBuilder,
    ) -> None:
        # Duck-typed at runtime — anything exposing ``build(bot, version) -> dict``
        # works (tests inject a lightweight stub). Annotated as the concrete
        # BotBuildService since that's what the DI root injects.
        self._build_service = build_service
        self._skills_manifest_builder = skills_manifest_builder

    def produce_artifact(self, request: ArtifactBuildRequest) -> DeployArtifact:
        """Delegate to ``build()`` and map its result onto :class:`DeployArtifact`.

        The build phase used to read ``success`` / ``migration_path`` /
        ``build_target_path`` straight off ``build()``'s dict and pin the two
        paths onto ``ext`` (``publish_flow_service.py:291-300``). We reproduce
        exactly that: same keys, same values, same failure message — only the
        return type changes.
        """
        if request.version is None:
            raise ValueError("ARCA snapshot build requires a publish version")
        bot = dict(request.bot)
        captured_layout = self._skills_manifest_builder.capture(
            bot=bot,
            layout_observation=request.layout_observation,
        )
        build_kwargs: dict[str, Any] = {"bot": bot, "version": request.version}
        if captured_layout is not None:
            build_kwargs["shared_corpora"] = captured_layout.shared_corpora
            build_kwargs["active_runtime_path"] = captured_layout.active_runtime_path
        result = self._build_service.build(**build_kwargs)

        success = bool(result.get("success"))
        ext: dict[str, Any] = {}
        # Carry through only the deployable pointers the build phase pins today,
        # and only when present — keep the pinned ext byte-for-byte equivalent.
        if "migration_path" in result:
            ext["migration_path"] = result.get("migration_path")
        if "build_target_path" in result:
            ext["build_target_path"] = result.get("build_target_path")
        if success and result.get("build_target_path"):
            _copy_cli_snapshot(Path(result["build_target_path"]))
        if success and "publish_ignore" in result:
            ext["publish_ignore"] = result["publish_ignore"]
        if success and result.get("active_skill_snapshot_path"):
            ext["active_skill_snapshot_path"] = result["active_skill_snapshot_path"]
        if success and captured_layout is not None:
            build_target_path = result.get("build_target_path")
            if not build_target_path:
                raise ValueError(
                    "successful service build is missing build_target_path"
                )
            try:
                delivered_center_skills = self._validate_shared_corpus_snapshot(
                    captured=captured_layout,
                    build_target_path=str(build_target_path),
                    snapshot_paths=result.get("shared_corpus_snapshot_paths"),
                    active_snapshot_path=result.get("active_skill_snapshot_path"),
                )
            except CenterLinksMismatchError as mismatch_error:
                # A draft that moved while the physical snapshot ran (skill
                # activated or layout migrated) is the actionable cause of a
                # link mismatch; surface its precise error instead of the
                # generic physical one when the draft visibly moved.
                concurrent_change = (
                    self._skills_manifest_builder.concurrent_draft_change_error(
                        captured=captured_layout,
                        bot=bot,
                    )
                )
                if concurrent_change is not None:
                    raise concurrent_change from mismatch_error
                raise
            # This manifest only describes the Skills slice frozen inside the
            # service version. It augments — never replaces — build_target_path.
            ext["skills_manifest"] = self._skills_manifest_builder.finalize(
                captured=captured_layout,
                delivered_center_skills=delivered_center_skills,
                bot=bot,
            )

        return DeployArtifact(
            success=success,
            ext=ext,
            message="" if success else "构建失败",
        )

    @staticmethod
    def _validate_shared_corpus_snapshot(
        *,
        captured: CapturedServiceSkillsLayout,
        build_target_path: str,
        snapshot_paths: object,
        active_snapshot_path: object,
    ) -> tuple[dict[str, Any], ...]:
        """Validate corpus exclusions and return the Center versions delivered by the snapshot."""

        if not captured.shared_corpora:
            return ()
        if (
            not isinstance(snapshot_paths, list)
            or len(snapshot_paths) != len(captured.shared_corpora)
            or any(not isinstance(item, str) for item in snapshot_paths)
        ):
            raise ServiceSkillsManifestError(
                "shared corpus snapshot is missing resolved exclusions"
            )
        root = Path(build_target_path)
        if not isinstance(active_snapshot_path, str):
            raise ServiceSkillsManifestError(
                "shared corpus snapshot is missing the active Skills root"
            )
        active_path = PurePosixPath(active_snapshot_path)
        if (
            not active_path.parts
            or active_path.is_absolute()
            or active_path.as_posix() != active_snapshot_path
            or any(part in {"", ".", ".."} for part in active_path.parts)
        ):
            raise ServiceSkillsManifestError(
                "shared corpus snapshot has an invalid active Skills root"
            )
        for relative in snapshot_paths:
            path = PurePosixPath(relative)
            if (
                path.is_absolute()
                or path.as_posix() != relative
                or any(part in {"", ".", ".."} for part in path.parts)
            ):
                raise ServiceSkillsManifestError(
                    "Center snapshot contains an invalid corpus exclusion"
                )
            copied = root.joinpath(*path.parts)
            if copied.exists() or copied.is_symlink():
                raise ServiceSkillsManifestError(
                    "Center snapshot must not copy the shared corpus"
                )

        center_delivery, center_snapshot_path = next(
            (delivery, PurePosixPath(relative))
            for delivery, relative in zip(captured.shared_corpora, snapshot_paths, strict=True)
            if delivery.corpus == "center"
        )
        center_root = PurePosixPath(center_delivery.runtime_path)
        active = root.joinpath(*active_path.parts)
        if any(
            root.joinpath(*active_path.parts[:depth]).is_symlink()
            for depth in range(1, len(active_path.parts) + 1)
        ):
            raise ServiceSkillsManifestError("shared corpus snapshot has an invalid active Skills root")

        delivered = []
        expected = set()
        for item in captured.center_skills:
            name = item["runtime_name"]
            if ArcaSnapshotProducer._is_self_contained_skill(active / name):
                continue
            delivered.append(item)
            expected.add(
                (str(active_path / name), str(center_root / item["skill_uuid"] / item["sc_version_number"]))
            )
        actual: list[tuple[str, str]] = []
        assert captured.active_runtime_path is not None
        runtime_parent = PurePosixPath(captured.active_runtime_path).parent
        snapshot_parent = active.parent
        # Existing publications tolerate opaque, unrelated snapshot directories.
        # Omitting configured Center references requires a complete dependency scan.
        omitted_center = len(delivered) != len(captured.center_skills)
        try:
            for entry in _snapshot_links(root, strict=omitted_center):
                relative = entry.relative_to(root)
                target = PurePosixPath(os.readlink(entry))
                points_to_center = target.is_relative_to(center_root)
                if omitted_center and not points_to_center:
                    if target.is_absolute():
                        points_to_center = PurePosixPath(os.path.normpath(target)).is_relative_to(center_root)
                    else:
                        points_to_center = PurePosixPath(
                            os.path.normpath(relative.parent / target)
                        ).is_relative_to(center_snapshot_path)
                        if not points_to_center and entry.is_relative_to(snapshot_parent):
                            runtime_target = runtime_parent / entry.relative_to(snapshot_parent).parent / target
                            points_to_center = PurePosixPath(os.path.normpath(runtime_target)).is_relative_to(center_root)
                if points_to_center:
                    actual.append((relative.as_posix(), target.as_posix()))
        except OSError as error:
            raise ServiceSkillsManifestError("cannot inspect Skills links in snapshot") from error
        actual_links = set(actual)
        if len(actual) != len(actual_links) or actual_links != expected:
            paths = ", ".join(sorted({path for path, _ in actual_links ^ expected}))
            raise CenterLinksMismatchError(
                f"Center links do not match the frozen exact manifest: {paths}"
            )
        return tuple(delivered)

    @staticmethod
    def _is_self_contained_skill(directory: Path) -> bool:
        if directory.is_symlink() or not directory.is_dir():
            return False
        manifest = directory / "SKILL.md"
        if manifest.is_symlink() or not manifest.is_file():
            return False
        try:
            with manifest.open("rb") as stream:
                if not stream.read(1):
                    return False
        except OSError:
            return False
        package_root = directory.resolve()
        try:
            for entry in _snapshot_links(directory):
                target = Path(os.readlink(entry))
                if target.is_absolute() or not Path(
                    os.path.normpath(entry.parent / target)
                ).is_relative_to(directory):
                    return False
                candidate = entry.parent
                for part in target.parts:
                    candidate /= part
                    if not candidate.resolve(strict=True).is_relative_to(package_root):
                        return False
        except (OSError, RuntimeError):
            return False
        return True


def _snapshot_links(root: Path, *, strict: bool = True) -> Iterator[Path]:
    if not root.exists():
        return
    for directory, _, names in root.walk(on_error=_raise_walk_error if strict else None):
        for name in names:
            entry = directory / name
            if entry.is_symlink():
                yield entry


def _raise_walk_error(error: OSError) -> None:
    raise error


def _copy_cli_snapshot(target: Path) -> None:
    """Freeze the Engine-owned draft pointer and the exact archive it names."""
    draft = target.parent.parent / "cli" / "draft" / target.name
    pointer = draft / "cli-bundle.json"
    try:
        try:
            payload = pointer.read_bytes()
        except FileNotFoundError:
            return
        metadata = json.loads(payload)
        if not isinstance(metadata, dict) or (
            type(metadata.get("schema_version")) is not int or metadata["schema_version"] != 1
        ):
            raise ValueError("unsupported CLI snapshot schema")
        archive, digest, size, codes, updated_at = (
            metadata[key] for key in ("archive", "sha256", "size_bytes", "cli_codes", "updated_at")
        )
        if (
            type(size) is not int or not 0 <= size <= _MAX_CLI_BUNDLE_BYTES
            or not isinstance(codes, list) or any(not isinstance(code, str) or not code for code in codes)
            or not isinstance(updated_at, str) or not updated_at.strip()
        ):
            raise ValueError("invalid CLI snapshot metadata")
        if archive is None:
            if digest is not None or size or codes:
                raise ValueError("invalid empty CLI snapshot")
        elif (
            not isinstance(archive, str)
            or not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            or archive != f"cli-bundle.{digest}.tar.gz"
            or not size or not codes
        ):
            raise ValueError("invalid CLI snapshot archive metadata")
        destination = target / "cli"
        if destination.is_symlink():
            raise ValueError("invalid CLI snapshot directory")
        destination.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination) as staging:
            temporary = Path(staging)
            if archive is not None:
                source = draft / archive
                if source.is_symlink() or not source.is_file():
                    raise ValueError("CLI snapshot archive is unavailable")
                staged_archive = temporary / archive
                shutil.copyfile(source, staged_archive)
                if staged_archive.stat().st_size != size:
                    raise ValueError("CLI snapshot archive size changed")
                os.replace(staged_archive, destination / archive)
            staged_pointer = temporary / pointer.name
            staged_pointer.write_bytes(payload)
            os.replace(staged_pointer, destination / pointer.name)
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise ServiceArtifactBuildError(
            ServiceArtifactBuildErrorCode.SNAPSHOT_INVALID,
            "无法复制草稿 CLI 快照，请检查引擎生成的快照后重试",
        ) from error
