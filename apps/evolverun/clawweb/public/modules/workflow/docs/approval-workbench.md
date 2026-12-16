# ClawWeb 审批工作台：使用与接口

> 状态：本文描述当前工作区的合同与实现，不代表已部署能力。前端、
> `createApprovalWorkbenchRouter` 和公共宿主
> `public/app/clawweb/server/public-bootstrap.ts` 均已接入；宿主使用受限的本地
> 登录身份解析器与动态管理员仓库，不信任浏览器自报管理员请求头。v161 迁移、
> 其他宿主接入、评审与端到端验收均需分别确认。

## 使用与两种角色

在任务护航侧栏选择「工作台」，不需要先选择某个工作流。初始选中「待审批」，
默认查询**登录本人**、角色为 `approver`（审批人）。「待审批」和「已办」两个 tab
都保留「审批人是我」「通知人是我」角色按钮、工作流 ID、工作流输入关键字和创建日期筛选，
并展示工作流 ID、审批人及通知人的姓名/工号。角色切换立即查询，保留已提交筛选条件，
清空旧游标、回到第一页并关闭详情侧栏；尚未提交的输入框内容不会替换已提交条件。

| 角色 | 待审批 | 已办 |
| --- | --- | --- |
| `approver` | 被查询审批人尚未处理的卡片；已结束运行或被新卡替代的待办排除。运行状态无法确认时可能显示「待确认」，不可据此审批。 | 被查询审批人本人曾同意或驳回的记录，不表示整个卡片或工作流已结束。 |
| `notifier` | 创建卡片时已保存的通知名单匹配，卡片整体仍待处理，且运行活跃、卡片最新。 | 名单匹配且卡片整体已同意或驳回，**不是**通知人本人进行了审批。 |

通知人角色按任务整体状态展示「任务待审批」「任务已通过」「任务已驳回」，已办筛选称为
「任务结果」；审批人角色展示个人状态与「处理结果」。同一会签卡可能在不同审批人的待办
与已办中同时出现。管理员全部人员查询仍以卡为单位分页，每张卡只返回一次；审批人视角
的状态列列出匹配筛选的审批人及个人状态，不把通知人伪装为审批人。

管理员也默认查看本人；点击「启用管理员」才进入跨人查询模式。工号留空查询所选角色的
全部人员，填写工号并提交则查询指定人员；「关闭管理员」返回本人。普通用户不能启用此
模式，权限始终由服务端验证。已办还可筛选全部、同意/通过或驳回。「重置」清空筛选但保留
当前角色、tab 和管理员模式。日期按浏览器本地时区自然日计算，结束日期包含当天。
列表支持上一页、下一页与每页条数，使用游标而非总页数或随机跳页。

「已办」支持「导出 Excel」：按当前角色、查看范围及已提交的筛选条件，从第一页开始导出匹配
的所有记录，不受当前页码、每页条数或未提交的输入影响。导出仅使用现有查询响应，不额外读取
详情或补全无权限的输入；仅通知人看不到的工作流输入在 Excel 中留空。导出为 `.xlsx` 文件，
包含工作流、审批内容、可见的输入快照、审批人、通知人、创建时间及对应角色的状态。过长单元格
会标记「已截断」；单次最多导出 1,000 条，结果过多或内容过大时需缩小筛选范围，不会下载部分结果。

## 输入快照与最小权限

列表中的「审批卡创建时采集的输入快照」来自 `approval_cards.params_json` 和
`input_json`：它们是**审批卡创建时采集的运行输入**，先脱敏再持久化；既不是原始启动
时刻的输入承诺，也不是关联运行当前值。查询不从最新 `flow_runs` 回填或刷新快照。
`inputSnapshotAt` 是采集时间的 Unix 秒元数据；UI 仅在存在有效元数据时转换显示时间。
输入 JSON 以 React 文本安全展示，不能执行其中的 HTML。

仅当前认证用户是该卡实际审批人，或经服务端验证为管理员时，才可返回及搜索脱敏输入。
这与查询的 `role`、`empId`、管理员 UI 开关以及 `canAct` 是独立的权限维度：

- 仅通知人仍可查看有权访问的卡片、人物和任务状态；`paramsJson`、`inputJson` 返回 `null`，
  `inputKeyword` **不得匹配隐藏输入**，也不能通过结果数量、分页或游标探测隐藏输入。
