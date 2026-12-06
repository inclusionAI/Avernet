"""Resolve employee work numbers to 花名 for product display surfaces.

Bot-team list/detail responses persist the operator work number in
``created_by`` / ``updated_by``.  The product API additionally exposes
``creator_nickname`` / ``updater_nickname`` so the web UI can render the human
readable 花名 and keep the work number for profile navigation.

The lookup is deliberately best-effort: a directory outage or a person without
a nickname must never fail the Bot-team read.  Callers receive the work number
as the display fallback (the "无花名时降级展示工号" contract) and the original
``created_by`` / ``updated_by`` fields stay untouched.

The employee directory is expensive, so one page resolves each distinct work
number at most once.  Distributed caching belongs to the ``StaffDeptPlugin``
implementation (corp backs it with ZCache/Redis); this service only de-dupes
and degrades.
"""
from __future__ import annotations

from collections.abc import Iterable

from injector import inject

from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.staff_dept import StaffDeptPlugin


logger = get_logger()


class StaffNicknameService:
    """Translate work numbers into nicknames, falling back to the work number."""

    @inject
    def __init__(self, staff_dept: StaffDeptPlugin) -> None:
        self._staff_dept = staff_dept

    def resolve_many(self, work_nos: Iterable[str | None]) -> dict[str, str]:
        """Return ``{work_no: display_name}`` for every distinct non-blank id.

        Blank / non-string inputs are ignored.  A work number that has no
        nickname, or whose lookup fails, maps back to itself so callers can use
        the same value as the degraded display.
        """

        resolved: dict[str, str] = {}
        for work_no in self._distinct_work_nos(work_nos):
            resolved[work_no] = self._resolve_one(work_no)
        return resolved

    def resolve(self, work_no: str | None) -> str | None:
        """Resolve one work number, or ``None`` when the input is blank."""

        if not isinstance(work_no, str) or not work_no.strip():
            return None
        normalized = work_no.strip()
        return self._resolve_one(normalized)

    def _resolve_one(self, work_no: str) -> str:
        try:
            profile = self._staff_dept.get_profile_by_work_no(work_no=work_no)
        except Exception:  # noqa: BLE001 — display enrichment is best-effort
            logger.warning(
                "staff nickname lookup failed; degrading to work number",
                extra={"work_no": work_no},
                exc_info=True,
            )
            return work_no
        nickname = (profile.nick_name or "").strip()
        return nickname[:128] or work_no

    @staticmethod
    def _distinct_work_nos(work_nos: Iterable[str | None]) -> tuple[str, ...]:
        distinct: list[str] = []
        seen: set[str] = set()
        for value in work_nos:
            if not isinstance(value, str):
                continue
            normalized = value.strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            distinct.append(normalized)
        return tuple(distinct)
