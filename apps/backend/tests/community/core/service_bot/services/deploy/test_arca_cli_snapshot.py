"""The release freezes exactly the Engine-owned draft CLI snapshot."""
import hashlib
import json
from unittest.mock import Mock

import pytest

from agentclaw.community.core.service_bot.services.deploy.arca_snapshot_producer import (
    ArcaSnapshotProducer,
)
from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
    ArtifactBuildRequest,
    ServiceArtifactBuildError,
)


@pytest.mark.parametrize("state", [
    "absent", "empty", "installed", "missing_archive", "unsafe_archive",
    "missing_cli_codes", "missing_updated_at", "invalid_size", "invalid_schema",
    "invalid_codes", "invalid_updated_at", "invalid_empty",
])
def test_arca_build_copies_draft_cli_pointer_and_archive(tmp_path, state):
    draft = tmp_path / "cli" / "draft" / "openclaw"
    draft.mkdir(parents=True)
    target = tmp_path / "7" / "openclaw"
    target.mkdir(parents=True)
    archive_bytes = b"immutable CLI archive"
    digest = hashlib.sha256(archive_bytes).hexdigest()
    archive = {
        "absent": None,
        "empty": None,
        "unsafe_archive": "../outside.tar.gz",
    }.get(state, f"cli-bundle.{digest}.tar.gz")
    metadata = {
        "schema_version": 1,
        "archive": archive,
        "sha256": digest if archive else None,
        "size_bytes": len(archive_bytes) if archive else 0,
        "cli_codes": ["example-cli"] if archive else [],
        "updated_at": "2026-12-07T00:00:00Z",
    }
    if state in {"missing_cli_codes", "missing_updated_at"}:
        del metadata[state.removeprefix("missing_")]
    elif state == "invalid_size":
        metadata["size_bytes"] = True
    elif state == "invalid_schema":
        metadata["schema_version"] = True
    elif state == "invalid_codes":
        metadata["cli_codes"] = [None]
    elif state == "invalid_updated_at":
        metadata["updated_at"] = ""
    elif state == "invalid_empty":
        metadata["archive"] = None
    pointer = json.dumps(metadata).encode()
    if state != "absent":
        (draft / "cli-bundle.json").write_bytes(pointer)
    if state not in {"missing_archive", "unsafe_archive"} and archive:
        (draft / archive).write_bytes(archive_bytes)
    build = Mock()
    build.build.return_value = {"success": True, "build_target_path": str(target)}
    skills_manifest = Mock()
    skills_manifest.capture.return_value = None
    producer = ArcaSnapshotProducer(build, skills_manifest)
    request = ArtifactBuildRequest.create(bot={"active_engine": "openclaw"}, version=7)

    published = target / "cli"
    if state == "unsafe_archive" or state.startswith(("missing_", "invalid_")):
        with pytest.raises(ServiceArtifactBuildError, match="无法复制草稿 CLI 快照"):
            producer.produce_artifact(request)
        assert not (published / "cli-bundle.json").exists()
        return

    assert producer.produce_artifact(request).success
    if state == "absent":
        assert not published.exists()
    else:
        assert (published / "cli-bundle.json").read_bytes() == pointer
        if archive:
            (draft / archive).unlink()
            assert (published / archive).read_bytes() == archive_bytes