- 通知人同时也是实际审批人，或是已验证管理员时，切到通知人视角不会撤销其已有输入读取权限。
- 已办审批人可以有输入读取权限但 `canAct: false`；管理员可读取但不能代替他人审批。
- NULL 既可能表示权限不足，也可能表示源缺失、旧行无记录、无效或超预算输入。UI 统一显示
  「不可用或无查看权限」，不无条件断言「历史无快照」，不伪造 `{}` 或空字符串。
  实际 JSON 文本 `{}`、`[]`、`null` 则是有效内容，不等于 SQL NULL。

仅被通知不会自动获得审批或查看完整输入的权限。前端不能自行补全 Owner、审批人输入、
运行详情或其他接口的数据。工作流输入框最多 256 字符；UI 提交时去首尾空格，纯空格视为空条件。

## 按钮、详情与动作权限

列表只在 **`canAct === true`** 时显示「进行审批」，否则为「查看详情」；缺失值按只读处理，
不使用 `actionability`、个人待办状态、查询角色或 admin 模式推导授权。详情侧栏再读取详情接口
返回的 `canAct` 决定是否展示同意/驳回按钮，列表权限不代替详情或提交时校验。

`canAct` 描述**当前认证用户**，不是被查询工号的权限。用户必须是实际指定审批人且本人未处理、
卡片仍 pending、是同一运行和节点的最新卡片、运行状态活跃（`running`、`pending`、`waiting`、
`blocked`），才能处理。工作台事务提交重新检查这些事实，重复决定与改票返回冲突。
管理员跨人查询或通知身份不赋予代审批权限，旧审批路径语义不变。

每行「复制链接」使用服务端返回的 `approvalUrl`。未配置 `publicBaseUrl` 时，前端用当前
站点 origin 将相对路径转为绝对地址，不附带工作台筛选参数或访问凭证。
列表只覆盖 `card-web` 审批卡，不是全渠道审批总账；无匹配结果不能证明不存在其他投递方式、
无权查看或尚未接入的数据。

## 查询接口（路由工厂合同）

前端请求 `GET /api/approval/search`。宿主必须挂载工作台路由到 `/api/approval`，并提供
可信的认证用户及管理员身份解析器；浏览器工号、自报管理员请求头或角色筛选均不是凭据。

宿主可传入 `trustedOrigins`，为工作台读取和两个会话审批端点配置浏览器来源。每项必须是
精确序列化的 HTTP(S) origin（如 `https://approvals.example`），不允许通配符、路径（包括末尾
`/`）、查询、片段或凭据；无效配置在创建路由时拒绝。显式列表完全替代 `publicBaseUrl` 的
origin（空列表不信任任何来源）；省略列表则仅信任 `publicBaseUrl` 的 origin。审批链接仍用
`publicBaseUrl` 生成。默认保持严格同源策略：GET 列表和详情允许省略 `Origin`，但若提供则
必须在名单中；若提供 `Sec-Fetch-Site`，仅允许 `same-origin` 或 `none`。两个会话审批 POST
必须提供名单中的 `Origin`，且 `Sec-Fetch-Site` 若提供则必须是 `same-origin`。
来源检查失败返回 403，并在身份解析及 store 调用前终止。

### 宿主验证的最小跨域扩展

路由工厂选项可由 **host composition root** 注入可选的同步回调：

```ts
allowTrustedCrossOrigin?: (req: Request) => boolean
```

它仅控制工作台浏览器请求的来源例外，不解析或授予用户身份、管理员角色、查询或审批权限。
只有同时满足以下条件才调用回调并放行跨域请求：

1. 请求明确提供 `Origin`，且与既有 `trustedOrigins` 中的一项精确匹配；缺省名单仍只取
   `publicBaseUrl` 的 origin，显式空名单仍不信任任何来源。先检查名单，不为未信任来源调用回调。
2. `Sec-Fetch-Site` 严格为 `same-site` 或 `cross-site`。
3. 回调同步返回 **`=== true`**。省略、返回 false、其他真值或 Promise、抛出异常均拒绝。

宿主只能根据此前完成服务端验证的请求上下文确认例外，不能信任请求头自报身份、普通 cookie
会话的存在或 CORS 配置来实现该回调。路由把原始 Express `Request` 交给回调及身份解析器，
不删除或改写 `Origin`、`Sec-Fetch-Site`。未知 metadata、缺少 Origin 的跨域读取及所有缺少
Origin 的会话写入均不能借回调放行。原有 same-origin、读取 `none` 和无 metadata 的本地行为
不依赖回调；写入 `none` 仍拒绝。

