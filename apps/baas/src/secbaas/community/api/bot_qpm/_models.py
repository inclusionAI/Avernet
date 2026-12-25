from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class BotQpmConfigItem:
    """QPM 配置返回项。"""

    id: int
    bot_id: str
    qpm: int
    env: str | None
    gmt_create: datetime | None
    gmt_modified: datetime | None
    ingress_qpm: int | None = None


@dataclass(slots=True)
class BotQpmRecord:
    """每个 bot 的每分钟请求数（QPM）上限配置。"""

    id: int
    bot_id: str
    qpm: int
    env: str | None
    gmt_create: datetime | None
    gmt_modified: datetime | None
    ingress_qpm: int | None = None


@dataclass(slots=True)
class BotQpmConfigListResult:
    """QPM 配置列表返回。"""

    items: list[BotQpmConfigItem]
    total: int
