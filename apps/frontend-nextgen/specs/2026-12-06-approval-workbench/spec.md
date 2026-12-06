# 真实审批工作台接入 — 2026-12-06

## 范围
在任务护航现有六栏导航中启用“工作台”，替换 workbench→issues 的旧别名。
复用 ClawWeb 审批服务：列表、详情、会话审批写入。不会将隔离 HTML 原型当真实页面，
不会调用生产数据库、创建审批或在联调时处理真实待办。保持现有其他页面和设计 token。

## 数据与鉴权边界
- 公共 frontend controller 使用现有 backendRequest 与 /openapi/v1/harnessflow/api 前缀；
  网关移除前缀并代理至 clawweb，不添加内部域名、假工号或代他人审批能力。
- GET /approval/search；GET /approval/workbench/:id；POST /approval/:id/resolve/session。
- 身份及 isAdmin 从经过服务端验证的登录接口获取，不能使用本地角色或 header 冒充。
- 若会话 principal/来源验证不兼容则明确失败，不绕过 session/CSRF/原始来源校验。
- closed origin 配置只增加 TeamClaw 精确应用 origin；公开同源规则默认不变，
  跨域请求必须通过下述 host 验签 human principal 的显式窄例外，并有边界测试。

## 验收条件
1. 默认“待审批/审批人是我”，全局我的审批，不受当前工作流是否存在/读取失败限制；
   workflowId URL 仅上下文，不自动作为搜索条件。只有身份就绪才能加载。
2. 分类 待审批/已办、角色 审批人是我/通知人是我；过滤 workflowId、输入字串、
   本地自然日创建范围（起日含、末日次日零点不含）、管理员工号/全部。
   草稿只在查询提交；切角色/分类保留已应用条件；重置保留角色/分类和管理模式。
3. 10/20/50/100 cursor 分页，过滤/切分类/页大小回第一页，无伪造总数。
4. 八列：工作流、审批内容、输入快照、审批人、通知人、创建时间、个人或任务状态、操作。
   服务端 null 快照保持“不可用或无查看权限”；通知人 null 历史未记录、[] 无。
5. personalStatus 与 taskStatus/status 独立；canAct 只依赖服务端 true，未知只读。
   notifier 显示任务状态。管理员查询不改变真实操作者；详情再次读取实时 canAct。
6. 抽屉显示真实内容、人员、策略、状态、输入快照、意见和结构化字段/section 选择。
   同意/驳回提交 action/comment/detail；成功后刷新详情与列表。
   all 部分通过返回 pending 显示“已提交，等待其他审批人”，不是拒绝提示。
7. 写请求禁止自动重试，重复点击单飞；失败保留意见/选择。
   409/未知结果提示重新读状态，无假成功；身份切换/请求乱序不得保留前人数据。
8. 完整加载、空、401/403/404/409/503/格式错误状态，支持重试，无模拟数据兜底。
   UI 不新增“示例”“DEMO”字样；复制/深链打开同一审批详情。
9. 公共 source <1000 行/文件，components 尽量<300、hooks<250、store<150；无新依赖。

## 写入划分
A. public domain + backend controller + application service + store + hook + tests（网络状态和纯逻辑）。
   调用遵循 Page → Hook → Service → API Controller；store 不执行 I/O。
B. public page/workbench UI + navigation/global readiness + UI tests（消费 A 的约定）。
C. closed 审批来源配置及 contract tests/public-tests.list（不修改公开代码）。

## 验证与发布
先独立审查设计；TDD：controller/filter/state/concurrency/UI权限/写入响应 tests。
专用 assembled tree typecheck、focused Jest、public boundary check、changed-file lint。
独立 review 后修复并重测，浏览器只读核对真实列表/详情。
不使用 dirty 主树组装发布。发布遵循 Avernet dev→OCB dev→pr-internal.sh 部署 PR；
任何 PR 开 auto-merge 并读回，等待人工评审和 CI，不强制合并。

## 设计审查修订
- status: approved（独立架构复审通过，代码审查与发布验证另行执行）
- 部署链路实测为 Tern cors → 网关：公开默认保留严格同源规则。host 显式提供
  `allowGatewayCrossOrigin(req)` 时，且仅请求带有网关验签通过的 human principal，
  才允许 exact trusted Origin + same-site/cross-site Fetch Metadata；浏览器头不改写。
  POST 还要求 JSON Content-Type，未知/缺失 Origin、app-only/无效 signed principal拒绝。
- GET `/api/approval/principal` 使用与search/resolve完全相同的 verified resolver，
  no-store 返回 `{userId,isAdmin}`；不使用legacy auth/me或页面形态capability代替权限。
- 当工作流读取中、失败、空集合或URL所选工作流无效时，工作台不经过工作流门禁。
- 主动刷新、审批成功、身份/条件/角色/范围改变后清全部cursor历史并回第一页。
  所有旧GET响应须失效；写成功但刷新失败保留成功回执，提示“已提交，刷新失败”。
- section字段强类型和runtime校验，未知/畸形交互配置报错，不降级普通可审批卡。
  action/key/autoFill/accept(expected)/keep(actual)/customize(value)遵循ClawWeb契约。
- 当前意见接口是“卡片级最后非空意见”，不是逐人审批历史；UI明确此归属，
  不新增逐人意见存储或改变现有会签策略。

## 失败边界补充
- workbench 专用详情路由在宽容共享 parser 前校验持久内容：JSON 损坏、非法根、
  非数组 fields/sections、会被过滤的非法 field 返回 no-store 503；不提供 canAct。
  历史 NULL、JSON null、旧数组以及合法 envelope 兼容；不改变共享 parser。
- 详情 principal 验证失败时，“重新读取”先重验身份；恢复期间不可操作，
  身份不匹配或 scope 已变更仍不能读取详情或提交。
