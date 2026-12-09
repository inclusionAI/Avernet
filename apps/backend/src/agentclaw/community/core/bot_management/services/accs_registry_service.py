"""ACCS 受管 Team 关系同步客户端（v2）— OCB → accservice 的 S2S 通道。

契约：accservice PR #116 冻结的 ``contracts/internal-team-membership.json``
（spec §14.1）。四条服务路由，全部在 ``/internal/v1`` 下；本服务**只**发这些
字段 —— 契约对 JSON body 与 query 拒绝未知字段，schemaVersion / tenantId /
environment / source / name / ownerRef 一律不出网：

- ``POST /internal/v1/teams:ensure``               建/取专属队（架构 Bot 开通）
- ``POST /internal/v1/memberships:change``          入队/退队/整组移动（204）
- ``DELETE /internal/v1/principals/{ref}/memberships`` 权威注销（独立的 cleanup 凭证）
- ``GET  /internal/v1/team-bindings``               对账读面（仅读，无幂等头）

语义约定：

- **未配置即跳过**：``base_url`` 为空（devbox、未接入环境）时所有方法直接
  返回 ``False``，不打错误日志。
- **幂等键 + 来源版本**（仅写操作）：同一已提交事实重试必须同
  ``Idempotency-Key`` 同 ``Source-Revision`` —— 键按
  ``ocb-{fact}-{factKey}-{revision}`` 从事实行可重建（跨进程无需落盘），
  revision 取触发行 ``gmt_modified`` 的 Unix 毫秒（DB 时间、单写库，无多机
  墙钟问题）。同 key 异内容会被 accs 以 ``IDEMPOTENCY_CONFLICT`` 拒绝 ——
  客户端侧严禁为绕过冲突重新造 key。
- **双凭证**：POST/GET 用 ``token``；DELETE 用独立的 ``cleanup_token``
  （OCB cleanup 仅允许 ``agent:`` 前缀主体）。
- **错误分类**：非 2xx 抛 :class:`AccsRegistryError`（含错误码解析），挂载
  点按 §14.1 的动作表处置 —— accs 故障绝不阻断 OCB 主流程。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode

from agentclaw.community.plugin_api.http_client import (
    HttpClient,
    HttpClientRequestError,
    HttpClientStatusError,
    HttpClientTimeoutError,
)

from agentclaw.community.di.accs_registry_config import AccsRegistryConfig

from agentclaw.community.log import get_logger

logger = get_logger()

#: accs 契约给写操作的成员上限。
MAX_MEMBERS_PER_REQUEST = 500

#: 挂载点按错误码决定的动作类型（§14.1 动作表）。
RETRY_AFTER_ENSURE = "retry_after_ensure"
STOP_FOR_HUMANS = "stop_for_humans"
RECONCILE_LATER = "reconcile_later"
FIX_INPUT = "fix_input"
RETRY_TRANSIENT = "retry_transient"
#: 客户端出网前预检失败（载荷形状本地即为错）：重试永远不会成功，
#: 与服务端暂态失败分开，便于告警按「需要修代码」而非「等一会」处置。
INVALID_REQUEST = "invalid_request"

#: accs 契约在错误体里可能出现、需要映射动作的稳定错误码。
_ERROR_CODE_TOKENS = frozenset((
    "TARGET_TEAM_MISSING", "SOURCE_TEAM_MISSING", "TEAM_ARCHIVED",
    "COORDINATOR_CONFLICT", "STALE_CHANGE", "IDEMPOTENCY_CONFLICT",
    "INVALID_SCHEMA",
))


class AccsRegistryError(Exception):
    """accs S2S 调用失败（非 2xx / 网络异常 / 出网前预检失败）。

    ``code`` 从错误体解析（优先 JSON ``code`` 字段，退化全文子串）——
    TARGET_TEAM_MISSING / IDEMPOTENCY_CONFLICT / …；``action`` 是 §14.1
    动作表给出的处置建议，挂载点据此分支；自定义 ``action`` 仅用于
    本地预检（INVALID_REQUEST，无 HTTP 对话）。
    """

    def __init__(self, operation: str, status: Optional[int], detail: str,
                 *, action: Optional[str] = None):
        self.operation = operation
        self.status = status
        self.detail = detail
        self.code = _parse_error_code(detail)
        self.action = action if action is not None else _action_for(self.code, status)
        # detail 只在异常消息里截断——完整错误体用于 code 解析，长 body
        # 里 code 字段出现在开头之外的任意位置都必须解析得到。
        super().__init__(
            f"accs {operation} failed: status={status} code={self.code} "
            f"detail={str(detail)[:300]}"
        )


def _parse_error_code(detail: str) -> Optional[str]:
    text = detail or ""
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    code = payload.get("code") if isinstance(payload, dict) else None
    if isinstance(code, str) and code in _ERROR_CODE_TOKENS:
        return code
    for token in _ERROR_CODE_TOKENS:
        if token in text:
            return token
    return None


def _action_for(code: Optional[str], status: Optional[int]) -> str:
    if code == "TARGET_TEAM_MISSING":
        # 仅目标队缺失可补建后原 key 重试一次；源队缺失（SOURCE_TEAM_MISSING）
        # 是事实侧异常（该队未注册/已被注销），补建目标或原样重试都无济于事。
        return RETRY_AFTER_ENSURE
    if code == "SOURCE_TEAM_MISSING":
        return RECONCILE_LATER
    if code in ("TEAM_ARCHIVED", "COORDINATOR_CONFLICT", "IDEMPOTENCY_CONFLICT"):
        # IDEMPOTENCY_CONFLICT：同 key 异内容重放被拒——严禁造新 key 绕过，
        # 必须停下让人工裁决键生成口径。
        return STOP_FOR_HUMANS
    if code == "STALE_CHANGE":
        return RECONCILE_LATER
    if code == "INVALID_SCHEMA":
        return FIX_INPUT
    if status in (401, 403):
        return STOP_FOR_HUMANS
    return RETRY_TRANSIENT


class AccsBotRegistryService:
    """OCB → ACCS 受管 Team 关系的唯一出口客户端（DI 单例）。"""

    def __init__(
        self,
        http_client: HttpClient,
        config: "AccsRegistryConfig | None" = None,
        timeout: float = 10.0,
    ):
        """Args:
            http_client: accs_registry-qualified :class:`HttpClient`
                （base_url 即 accs 服务裸域名，本服务只发相对路径）。
            config: :class:`AccsRegistryConfig` — base_url + 双服务 token。
            timeout: 每请求超时（秒）。挂载点为同步调用，超时不宜大；
                对账读面继承同一预算。
        """
        self._http = http_client
        # None → 空配置：与 BcnConfig 同口径，"未配置"是合法部署形态。
        self._config = config if config is not None else AccsRegistryConfig()
        self._timeout = timeout
        # per-principal 已送出 revision 锁存：见 reserve_revision。
        self._revision_latch: Dict[str, int] = {}
        logger.info(
            "[AccsBotRegistryService] Initialized (configured=%s)",
            self.is_configured,
        )

    @property
    def is_configured(self) -> bool:
        """accs 地址未配置 ⇒ 同步整层跳过（合法形态，不算失败）。"""
        return bool(self._config.base_url.strip())

    # ── 幂等键 / 来源版本（写操作公共头）────────────────────────────────

    def reserve_revision(self, principals: Sequence[str], base_revision: int) -> int:
        """保证相邻事实的 revision 对每个 principal 严格递增。

        行派生的 base 在 DB 秒级时间戳下会让同一秒内的相邻事实同值（连绑
        A→B→C、随后软删），accs 按 revision 判序会拒收后到的事实（409
        STALE_CHANGE），终态留在旧值。锁存以 principal 为键收敛：
        ``rev = max(base, max(latch)+1)`` 并把 rev 记入全部参与 principal。

        **同 key 同 revision 重试仍成立**：同一事实重算得同一 base，且其
        latched rev 已在锁存里（幂等回读 max 不变）。**进程内序**（DI 单
        例、单写库、OCB 写路径共Injector 单实例）；跨工作进程/重启的亚秒
        突发是 P0 已知边界，收敛交给对账与 P1 outbox 的持久序号。
        """
        if not principals:
            return base_revision
        peak = max(self._revision_latch.get(p, 0) for p in principals)
        rev = max(base_revision, peak + 1)
        for p in principals:
            self._revision_latch[p] = rev
        return rev

    @classmethod
    def build_idempotency_key(cls, fact: str, fact_key: str, revision: int) -> str:
        """稳定幂等键：同一已提交事实重试同 key，跨进程可从事实行重建。

        契约约束：非空、无空格、printable ASCII、≤128 bytes。
        """
        key = f"ocb-{fact}-{fact_key}-{revision}"[:128]
        return key

    @classmethod
    def build_group_fact_key(cls, bot_ids: Sequence[str], route: str = "") -> str:
        """组操作（换绑）的事实键：排序成员集 + 移动路由的短摘要。

        路由（``"agent:old->agent:new"``）必须参与键：同一组连续两次换绑到
        不同目标、若 DB 时间戳秒级精度使 revision 相同，成员集摘要会撞出
        **同 key 异内容**，accs 将以 IDEMPOTENCY_CONFLICT 拒收。用法：
        ``build_idempotency_key("move", build_group_fact_key(ids, route), rev)``。
        """
        digest_input = "|".join(sorted(bot_ids)) + (f"#{route}" if route else "")
        return hashlib.sha256(digest_input.encode()).hexdigest()[:16]

    @classmethod
    def revision_from_timestamp(cls, value: Any) -> int:
        """触发行 ``gmt_modified`` → 正 u64（Unix 毫秒）。

        行时间是 DB 写入时间（单写库），同一提交事实重试时值稳定、事实
        更新则自然前进——满足 accs 的来源序号可比性。naive 值（DB 的
        DateTime 列普遍不带 tz）**一律按 UTC 解释**：按进程本地时区解释
        会让跨时区部署的 OCB 实例对同一事实派生出相差数小时的 revision，
        accs 的 STALE_CHANGE 判序随之失效；统一 UTC 后残余的恒定偏移
        无害——同源比较只看相对先后。**解析失败直接拒绝**（抛
        ValueError，由挂载点吞成欠账日志、转对账收敛）：降级进程墙钟
        会产生跨进程不可重算、且可能后退的版本，宁可本次不送、由对账
        补平。
        """
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return int(value.timestamp() * 1000)
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return int(parsed.timestamp() * 1000)
            except ValueError:
                pass
        raise ValueError(
            f"unparseable gmt_modified: {value!r} — refuse to send a "
            "non-rebuildable Source-Revision; defer to reconcile"
        )

    # ── 内部 ────────────────────────────────────────────────────────────

    def _headers(
        self,
        token: str,
        *,
        write: bool,
        idempotency_key: str = "",
        revision: int = 0,
        caller_cookie: str = "",
    ) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        # 用户浏览器 cookie 仅作 ACE 网关准入门票（S2S 应用层仍只认 Bearer）；
        # 内网免登配置到位后可移除本透传。**严禁**在日志中输出该值。
        if caller_cookie:
            headers["Cookie"] = caller_cookie
        if write:
            headers["Idempotency-Key"] = idempotency_key
            headers["Source-Revision"] = str(revision)
        return headers

    def _raise(self, operation: str, e: Exception) -> None:
        if isinstance(e, HttpClientStatusError):
            status = e.response.status_code if e.response is not None else None
            body = (e.response.text if e.response is not None else "") or ""
            raise AccsRegistryError(operation, status, body) from e
        raise AccsRegistryError(operation, None, type(e).__name__) from e

    def _check_configured(self, operation: str) -> bool:
        if self.is_configured:
            return True
        logger.info(
            "[AccsBotRegistryService] %s skipped: accs base_url not configured",
            operation,
        )
        return False

    def _post(self, operation: str, path: str, payload: Mapping[str, Any],
              *, idempotency_key: str, revision: int, caller_cookie: str = "") -> None:
        try:
            response = self._http.post(
                path,
                json=dict(payload),
                headers=self._headers(
                    self._config.token, write=True,
                    idempotency_key=idempotency_key, revision=revision,
                    caller_cookie=caller_cookie,
                ),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise(operation, e)

    # ── 公有 API（未配置返回 False；成功 True；失败抛 AccsRegistryError）──

    def ensure_team(
        self,
        *,
        coordinator_ref: str,
        member_refs: Sequence[str] = (),
        idempotency_key: str,
        revision: int,
        caller_cookie: str = "",
    ) -> bool:
        """建/取架构 Bot 的专属队（``teams:ensure``，200 → 契约由 accs 幂等保证）。

        memberRefs 携带该架构 Bot 的**真实 owner 引用**（human:，仅 owner，
        绝不是协作者集合）——必须在首次建队时就位：accs 对已存在的队不会
        补装初始成员，后到无法回补；active 绑定已存在时原样返回 teamId、
        不重装成员、不复活退出者与 archived 队。team 的其余 human 成员是
        accs 侧独立概念，不由 OCB 驱动。
        """
        if not self._check_configured("ensure_team"):
            return False
        payload: Dict[str, Any] = {"coordinatorRef": coordinator_ref}
        if member_refs:
            payload["memberRefs"] = list(member_refs)
        self._post("ensure_team", "/internal/v1/teams:ensure", payload,
                   idempotency_key=idempotency_key, revision=revision,
                   caller_cookie=caller_cookie)
        return True

    def ensure_team_for_architect(self, architect: Mapping[str, Any], caller_cookie: str = "") -> bool:
        """按架构师 Bot 行装配 ``teams:ensure`` —— 全部建队路径的共享出口。

        建队口径（create 主路径、join/move 的 TARGET_TEAM_MISSING 兜底）只有
        这一份：初始成员取 ``owner_id``，缺失回退 ``modifier_id``，两者皆缺
        **省略 memberRefs**（绝不发 ``human:`` 空引用）；幂等键/revision 由行
        ``gmt_modified`` 派生。行缺 bot_id 或时间不可解析则抛错，由挂载点
        吞成欠账、转对账收敛。
        """
        bot_id = str(architect.get("bot_id") or "")
        if not bot_id:
            raise AccsRegistryError(
                "ensure_team_for_architect", None, "architect row missing bot_id",
                action=INVALID_REQUEST,
            )
        owner = architect.get("owner_id") or architect.get("modifier_id") or ""
        revision = self.revision_from_timestamp(architect.get("gmt_modified"))
        return self.ensure_team(
            coordinator_ref=f"agent:{bot_id}",
            member_refs=[f"human:{owner}"] if owner else (),
            idempotency_key=self.build_idempotency_key("ensure", bot_id, revision),
            revision=revision,
            caller_cookie=caller_cookie,
        )

    def change_memberships(
        self,
        *,
        from_ref: Optional[str],
        to_ref: Optional[str],
        members: Sequence[Mapping[str, Any]],
        idempotency_key: str,
        revision: int,
        operation: str = "change_memberships",
        caller_cookie: str = "",
    ) -> bool:
        """入队(to)/退队(from)/整组移动(both)——``memberships:change``，204。

        members: ``[{principalRef, role?}]``，1..500 互异；role 非空 trimmed
        ≤64 —— 质检子首次入队与随父移动都显式带 "quality"（重写同值幂等），
        应用主体不传 role。整组原子：任一子项失败整组不写。
        ``operation`` 只影响异常里的事实名，便于日志区分 join/move。
        """
        if not self._check_configured(operation):
            return False
        if not members or len(members) > MAX_MEMBERS_PER_REQUEST:
            raise AccsRegistryError(
                operation, None,
                f"members must be 1..{MAX_MEMBERS_PER_REQUEST}, got {len(members)}",
                action=INVALID_REQUEST,
            )
        payload: Dict[str, Any] = {"members": [dict(m) for m in members]}
        if from_ref:
            payload["from"] = from_ref
        if to_ref:
            payload["to"] = to_ref
        self._post(operation, "/internal/v1/memberships:change", payload,
                   idempotency_key=idempotency_key, revision=revision,
                   caller_cookie=caller_cookie)
        return True

    # 挂载点语义薄壳（spec §14.1 命名），全部汇入 change_memberships 单路由。

    def join(
        self, *, to_ref: str, members: Sequence[Mapping[str, Any]],
        idempotency_key: str, revision: int, caller_cookie: str = "",
    ) -> bool:
        """应用/质检 Bot 首次入目标架构师队。"""
        return self.change_memberships(
            from_ref=None, to_ref=to_ref, members=members,
            idempotency_key=idempotency_key, revision=revision, operation="join",
            caller_cookie=caller_cookie,
        )

    def move(
        self, *, from_ref: Optional[str], to_ref: str,
        members: Sequence[Mapping[str, Any]],
        idempotency_key: str, revision: int, caller_cookie: str = "",
    ) -> bool:
        """换绑：应用 Bot + 其质检子（随行 role:"quality"）整组原子移动。

        ``from_ref=None`` 表示旧架构师缺失/未测定（无旧队可退），等价 join。
        """
        return self.change_memberships(
            from_ref=from_ref, to_ref=to_ref, members=members,
            idempotency_key=idempotency_key, revision=revision, operation="move",
            caller_cookie=caller_cookie,
        )

    def retire_principal(
        self,
        *,
        principal_ref: str,
        idempotency_key: str,
        revision: int,
        caller_cookie: str = "",
    ) -> bool:
        """权威注销（``DELETE /principals/{ref}/memberships``，204）。

        归档该主体的专属队、清除其在其它队的有效关系，重复/从未入队均成功
        且登记注销屏障（防延迟创建）。principalRef 作**单段单次**编码：
        ``agent:B`` → ``agent%3AB``（quote 一次，严禁双重编码）。凭证用
        独立的 ``cleanup_token``；OCB cleanup 仅允许 ``agent:`` 前缀。
        """
        if not self._check_configured("retire_principal"):
            return False
        if not principal_ref.startswith("agent:"):
            raise AccsRegistryError(
                "retire_principal", None,
                f"OCB cleanup permits agent: only, got {principal_ref}",
                action=INVALID_REQUEST,
            )
        path = f"/internal/v1/principals/{quote(principal_ref, safe='')}/memberships"
        try:
            response = self._http.delete(
                path,
                headers=self._headers(
                    self._config.cleanup_token, write=True,
                    idempotency_key=idempotency_key, revision=revision,
                    caller_cookie=caller_cookie,
                ),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise("retire_principal", e)
        return True

    def list_team_bindings(
        self,
        *,
        coordinator_ref: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """对账读面（``GET /team-bindings``）；未配置返回 None。

        返回**整页** ``{"items": [...], "nextCursor": …}``（nextCursor缺省
        None 即末页）——只回 items 会丢游标、对账翻不了页；调用方循环
        nextCursor 至其缺省。仅返回本来源（service:ocb）受管绑定与成员，
        含 archived；空页不是删除证据。
        """
        if not self._check_configured("list_team_bindings"):
            return None
        params: Dict[str, Any] = {}
        if coordinator_ref:
            params["coordinatorRef"] = coordinator_ref
        if cursor:
            params["cursor"] = cursor
        params["limit"] = max(1, min(100, limit))
        try:
            response = self._http.get(
                f"/internal/v1/team-bindings?{urlencode(params)}",
                headers=self._headers(self._config.token, write=False),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise("list_team_bindings", e)
        data = response.json() if isinstance(response.text, str) and response.text else {}
        if not isinstance(data, dict):
            return {"items": [], "nextCursor": None}
        return {"items": data.get("items") or [], "nextCursor": data.get("nextCursor")}
