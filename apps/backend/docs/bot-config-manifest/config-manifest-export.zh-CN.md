# 导出一个 Bot 的配置清单（Export）

> **状态：已实现（2026-12）。** 本文描述
> `POST /openapi/v1/bots/{bot_id}/config-manifest/export`。语法与语义以
> [manifest-schema.zh-CN.md](manifest-schema.zh-CN.md) 为准，本文只描述这一条
> 读取入口。

## 它解决什么

清单格式早就可以**存储**（`PUT …/config-manifest`）和**下发**（apply 引擎），
但很久没有**作者**入口：想给一个已经在跑、工作正常的 Bot 写一份清单，只能把
平台本来就存着的脚本、渲染屏、技能集重新手打一遍。唯一会把 Bot 配置读成清单
文档的序列化器只存在于复制接口内部，而复制接口的副作用是**创建一个新 Bot**。

导出补上的是这一半：**读一个 Bot 的配置，产出描述它的清单文档，到此为止。**

## 它不是复制

| | 复制 `POST /bots/copy` | 导出 `POST …/config-manifest/export` |
| --- | --- | --- |
| 读源配置 | 读 | 读（同一批行、同一个序列化器） |
| 产出 | 清单文档 | 清单文档 |
| 写 `ac_bot_copy` | 写 | **不写** |
| 建 dst Bot / Passport / apply | 是 | **不写任何** |
| `task_nav`（工作流权限克隆） | **总是写出** | **不写** |

导出是纯读操作：不创建 Bot、不写操作台账、不走 Passport、不触发 apply。

## 请求

```bash
curl -sS -X POST \
  'https://<host>/openapi/v1/bots/<bot_id>/config-manifest/export' \
  -H 'Content-Type: application/json' \
  -d '{"excludes": ["secrets/", "tmp/"]}'
```

- `excludes`（可选）：工作区相对路径，原样写进文档 `resources` 条目的
  `excludes`。空数组不写这个键。

## 响应

```json
{
  "data": {
    "bot_id": "20251201_ab12",
    "document": "schema_version: 1\nsources:\n  from_bot:\n...",
    "warnings": [
      "MCP servers are not exported; a bot created from this document will have none of them",
      "the workspace is a reference to source bot 20251201_ab12; bots created from this document depend on that bot existing, on the same engine and environment, with a device binding"
    ]
  }
}
```

`document` 是 YAML 字符串，可直接用于：

- `PUT /openapi/v1/bots/{bot_id}/config-manifest`（`document` 字段）
- `POST /openapi/v1/bots/with-manifest`
- agentswarm 提交里的 `agents[].config_manifest`

**返回前会过一遍创建用的 preflight**（`ManifestCreationSeam.preflight`）：凡是
本接口返回的文档，平台都接受。导出绝不能吐出一次写入会拒绝的东西。

## 文档里有什么

与复制产出的文档**同一形状**，由同一个序列化器产出
（`core/bot_copy/manifest_document.py`）：

| 内容 | 形态 |
| --- | --- |
| 启动脚本 | 内联 `script.body`，逐字节保留引号与尾随空白 |
| 渲染屏 | 内联 `bot_config.render_screen` 行（name/cdn_url）；无则整个键省略 |
| 技能集 | `skill_sets`，Skill 成员按 origin 序列化（center / repo / local） |
| 市场 CLI | Direct 写入 `manifest.capabilities.clis`，普通集成员写入 `manifest.capabilities.skill_sets[].clis` |
| 工作区 | `sources.from_bot`（`protocol: bot`）+ `resources: [{path: workspace/}]` |
| 工作流权限 | **不写**（见下） |

资源文件、identity 文件与 local 技能包的**字节**不在这份文档里：它们位于工作区
树中，通过 `protocol: bot` 的引用在 apply 时由 file-sync 搬运。

市场 CLI 来自源 Bot 的受管声明，包括停用普通集的成员。目标 Bot Apply
时会重新校验引擎和归属。完整 Default 排除可通过省略 `default` 表达，
Direct 声明可表达对同名 Default CLI 的排除。其他逐包 Default 排除无法
单独写入 Schema v1。容器遗留包和 Caller 身份覆盖在各自入口管理。

## 文档里刻意没有什么

这些内容**读到也没写进文档**，并在 `warnings` 里逐项点名：

| 类别 | 原因 |
| --- | --- |
| `mcp` | MCP 是 Passport 授权而非纯配置行，复制其授权需单独决策 |
| `engine_config` | 没有 materializer，声明它的文档会被拒绝 |
| `cli_tools` | 平台安装的 per-bot 行，不是工作区文件 |
| `bot_config.task_nav` | 它在 apply 时克隆源 Bot 的工作流权限；导出的文档要能被**非克隆**的 Bot 复用 |

`warnings` 从**读到的源状态**推导，而不是从文档文本推导——文档按构造就没有这些
段，永远不能作为"它们被省略了"的证据。

## 文档是引用，不是快照

`document` 里是 `sources.from_bot`，指向源 Bot。因此：

- 由这份文档创建的 Bot 依赖源 Bot **存在**、**同引擎**、**同环境**、有设备绑定。
- 源 Bot 被删除后，后续从这份文档创建的 Bot 会在 `FILE_SYNCED` 阶段失败。

这一点永远是 `warnings` 的最后一项——它是唯一让"这是引用而非快照"这件事被写出来的地方。

要一份**自包含**的文档，需要 git 或对象存储源，属于后续独立变更。

## 引擎与状态限制

与复制接口共用同一组判据：

- 引擎必须是 `openclaw`（`_COPYABLE_ENGINES` / `EXPORTABLE_ENGINES`）。
- `DEPLOYING` / `FAILED` / `UNKNOWN` 状态的 Bot 拒绝导出。
- 调用者必须是源 Bot 的 owner，或在其 `ac_bot_collaborator` 里有行（任意 role）。

| 状态码 | 含义 |
| --- | --- |
| `404` | 该标识下没有可见的 Bot |
| `403` | 既非 owner 也非协作者 |
| `409` | 引擎不支持，或生命周期状态无法导出 |
| `422` | 产出的文档未通过 preflight |