"""OCB → accs 协作平面 S2S 通道的部署配置（``accs_registry`` user_config block）。

base_url 是 accs 服务裸域名（/internal/* 挂根）；token / cleanup_token 是
accs 网关签发的**双服务凭证**——写面（teams:ensure / memberships:change /
读面 team-bindings）用 token，权威注销（DELETE principals）用独立的
cleanup_token（≥32B，权限面更窄）。三值都由部署 overlay 注入，**绝不落库、
绝不透传前端**。空 base_url ⇒ 同步整层跳过（devbox 与未接入环境的合法形态，
与 ``BcnConfig`` 的降级口径一致）。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

CONFIG_BLOCK_NAME = "accs_registry"
_ALLOWED_KEYS = frozenset({"base_url", "token", "cleanup_token"})


@dataclass(frozen=True)
class AccsRegistryConfig:
    base_url: str = ""
    token: str = ""
    cleanup_token: str = ""


def parse_accs_registry_config(block: Mapping[str, object] | None) -> AccsRegistryConfig:
    """Reject unknown keys: a typo'd overlay key must not silently disable sync."""
    if block is None:
        return AccsRegistryConfig()
    if not isinstance(block, Mapping):
        raise ValueError(f"{CONFIG_BLOCK_NAME} must be a mapping")
    unknown = set(block) - _ALLOWED_KEYS
    if unknown:
        raise ValueError(
            f"{CONFIG_BLOCK_NAME} has unknown keys {sorted(unknown)}; "
            f"allowed: {sorted(_ALLOWED_KEYS)}"
        )
    return AccsRegistryConfig(
        base_url=str(block.get("base_url") or ""),
        token=str(block.get("token") or ""),
        cleanup_token=str(block.get("cleanup_token") or ""),
    )
