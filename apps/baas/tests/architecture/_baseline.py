"""Compare current findings with checked-in exceptions."""

import json
from pathlib import Path

_BASELINE = json.loads(
    Path(__file__).with_name("architecture-baseline.json").read_text()
)


def assert_frozen(
    rule: str, findings: dict[str, int], *, allow_shrink: bool = False
) -> None:
    """Fail on new keys, growth beyond the recorded limit, or unused entries."""
    expected = _BASELINE[rule]
    new = findings.keys() - expected.keys()
    common = findings.keys() & expected.keys()
    stale = expected.keys() - findings.keys()
    if not allow_shrink:
        stale.update(key for key in common if findings[key] < expected[key])
    grown = [
        f"{key}: {expected[key]} -> {findings[key]}"
        for key in sorted(common)
        if findings[key] > expected[key]
    ]
    failures = (
        [f"New: {key} ({findings[key]})" for key in sorted(new)]
        + [f"Grew: {finding}" for finding in grown]
        + [f"Stale baseline: {key}" for key in sorted(stale)]
    )
    assert not failures, f"{rule}:\n" + "\n".join(failures)
