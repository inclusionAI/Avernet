# 新建工作流时配置工号与 Bot 默认权限

- 日期：2026-12-08
- 状态：approved（2026-12-08 独立 spec 评审 APPROVE；实现与验证见文末）
- 范围：frontend-nextgen 正式任务护航的空白、基于已有工作流、AI 生成三种创建方式。
- 不包含：部署/执行工作流、批量授权、修改既有工作流管理页、生产数据库操作。

## 需求与验收

1. 三种创建方式均在表单内容底部、操作按钮之前显示同一行「工号」「当前空间 Bot」。工号默认取当前登录用户 ID，允许修改；Bot 必须显式从当前空间可读列表中选择，展示名称与 Bot ID。
2. 工号和具体 Bot 均必填；不允许空白、控制字符、通配符或 owner-only 授权。选择列表加载中、失败、空间未就绪或已选 Bot 不再在列表时不发起新建。列表失败有重试入口，空列表明确提示。
3. 新建成功且目标工作流身份核对完成后，以用户填写的工号作为 botOwnerId、所选具体 Bot ID 作为 botId，upsert 查看、执行、编辑均为 1 的权限。三种方式使用相同授权路径。
4. 创建与权限请求的调用者始终为原已登录用户；工号仅为授权目标，不替换 query user_id 或 X-User-Id、不伪装登录身份，也不从 Bot 列表推断或覆盖用户填写的工号。权限端继续使用原服务端 edit 鉴权。
5. 只有权限写入返回 ok:true 且读回的对应 (botOwnerId, botId) 三项权限均为 1 后，才关闭弹窗、刷新列表并进入新工作流编辑器。不得自动部署或执行。
6. 新建失败不写权限；新建结果未知保持现有锁定行为，不能盲目重试。已确认新建但授权失败时明确提示「工作流已创建，授权未完成」，锁定原创建/授权字段；按钮变为「重试授权」，只重试同一目标的幂等 upsert 与读回，不再次调用新建/克隆接口。
7. 切换用户/空间、关闭弹窗时取消当前请求；忽略旧列表、新建及授权的晚回包。新建的晚回包不得触发旧空间授权。已发出的服务端写入不能保证被撤销，关闭/切换不会宣称回滚。

## 实现边界与兼容性

- UI 仅渲染，Hook 管理列表与创建/授权状态，Service 处理授权输入和回执校验，Controller 封装 HTTP；沿用现有设计 token 与组件。
- 当前空间由 TaskEscortParityContext 的显式 spaceId 传递，不解析 scopeKey；Bot 列表复用现有宿主目录服务，不回退全局 Bot/演示数据，不将前端列表视为服务端授权凭证。
- 沿用现有 Service API：`PUT /openapi/v1/harnessflow/api/workflows/:workflowId/bot-permissions`，query 的 user_id 与 PUT/GET 的 X-User-Id 均为原调用者；PUT 另带 X-Workflow-Management-CSRF: 1。body 为 `{ botOwnerId, botId, canView: 1, canExecute: 1, canEdit: 1 }`，回执为 `{ ok: true }`。再用既有 GET 同路径读取并精确校验目标与三项数值权限。
- botOwnerId 与 botId 沿用现有权限表键语义；用户修改工号不是改工作流 owner，也不新增用户目录查验或 Bot owner 自动替换。
- 不修改后端接口/表结构/鉴权，不把 Bot 绑定塞入现有原子创建接口，不复制源工作流其他 Bot 权限，不变更共享空间授权列表语义。
- 既有 GET 按跨环境授权读取；读回仅核对该 API 返回的目标配置，不宣称其证明当前环境某一物理行或所有后续动作的有效权限。401/403 仍由现有登录/服务端权限边界处理，错误提示给出重新登录或联系管理员的恢复方式，不自动循环。
- 两次写入不是分布式事务；不自动删除已创建工作流，保留确认状态并允许仅授权重试。upsert 重试不会为同一授权键增加重复行。
- 影响调用方：正式任务护航的新建弹窗及其单测；其他 authoring API 调用者不变。前后端兼容，无迁移，无新依赖；回滚本前端改动不回收已创建权限。

## 验证计划

