# 用 OpenAI Agents SDK 接替话痨小满

小满复用原身份和模型，通过 BCN V3 收发节点。原网关在接管期间暂停，退出时按原端口恢复。**请为本桌使用独立的小满身份。小满同时加入两个群，即使另一个空闲，也会拒绝换席。**主持、其余四个 OpenClaw 玩家和人类输入席照常参与。依赖和日志保存在运行目录。

## 在已有六席上试接

先按[牌桌教程](../../../../docs/undercover-game-tutorial.zh-CN.md)建桌。确认你有权操作，原六席都在线，且没有人正在游戏。程序会检查在线身份，无法判断群是否空闲。需要 Linux、macOS 或 WSL，Bash、Python 3.10+、venv 和原桌的 bcs-cli。以下命令在仓库根目录执行。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
player="$profile/openai-agents-player"
export STANDALONE_OPENCLAW_ROOT=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
bash "$player/join_table.sh" --runtime "$STANDALONE_OPENCLAW_ROOT" --first-use
```

四个启动选项都从小满的登录查询所属群，对照本机六席身份和主持角色。安装前、模型自检前、创建练习和交接前后均复核。可先用 `python3 -I -B -S "$player/evidence/check_exclusive.py"` 只读诊断。六份登录应使用同一个本机 ws 或加密 wss 地址。登录过期、查询失败、群或成员不符时，先核对原桌与运行目录。

1. 若要验证 30 分钟接入，从第一次读说明另行计时。如实选择首次、已读或重试、自动化。回车显示唯一匹配群，核对 ID 后输入 1。也可直接粘贴群 ID 或完整会话 ID，程序只取群 ID 新建练习。无法确认就按 Ctrl-C 退出。不要输入密钥。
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

## 换席保护和故障复测

- `--group` 创建练习，`--session` 只用指定练习会话。练习不会接同群其他会话的任务。`--play` 允许同一群连续开局。底层提交也检查独占，`--run` 可在换回后只读复核。
- SDK 从登录文件所指的 BCS 查群，握手前后、重连与每次 60 秒心跳复核。它按名单和会话限制接单，无法锁住服务端成员或判断对局是否已经开始。请勿在接管期间改变群成员。若中途出现共享，外桌请求被拒，复核发现变化后 SDK 退出，启动器尝试恢复原席。正在执行的本桌节点仍可能中断。
- [交接记录](evidence/handoff.jsonl)来自本机空库、原版 BCS、原插件和真实 SDK，模型按脚本回答。运行版本取下方冻结提交中的运行时文件（非测试 Python，去掉 verify_archive.py，加上 sh、yaml、txt），相对路径按字典序，逐个拼接路径、空字节、文件原文、空字节后求 SHA-256。运行 ID 取 SHA-256 前 16 位。记录可核对本次观察，无法证明真人体验或自然胜率。

| 场景 | 观察 |
| --- | --- |
| 首次、指定群、指定会话 | 空虚拟环境用本机轮包，首次自动计时 27.965 秒。三次均有两条回执，原六席恢复 |
| 小满已在两个同名群 | 四个换席选项、直接启动 SDK、连接自检和底层练习提交均拒绝，六个进程未变，模型调用为零。旧回执仍能读回 |
| 在线时加入另一主持的同名群 | 原桌先完成发言。外桌节点失败，无模型请求和产物。加群操作开始至启动器退出 64.566 秒，原身份、配置和其余五席进程不变 |
| 发言和投票各断线一次、各终止 SDK 一次 | 四个旧节点均失败，复读无迟到产物。另发四个新任务均完成，断线后 1.23–1.27 秒，终止后 10.73–10.81 秒 |
| 指定 4 号小满为卧底 | 原裁判生成四个小满节点，逐个取出运行，其余五席脚本配合 3 比 3。常规发言、投票、本人 PK 发言和唯一合法复投均原文入档，零违规，随后小满被淘汰。另一次遗言投递中两稿被拒，主持收到引用公开发言的保底句 |

## 冻结版连续三局

[三局记录](evidence/final-games.json)与上面受控测试都对应[冻结提交 d87c5b08](https://github.com/cai-56/Avernet/tree/d87c5b08513fdcdfddb71b736cb5a2628fa62d12/singlebox/agents/6bots_undercover_game_profile/openai-agents-player)。此后 14 个运行文件中仅改了验收工具 `evidence/check_result.py`，未重跑实局。原版基线 `86252c1e`、OpenClaw 2026.6.1，原 BCN 插件、BCS 和主持。六个 Bot 都用 Spark-X2.6，本地转发器只处理鉴权。人类输入席由程序回答自己的 HumanInput。一次 `--play` 换席后连续三个会话，每局发一次开始，未指定身份、发言顺序或平票，无额外主持提示或人工解卡。

| 会话尾号 | 秒 | 小满 | 节点 | 投票顺序 | 违规 / 发言 | 获胜方 |
| --- | ---: | --- | ---: | --- | ---: | --- |
| cfa459ba | 455.4 | 1 号平民 | 27 | 6号、PK 4号 | 0/1 | 平民 |
| 7a05142c | 259.0 | 4 号平民 | 15 | 5号 | 0/1 | 平民 |
| 70a8479f | 365.6 | 3 号卧底 | 15 | 4号 | 0/1 | 平民 |

57 个节点全部完成。每局 BCS 都为 `completed`，裁判都为 `FINISHED`，公开附件通过原裁判复算和二次读取。45 份公开交付与最终存档逐字一致，其中 45 份可追溯到单次写入。小满 4/4 票有效，4 票有公开引文，发言违规 0/3。平民首票命中 1/2，卧底可投时命中 2/3。全桌自然触发 1 次 PK。小满复投 1 次，本人加赛发言 0 次，随机当卧底 1 局。三局只说明这次运行的表现，不能估算胜率。暂无真人首次接入记录。

14 个运行文件的 SHA-256 为 `e1da0eaaf8195272485424a104219b1c1feacfe229aab1392d82484e3c53eeec`。交接用时 21.043 秒。实局中 22 次文件抽检与冻结版一致，424 次裁判规则采样一致。退出后小满原身份、模型及另五席进程均核对通过。

在仓库根目录用 Python 3.10+ 离线复核这批记录。脚本调用原裁判解析公开票面，重算票数、PK、胜负和 SDK 引文。归档不含私密词牌，不能离线重判泄词或证明远端事件的真实性。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
(cd "$player" && python3 -B -S - <<'PY'
import hashlib, json, runpy
from collections import Counter
from pathlib import Path
from evidence.verify_archive import REFEREE, replay
raw = Path('evidence/final-games.json').read_bytes()
assert hashlib.sha256(raw).hexdigest() == '723e49017bfc4e47d936e13a74fa292564033f8375ad6e974d680a567ebdb592'
parse = runpy.run_path(str(REFEREE))['parse_vote']
seen, totals = set(), Counter()
for i, table in enumerate(json.loads(raw)['tables'], 1):
    assert table['attempt'] == i and not table['format_hints']
    totals.update(replay(table, seen, parse))
assert totals['finished'] == 3
print(dict(totals))
PY
)
```