GET `/search`、GET `/workbench/:id`、POST `/workbench/:id/resolve` 和
POST `/:id/resolve/session` 复用同一来源 policy。通过例外后仍须解析已验证的 principal/role；
缺身份 401、越权 403、失活运行/旧卡/重复表决等事务冲突 409 均保持。`resolveActive` 的事务内
锁定与实际审批人校验不变，管理员或通知人不因此获得代审批权限。

此选项仅影响显式接线的工作台路由工厂，不改变全局 approval read guard、legacy approval
路由或接收人字段；默认宿主无需迁移，也不默认开启跨域。opt-in POST `/search` 仍由宿主的
服务间认证合同保护，不使用此浏览器例外。宿主接线、认证上下文验证和部署验收须另行完成。
来源契约回归见
[真实 Express 请求测试](../server/routes/__tests__/approval-workbench-origin-policy.test.ts)，
并保留既有 [origin 名单回归](../server/routes/__tests__/approval-workbench-origins.test.ts)。

| 参数 | 说明 |
| --- | --- |
| `role` | `approver`（默认）或 `notifier`，决定按哪种名单匹配工号；响应顶层回显有效 `role`。不授予新权限。 |
| `inputKeyword` | 可选，最多 256 字符；仅匹配当前认证用户有权读取、脱敏后的卡片 `params_json` **或** `input_json` 文本，大小写不敏感的字面子串，其他条件取 AND。不解析 JSON 路径；`%`、`_`、反斜杠没有通配语法。API 保留首尾空格，空字符串不限制结果；UI 提交时另行 trim。隐藏或不可用输入不能匹配非空关键字。 |
| `empId` | 所选角色的目标工号；缺省且未传 `scope=all` 时使用认证用户。非管理员查询他人返回 403。 |
| `scope` | 显式 `all` 查询所选角色的全部人员；仅已验证管理员可用，不得同时传 `empId`。缺省仍为本人或指定工号。 |
| `workflowId`、`flowId` | 精确工作流 ID、运行 ID；UI 只提供工作流 ID。 |
| `personalStatus` | `pending`、`handled`、`approved`、`rejected`。审批人按个人决定；通知人按卡片整体状态，`handled` 只含整体同意或驳回。通知人 pending 必须是活跃运行的最新卡片。缺省不限制对应状态。 |
| `status` | 卡片整体 `pending`、`approved`、`rejected`，与审批人个人状态独立，可同时筛选。 |
| `createdFrom`、`createdTo` | 创建时间下限（含）、上限（不含），Unix 秒数字符串或带时区 ISO 8601；同时传时下限必须小于上限，不接受纯日期。 |
| `limit`、`cursor` | 默认 20，范围 1–100，表示单页最多条数而非保证条数；即使少于 `limit`，有 `nextCursor` 就须继续翻页。查询人、范围或筛选条件（含角色和输入关键字）变化后不得复用旧游标；仅关键字大小写变化可复用。 |
| `start`、`end` | 可选的 1 起匹配结果序号区间，含两端；必须同时传，`end <= 10000`，每次最多 100 条，不能与 `limit` 或 `cursor` 混用。 |

例如，使用现有登录会话查询本人审批待办（宿主完成挂载后）：

```http
GET /api/approval/search?role=approver&personalStatus=pending&limit=20
```

成功响应包含 `role`、`items`、`nextCursor` 和 `page`（`returned`、`hasMore`、`nextCursor`）。
每项保留 `cardId`、`flowId`、`nodeId`、`workflowId`、`workflowTitle`、`message`、`approverIds`、
卡片 `status`、`personalStatus`、`actionability`、ISO `createdAt` 和 `approvalUrl`，并提供：

| 字段 | 类型与语义 |
| --- | --- |
| `approverNames` | 审批人姓名数组；旧数据缺姓名时 `[]`。 |
| `notificationIds`、`notificationNames` | 创建时持久化的通知目标工号/姓名数组或 `null`。NULL 表示未知，不能用审批人、Owner 或当前通知配置代替；已知空 CSV 投影为 `[]`。这是目标名单，不是成功送达回执。 |
| `paramsJson`、`inputJson` | `string | null`；审批卡创建时采集并脱敏存储的运行输入，仅真实审批人或已验证管理员可读。仅通知人返回 NULL。 |
| `inputSnapshotAt` | `number | null`，采集时间 **Unix 秒**，不是毫秒或 ISO，也不等于运行开始时间。元数据本身不授予输入权限。 |
| `taskStatus` | 卡片整体状态，与 `status` 一致，不是个人决定。 |
| `canAct` | 当前认证用户的真实审批权限；即使以通知人角色或 admin 模式查询，也不改变判断规则。 |

