# 本地运行

在 Avernet 仓库根目录执行（Python 需安装 PyYAML；Node >=22.19、OpenClaw 及 BCN 插件构建需提前准备；服务依赖/构建由 Singlebox setup 处理）：

```bash
python3 apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/scripts/bench.py run --mode local \
  --bench-dir apps/evolverun/bench-case/bcn-bench-case/local/task_00_connectivity
```

- `--check` 只验证 Case/Profile，不读取模型配置或启动服务。
- 模型默认读取 `~/.openclaw/openclaw.json`，可通过 `--model-config` 指定；只把模型字段复制到本次成员配置。
- 输出默认 `~/.cache/clawbench-bcn/runs/<run_id>/`，可用 `--output-dir` 调整父目录。
- Backend、BCS 由用户通过 Singlebox 提前准备、启动；Bench 只检查健康状态。缺失时退出并提示下方命令，端口不健康时要求排查，不会启动、停止或重启基础服务。
- 首次准备：`./singlebox/singlebox.sh setup baas backend bcs`；之后启动：`./singlebox/singlebox.sh start baas backend bcs`。不要使用无参数命令或 `all`，不会要求启动默认 Demo Agent。
- 本次评测成员按 Case/Profile 在运行目录下独立启动，结束后停止；不会停止用户启动的基础服务。
- 公共入口为 `bench.py run/finalize`；Online/Simulator 尚未实现，不会自动回退本地。旧启动入口已删除。

## 报告补全

独立评测宿主按 SKILL.md 和 `prompts/report.md` 阅读证据、生成报告，再执行：

```bash
python3 apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/scripts/bench.py finalize \
  --run-dir <运行目录> --report <报告文件>
```

`llm_judge` / `hybrid` 另传 `--assessment <JSON文件>`。不改变执行终态与代码分；超时仍不评分，但要出报告。

退出码：0 完成指定操作；1 被测执行未完成；2 环境/清理或参数错误；3 运行归档完成、等待独立评测报告。退出码 3 不代表整个评测已完成。

## 输出边界

`result.json`、`report.md`、`evaluation-request.json`、`evidence/` 用于评测交接；完成后增加 `analysis-report.md`。OpenClaw 配置、服务配置及私有日志可能含凭据，不属于可上传证据。

评分条件是正式终态、证据完整且已固定，不是某个本地进程必须停止。清理详情单独记录在 `cleanup` 中；Token 缺失与日志缺失分别披露。


## 四模式同题运行

默认命令继续运行主从。新增策略为 solo、manager-worker、peer-to-peer 和 a2a；Profile 默认取案例内 profiles，覆盖路径相对当前工作目录解析。

仓库根目录示例：

```bash
BENCH=apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/scripts/bench.py
CASE=apps/evolverun/bench-case/bcn-bench-case/local/task_03_quote_selection
python3 "$BENCH" run --mode local --strategy solo --bench-dir "$CASE" --profile-dir "$CASE/profiles-solo"
python3 "$BENCH" run --mode local --strategy manager-worker --bench-dir "$CASE"
python3 "$BENCH" run --mode local --strategy peer-to-peer --bench-dir "$CASE"
python3 "$BENCH" run --mode local --strategy a2a --bench-dir "$CASE"
```

Solo 直接启动一次隔离 OpenClaw 本地运行，使用 Profile 中的业务指令、材料和显式 Skill 名单。默认 BCN 插件、渠道及协作 Skill 关闭，单成员配置不会注册 BCN Bot。主从与对等群复用已启动的基础服务。对等群默认注入最低限度的运行说明，成员使用 bcs_route 互询，Bench 仅在本轮 Driver 的临时工作区放置 .bench-driver/bcs_lifecycle.py 和根会话 ID，并在临时 TOOLS.md 追加交卷说明。Driver 主动提交原始 JSON，Runner 继续通过 session get 判断完成。停止成员后，Runner 仅终止本轮创建的群，首次清理未确认时在释放阶段补偿。

task_04_peer_connectivity 检查两成员路由往返；task_00_connectivity 继续用于原主从链路检查。task_03_quote_selection 的四模式都能读取相同报价，业务评分检查最终 JSON，而非讨论过程中的数字。

按次保存 run.json 的策略、Profile 摘要、实际会话和成员证据。Solo 的标准输出在 `solo-agent-private.log`，标准错误在 `solo-stderr-private.log`，精确会话归档位于 evidence/<成员>。该私有日志可能含模型上下文，按本地私有运行材料管理。所有模式最终通过独立评测 Agent 阅读 evaluation-request.json，生成报告后执行 finalize；退出码 3 仍表示等待报告。

Node 请求如遇到本机证书链错误，应配置本机信任的 CA。例如支持系统证书的 Node 可在该次命令前设置 NODE_OPTIONS=--use-system-ca，保留证书验证。模型配置继续从本机读取，不将凭据写入案例。

### BCS Direct 一对一咨询

Local A2A 复用群策略的基础服务。Runner 将 Case 原题发送给入口成员，并以这次根 ChatRun 的最终答复收卷。每位成员都可使用 `bench_consult(peer, question)`。工具参数列出其他成员的别名、名称和能力摘要，取自 `profiles/bots.json`。Bench 不向 `AGENTS.md` 追加协作要求。

咨询使用调用者自己的 Bot 身份执行 `bcs-cli chat`。同一轮内按发送者和接收者复用直聊会话。回复只返回给调用者。工具同步等待答复，因此正在等待 B 的 A 不能被 B 反向同步调用。跨多名成员形成等待环时，新调用也会被拒绝。所有咨询共用 Case 的超时期限。

```bash
python3 "$BENCH" run --mode local --strategy a2a --bench-dir apps/evolverun/bench-case/bcn-bench-case/local/task_19_a2a_chain
```

三人案例要求 lead 联系 broker，broker 联系 issuer，校验值逐级返回。两人直聊可运行 `task_05_a2a_connectivity`。普通案例允许零次咨询。

`run.json` 的 `consultation_count` 统计咨询记录总数，`consultation_replies_received` 统计各调用者日志中已核验的回执数。可在 `evidence/session.json` 的 `consultations` 中逐条核对发送者、接收者、会话和回执。
