# 离线验证记录

基于活动分支共同祖先 `e8e220099e`，独立玩家模块在 Windows amd64、Go 1.27.4 上运行。
使用 Eino v0.9.24、OpenAI 兼容适配器 v0.1.13、coder/websocket v1.8.17。
竞态测试使用 CGO_ENABLED=1 与 MinGW GCC 13.1.0。Sonic 在此 Go 版本回退到标准库 JSON。

| 检查 | 实际结果 |
| --- | --- |
| `gofmt -l .` | 无输出 |
| `go vet ./...`、`go build ./...`、`go mod verify` | 通过 |
| `go test -count=1 -cover ./...` | 全部通过。语句覆盖率见下表 |
| `go test -race -count=1 ./...` | 七个包通过，无竞态报告 |
| `go test -count=1 -tags referee -run TestReferee ./internal/agent` | 普通与 PK 的渲染、发言校验和票面解析通过。Python 3.14.3、PyYAML 6.0.3 |
| `go test -count=1 -run TestLocalPlayer ./cmd/player` | 本机模拟 BCN 和模型 HTTP，握手、注册、ACK、最终 PK 票面、停止通过 |

| 包 | 语句覆盖率 |
| --- | ---: |
| cmd/player | 41.2% |
| internal/agent | 88.4% |
| internal/config | 100.0% |
| internal/domain | 96.2% |
| internal/protocol | 85.4% |
| internal/runtime | 90.3% |
| internal/transport | 84.8% |

额外核对了上游 `40504888c9` 的原裁判。该版本的 recovery.py 依赖 fcntl，
原生 Windows Python 无法加载。临时目录使用该版本的原脚本和同一组 Go 断言，
将解释器切换为 Ubuntu 24.04 WSL 的 Python 3.12.3、PyYAML 6.0.3 后通过。

## 实机验收状态

初次检查时默认 BCS 健康端点不可用。随后使用 `8288a04f33` 的源码快照，
在 Ubuntu 24.04 WSL 中启动本机 Singlebox、legacy 前端和原六 Bot 配置。
使用 OpenClaw 2026.5.12、BCN 插件 1.0.26 和本地 mock 模型。
Linux amd64 上的 Go 1.27.4 构建、七个包的测试和原裁判契约测试通过。

BCS 健康检查返回 `ok`，`bcs-cli list` 显示原主持人和五名玩家。
Eino 完成 V3 握手和注册，停止后复用身份重连。仅在该隔离牌桌内将 Eino 可见性
调整为与原玩家相同的 `public`。从 Windows 访问工作台首页返回 HTTP 200，
通过工作台代理查询到七个 Bot 的 `dynamic_status.status` 均为 `active`。

尚未配置真实模型。带 live 标签的测试仅验证编译，未调用真实模型。
尚无独立开发者计时及三局公开对局记录，无法计算解析率或报告违规数量。
回环测试和合成局面不计入对局。

## 提交范围核对

以 `git merge-base upstream/oss-camp2026 HEAD` 为基准，33 个新增文件全部位于
`singlebox/agents/eino-undercover-player/`。26 个 Go 源文件最长 222 行。
工作区和提交范围的 `git diff --check` 均通过，仓库明文凭据扫描通过。
`git check-ignore` 确认排除了本地环境文件、身份文件、原始日志与临时产物。

预推送比较目标为 `upstream/oss-camp2026`。手动执行仓库默认 lint-only 钩子通过。
本机 Git Bash 的 `python3` 原先指向 Windows Store 占位程序，检查期间临时指向已安装的
Python 3.14.3。钩子没有为此独立 Go 模块运行 Go 检查，上表结果来自模块内单独执行的命令。
