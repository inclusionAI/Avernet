"""Shared, closed pre-release execution profiles (no runtime/provider imports)."""

PERSONA = "persona-heading-smoke@1"
MEETING = "eval-only/meeting-ifeval-mini@1"
SOUL = "persona/SOUL.md"
SKILL = "skills/meeting-actions-local/SKILL.md"
IFEVAL_KEYS = (1162, 2015, 1187, 2239, 2324, 281, 3323, 2010)
CASES = tuple(f"ifeval-mini@1/{key}" for key in IFEVAL_KEYS)
MODEL_CALLS = 2 * len(CASES) + 1


def parent_evidence(run: str, profile: str) -> tuple[str, ...]:
    prefix = f"eval:{run}_parent"
    return tuple(f"{prefix}_{key}" for key in IFEVAL_KEYS) if profile == MEETING else (prefix,)
