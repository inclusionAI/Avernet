"""`AGENTS.md` joins `CLAUDE.md` as a legal claude_code identity file.

The set widened rather than changed. An expert-referenced swarm agent declares
AGENTS.md, while expert creation keeps emitting CLAUDE.md — so both must stay
legal, and no stored document may become unappliable.
"""

from agentclaw.community.core.apply_engine.identity_types import (
    legal_identity_types,
)
from agentclaw.community.core.bot_config_manifest.schema.entries import (
    validate_identity_entry,
)


def test_claude_code_accepts_both_names():
    legal = legal_identity_types("claude_code")

    assert "CLAUDE.md" in legal
    assert "AGENTS.md" in legal


def test_claude_code_set_is_only_those_two():
    assert legal_identity_types("claude_code") == {"CLAUDE.md", "AGENTS.md"}


def test_other_engines_keep_the_full_vocabulary():
    """Narrowing was kept to claude_code; nothing else was touched."""
    openclaw = legal_identity_types("openclaw")

    assert {"SOUL.md", "IDENTITY.md", "AGENTS.md", "CLAUDE.md"} <= openclaw
    assert len(openclaw) > len(legal_identity_types("claude_code"))


class _Ctx:
    """Minimal collector: records issues rather than raising."""

    def __init__(self):
        self.issues: list[tuple[str, str]] = []

    def add(self, location, code, message):
        self.issues.append((code, f"{location}: {message}"))


def _validate(entry):
    ctx = _Ctx()
    validate_identity_entry(ctx, "manifest.identity[0]", entry, engine_type="claude_code")
    return ctx


def test_an_agents_md_entry_is_accepted_for_claude_code():
    ctx = _validate({"type": "AGENTS.md", "content": "persona"})

    assert not [code for code, _ in ctx.issues if code == "invalid_identity_type"]


def test_a_claude_md_entry_is_still_accepted_for_claude_code():
    ctx = _validate({"type": "CLAUDE.md", "content": "persona"})

    assert not [code for code, _ in ctx.issues if code == "invalid_identity_type"]


def test_an_unrelated_name_is_still_refused_for_claude_code():
    ctx = _validate({"type": "SOUL.md", "content": "persona"})

    assert any(code == "invalid_identity_type" for code, _ in ctx.issues)