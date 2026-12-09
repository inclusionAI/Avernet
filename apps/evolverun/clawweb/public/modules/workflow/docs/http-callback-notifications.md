# HTTP 回调通知配置

工作流的「管理 → 工作流设置 → 回调」和管理员的「平台级 HTTP 回调」页面
复用同一配置面板。此面板通过配置管理 Service API 保存 `notifyOn`；工作流引擎
向接收方发送 HTTP 通知属于另一个回调 Plugin API。本文说明配置界面及配置管理
API 的行为，不改变引擎的事件触发或投递策略。

## 订阅工作流中止／取消

1. 点击「新增回调」，填写名称及接收地址；或点击已有配置的「编辑」。
2. 在「通知事件（notifyOn）」中点击「工作流中止／取消」。再次点击可取消选中。
3. 点击「创建回调」或「更新回调」。保存后面板重新读取配置，列表显示
   「工作流中止／取消」标签；重新进入编辑时仍保持已保存的选中状态。
4. 如需停用该事件的订阅，编辑配置、取消选中并保存。其他事件不受影响。

「工作流中止／取消」对应的事件值是 **`workflow_cancelled`（双 l）**，
与「工作流失败」的 `workflow_failed` 是两个独立订阅，不能互相替代。
仅订阅取消事件时，`notifyOn` 为：

```json
["workflow_cancelled"]
```

可订阅事件：

| 事件值 | 表单标签 |
| --- | --- |
| `workflow_started` | 工作流启动 |
| `node_started` | 节点开始 |
| `node_succeeded` | 节点成功 |
| `node_failed` | 节点失败 |
| `node_rejected` | 节点审批拒绝（API） |
| `node_skipped` | 节点跳过 |
| `workflow_succeeded` | 工作流成功 |
| `workflow_failed` | 工作流失败 |
| `workflow_cancelled` | 工作流中止／取消 |

## 工作流设置 Service API

`POST /api/workflows/:workflowId/callback-configs` 接受上表的 `notifyOn`
事件值，包括 `workflow_cancelled`，创建成功返回 HTTP 201。
`GET /api/workflows/:workflowId/callback-configs` 返回持久化后的订阅数组，
不会自动补充其他事件。

`PUT /api/workflows/:workflowId/callback-configs/:configId` 只修改请求中提供的字段，
`DELETE` 删除同一工作流下的指定配置；其他工作流的配置 ID 返回 HTTP 404。
创建和修改都拒绝空的 `notifyOn` 数组和未知事件（包括单 l 的 `workflow_canceled`），
且不会保存部分配置。新填的 `url` 必须是绝对 HTTP(S) 地址，不能包含用户名、密码或片段。
`timeoutMs` 和 `retryDelayMs` 分别至少为 1000 和 100，最大值为 2147483647；
`maxRetries` 必须在 0–10 之间。这三个字段只接受整数。

省略 `secret` 不修改存量签名密钥。旧界面的显示掩码不能成为新密钥：创建时拒绝掩码，
修改时将旧界面回传的掩码视为未修改。

TeamClaw 发起 `GET /api/workflows/:workflowId/callback-configs?projection=management`
时，`hasSecret` 表示是否已配置签名密钥，响应不含 `secret`。`url` 只显示 origin
（旧记录的无效或非 HTTP(S) 地址返回空字符串），不应作为可回写的完整地址。
带有 `X-Workflow-Management-CSRF: 1` 的 POST/PUT 返回同一脱敏结构，并包含实际的
`workflowId` 和 `configId`。该请求头在此仅选择响应结构，不替代宿主认证或编辑权限校验。
原 ClawWeb 客户端仍收到完整 URL 和掩码，不需要改变路由。

设置路由仅验证 URL 格式并保存配置，不解析 DNS 或尝试发送回调。部署端仍需在投递时
限制目标网络、拦截不允许的 DNS 解析结果并验证每次重定向；本 API 不提供出站防护。

平台级页面使用保留的 `workflowId=__platform__` 调用同一配置 API，因此同样接受
`workflow_cancelled`，不需要另一份事件白名单。

## 兼容性与默认值

- 新建表单仍仅默认选中 `workflow_started`、`workflow_succeeded`、
  `workflow_failed`；**不会默认订阅 `workflow_cancelled`**。
- 旧配置（包括订阅原有全部 7 种事件的配置）按已有 `notifyOn` 加载和保存，
  不自动补上取消事件，也不需要迁移。
- 已包含 `workflow_cancelled` 的配置会显示中文列表标签，编辑、保存、重新加载
  或重新打开面板均保留该订阅。
- 平台级和工作流级配置均支持此选项。至少需要选中一个事件才能保存。
- 不需要数据库迁移。实际投递仍需要引擎支持相同事件值；保存层的变化不会批量修改
  现有配置或已保存的订阅。

## 本地回归测试

先按应用的 [CI 与本地验证指南](../../../../scripts/ci/README.md) 安装依赖。
在 ClawWeb workspace 根目录按依赖顺序构建，再检查并运行定向测试，无需部署：

```sh
npm run build --workspace @avernet/clawweb-shared
npm run build --workspace @avernet/clawevolve
npm run build --workspace @avernet/workflow
npm run check --workspace @avernet/clawweb-shared
npm run check --workspace @avernet/workflow
npm run test --workspace @avernet/workflow -- server/routes/__tests__/http-callback-configs.test.ts
npm run test --workspace @avernet/workflow -- web/components/__tests__/HttpCallbackPanel.test.tsx
```

遵循标准构建后检查流程：包导出引用 `dist`，因此共享类型修改后应先重建共享包；
全新工作区还需构建 workflow 所依赖的 clawevolve 包，再构建和检查 workflow 包。

UI 测试挂载真实面板并使用真实 API 客户端，仅隔离 HTTP 边界；覆盖工作流级、平台级
新建，选中／取消选中，旧 7 事件兼容，以及已有取消订阅的回显与保存。

路由测试使用真实 loopback HTTP、Express 路由、权限仓储、回调仓储和 SQLite，
不模拟 fetch 或持久化。测试断言 POST 返回 201、数据库写入的 `notify_on`、GET
重载结果，并覆盖工作流级／平台级取消订阅、取消与失败的独立性、旧 7 事件配置的
创建／更新／重载，以及未知事件或空数组返回 400 且不写入配置。
