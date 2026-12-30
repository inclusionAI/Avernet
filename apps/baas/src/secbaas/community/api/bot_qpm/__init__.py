"""Bot QPM 配置管理 API 接口定义。"""

from __future__ import annotations

from ._models import BotQpmConfigItem, BotQpmConfigListResult, BotQpmRecord
from ._protocols import BotQpmManageService, BotQpmRepository

__all__ = [
    "BotQpmConfigItem",
    "BotQpmConfigListResult",
    "BotQpmManageService",
    "BotQpmRecord",
    "BotQpmRepository",
]
