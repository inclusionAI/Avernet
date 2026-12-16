# 服务 Bot 目录文件计数：前后端接口

## 请求

`GET /api/service-bot/publish/ops/file-count`

沿用现有登录认证。平台超级管理员和具有目标 Bot ADMIN 权限的用户可调用。接口只读，不修改文件、ignore 规则或发布状态。

| Query 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| bot_id | string | 是 | 服务 Bot ID |
| entity_id | string | 是 | Bot 所属 entity；不是授权凭据 |
| stage | string | 是 | `draft`、`verify`、`online` |
| path | string | 是 | 1–4096 字符，目标目录；不支持 version 参数 |
| timeout_seconds | number | 否 | 默认 2.0；有限正数，最大 120 秒；扫描预算 |

示例：

```http
GET /api/service-bot/publish/ops/file-count?bot_id=20260918_51d4ual4&entity_id=ENTITY_ID&stage=draft&path=workspace%2Ftest_ignore
```

OpenClaw 中 `workspace/test_ignore` 相对当前引擎根目录；也可传允许根内的绝对路径，例如 `/home/admin/.openclaw/workspace/test_ignore`。`.` 查询根目录。允许根为当前引擎根目录和同级 `openclawExt`，因此 `workspace/clawmind` 指向 `/home/admin/openclawExt/clawmind` 时可以统计。不同引擎物理路径可能不同，不能把上述绝对路径当作所有引擎的固定地址。直接传入越界路径或 `..` 仍报错。

## 成功结果

```json
{
  "success": true,
  "message": "OK",
  "error_code": 200,
  "data": {
    "success": true,
    "scope": "current_instances",
    "stage": "draft",
    "path": "workspace/test_ignore",
    "request_id": "generated-request-id",
    "results": [
      {
        "provider": "arca",
        "binding_id": 44,
        "instance_id": "instance-id",
        "path": "workspace/test_ignore",
        "status": "success",
        "file_count": 12,
        "skills_local_file_count": 2,
        "timeout_seconds": 2.0,
        "complete": true,
        "timed_out": false,
        "elapsed_ms": 35
      }
    ]
  }
}
```

`request_id` 用于问题排查。`elapsed_ms` 为该实例查询耗时。绑定标识的实际类型沿用后端绑定模型，前端只作为标识展示，不做计算。

## 展示规则

- 递归统计普通文件，包含隐藏文件；压缩包算一个文件，不统计包内内容；硬链接按目录项计数。
- 跟随允许范围内的符号链接：文件链接计一个文件，目录链接递归扫描；多个入口指向同一目标时按各入口分别计数，不按 inode 全局去重。不计目录和特殊文件。
- 循环、断链和越界软链跳过、不报错、不参与计数；请求路径自身为这类异常软链时成功返回 `0`。因此成功数量是按跳过规则统计的结果，不保证包含全部链接目标。空目录也成功返回 `0`；普通不存在目录、无权限、超时等仍返回失败，不能与跳过混淆。
- 统计当前实际运行目录，不是发布物；命中 ignore 的实际文件仍计入。
- draft 查询 Bot 当前草稿运行实例；verify/online 查询当前阶段绑定。没有绑定或实例时明确失败，不回退其他阶段。
- 多实例逐个显示，不能把各副本相加当作 Bot 文件总数。扫描不是原子快照，过程中有文件变化时结果可能变化或失败。
- HTTP 200 不等于业务成功。检查外层 `success`，并逐项检查 `status`。

## 失败与部分成功

实例因网络、上游或文件系统错误失败时保留身份、路径和耗时，`file_count=null`；`status` 为 `failed` 或 `timeout`，另带稳定的 `error_code`。某个实例失败不会抹去其他实例的成功结果，外层 `success=false`。Engine 扫描预算到期则返回 `status=success`、`complete=false`、`timed_out=true` 及已累计的部分数量，不属于下面的失败示例。

以下示例表示 Backend 等待 Engine 响应超过网络调用预算（扫描预算加 2 秒），没有取得可信的扫描结果：

```json
{
  "provider": "baas",
  "binding_id": 44,
  "instance_id": "replica-b",
  "path": "workspace/test_ignore",
  "status": "timeout",
  "file_count": null,
  "skills_local_file_count": null,
  "timeout_seconds": 2.0,
  "elapsed_ms": 4000,
  "error_code": "timeout"
}
```

| error_code | 前端提示建议 |
| --- | --- |
| invalid_path / path_forbidden | 路径无效或不在允许访问范围内 |
| not_directory / path_not_found | 目标不是目录或目录不存在 |
| permission_denied | 运行实例没有目录读取权限 |
| directory_changed | 扫描期间目录发生变化，可重试 |
| timeout | 网络调用预算到期，结果未知，可手动重试 |
| scan_timeout | 上游明确返回超时失败，结果未知；不表示本协议的扫描预算到期 |
| busy | 查询繁忙，稍后重试 |
| unsupported | 当前引擎不支持文件计数 |
| engine_call_failed / invalid_engine_response / scan_failed | 查询失败，携带 request_id 联系排查 |