姓名 CSV 保留首、中、尾空槽以按索引配对工号；例如 `Alex,,Chris` 投影为
`["Alex", "", "Chris"]`，不能将 Chris 错配给第二个工号。缺姓名时展示工号。
通知名单缺失、为 NULL 或为空时统一显示「—」，不报错，也不从审批人或 Owner 推断。
通知名单不影响审批权限或操作。

`personalStatus` 仍表示被查询审批人的个人状态；仅通知身份无个人审批状态，返回 NULL。
全部人员响应顶层 `scope: "all"`、`personalStatus: null`，每张卡一次；审批人视角
`matchedApprovers` 列匹配筛选的审批人工号及状态。通知人全部人员视角按任务状态过滤，
不能将终态任务显示为通知人个人已同意。

分页另有 **32 MiB 的 sanitized input 总预算**，仅累计本页返回且当前用户获准读取的
`paramsJson`、`inputJson` UTF-8 字节数；不是整个响应的固定字节上限，也不是整页 16 MiB 限制。
`limit` 只表示最多条数，可能未满就返回 `nextCursor`；调用方必须按游标继续，不能用
`items.length < limit` 判断结束。下一张匹配卡超预算时整卡留到下一页，游标停在最后一张已返回卡，
不截断 JSON、不丢卡。**每字段**仍为 16_777_215 字节，单卡双字段合计略低于 **32 MiB**；
生产扫描 batch 为 **2**，每批 raw 双字段输入最多约 **64 MiB**，另有 JS 字符串/JSON 处理开销。
扫描批次上限与本页保留预算是不同边界，不能将 100 条上限理解为无限累积大输入的许可。

`actionability` 的 `available`、`unknown`、`none` 只是兼容提示，可能描述被查询对象而非当前用户，
不能作为按钮权限。列表按创建时间、卡片 ID 倒序：存储层筛选候选，服务层进行规范化工号精确
匹配、权限裁剪、脱敏输入匹配及其他过滤，**之后**才应用游标页大小或序号范围。不能在原始或
隐藏输入上提前筛选，也不能先分页后丢弃不匹配项。无虚构总数或总页数。
`approvalUrl` 使用配置的 `publicBaseUrl`，缺省 `/approval/<cardId>`。

认证缺失 401、越权 403、参数或游标无效 400、查询服务失败 503；响应设置
`Cache-Control: no-store`。工号比较去首部零后精确核对，存储层的子串候选不代表授权。
数据库失败不能返回空列表，客户端不能把 503 当无数据。

## 详情与审批（路由工厂合同）

`GET /api/approval/workbench/:id` 允许实际审批人、持久化通知工号精确匹配的认证通知人或
管理员读取卡片详情，并返回 `canAct`。旧 `notification_ids = NULL` 不授予通知读取权限。
详情使用 store 显式 `findWorkbenchById` 投影，不回退到排除快照的旧 `findById`。
它返回姓名、通知名单、`paramsJson`、`inputJson`、`inputSnapshotAt`、`taskStatus`；输入仍只
对实际审批人或已验证管理员开放，仅通知人字段为 NULL。详情 `createdAt` 与
`inputSnapshotAt` 均保持 Unix 秒。缺少显式查询能力或查询失败返回 503，不能伪造空快照。

`POST /api/approval/:id/resolve/session` 的 JSON 体为 `action: "approve" | "reject"`，
可附字符串 `comment` 和对象 `detail`。既有 session 审批端点不扩大通知人权限。
工作台另保留 `POST /api/approval/workbench/:id/resolve`，`comment` 最多 UTF-8 10000 字节、
`detail` 序列化后最多 64000 字节；要求通过上述浏览器来源 policy，事务内先锁运行再锁卡片，重新验证活跃
运行、最新卡片、本人实际审批人且未处理。锁定读使用不含大输入字段的旧字段显式投影。

UI 与运行概览使用同一 session 解析端点，操作人来自认证上下文而非请求工号。
缺身份、非审批人、卡不存在或冲突分别 401、403、404、409；服务不可用或结果未确认 503，
应刷新确认，不能推断成功或失败。详情和动作响应同样禁止缓存；来源例外不改变认证与授权约束。

### 审计重试（v2）卡的额外限制

