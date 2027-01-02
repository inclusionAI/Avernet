"""Unit tests for PatchEngine update_file op (skill SKILL.md patches)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.harness.models import (
    PatchDefinition,
    PatchOperation,
    PatchRecord,
    PatchStatus,
    PatchTarget,
)
from agentclaw.community.core.harness.path_guard import (
    PatchPathValidationError,
    validate_serialized_patch_content,
    validate_update_file_target,
)
from agentclaw.community.core.harness.services.patch_engine import (
    PatchEngine,
    PatchEngineError,
)


ENTITY_TYPE = "staff"
ENTITY_ID = "test_user"
BOT_ID = "test_bot"


SKILL_REL_PATH = "skills/test-skill/SKILL.md"


@pytest.fixture
def tmp_skill_path(tmp_path: Path) -> Path:
    """Create a dummy SKILL.md file under the mock sandbox root."""
    skill_file = tmp_path / SKILL_REL_PATH
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("---\nname: test-skill\ndescription: Test\n---\n\n## Usage\n\nHello world.\n")
    return skill_file


@pytest.fixture
def identity_mock(tmp_path: Path):
    """IdentityService mock backed by tmp_path simulating a managed sandbox."""
    mock = MagicMock()

    def _sandbox_path(file_path: Path) -> Path:
        raw = str(file_path)
        if raw.startswith("/"):
            return tmp_path / raw.lstrip("/")
        return tmp_path / file_path

    async def read_file(file_path: Path, bot_id=None, owner_id=None):
        target = _sandbox_path(file_path)
        if target.exists():
            return target.read_text(encoding="utf-8")
        return ""

    async def write_file(file_path: Path, content: str, bot_id=None, owner_id=None):
        target = _sandbox_path(file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    mock.read_file = read_file
    mock.write_file = write_file
    return mock


@pytest.fixture
def bot_profile_mock():
    mock = MagicMock()
    return mock


@pytest.fixture
def patch_engine(bot_profile_mock, identity_mock):
    return PatchEngine(
        bot_profile=bot_profile_mock,
        scanner=MagicMock(),
        db=MagicMock(),
        patch_record_repo=MagicMock(),
        identity_service=identity_mock,
    )


def _make_update_file_op(target: str, src: str, dst: str) -> PatchOperation:
    return PatchOperation(
        op="update_file",
        target=target,
        template="",
        detail={"src_content": src, "dst_content": dst},
    )


def _make_record() -> PatchRecord:
    return PatchRecord(
        bot_id=BOT_ID,
        entity_id=ENTITY_ID,
        patch_id=1,
        layer=1,
        target=PatchTarget(files=[]),
        status=PatchStatus.PLANNED,
    )


# ── preview ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_update_file(patch_engine):
    op = _make_update_file_op(SKILL_REL_PATH, "old", "new")
    file_type, results = await patch_engine.preview(
        ENTITY_TYPE, ENTITY_ID, BOT_ID, [op],
    )
    assert len(results) == 1
    op_type, target, diff_text, content = results[0]
    assert op_type == "update_file"
    assert "old" in diff_text
    assert "new" in diff_text
    assert content == "new"


# ── apply ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_apply_update_file_writes_dst_content(patch_engine, tmp_skill_path, bot_profile_mock):
    src_content = tmp_skill_path.read_text()
    dst_content = src_content + "\n## New Section\n\nPatched content.\n"
    op = _make_update_file_op(SKILL_REL_PATH, src_content, dst_content)
    record = _make_record()

    bot_profile_mock.create_backup = MagicMock(
        return_value=MagicMock(checksum="abc", affected_types=[]),
    )

    result = await patch_engine.apply(
        ENTITY_TYPE, ENTITY_ID, BOT_ID, record, [op],
    )

    assert result.status == PatchStatus.APPLIED
    assert tmp_skill_path.read_text() == dst_content


@pytest.mark.asyncio
async def test_apply_update_file_saves_backup(patch_engine, tmp_skill_path, bot_profile_mock):
    src_content = tmp_skill_path.read_text()
    dst_content = src_content + "\n## Patched\n"
    op = _make_update_file_op(SKILL_REL_PATH, src_content, dst_content)
    record = _make_record()

    bot_profile_mock.create_backup = MagicMock(
        return_value=MagicMock(checksum="abc", affected_types=[]),
    )

    await patch_engine.apply(ENTITY_TYPE, ENTITY_ID, BOT_ID, record, [op])

    backup_content = json.loads(record.backup_content)
    assert SKILL_REL_PATH in backup_content
    assert backup_content[SKILL_REL_PATH] == src_content


# ── rollback_by_patch ────────────────────────────────────────


@pytest.mark.asyncio
async def test_rollback_update_file_restores_src(patch_engine, tmp_skill_path, bot_profile_mock):
    src_content = tmp_skill_path.read_text()
    dst_content = src_content + "\n## Patched\n"
    op = _make_update_file_op(SKILL_REL_PATH, src_content, dst_content)
    record = _make_record()

    bot_profile_mock.create_backup = MagicMock(
        return_value=MagicMock(checksum="abc", affected_types=[]),
    )

    # Apply first
    await patch_engine.apply(ENTITY_TYPE, ENTITY_ID, BOT_ID, record, [op])
    assert tmp_skill_path.read_text() == dst_content

    # Then rollback
    patch_def = PatchDefinition(
        template_id=1,
        name="test",
        layer=1,
        content=json.dumps([{
            "op": "update_file",
            "target": SKILL_REL_PATH,
            "template": "",
            "detail": {"src_content": src_content, "dst_content": dst_content},
        }]),
    )
    success, msg = await patch_engine.rollback_by_patch(
        ENTITY_TYPE, ENTITY_ID, BOT_ID, patch_def,
    )
    assert success, f"Rollback failed: {msg}"
    assert tmp_skill_path.read_text() == src_content


@pytest.mark.asyncio
async def test_rollback_update_file_rejects_when_modified(patch_engine, tmp_skill_path, bot_profile_mock):
    src_content = tmp_skill_path.read_text()
    dst_content = src_content + "\n## Patched\n"
    op = _make_update_file_op(SKILL_REL_PATH, src_content, dst_content)
    record = _make_record()

    bot_profile_mock.create_backup = MagicMock(
        return_value=MagicMock(checksum="abc", affected_types=[]),
    )

    await patch_engine.apply(ENTITY_TYPE, ENTITY_ID, BOT_ID, record, [op])

    # Modify file externally (simulate concurrent edit)
    tmp_skill_path.write_text("externally modified content")

    patch_def = PatchDefinition(
        template_id=1,
        name="test",
        layer=1,
        content=json.dumps([{
            "op": "update_file",
            "target": SKILL_REL_PATH,
            "template": "",
            "detail": {"src_content": src_content, "dst_content": dst_content},
        }]),
    )
    success, msg = await patch_engine.rollback_by_patch(
        ENTITY_TYPE, ENTITY_ID, BOT_ID, patch_def,
    )
    assert not success
    assert "changed" in msg.lower()


# ── path safety validation ───────────────────────────────────


@pytest.mark.parametrize(
    "unsafe_target",
    [
        "",
        "   ",
        " skills/test-skill/SKILL.md",
        "skills/test-skill/SKILL.md ",
        ".",
        "/",
        "../etc/passwd",
        "skills/../../etc/passwd",
        "/workspace/../../etc/passwd",
        "/home/admin/.openclaw/../.ssh/authorized_keys",
        "/etc/passwd",
        "/app/main.py",
        "/tmp/evil.py",
        "/usr/lib/python3.12/site.py",
        "/home/admin/.ssh/authorized_keys",
        "/root/.bashrc",
        "skills/test\x00.md",
        "skills/test\n.md",
        "skills\\test\\SKILL.md",
        "~/.openclaw/workspace/AGENTS.md",
        "~root/.bashrc",
        "//workspace/SKILL.md",
        "C:skills/SKILL.md",
        "/workspace/",
    ],
)
def test_validate_update_file_target_rejects_unsafe_paths(unsafe_target):
    with pytest.raises(PatchPathValidationError):
        validate_update_file_target(unsafe_target)


@pytest.mark.parametrize(
    "safe_target",
    [
        "skills/test-skill/SKILL.md",
        "workspace/AGENTS.md",
        "RULES.md",
        "/workspace/skills/test-skill/SKILL.md",
        "/home/admin/.openclaw/workspace/skills/test-skill/SKILL.md",
        "/aidesktop/aidesktop_dev/bolt_data/staff_1/bot_1/openclaw/workspace/skills/s1/SKILL.md",
        "/home/admin/.merge_nas/dev_staff_1_openclaw_bot_1/.openclaw/workspace/AGENTS.md",
    ],
)
def test_validate_update_file_target_accepts_managed_paths(safe_target):
    assert validate_update_file_target(safe_target)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe_target",
    [
        "../etc/passwd",
        "/etc/passwd",
        "/app/sitecustomize.py",
        "skills/a\x00.md",
        "skills\\a.md",
    ],
)
async def test_patch_engine_rejects_unsafe_update_file_paths(
    patch_engine, bot_profile_mock, unsafe_target,
):
    op = _make_update_file_op(unsafe_target, "old", "new")
    record = _make_record()
    bot_profile_mock.create_backup = MagicMock(
        return_value=MagicMock(checksum="abc", affected_types=[]),
    )

    with pytest.raises(PatchEngineError):
        await patch_engine.preview(ENTITY_TYPE, ENTITY_ID, BOT_ID, [op])

    with pytest.raises(PatchEngineError):
        await patch_engine.apply(ENTITY_TYPE, ENTITY_ID, BOT_ID, record, [op])

    patch_def = PatchDefinition(
        template_id=1,
        name="unsafe",
        layer=1,
        content=json.dumps([
            {"op": "update_file", "target": unsafe_target, "detail": {"src_content": "old", "dst_content": "new"}}
        ]),
    )
    ok, _msg = await patch_engine.rollback_by_patch(ENTITY_TYPE, ENTITY_ID, BOT_ID, patch_def)
    assert not ok


def test_validate_serialized_patch_content_rejects_unsafe_update_file():
    payload = json.dumps([
        {"op": "update_file", "target": "../../etc/passwd", "detail": {"dst_content": "x"}}
    ])
    with pytest.raises(PatchPathValidationError):
        validate_serialized_patch_content(payload)


@pytest.mark.parametrize("empty_content", ["", "   "])
def test_validate_serialized_patch_content_allows_blank(empty_content):
    assert validate_serialized_patch_content(empty_content) is None


@pytest.mark.parametrize(
    "invalid_content",
    [
        "{not-json",
        json.dumps({"op": "update_file", "target": "skills/a/SKILL.md"}),
        json.dumps(["not-an-object"]),
    ],
)
def test_validate_serialized_patch_content_rejects_malformed_json_shapes(invalid_content):
    with pytest.raises(PatchPathValidationError):
        validate_serialized_patch_content(invalid_content)


@pytest.mark.asyncio
async def test_rollback_update_file_returns_false_when_write_raises_validation_error(
    tmp_skill_path, bot_profile_mock,
):
    src_content = tmp_skill_path.read_text()
    dst_content = src_content + "\n## Patched\n"

    identity = MagicMock()

    async def read_file(file_path: Path, bot_id=None, owner_id=None):
        return dst_content

    async def write_file(file_path: Path, content: str, bot_id=None, owner_id=None):
        raise ValidationError("Managed arca sandbox required (provider='baas')")

    identity.read_file = read_file
    identity.write_file = write_file

    engine = PatchEngine(
        bot_profile=bot_profile_mock,
        scanner=MagicMock(),
        db=MagicMock(),
        patch_record_repo=MagicMock(),
        identity_service=identity,
    )
    patch_def = PatchDefinition(
        template_id=1,
        name="test",
        layer=1,
        content=json.dumps([
            {
                "op": "update_file",
                "target": SKILL_REL_PATH,
                "template": "",
                "detail": {"src_content": src_content, "dst_content": dst_content},
            }
        ]),
    )
    ok, msg = await engine.rollback_by_patch(ENTITY_TYPE, ENTITY_ID, BOT_ID, patch_def)
    assert not ok
    assert msg == "Managed arca sandbox required (provider='baas')"


@pytest.mark.asyncio
async def test_apply_update_file_wraps_identity_validation_error_as_patch_engine_error(
    bot_profile_mock,
):
    identity = MagicMock()

    async def read_file(file_path: Path, bot_id=None, owner_id=None):
        raise ValidationError("Managed arca sandbox required (provider='baas')")

    identity.read_file = read_file

    engine = PatchEngine(
        bot_profile=bot_profile_mock,
        scanner=MagicMock(),
        db=MagicMock(),
        patch_record_repo=MagicMock(),
        identity_service=identity,
    )
    op = _make_update_file_op(SKILL_REL_PATH, "old", "new")
    with pytest.raises(PatchEngineError, match="Managed arca sandbox required"):
        await engine.apply(ENTITY_TYPE, ENTITY_ID, BOT_ID, _make_record(), [op])