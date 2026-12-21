# 用 OpenAI Agents SDK 接替话痨小满

小满复用原身份和模型，通过 BCN V3 收发节点。原网关在接管期间暂停，退出时按原端口恢复。**换席影响使用这个小满身份的所有群。** 若其他桌也在用它，请等它们空闲，或用独立的六席环境试接。主持、其余四个 OpenClaw 玩家和人类输入席照常参与。依赖和日志保存在运行目录。

## 在已有六席上试接

先按[牌桌教程](../../../../docs/undercover-game-tutorial.zh-CN.md)建桌。确认你有权操作，原六席都在线，且没有人正在游戏。程序会检查在线身份，无法判断群是否空闲。需要 Linux、macOS 或 WSL，Bash、Python 3.10+、venv 和原桌的 bcs-cli。以下命令在仓库根目录执行。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
player="$profile/openai-agents-player"
export STANDALONE_OPENCLAW_ROOT=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
python3 -I -B -S "$player/evidence/check_exclusive.py" &&
  bash "$player/join_table.sh" --runtime "$STANDALONE_OPENCLAW_ROOT" --first-use
```

前一条检查只读取本机 21000 端口的 BCS，要求小满仅参加一个群且六席与主持都匹配。自定义目录请先导出建桌时的绝对路径。检查失败会阻止上面这组命令换席。检查不锁群，也无法判断有无人正在游戏。换席期间请勿把该身份加入别桌。直接运行启动脚本不会检查群的独占性。

1. 若要验证 30 分钟接入，从第一次读说明另行计时。如实选择首次、已读或重试、自动化。询问群 ID 时按回车列出匹配六席的群。多群同名时请对照工作台的群 ID，也可直接粘贴群 ID 或完整会话 ID。无法确认就按 Ctrl-C 退出。不要输入密钥。
2. 工具检查端口、主持与成员身份及 BCS 在线状态，创建独立虚拟环境，安装锁定的依赖，在原小满在线时自检模型。通过后才创建练习会话并换席。自检、小满和可能被唤醒的主持都会使用牌桌模型，可能产生费用。
3. 不要发「开始」。收到发言和投票回执后，程序换回原小满，查六席在线状态，再按原运行 ID 核对回执。真人试用请按提示回答是否获得过他人或 AI 帮助，自动化会跳过此问题。只需分享“可复制反馈”这一行和手动耗时。
4. 看到复查一致后，检查原六席都为 Running。工具计时从引导开始，包含下载、自检和恢复，取系统时间与单调时钟较大值，另验 BCS 时间。管道输入归为自动化。人工首次无帮助、有效票、两段均在 30 分钟内并经 BCS 确认恢复，才计入 `unassisted_first`。本地自报记录无法认证操作者身份。

```bash
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
mixed="$runtime/undercover-openai-agents"
./singlebox/singlebox.sh status bots --profile-dir "$profile"
python3 -B -S "$player/first_use.py" "$mixed"
```

命令沿用建桌环境并读取 `singlebox/.env.local`。自定义运行目录请先导出 `STANDALONE_OPENCLAW_ROOT` 绝对路径。CLI 默认查找 PATH 和 `./apps/bcs/target/debug/bcs-cli`，可追加 `--cli 绝对路径`。支持 OpenAI 兼容的 Responses、Chat Completions 和 Ollama。原配置若使用环境变量引用，须在本终端载入该变量。依赖缓存或本地 wheel 目录可通过 pip 的标准配置提供。

## 正式对局与恢复

在空闲原桌运行下列命令，与试接二选一。看到 `Xiaoman is online for games` 后，在工作台新建会话，加入真人席，按原桌流程开始。终端保持打开，可连续对局。结算后按 Ctrl-C，等待原席恢复。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
export STANDALONE_OPENCLAW_ROOT=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
python3 -I -B -S "$player/evidence/check_exclusive.py" &&
  bash "$player/join_table.sh" --runtime "$STANDALONE_OPENCLAW_ROOT" --play
```