- Controller：相对 URL/编码、PUT 方法、明确调用者 query 与 X-User-Id、PUT 的 CSRF 标记、数值 flags、AbortSignal、无身份自动注入；GET 回读失败不得当成功。
- Service：完整输入、拒绝 wildcard/owner-only、ok 回执、精确目标、三个权限均为 1、只读/缺失行/错误响应/取消；不暴露上游错误正文。
- Hook/UI：三种方式的默认工号与手改、当前空间 Bot、非当前空间不可选、必填/加载/失败/空态；先新建后授权、编辑工号不影响调用者；授权期间不提前关闭/导航；授权失败后只重试授权；403/409/不确定新建不授权；切空间/用户/关闭/旧回包隔离。
- 回归现有 workflowCreation、workflowCreationAi、workspaceContext 及 TaskEscortParity/TaskEscortWorkspace 测试；执行类型检查、可用 lint/guardrails，分别报告既有阻塞。
- 独立代码评审；检查文件行数不超过 1000、无 TODO 占位或 skip/only、保留工作区既有无关修改。

## 原工作树实现与验证（历史证据，2026-12-08）

- 原旧基线工作树已实现共享权限表单、当前空间 Bot 列表、明确调用者的 PUT/GET 校验、仅授权重试及请求栅栏；独立代码评审结论为 APPROVE。
- 原工作树回归记录为 **75 suites、1156 tests 通过**；独立重复运行 7 suites、269 tests 通过，任务文件聚焦类型诊断为 0。上述结果仅适用于原工作树，不代表最新 dev 移植后的验证结果；原工作树的依赖及项目级检查阻塞也不适用于目标工作树。

## 最新 dev 安全移植与验证（2026-12-08）

- 目标基线：`origin/dev` 的 `bff1f1cbc2`，分支 `codex/workflow-creation-permissions`。仅移植任务改动，补齐当前 dev 的页面创建集成测试，并更新既有 authoring 文档；共 18 个源码/测试文件与 2 个文档。
- 保留最新 dev 的 API 候选源列表、无 `workflows` 属性的创建弹窗、产品导航与 introduction 行为，以及对应既有测试；Workspace Context 仅增加显式 `spaceId` 传递和待完成创建刷新栅栏。
- 目标工作树的 `check:open-core` 与 `ci:guardrails` 均通过；原旧基线的 5 项超长文件失败不适用于此处。
- 目标原生 npm typecheck、lint、test 因未安装 node_modules、缺少可执行文件（tsc/max/jest）返回 exit 127。回归使用仓库外的真实公开依赖，指向目标工作树源码，保留上游测试匹配、Babel 配置、默认 node 环境、各测试 jsdom docblock 和 render-loop tripwire；不修改项目依赖或测试断言来绕过失败。
- 最终回归：`test/taskEscortParity`、`test/taskEscortWorkspace` 与 `test/services/backendApi/spaceWorkflowController.test.ts` 合跑，启用 `--detectOpenHandles`，**90 suites、1486 tests 全部通过，exit 0**。
- 中途一次回归出现未修改的审批页晚回包测试时序断言失败；该套件单独 24 tests 及最终全量 90 suites 均通过，未改动或跳过此测试。
- 移植独立评审发现权限请求仅传 query user_id 不足以供实际后端识别调用者；已补齐 PUT/GET 的原调用者 X-User-Id 和 PUT 管理写入标记。精确请求测试与实际后端 actor resolver 的契约测试覆盖该修复；权限套件 90 tests 通过。
- 20 个变更文件的范围核对、`git diff --check`、源码/测试行数及占位/skip/only 检查通过；18 个源码/测试文件均小于 1000 行。
- 更新的持久行为说明：[TaskEscort authoring](../../../apps/frontend-nextgen/docs/task-escort-authoring.md#new-workflow-bot-authorization)。
- 未执行完整产品构建、真实浏览器端到端、预发部署、生产数据库写入或线上认证接口验证。上述源码/单测结果不是已合并、已集成或已上线的证据；完整 typecheck/lint 仍需安装项目依赖后验证。

- 最终独立代码复核：**APPROVE，0 个阻塞问题**。复核者独立重跑权限套件 90 tests，并用真实 backend actor resolver/access helper 验证原调用者身份请求；query-only 负例返回 401。该探针不是线上认证或宿主 CSRF 中间件验证。
