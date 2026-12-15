from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _is_expected_distributed_lock_conflict(
    instance: Any,
    func: Callable[..., Any],
    exc: Exception,
) -> bool:
    """分布式锁的正常锁竞争：ORM 装饰器按 WARNING(CONFLICT) 记录，不打 ERROR。

    - ``try_acquire_lock`` 的 IntegrityError：并发加锁冲突（既有语义）；
    - ``delete_lock`` 的 1205 锁等待超时：释放路径撞上瞬时在途 takeover
      upsert / 续期 UPDATE 的行 X-lock。服务层已按竞争做有界重试并降级，
      该层若仍打 ERROR，1205 会经 ORM 装饰器重新进入 ERROR 通道，
      "锁竞争不放大为告警"的修复只完成一半。

    仅对分布式锁仓储生效，其他仓储异常不受影响。
    """
    if "OrmDistributedLockRepository" not in type(instance).__name__:
        return False
    if func.__name__ == "try_acquire_lock":
        from sqlalchemy.exc import IntegrityError

        return isinstance(exc, IntegrityError)
    if func.__name__ == "delete_lock":
        # 经子包公开导出引用，避免全路径私有模块导入（架构门禁
        # test_no_private_imports）；懒加载也避免了 __init__ 期循环依赖。
        from secbaas.community.core.repository.distributed_lock import (
            is_lock_wait_timeout,
        )

        return is_lock_wait_timeout(exc)
    return False