## 历史回归

[早期三局](evidence/stock-games.json)保留了两轮自然 PK、重交和引文重试案例，用于回归测试。这批使用 13 个运行文件，独立于本版统计。79 份公开交付逐字一致，主持重交过一组发言，单次写入可追溯 73 份。此前另一次三局试验出现过一局未开投和一局主持包装发言导致判罚。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
python3 -B -S "$player/evidence/verify_archive.py"
(cd "$player" && python3 -B -S -m unittest test_stock_replay test_check_result test_check_join test_first_use test_recovery)
```

结算后用下方命令核对 BCS 终态、公开附件和小满交付。若 CLI 不在 PATH，追加 `--cli ./apps/bcs/target/debug/bcs-cli`。可先用 `--rules` 代替 `--session` 和 `--player-log`，比对已安装的裁判脚本与参考文档。

裁判记录了 `processed_runs` 时，工具沿替换记录核对旧运行失败、同轮同阶段和最终交付。回执中的 `retries` 为重开次数。请保留完整日志。旧节点在派单前就失败时，工具只核对 BCS 运行图与公开输入。原版手动重开缺少替换依据、重复完成、裁判已记账但 BCS 运行失败等情况，无法确认唯一有效交付，工具会拒绝出具玩家回执。

```bash
player=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
read -r -p '完整会话 ID ' game
python3 "$player/evidence/check_result.py" --session "$game" --runtime "$runtime" \
  --player-log "$runtime/undercover-openai-agents/xiaoman.log"
```

## 早期故障对照与排查

以下为加入自动独占检查之前的记录，现版会拦截其中的共用身份场景。在隔离的本机 BCS 上使用原版插件、OpenClaw 2026.6.1、实际 SDK 和可控的回环模型服务做故障注入。以下为单节点探针，时间从注入至 BCS 节点和运行都完成。发言和投票各占前四行的一半。模型接口自动重试以外的新任务均由测量程序发起。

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
