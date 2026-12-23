"""Union failure diagnostics of the closed value codec.

A union mismatch previously raised one opaque message; stored-profile
incidents then required raw row access to tell which arm rejected the
data. The aggregated per-arm report names installed types and static
reasons only — definition content never enters the message.
"""

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l5_methods.value_codec import (
    _UNION_ARM_CHARS,
    _UNION_DETAIL_CHARS,
    decode,
)


def test_union_failure_accepts_matching_arm_unchanged():
    assert decode(5, int | str, ()) == 5
    assert decode("x", int | str, ()) == "x"


def test_union_failure_reports_each_arm_reason():
    with pytest.raises(ContextCollabValidationError) as raised:
        decode([], int | None, ())

    message = str(raised.value)
    assert message.startswith("definition union type/discriminator mismatch")
    assert "int: definition requires int" in message
    assert "NoneType: definition requires NoneType" in message


def test_union_failure_report_is_bounded_and_prefix_stable():
    with pytest.raises(ContextCollabValidationError) as raised:
        decode({"unexpected": "shape"}, int | str | bool | None, ())

    message = str(raised.value)
    assert message.startswith("definition union type/discriminator mismatch [")
    assert message.endswith("]")
    # Truncation keeps the report within the declared budgets.
    assert len(message) <= _UNION_DETAIL_CHARS + _UNION_ARM_CHARS + 64
