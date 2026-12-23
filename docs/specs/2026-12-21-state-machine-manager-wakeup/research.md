# 本地复现记录 · StateMachine 终态通知

2026-12-21，`oss-camp2026` 基线 [e8e220099e](https://github.com/inclusionAI/Avernet/commit/e8e220099e956b37ac81c1565b16bbb711894f88)。[设计提案](spec.md) · [可执行复现](reproduce.py) · [AI 使用说明](ai-usage.md)

**结论**　开启 Send 队列后，正常发言的结果能到达主持人。人类发言超时和显式取消后，Chat 会话仍为 `running`，在各自的 60 秒观察期内没有新增主持人投递，也未产生相应的公开终态事件。失败发生在队列接管之前。

## 实验范围

- macOS arm64，Rust/Cargo 1.94.0，Python 3.12.15，SQLite。使用仓库本地配置、真实 BCS 进程、真实 HTTP 路由、协作存储、事件表与队列调度器。`group` 和 `system` 开启，主持人策略为 `enforce`，`max_running=1`。
- 用 [Singlebox 主持人脚本](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py) 的 `prepare_speak_run` 从测试座位生成首轮发言图。主从群包含主持人、5 名玩家 Bot 和 1 名 Human。每个场景使用独立群和 Chat 会话。
- 使用仓库的 [HTTP Provider 测试端](../../../apps/bcs/scripts/e2e-test/http_provider_judge_mock.py) 记录真实下行并按脚本回调。复用 [ResultQueueStory](../../../apps/bcs/scripts/e2e-test/result_queue_story.py) 的注册、认证和策略设置。没有调用外部模型，没有运行 OpenClaw 推理或浏览器副屏。实验验证通知是否产生并到达 Bot 接收端，未验证模型能否自行恢复。
- 仅在临时生成的 YAML 中将 HumanInput 超时从 900,000 ms 缩短到 5,000 ms，保留节点单次尝试和真实超时扫描。未改仓库配置或业务代码。计时由单调时钟完成。

## 复跑

在提交 `5c40602d0f` 的独立检出根目录执行。该版本包含复现脚本，BCS 与基线 `e8e220099e` 相同。需能在本地绑定回环端口。复现脚本使用 Python 标准库和仓库模块，运行时无需模型密钥。

```sh
cargo build --locked --manifest-path apps/bcs/Cargo.toml -p bcs
python3 -B docs/specs/2026-12-21-state-machine-manager-wakeup/reproduce.py
```

脚本启动独立临时实例，只使用子进程报告的回环地址。SQLite 只读查询用于核验，不写入测试状态。临时凭据、数据库和服务日志随退出清理。指定 `--binary` 可使用单独编译的 BCS，`--human-ms 900000` 可恢复默认等待时长。`--observe` 单位为秒，默认每个异常场景 60 秒。脚本断言的是修复前行为，修复后应改用正向验收测试。

## 本次观测

建群和另开会话分别触发一次 SessionStart。先确认两次都完成并排除开场投递，再提交 Run，以免初始请求占满主持人的唯一执行槽。每个场景都核对目标会话、终态、Run 数、内部超时记录、公开事件、主持人投递和 Provider 收到的 `chat.send`。

| 场景 | 到首次观测终态 | 内部超时事件 | 公开 Run 终态事件 | 新增主持人队列记录 | 主持人收到的请求 | 会话内 Run 数 |
| --- | ---: | ---: | --- | --- | ---: | ---: |
| 正常完成 | 0.670 s | 0 | `state_machine.run.completed` × 1 | Send 完成 × 1 | 2 | 1 |
| 人类节点超时 | 5.586 s | 1 | 无 | 0 | 0 | 1 |
| 显式取消 | 0.004 s | 0 | 无 | 0 | 0 | 1 |

正常与超时行从确认 `speak_2` 等待人类输入开始计时。取消行从第一名玩家收到派发后发起取消开始计时。异常行在首次观测终态后额外等待 60 秒，再读取累计结果。表中耗时仅描述本次样本，不是恢复延迟。

1. **正常对照**　回应 `speak_2` 并依次完成其余发言。Provider 收到 7 次请求，其中 5 次玩家发言、1 次主持人 `collect`、1 次发布后的主持人结果 Send。最后一条以 `state-machine-result:{run_id}` 入队并完成。可排除主持人未注册或测试队列未工作的解释。
2. **失败**　只完成 `speak_1`，让 `speak_2` 自然超时。`bcs_collaboration_events` 有一条 `state_machine.node.timeout`，`bcs_events` 的 Run 事件只有 created、started。Provider 只收到第一名玩家的请求。观察结束后补交迟到输入，HTTP 返回 409，Run 仍为 failed。
3. **取消**　预试中，Human 取消由 Bot 创建且包含 HumanInput 的 Run 返回 403，符合[现有授权检查](https://github.com/inclusionAI/Avernet/blob/e8e220099e956b37ac81c1565b16bbb711894f88/apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime.rs#L3864-L3890)。正式对照把人类座位设为已出局，主持人生成不含 HumanInput 的发言图。首名玩家收到派发后，以创建者 Bot 凭据请求取消。Run 进入 aborted，Provider 仍只有首名玩家的请求。

`bcs_message_deliveries` 按会话和目标 Bot 过滤，仅排除已记录的开场投递 ID。`bcs_events` 按 Run ID 检查。两条异常路径均未收到人工催促。旧基线不会自行创建后继 Run，且此处没有真实模型，不能将 Run 数单独作为唤醒证据。

## 编译与回归基线

本机对照 `Cargo.lock` 校验依赖后离线构建。下列命令省略本机缓存参数。Singlebox 的 BCS 依赖检查、构建和副屏资源打包均通过。

```sh
./singlebox/singlebox.sh check bcs
./singlebox/singlebox.sh setup bcs
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-collaboration-runtime -p bcs-message-flow
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-cli --test e2e custom_collaboration_test
python3 -B -m pytest -p no:cacheprovider -q singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests
npm --prefix apps/bcs/assets/panel run test:focused
```

| 检查 | 结果 |
| --- | --- |
| `bcs-collaboration-runtime` 和 `bcs-message-flow` | 1,022 通过，0 失败，0 忽略 |
| CLI `custom_collaboration_test` | 11 通过，另有 44 项被过滤 |
| 主持人技能 | 51 通过，另有 51 个子测试通过 |
| 副屏聚焦测试 | 游戏行为、组件生命周期、公开结果和笔记本四组通过 |

基线复现未使用 MySQL 或真实模型，也未运行全仓 CI。修复后的[真实模型 10 次故障注入](acceptance-0744b3ab45.md)与[回归和完整 Singlebox 联合覆盖率](regression.md)分别记录。