- 端口在线仍提示 BCS 离线时，核实原六席登录和网关地址。试接的在线检查只连接本机回环地址或加密的 wss 地址。
- 下载失败先核实镜像与 `singlebox/.env.local`，模型失败检查服务地址、模型名和额度。原席未交接时不必重启。不要删除失败记录。
- 异常中断请先用上面的状态命令核对六席。仅在 SDK 已退出、确认原小满离线且其余五席正常时，保留建桌环境，在同一终端执行以下命令。若出现 `already_connected`，先排查重复进程。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
export STANDALONE_OPENCLAW_ROOT=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
mixed="$STANDALONE_OPENCLAW_ROOT/undercover-openai-agents"
test -f "$mixed/xiaoman-only/bots.json" &&
  ./singlebox/singlebox.sh start bots --profile-dir "$mixed/xiaoman-only"
./singlebox/singlebox.sh status bots --profile-dir "$profile"
```

## 三局原版桌与复核

[脱敏记录](evidence/stock-games.json)来自一次换席的三个连续会话。原版基线 `86252c1e`，OpenClaw 2026.6.1，使用原 BCN 插件、裁判与 BCS 服务端，无额外主持提示。六个 Bot 用 Spark-X2.6，本地转发器仅处理模型鉴权。真人席由程序对自己的 HumanInput 节点作答。每局发一次「开始」，没有人工解卡。正式局复用轮包。

| 会话尾号 | 耗时 | 节点 | 小满投票 | 发言违规 | BCS / 裁判 |
| --- | ---: | ---: | --- | ---: | --- |
| 27c7dbe7 | 376.7 秒 | 15 | 4 号 | 0/1 | completed / FINISHED |
| 6c0f9f5a | 402.8 秒 | 28 | 6 号、3 号 | 0/2 | completed / FINISHED |
| 44a08808 | 674.0 秒 | 60 | 1 号、PK 2 号、1 号、PK 4 号、3 号 | 0/3 | completed / FINISHED |

8 张票都有公开引文，全部计入有效目标。三局小满都是平民，首轮命中 1/3，卧底在合法候选中时命中 3/6。第三局首轮 1、2 号各两票，次轮 4、5 号各两票。小满是 6 号，两次均只参加复投，卧底 3 号均不在复投名单，第三轮才投中。次轮常规票的前两次草稿被拒，第三次按引文编号交付一次。样本不足以推断胜率。

79 份公开发言与投票在 BCS 和最终存档逐字一致。第三局主持自动重交过首轮六席发言，单次写入可追溯 73/79。终局附件当场与原裁判复算一致。记录版本号来自本次运行的 13 个文件摘要。归档不含私密词牌，离线无法重做泄词检查。本表是遗言修复后第二批连续三局。上一批三局有一次未开投、一次主持包装发言导致判罚、一次严格通过。

在仓库根目录运行。脚本调用原裁判的 `parse_vote` 解析票面，再用本地校验逻辑核对引文、复算票数、PK 和胜负，无需模型或 SDK。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
python3 -B -S "$player/evidence/verify_archive.py"
(cd "$player" && python3 -B -S -m unittest test_stock_replay test_check_result test_check_join test_first_use)
```

在自己的桌上，结算后从本机核对相同会话的 BCS 终态、公开附件和小满交付。若 CLI 不在 PATH，追加 `--cli ./apps/bcs/target/debug/bcs-cli`。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
read -r -p '完整会话 ID ' game
python3 "$player/evidence/check_result.py" --session "$game" --runtime "$runtime" \
  --player-log "$runtime/undercover-openai-agents/xiaoman.log"
