"""The scan-shaped bounded read for DesktopBotLifecycle's periodic walk.

Split out of ``bot.py`` when that file crossed the repo's 1000-line gate
(``test_no_new_oversized_files``). One concern — the one query the
periodic health scan issues every round — kept beside the reachability
and quota mixins it follows, with the same session/model scoping
conventions.

Why this read exists, and why it must NOT be merged back into the
user-facing ``search_bots`` path: that query per page runs
``ac_bots ⟕ ac_bot_publish`` + ``COUNT(*)`` + a cross-table
``gmt_create`` sort — on OceanBase a full-table scan. In production
every 2-minute round of the periodic scan hit the database's 10s max
query timeout (MySQL 4012) and the whole round aborted. The scan gets a
single-table, COUNT-free, PK-ordered read instead:

- no publish JOIN, no ``COUNT(*)`` and no cross-table sort
- status exclusions (e.g. RELEASED) pushed down to SQL
- keyset pagination (``id > after_id``, ordered by ``id``): the scan
  itself flips bots to RELEASED mid-round, which with offset paging
  left-shifted every following page and could skip bots until the next
  round; the seek key also keeps every page a local tail range of
  ``idx_bots_health_scan (avernet_tenant, env, bot_type, is_delete, id)``
  rather than a repositioned OFFSET window.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from agentclaw.community.utils.env_utils import get_current_env


class BotHealthScanQueries:
    """Bounded, scan-shaped reads of ``ac_bots`` for the periodic scan."""

    def search_bots_for_health_scan(
        self,
        bot_type: str,
        page_size: int = 50,
        exclude_status_list: Optional[List[str]] = None,
        after_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """单表有界 keyset 分页读取，生命周期健康扫描专用（见协议 docstring）。

        刻意不复用 ``search_bots``：那条路径每页都带
        ``ac_bot_publish`` JOIN + ``COUNT(*)`` + 跨表 ``gmt_create``
        排序，在 OB 上是全表扫描（线上曾因此每轮触发 4012 10s
        查询超时），不允许进入每 2 分钟一轮的后台扫描。
        """
        env = get_current_env()
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(
                self.Model.is_delete == 0,
                self.Model.env == env,
                self.Model.bot_type == bot_type,
            )
            if after_id is not None:
                # Keyset seek: rows come back ORDER BY id, so
                # ``id > after_id`` resumes exactly after the last row
                # the caller saw — no OFFSET, hence no left-shift when
                # the scan itself RELEASEs rows mid-round, and every
                # page stays a tail range of idx_bots_health_scan.
                query = query.filter(self.Model.id > after_id)
            if exclude_status_list:
                query = query.filter(
                    self.Model.status.notin_(exclude_status_list)
                )
            results = query.order_by(self.Model.id).limit(page_size)
            return [bot.to_dict() for bot in results]


__all__ = ["BotHealthScanQueries"]
