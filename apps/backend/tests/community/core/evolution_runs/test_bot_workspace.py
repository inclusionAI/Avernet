"""Exercise OpenClaw document policy, staging and readback without a deployment."""

import asyncio
import hashlib
import json
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agentclaw.community.core.content_store.tree import canonical_tree_bytes
from agentclaw.community.core.evolution_runs.control import bot_workspace
from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
    OpenClawBotEvaluation,
)
from agentclaw.community.core.evolution_runs.control.strategy_bots import (
    validate_bot_workspace,
)
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)
from agentclaw.community.core.services.identity import IdentityService


@pytest.fixture
def assets(tmp_path):
    release = tmp_path / "frozen"
    (release / "workspace").mkdir(parents=True)
    artifacts = bot_workspace.OpenClawWorkspace(release, tmp_path)
    yield artifacts
    artifacts.cleanup()
    assert not artifacts.stage.exists()


@pytest.mark.parametrize(
    "gene",
    [
        "skills/demo/run.sh",
        "skills/demo/.env",
        "skills/demo/%2E%2E/file.md",
        "skills/demo/a%2Fb.md",
        "skills/demo/binary.bin",
        "resources/config/mcporter.json",
        "resources/data/.secret.md",
        "persona/IDENTITY.md",
        "persona/MEMORY.md",
        "persona/subdir/AGENTS.md",
        "engine_config/openclaw.json",
    ],
)
def test_forbidden_document(gene):
    with pytest.raises(ValueError):
        bot_workspace.asset_paths(gene)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "wrong_parent",
        "directory_link",
        "file_link",
        "duplicate",
        "other_file",
    ],
)
def test_multi_asset_integrity(assets, fault):
    rules = assets.parent / "workspace/RULES.md"
    rules.write_bytes(b"original")
    old = {"persona/RULES.md": b"original", "skills/demo/SKILL.md": b"skill"}
    new = {k: v + b" edited" for k, v in old.items()}
    legacy, pool = (
        assets.parent / path
        for path in bot_workspace.asset_paths("skills/demo/SKILL.md")
    )
    legacy.parent.mkdir(parents=True)
    if fault == "directory_link":
        legacy.parent.rmdir()
        legacy.parent.symlink_to(assets.parent / "workspace")
        (assets.parent / "workspace/SKILL.md").write_bytes(b"skill")
    elif fault == "file_link":
        (assets.parent / "source").write_bytes(b"skill")
        legacy.symlink_to(assets.parent / "source")
    elif fault != "missing":
        legacy.write_bytes(b"wrong" if fault == "wrong_parent" else b"skill")
    if fault == "duplicate":
        pool.parent.mkdir(parents=True)
        pool.write_bytes(b"skill")
    if fault == "other_file":
        assets.prepare(old, new)
        (assets.child / "workspace/extra").write_text("unauthorized")
        with pytest.raises(bot_workspace.EvalParentMismatch):
            assets.verify()
    else:
        with pytest.raises(bot_workspace.EvalParentMismatch):
            assets.prepare(old, new)
        assert not assets.stage.exists()
    assert rules.read_bytes() == b"original"


