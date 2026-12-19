---
status: accepted
---

# CLI 能力生效与 Passport 授权独立

## 背景

同一 CLI 可以供个人 Bot 使用，也可以同时出现在服务 Bot 的草稿和线上运行时。Passport 授权允许 Bot 调用 CLI 后端，技能集和 Direct 安装关系决定平台期望 Bot 使用哪些 CLI。若停用草稿 CLI 时同时撤权，共用授权的线上实例可能失去调用权限。

## 决策

- **容器装机前**必须确保目标 CLI 的 Passport 授权存在并回读确认：控制面事务不调用远端 Passport；事务提交（且技能集同步投影确认无回滚）后先执行一次批量补授权与回读，若瞬时失败不回滚期望态，由后台串行收敛任务在提交容器装机前再次校验并回读兜底。
- 个人 Bot 和服务 Bot 的技能集停用、成员移除、Direct 移除及运行时卸载均保留授权。
- 业务有效性、Caller 目标校验和聚合统一查询 `collect_bot_active_clis` 的控制面期望态（受当前 `active_engine` 支持范围约束）。历史 Passport grant 不参与有效 CLI 推断。
- CLI 授权使用独立 RPC，只写 `clis`，请求中省略 `mcps`。CLI 能力移除不触发该通道的撤权操作；`PATCH /call-type` 在校验目标有效后经该通道幂等写入目标 `cli_code` 与身份模式，不强依赖后台装机任务先完成首次补授权。

## 权衡与后果

沿用 MCP 停用时撤权的方式，可以让授权持续反映使用状态，但会让共享同一授权的服务 Bot 草稿和线上实例互相影响。CLI 延续 ACLI D9，草稿停用只改变草稿能力，重新安装可以复用已确认的授权，避免反复发起审批。MCP 继续遵循自身的撤权与服务 Bot 共享凭证保护规则。 [ACLI D9](../../apps/backend/specs/2026-10-21-acli-cli-operations/spec.md)

Passport 可以保留已经停用的 CLI 授权，也可以保留授权成功但装机失败的记录。判断某个 CLI 是否对 Bot 生效时，消费者查询控制面。Avernet Backend 的 Skill Center、ACLI 与 Caller Identity 共同维护该口径，OCB 实现企业 Passport RPC。 [阶段一 Spec](../specs/2026-12-06-teamclaw-cli-phase1/spec.md)
