"""Nickname enrichment for Bot-team operator display fields."""

from __future__ import annotations

from agentclaw.community.core.task.todos.services.staff_nickname_service import (
    StaffNicknameService,
)
from agentclaw.community.plugin_api.staff_dept import (
    StaffProfileInfo,
)


class _Staff:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.profiles = {
            "35983": "蒋建",
            "10001": "",
        }
        self.failures: set[str] = set()

    def get_profile_by_work_no(self, *, work_no: str) -> StaffProfileInfo:
        self.calls.append(work_no)
        if work_no in self.failures:
            raise RuntimeError("directory down")
        return StaffProfileInfo(work_no=work_no, nick_name=self.profiles.get(work_no))


def test_resolve_many_prefers_nickname_and_falls_back_to_work_no() -> None:
    staff = _Staff()
    service = StaffNicknameService(staff)

    names = service.resolve_many(["35983", " 35983 ", "10001", "20002", "", None])

    assert names == {"35983": "蒋建", "10001": "10001", "20002": "20002"}
    # Each distinct work number is looked up once, even when repeated.
    assert staff.calls == ["35983", "10001", "20002"]


def test_resolve_many_degrades_on_directory_failure_without_failing_read() -> None:
    staff = _Staff()
    staff.failures.add("20002")
    service = StaffNicknameService(staff)

    names = service.resolve_many(["35983", "20002"])

    assert names == {"35983": "蒋建", "20002": "20002"}


def test_resolve_returns_none_for_blank_input() -> None:
    service = StaffNicknameService(_Staff())

    assert service.resolve(None) is None
    assert service.resolve("   ") is None