此处只适用于固定 DAG 灰度的 private `HUMAN_CONFIRM` / `card-web`，不改变普通卡的提交协议。
可表决人及策略来自已验证的固定节点定义；创建请求必须逐项匹配静态工号（保留前导零）和
`any` / `all` 策略，未配置策略时为 `any`。不能仅凭运行时解析的动态名单创建卡或授予权限。

会签中间票记表决人但不写节点输出意见。真正结束卡片的那一票决定最终表决人和意见；没有填写
意见时不会继承他人的意见。终结票、卡片更新和审计绑定同一事务提交。若最终节点结果 JSON
超过 65,535 UTF-8 字节或意见无法无损保存，提交返回 `400 invalid_audited_approval_output`，
不会保存该票，可精简后重新提交。已终结的历史 v2 卡若没有终结票证据，恢复不会猜测结果。

## 写入、幂等与脱敏存储

创建接口由内部认证保护，写入方上报执行器已解析的通知目标（例如
`executor.notificationRecipients`），而非当前 Owner 或工作流级默认通知人。新卡将解析后的
`notification_ids`、`notification_names` 按位置存为 nullable CSV，跟随卡片持久化；后续通知配置
变化不改变历史名单。旧写入方省略名单时，新卡仍保存 NULL；**不回退到审批人**。
显式 JSON null、新通知名字无工号、非字符串名单或显式空 card-web 接收人均拒绝。
兼容旧引擎对其他可选展示字段发送 null 并按缺省处理，不扩大到通知名单。

同一 `(flow_id, node_id)` 存在 pending 卡时，幂等请求先比对通知名单：

- 两次已知名单必须包含精确一致的 **ID/姓名配对及重复次数**，或两次均未知（已存 ID、姓名均为 NULL，且请求省略名单），才能复用原 ID；名单、快照和采集时间均不覆盖。
- 允许将 ID 与姓名**成对一起重排**；不按 ID 集合去重，也不归并工号前导零。`00123` 与 `123` 在重试持久一致性比较中不同，权限核对的工号 normalize 规则则不受影响。
- 改名、错配、仅 ID 重排、重复次数改变、已知 ID 的历史姓名 NULL/数量不齐，或 known↔unknown 变化（补报或省略）均返回
  **409 `NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED`**。必须先显式协调，不能静默覆盖旧卡或复用旧卡向不同配对投递。

pending 创建在同一事务内串行执行；MySQL 兼容写入方在查找 pending 前锁定所属 `flow_runs` 行，
可避免并发重复插入。

只有真正创建新卡时，repository 才按 `flow_id` **读取一次** `flow_runs.params_json`、
`input_json`，脱敏后写入 `approval_cards` 的两个独立字段和 `input_snapshot_at`。幂等复用不重新
读取源、不刷新快照。源记录不存在可保存 NULL；查询失败必须中止写入，不能冒充源缺失。
输入不从创建请求接受任意替代值。快照采集语义不保证与最初启动时刻相同。

纯脱敏 helper 对**每个字段**在解析前与脱敏序列化后均检查 UTF-8 **16_777_215 字节**预算，
最大深度 **64**、遍历节点预算 **16_384**。递归移除任意层级的 `_clawmind_state` 运行时信封及
其整个子树，绝不展开其中内容；递归剔除凭据内容，凭据字段值替换为 `[REDACTED]`，字段名匹配
忽略大小写和标点。无效 JSON、缺失、非有限数字、超字节/深度/节点预算按字段返回 NULL，
不截断 JSON、不返回不完整内容。保留有效 JSON 标量、对象和数组。按字段名脱敏不是自由文本秘密
扫描保证，不应往业务文本中写入凭据。读取与检索仍按同一权限与脱敏边界处理，不匹配已移除秘密。

历史行的快照与通知列保留 NULL，迁移与读取均不从最新运行、审批人或 Owner 回填。
列表仍 `LEFT JOIN flow_runs` 读取**状态**并判断相同运行/节点最新卡，详情独立读取运行状态与
最新卡 ID；这不等于使用实时运行输入。已办历史即使运行记录已删除仍可读已存且有权访问的快照；
通知人待办则必须确认活跃且最新。读写失败均应上报，不能伪造成功。

## v161 迁移与交付边界

本功能未发布的迁移唯一使用 **v161**。已发布 v153–v160 的历史版本与描述保持原样，
尤其历史 callback-compensation v160 的描述
`Add workflow terminal callback compensation metadata and leases` 不得改写或借用。
该历史版本虽未在当前 registry 注册，仍可能真实存在于安装 ledger；若本功能也用 v160，
MAX(version) 游标会跳过新增列。因此使用更高的 v161，而不是让用户删除历史 ledger 或仅提示风险。