```

## 断线后先查哪一步

在隔离的本机 BCS 上使用原版插件、OpenClaw 2026.6.1、实际 SDK 和可控的回环模型服务做故障注入。以下为单节点探针，时间从注入至 BCS 节点和运行都完成。发言和投票各占前四行的一半。模型接口自动重试以外的新任务均由测量程序发起。

| 注入位置 | 自动动作 | 原节点完成 | 新任务完成 | 完成耗时 |
| --- | --- | ---: | ---: | --- |
| 首个模型 POST 返回 503 | SDK 重试一次 | 10/10 | 无 | 444–590 ms |
| 首个模型 POST 被 TCP 重置 | SDK 重试一次 | 10/10 | 无 | 444–591 ms |
| 断开玩家的 BCN 连接 | 原进程重连 | 0/10 | 新会话 10/10 | 1.21–1.29 s |
| 只终止 SDK 子进程 | 存活的启动器恢复 OpenClaw | 0/10 | 新会话 10/10 | 3.99–5.15 s |
| 共用连接的两桌同时有任务，断线 4 次 | 同一进程重连 | 0/8 | 原会话各发新任务 8/8 | 两桌均完成 16.94–18.71 s |

- 见到上线提示后，先确认旧运行终态。测试把单节点超时缩短到 18 秒，限一次尝试。28 个中断节点均超时，无迟到产物。实际牌桌的时限由原主持决定。不要重复开局。等待主持按原流程处理失败阶段。子进程死亡时启动器以 1 退出，原席恢复后使用 OpenClaw。父进程一起退出时请按上面的异常恢复步骤检查。
- 同名群 A、B 使用不同身份。换席后给 A 的身份新增同名群 C，交替阻塞 A 或 C 的模型请求，另两桌先完成，再放行。换席前、中、后 25 个发言的会话、收件身份和预期原文全部匹配。A、C 一起切换和恢复。另让 B 与 D 共用身份并断开其唯一连接，两个任务同时中断，A 的 4 个对照任务均完成。需要独立可用性时请分配不同身份。
- 复现只用隔离测试桌。按 [练习定义](evidence/live-bcn.yaml) 分别保留单个发言或投票节点，去除跳转、设为最终输出。让本地兼容接口首次读完请求时返回 503 或重置连接，第二次返回合规回答。测试断线时挂起接口，等 SDK 记录 accepted 且 BCS 为 running，关闭本地转发器的这条连接或只向该启动器的 SDK 子进程发送 SIGKILL，再释放接口。核对新旧运行、模型配置、席位及其余五席进程。不要在共用桌上注入故障。
- 预试中，第二桌主持离线导致两次玩家节点完成、整条运行失败。主持上线后两次复测通过。抢在旧运行结束前向同一会话提交新任务也曾被拒绝。以上预试均单列。
- [脱敏记录](evidence/recovery.jsonl)使用 16 位摘要关联身份、会话及运行，时间为 UTC，耗时取单调时钟。离线执行 `(cd "$player" && python3 -B -S -m unittest test_recovery)` 检查 105 个节点的记录一致性。记录来自本机观察，未签名。这个命令不会启动服务或注入故障。

## 接入笔记

- [BCN](../../../../docs/bot-integration.zh-CN.md) 协商 V3，提供节点投递和运行 ID。[连接层](bcn.py)先校验 Bot 身份，确认任务后异步执行。按完整会话与运行 ID 处理 `chat.abort`，写入前仍可取消。已取消、超时和重连前的迟到结果无法再次提交。[回环测试](test_bcn_websocket.py)覆盖取消、延迟投票、写入拥塞和重复投递。
- Worker 没有群广播视野。小满只用本次投递的材料，`chat.inject` 只确认。原版主持用 `task.dispatch` 派遗言，这时 `bcs_group_id` 是完整会话 ID，需同时核对上下文会话与 `channel.thread_id` 的群 ID。
- 模型每次使用独立上下文，自己的词与座号按会话隔离。程序先检查发言长度、泄词和重复，裁判负责全局判定。PK 改稿太慢时沿用已通过的首稿。
- [投票](ballot.py)只从公开历史生成引文编号。模型选择原话，程序校验来源和合法候选，再交付「我投N号」。抽签、明确弃权、唯一合法 PK 票与引文票分别记账。确认包耗时也占用节点期限，唯一目标即使走到最后的保底路径仍属于强制票。
- 遇到 `artifact differs`，先按同一运行 ID 对比 BCS 原文和裁判存档。实测主持把 15 字发言包成含 `seat` 和 `text` 的对象传给 `speeches-set`，裁判存入 38 字并判超长。请保留判罚和原文差异。只有投票文字不同而计票相同时才可用 `--counted-votes` 复核，它不会放宽发言检查。
- 安装 SDK 后可在玩家目录用虚拟环境的 Python 执行 `-B -m unittest discover` 运行全部测试。