无权限、Bot 不匹配、阶段未绑定等前置失败可能没有 `results`。不要使用 `file_count || 0` 或把失败显示成零；只有 `status=success` 才展示数量，并用 `complete` 区分完整与部分结果。页面可保留成功实例、对失败实例显示“未知”，并提供用户主动重试入口。

本接口需要 Backend 与 Engine 同时具备新协议；旧 Engine 不会降级为全量文件列表查询。

当前共享计数器支持已定义规范物理根的 OpenClaw 和 Claude Code；尚未定义布局的引擎返回 `unsupported`。每个 Backend 请求最多同时查询 2 个实例，每实例连接/调用截止为 `timeout_seconds + 2` 秒；每个 Engine 进程最多 2 个扫描，默认扫描预算 2 秒、可配置最大 120 秒，满载立即返回 `busy`，不排队。worker回收可能增加少量耗时；多实例分批执行时整个请求可能超过单实例预算。前端请求超时和部署网关超时也需要覆盖实际等待时间，本次不会自动修改网关配置。


## Effective counts

Add `count_mode=effective` to the existing GET request to apply the latest saved
build-ignore configuration. Local Skills content and its aliases remain included
unless a saved user rule excludes their logical paths. Omitting the parameter keeps `raw` counting. Both modes include the scan budget
and completion metadata described below. The backend chooses the configuration for the
authorized Bot and its actual engine; clients cannot supply exclusion paths.

Every successful instance in both modes includes `skills_local_file_count`: the
number of local Skills entries included in `file_count`, not an additional total.
It uses the Engine layout stores and their aliases; an unrelated business
directory named `skills-local` is not automatically classified as local content.
Rules remove matching entries from both counts. For example, total 9/local 2
becomes total 6/local 2 after excluding three ordinary files. No file list or
individual filename is returned.

For effective results, both `data` and every instance result include:

```json
{
  "count_mode": "effective",
  "rule_source": "build_ignore",
  "ignore_revision": 3,
  "exclude_local_skills": false
}
```

The backend reads one immutable configuration snapshot for all instances. A new
query observes a new revision; changing rules does not alter a scan already in
progress. A missing configuration is an empty rule set at revision zero. A
configuration read error fails the operation rather than silently using no rules.

Rules are literal paths relative to the engine's primary root, even when querying
a subdirectory. A rule removes that path and its descendants, without matching
similarly named siblings. `stage=draft&path=.` is recommended for a preview of the
current draft's filtered source files. The same current configuration is applied
for verify/online queries; it is not a historical release snapshot. Direct
requests for additional allowed roots that lack this build namespace return
`unsupported` in effective mode; raw retains its previous access boundaries.

This count is a live filtered source count, **not the final artifact count**.
For `aicoding` and `claude_code`, effective counts exclude system build patterns
as well as literal user paths. The Backend sends the versioned build plan to
each instance. A successful instance must acknowledge `build_policy_revision`,
`default_excludes_applied=true` and a digest `effective_default_policy_revision`
of the actual rules (installed publisher defaults plus Bot-specific additions on
fast disk). A missing policy capability or invalid receipt never yields a raw
fallback. The build-ignore response optionally includes `default_excludes` for
read-only display; do not add these patterns to the user's `paths` or POST them.
The editor may request `include_runtime_defaults=true` on the internal build-ignore
GET. For a single Coding draft it asks the installed publisher for display rules
without scanning. Older or unavailable runtimes, ambiguous targets and timeouts
fall back to the Backend plan for display only. Normal reads and all writes still
work offline. Effective count failures do not use this display fallback.
Other engines do not simulate default exclusions. Additional source roots,
generated configuration and build-time copies are not simulated. Runtime installation publish-ignore rules
are a separate configuration and do not participate. Multiple instances remain
separate; never sum replica counts. Failed instances keep both `file_count=null` and `skills_local_file_count=null`.

Effective mode requires an Engine that supports the versioned filtered request.
An older Engine or a response missing the matching mode/revision fails clearly;
the backend never labels a raw count as effective or falls back to enumeration.


## Scan budgets and partial results

Both `raw` and `effective` accept `timeout_seconds`: default `2.0`, finite,
greater than zero and at most `120`. Each Engine instance receives this exact
budget. Backend transport waits at most the scan budget plus two seconds for
network transfer and worker termination/reaping. Multi-instance requests still
run with the existing bounded concurrency; this is not a whole-request deadline.

Every successful instance result includes `timeout_seconds`, `complete` and
`timed_out`. `complete` and `timed_out` are strict boolean opposites. A finished
scan returns `complete=true, timed_out=false`. When the scan budget is exhausted,
the Engine stops/reaps its worker and returns the accumulated total and local Skills subset from one committed checkpoint with
`complete=false, timed_out=true`. Such a partial result is successful and may be
zero; display it as a partial count, never as the final directory total. No worker
continues scanning after the response.

Transport errors, invalid paths, permissions and other failures still retain
both counts null; they cannot be relabeled as partial results. Backend validates
the exact budget, completion metadata and integer subset `0 <= skills_local_file_count <= file_count`. Engines lacking these fields are
incompatible and return `invalid_engine_response`, rather than claiming support
for the two-second default.