当前 canonical 旧 baseline 的非本功能迁移最高为 v152，仍由原有 assembly 组装；runner 按已注册
版本排序并执行大于 ledger 游标的迁移，允许 **v152 → v161** 的编号间隙，无须虚构 v153–v160
ledger 行。authoritative GitHub `dev=8a2b43f573` 的当前注册包含 v153 workflowAI、v154 botDiagnosis、
v157 lineage、v158 distributed-lock 和 v159 approval-consumption；正式 dev 经
`db/migrations-registry.ts` 组装，本功能在此追加注册并保留既有 assembly/guard。该 registry 从
**v159 → v161** 同样合法，不生成虚假的 v160 行；实际已装历史 callback v160 的数据库则从
**v160 → v161** 执行快照迁移，保留原 v160 的版本、描述及数据。

两根已执行 shared 全量测试与 typecheck。真实 SQLite 回归分别覆盖旧 canonical 的 152→161、
clean-dev 的 159→161，以及已装历史 callback160→新161（含重复执行）。后者断言历史审批行、
callback 表/数据/索引与原 ledger160 不变、新快照/通知列存在且历史值为 NULL、ledger161 仅新增一次。
旧 canonical 与 clean-dev 结果是不同基线的证据，均不代表已执行线上 MySQL/ZDAS 迁移、宿主集成或部署。

可交付 DDL：

- [MySQL v161 缺失列脚本](../../../shared/scripts/sql/migrate_v161_approval_inputs_mysql.sql)
- [SQLite v161 缺失列脚本](../../../shared/scripts/sql/migrate_v161_approval_inputs_sqlite.sql)

MySQL 两个输入列为 nullable **MEDIUMTEXT**，`input_snapshot_at` 为 nullable **BIGINT**（Unix 秒），
通知两列为 nullable **TEXT**；SQLite 对应 TEXT、INTEGER、TEXT。脚本包含旧 `comment TEXT`
列兼容语句，已存在时必须跳过。应用每字段字节预算与 MEDIUMTEXT 上限对齐，不依赖数据库截断。

脚本是缺失列语句清单，**不能无检查整份重复执行**：先核物理 schema，只执行缺失列（SQLite 用
`PRAGMA table_info(approval_cards)`）；已有列不得再次 ADD。迁移 ledger 由应用 migration runner
校验/写入，禁止手工伪造已执行版本。上线前核对实际物理列类型与可空性，尤其早期已有输入 TEXT
列不能仅因列名存在就视为满足 MEDIUMTEXT 合同；单独评审类型差异，不能靠 ledger 掩盖。
本变更未执行线上迁移、部署或历史数据修复；上线还需数据库核对、宿主集成与端到端验收。

## 内部接口与后续 Skill 委托限制

GET 列表与详情默认同源读取，仅可按上述宿主验证合同显式扩展；认证与 `Cache-Control: no-store`
保持。路由工厂仅在宿主显式
`allowPost: true` 时提供同语义 `POST /search`（JSON 参数），`allowGet` 可关闭 GET；
具体签名/委托认证由宿主负责，路由工厂不实现服务间身份委托。

后续 Skill/Bot 代用户查询仍须验证服务间认证、用户及管理员角色的可信委托、权限边界和实际
挂载部署，再提供调用方式与端到端证据。当前不能宣称 Skill 已可安全调用，不允许任意 `empId`
或自报管理员绕过本人范围，也不承诺 Skill 代审批。运行卡片及独立审批页的旧详情读取不返回
输入快照；仅已验证的该卡审批人或通知人可见[通知名单](approval-handler-visibility.md)。动作与轮询契约不变。

参考实现：`server/routes/approval-workbench.ts`、`server/services/approval-workbench.ts`、
`server/repositories/approval-workbench-store.ts`、`server/repositories/approval-card-repository.ts`、
`web/components/workflow-workspace/ApprovalWorkbench.tsx`；内部写入兼容性见
[internal-version-contract.md](internal-version-contract.md)，身份与旧审批流程见
[dingtalk-approval-auth.md](dingtalk-approval-auth.md)。此功能仍待评审和端到端验收，不作为已部署能力声明。

管理员人工清理无流程卡、补入漏记待办，见[待办管理](approval-todo-admin.md)。它独立于用户审批、Bot 轮询和消费确认。
