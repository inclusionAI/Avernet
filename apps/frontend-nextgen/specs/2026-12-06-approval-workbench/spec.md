# 真实审批工作台接入 — 2026-12-06

> 当前工作流作用域由[工作流工作台修订（现行）](#工作流工作台修订现行)定义。以下原始验收记录保留作历史对照。

## 范围
在任务护航现有六栏导航中启用“工作台”，替换 workbench→issues 的旧别名。
仅修改 `apps/frontend-nextgen/**`，复用基线 `origin/dev` 已存在的 ClawWeb 身份、列表、
详情及会话审批 API；不新增或修改任何后端路由、host policy、鉴权或 CSRF 策略。
不会将隔离 HTML 原型当真实页面，不会调用生产数据库、创建审批或在联调时处理真实待办。
无示例/DEMO UI、无模拟数据兜底。保持现有其他页面和设计 token。

## 已有 API 与鉴权边界（frontend-only）
核实基线：`origin/dev` = `f45ccde105a34d955e399968da353b7adbf4d503`。
以下均是已有接口，前端通过现有 `backendRequest` 和 URL resolver 接入，不创建新契约：

| 浏览器请求（前缀 `/openapi/v1/harnessflow/api`） | 既有服务端契约 |
| --- | --- |
| `GET /auth/me` | 返回 `userId`、布尔 `isAdmin` 及昵称、账号、头像等展示字段；前端只提取前两者，不从其他角色推断权限。 |
| `GET /approval/search` | 会话鉴权后返回 role/scope、items、cursor/page；管理员跨人条件由服务端检查。 |
| `GET /approval/workbench/:id` | 会话和访问权限验证，返回真实详情、快照和当前操作者的 `canAct`。 |
| `POST /approval/:id/resolve/session` | 仅提交 action/comment/detail，重新鉴权、校验来源及事务内审批条件；不自动重试。 |

源码证据（只读，均已存在于上述基线）：
- [已有身份路由](../../../evolverun/clawweb/public/app/clawweb/server/auth-me.ts)：
  `createAuthMeHandler` 返回的是展示身份；`resolveAuthMeIdentity` 是独立的敏感操作 resolver。
- [宿主装配](../../../evolverun/clawweb/public/app/clawweb/server/public-bootstrap.ts)：
  `/api/auth/me` 和审批 router 已挂载；公开审批 resolver 只允许受限的 loopback dev 会话，
  非本地部署不能把展示 IAM cookie 的解码结果视为验签身份。
- [审批路由](../../../evolverun/clawweb/public/modules/workflow/server/routes/approval-workbench.ts)与
  [现有契约](../../../evolverun/clawweb/public/modules/workflow/docs/approval-workbench.md)：
  search/detail/resolve 各自使用服务端 resolver，不以 auth/me 响应或前端角色代替验证。
- [来源规则](../../../evolverun/clawweb/public/modules/workflow/server/routes/approval-read-origin.ts)：
  已有严格 Origin / Fetch Metadata 规则保持不变。
- [现有 Gateway 配置](../../../gateway/configs/application.yaml) 的 harnessflow 路由移除
  `/openapi/v1/harnessflow` 前缀，转发到宿主 `/api/**`；前端不另造代理接口。

`auth/me` 仅用于 UI 身份一致性和查询控件展示，不证明审批会话已经通过鉴权。
不读取 JS cookie/JWT，不使用本地角色、选中 Bot、工号 query 或签名 header 冒充。
是否能查看/处理以 search/detail/resolve 的真实响应为准，只有详情 `canAct === true` 才启用动作。

### 不能由前端修复的部署限制
- auth/me 即使 200，生产公开宿主的审批 resolver 仍可能返回 401：展示身份不等于敏感操作身份；
  公开基线不把单独的 Gateway signed principal 作为该 resolver 可接受的会话。需要部署已经具备
  相容会话/身份适配的现有宿主环境，不能以本 PR 新增后端接口来解决。
- 若现有 URL resolver 将相对 URL 改为跨域 Gateway，浏览器会携带 `same-site` / `cross-site`
  Fetch Metadata。基线审批 GET 只接受缺失或 `same-origin` / `none`；POST 要求可信 Origin，
  且 Fetch Metadata 若存在须为 `same-origin`。因此即使有 signed principal 或 CORS 放行也可能 403。
  需要部署具备兼容身份适配和现有同源路由的环境；本 PR 不修改任何 host policy、Origin、
  Referer、Sec-Fetch-* 或 CSRF 校验，不通过隐藏/重写浏览器头绕过限制。
- 这些失败保持 fail-closed，展示真实错误、重试入口，不回填数据、不启用动作、不假报联通。
- 前端只校验收到的详情结构；不能检测基线后端宽容 parser 已丢弃的持久化字段。
  不再把后端存储内容硬化或新增 503 分支作为本次前端工作的交付承诺。

## 验收条件
1. 默认“待审批/审批人是我”，全局我的审批，不受当前工作流是否存在/读取失败限制；
   workflowId URL 仅上下文，不自动作为搜索条件。只有已有身份观察结果就绪且匹配当前用户后才加载；不宣称该结果已完成审批鉴权。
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

## 前端架构边界
本次只涉及公共 frontend domain/controller/service/store/hook/page 及相关测试和规格。
调用遵循 Page → Hook → Service → API Controller；store 不执行 I/O。
不改变任何后端路由、持久化结构、网关配置或宿主鉴权/来源策略；无新依赖。

## 设计修订与验证
原先要求新增专用身份路由、跨域 signed-principal 例外和 host policy 修改的方案已撤销；
不沿用先前方案的 approved 状态作为本修订的审批或部署证据。
以下前端行为继续保留：
- 工作流读取中、失败、空集合或 URL 所选工作流无效时，工作台不经过工作流门禁。
- 主动刷新、审批成功、身份/条件/角色/范围改变后清全部 cursor 历史并回第一页；
  旧 GET 响应失效。写成功但刷新失败保留成功回执，提示“已提交，刷新失败”。
- section 字段和运行时结构校验；未知/畸形交互配置报错，不降级普通可审批卡。
  action/key/autoFill/accept(expected)/keep(actual)/customize(value) 遵循现有 ClawWeb 契约。
- 意见是“卡片级最后非空意见”，不是逐人审批历史；UI 明确此归属。
- 详情身份观察失败时，“重新读取”先重读已有 auth/me；恢复期间不可操作。
  身份不匹配或 scope 变更仍不能读取详情或提交，匹配也不能代替详情的服务端权限。

最小验证范围：controller 身份投影/真实 API 路径、共享 httpClient 请求链路、
hook 身份隔离与 auth/me 成功但审批 401/403/503 的 fail-closed、现有工作台 UI 回归。
仅 fetch/网络边界使用单测 fixture；不是生产 UI fallback，也不证明部署已经联通。
本次最小验证结果：相关 9 个 Jest suites、266 个 tests 通过；变更 TypeScript 文件
ESLint、Open Core 边界检查和 diff whitespace 检查通过。覆盖 controller、共享请求链路、
service、hook、domain 和工作台页面/字段/嵌入/路由；不包含全量 CI、真实环境读写联调或部署，
本修订不声称已经连通。

## 工作流工作台修订（现行）

任务护航的工作台属于当前工作流。此修订取代上文“全局我的审批”、独立页头和跳过工作流门禁的约定；不改变原 ClawWeb 站点、现有审批 API 或授权规则。

- 与运行概览共用任务护航页头、工作流选择器和页签；进入工作台不隐藏工作流。
- 目录确认选中的工作流、且当前身份就绪后，首个列表查询就带其 `workflowId`，默认“待审批 / 审批人是我”。没有有效工作流不发全局查询。
- 角色、管理员查询、分页、刷新和重置均保留当前工作流。切换工作流从第一页开始，关闭旧详情，不沿用旧响应或游标。
- 新分享链接包含工作流 ID。对只有审批 ID 的旧链接，用现有有权限的详情读取定位到可访问的所属工作流；定位前不显示审批内容、不开放操作。不用链接覆盖用户中途选择的工作流。
- 来源校验失败与业务无权访问不是同一种错误。保留服务端拒绝，不从身份展示结果推断审批权限，也不改浏览器请求头。