def test_pool_skill_and_managed_agents_section(assets):
    gene = "skills/demo/references/faq.md"
    pool = assets.parent / "workspace/skills-pool/skills-local/demo/references/faq.md"
    pool.parent.mkdir(parents=True)
    pool.write_bytes(b"old")
    appendix = IdentityService._generate_reference_section().encode()
    (assets.parent / "workspace/AGENTS.md").write_bytes(b"old" + appendix)
    assets.prepare(
        {gene: b"old", "persona/AGENTS.md": b"old\n"},
        {gene: b"new", "persona/AGENTS.md": b"new\n"},
    )
    assert assets.runtime_files == {
        "identity/AGENTS.md": (b"old" + appendix, b"new" + appendix),
        "workspace/skills-pool/skills-local/demo/references/faq.md": (b"old", b"new"),
        "workspace/skills/demo/references/faq.md": (b"old", b"new"),
    }
    assert (assets.child / "workspace/AGENTS.md").read_bytes() == b"new" + appendix
    assert (assets.child / pool.relative_to(assets.parent)).read_bytes() == b"new"
    assert pool.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_verify_device_reads_active_skill_and_detects_stale_content(assets):
    key = "skills/demo/SKILL.md"
    path = assets.parent / "workspace/skills-pool/skills-local/demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old")
    reads = []

    async def read(logical):
        reads.append(logical)
        return b"new" if "skills-pool/" in logical else b"old"

    with pytest.raises(bot_workspace.EvalParentMismatch, match="runtime document"):
        async with assets.staged({key: b"old"}, {key: b"new"}):
            await assets.verify_runtime(candidate=True, read=read)
    assert reads == [
        "workspace/skills-pool/skills-local/demo/SKILL.md",
        "workspace/skills/demo/SKILL.md",
    ]
    assert not assets.stage.exists()
    assert path.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_verify_before_return_and_cleanup(assets):
    key = "persona/RULES.md"
    path = assets.parent / "workspace/RULES.md"
    path.write_bytes(b"old")
    with pytest.raises(bot_workspace.EvalParentMismatch, match="assets changed"):
        async with assets.staged({key: b"old"}, {key: b"new"}):
            (assets.child / "workspace/RULES.md").write_bytes(b"tamper")
    assert not assets.stage.exists()
    assert path.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_cancel_waits_for_copy_before_removing_stage(assets, monkeypatch):
    key = "persona/RULES.md"
    (assets.parent / "workspace/RULES.md").write_bytes(b"old")
    copy = bot_workspace.shutil.copytree
    started, resume = Event(), Event()

    def delayed(*args, **kwargs):
        started.set()
        assert resume.wait(timeout=5)
        return copy(*args, **kwargs)

    monkeypatch.setattr(bot_workspace.shutil, "copytree", delayed)

    async def run():
        async with assets.staged({key: b"old"}, {key: b"new"}):
            pytest.fail("cancelled staging opened a device")

    task = asyncio.create_task(run())
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and assets.stage.exists()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not assets.stage.exists()


def test_scoped_export_retains_manifest_and_excludes_unauthorized_bytes(tmp_path):
    class Runner(OpenClawBotEvaluation):
        def resolve(self, spec):
            return NS(owner_id="owner", entity_type="staff")

        def open_pair(self, *args):
            pytest.fail("export should not allocate a device")

    blobs = {}

    def put(data):
        key = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[key] = data
        return key

    registry = Mock()
    files = [("SKILL.md", b"allowed"), ("tools/run.py", b"script")]
    genome = NS(
        persona=[NS(type="SOUL.md", digest=put(b"outside scope"))],
        skills=[
            NS(origin="local", name="demo", digest=put(canonical_tree_bytes(files)))
        ],
        resources=[],
    )
    registry.get_revision.return_value = NS(spec=genome, revision=NS(id="base", seq=1))
    registry.read_content.side_effect = lambda bot, key: blobs[key]
    evaluation = Runner(
        registry=NS(get=lambda: registry),
        chats=None,
        feedback=None,
        evaluator_ref="test@1",
        ttl_minutes=60,
        max_duration_s=120,
    )
    spec = BotExperienceSnapshotSpec(
        bot_id="bot",
        owner_id="owner",
        actor_id="owner",
        allowed_genes=("skills/demo",),
        include_sessions=False,
        include_feedback=False,
    )
    assert evaluation.export_to_input_dir(spec, tmp_path)["genome_files"] == 1
    root = tmp_path / "parent_genome"
    manifest = json.loads((root / "manifest.json").read_text())
    assert set(manifest["text_files"]) == {
        "skills/demo/SKILL.md",
        "skills/demo/tools/run.py",
        "persona/SOUL.md",
    }
    assert [
        (f.relative_to(root / "files").as_posix(), f.read_bytes())
        for f in (root / "files").rglob("*")
        if f.is_file()
    ] == [("skills/demo/SKILL.md", b"allowed")]
    with pytest.raises(bot_workspace.EvalParentMismatch):
        evaluation.validate_target("skills/demo/tools/run.py")


def test_genome_workspace_binds_archive_and_rules():
    rules = {"allowed_genes": ["skills/demo"]}
    archive = {"name": "genome.zip", "size": 3, "sha256": "a" * 64, "parts": ["a" * 64]}
    request = {"workspace_v1": [archive]}
    spec = {"params": rules, "bot_experience": rules}
    validate_bot_workspace(spec, request)
    for body, job in (
        (request, spec | {"params": {}}),
        (request, spec | {"bot_experience": {}}),
        (request | {"attachments": []}, spec),
        ({"workspace_v1": [archive | {"name": "other.zip"}]}, spec),
    ):
        with pytest.raises(ValueError):
            validate_bot_workspace(job, body)
