# 使用 OpenAI Agents SDK 接入「话痨小满」

沿用小满原有的 Bot 身份和模型，把《谁是卧底》的一席换成 Python 玩家。原版主持、其他四个 OpenClaw 玩家和真人席照常参与。小满只读取当前节点里的材料，投票时从公开原话找出可疑描述，由程序核对作者和候选席，再把票面交给主持。

| 想做什么 | 从这里开始 |
| --- | --- |
| 在已有六席试接一次 | [独立练习会话](#首次在自己的桌上试接)，发言、投票、恢复后复查 |
| 正式玩一局 | [换入小满](#把小满接到自己的牌桌)，从工作台开局 |
| 没有本地牌桌 | [离线投一票](#先在观众席投一票)或[复算实战结果](#复核实测结果) |

## 把小满接到自己的牌桌

按[原版教程](../../../../docs/undercover-game-tutorial.zh-CN.md)启动 BCS、工作台和六个 Bot。使用你有权操作、当前没有对局的牌桌。主持人为 manager，五个玩家为 worker。请在 Linux、macOS 或 WSL 的仓库根目录使用 Bash 和 Python 3.10+，沿用建桌时的运行目录、模型环境和 BCS 地址。下列两种接入都会调用牌桌模型，请先确认用量和费用。

**首次试接可以沿用原桌插件。** 只换小满，其他五个进程保持在线。建议先做一次[自助试接](#首次在自己的桌上试接)。

复现本版三局时，用本次检出的源码插件启动六席（`BCN_PLUGIN_SOURCE=source`）。已启动的旧插件不会随小满换席更新。等桌上没有对局时，再按原版流程更新并重启。本版插件在默认群「谁是卧底」的开局消息中向主持标明本次投递的会话和接收者，避免误用发送方身份。在汇总发言和计票时提醒按座号提交原文字符串。原插件也能参赛，但实测中有一次把两轮发言存成了对象。[逐局对照](VALIDATION.zh-CN.md#默认桌连续三局)

```bash
bash singlebox/agents/6bots_undercover_game_profile/openai-agents-player/join_table.sh --play
```

原席在线时先自检模型的发言和 PK 投票。看到 `Xiaoman is online for games` 后，在工作台新建会话，加入真人席并按教程开始。终端可保持打开，结束时按 **Ctrl-C** 等待原席恢复。只有小满换进程。自定义目录加 `--runtime 绝对路径`，后续终端也要使用同一目录。若 `singlebox/.env.local` 引用外部环境变量，请先在当前终端设置。

[分步启动、依赖缓存和接口配置](ADVANCED.zh-CN.md) · [原主持工具调用遇阻时的可选配置](ADVANCED.zh-CN.md#可选主持实验的固定版本)

## 30 分钟接入计时

### 首次在自己的桌上试接

六席都已在线时，单独运行下列命令。试接用独立会话，只做发言和投票各一次，结束后自动换回原席。请勿同时使用 `--play`。

```bash
bash singlebox/agents/6bots_undercover_game_profile/openai-agents-player/join_table.sh --first-use
```

1. 依实际情况选择首次、已读或重试、自动化。不知道群 ID 时**直接回车**，按编号选本桌空闲群。也可以粘贴群 ID 或完整会话 ID。只使用冒号前的群 ID，另建练习会话。主持人也可能被唤醒并调用模型，请勿发送「开始」。请勿粘贴凭据。
2. 工具检查六个本地端口及群中六个 Bot 的身份和角色，安装依赖并自检模型，通过后才建立练习会话和交接小满。下载或模型检查失败时，原席保持在线，可修正问题后重试。两个练习节点完成后，工具恢复原小满，检查身份及六个端口，通过主持的 BCS 连接地址逐席核对原六个 Bot ID 和 `dynamic_status.status=active`，再按原运行 ID 复读 BCS 和 SDK 日志。复查不会重复投票。
3. 反馈是否接受他人或 AI 指导。查看本机 `first-use-*.json`，保留中断和重试。文件含运行 ID 和时间戳，分享前请检查。不要转发日志、会话文件或完整终端截图。

在已注册的六席上使用空用户目录和全新虚拟环境，联网下载 39 个包，自动试接到复查耗时 311.432 秒。[本次试接环境与复测步骤](VALIDATION.zh-CN.md#无缓存自助试接) · [查看回执](evidence/first-use-3798f8fd.json)。尚无首次使用的同学在自己桌上的独立计时。

计时从显示引导前到恢复后复查完成，包含输入、依赖安装、模型自检。本机同时记录单调时钟及系统时间，按较长的一段计时。另用 BCS 时间核对从创建练习会话到完成的间隔。两段都在 30 分钟内才算达时。首次搭桌、运行前阅读和最后填写反馈另计。管道输入必须提供群 ID，自动归为自动化。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
python3 -B -S "$example/first_use.py" "$runtime/undercover-openai-agents"
```

传单个文件可复核用时和分类。传目录复核同一台桌留存的全部尝试，按运行 ID 查重。`unfinished` 是未完成，`automated` 包括自动化失败，`abstentions` 另列完成但弃权的记录。`unassisted_first` 只计手动自报首次且无指导、两段达时、恢复复查通过并投出有效票的尝试。同一目录已有手动或身份未确认的尝试时，后续自报首次按重试保存。记录可被编辑或移走，离线统计无法核实操作者身份。[实测条件和失败记录](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md#自助试接与恢复)

新版记录中的 `six_active_restored` 表示 BCS 已确认原六席在线。状态复查使用主持本机登录文件中的回环地址或加密连接（`wss`），不会跟随重定向。若停在 `restore`，先在工作台检查原小满及同桌五席是否在线。旧版记录没有这个字段。

遇到 `incomplete_at`，先看该阶段的报错。`select_group` 时请检查群成员、角色及主持人登录。`timing` 表示时钟记录无法互相核对，请保留记录，检查系统时间后再试。换席以后报错，先[核实原席已恢复](#恢复原版小满)，再用[同一运行 ID 重查回执](ADVANCED.zh-CN.md#只读复查已结束练习)。

### 恢复原版小满

`--play` 退出和 `--first-use` 正常结束都会自动恢复。若运行中断或手动接管，请先确认 SDK 进程已经退出。在原桌仓库根目录运行以下命令。自定义运行目录需先把 `STANDALONE_OPENCLAW_ROOT` 设为对应绝对路径。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
export STANDALONE_OPENCLAW_ROOT=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
mixed="$STANDALONE_OPENCLAW_ROOT/undercover-openai-agents"
./singlebox/singlebox.sh status bots --profile-dir "$profile"
```

仅当原版小满确实离线时，在同一终端保留建桌时的模型配置和依赖缓存，单独启动这一席。六席已在线就跳过。

```bash
test -f "$mixed/xiaoman-only/bots.json" &&
  ./singlebox/singlebox.sh start bots --profile-dir "$mixed/xiaoman-only"
./singlebox/singlebox.sh status bots --profile-dir "$profile"
```

如遇 `already_connected`，请核对原小满和 SDK 进程，避免重复启动。`model_not_found` 时先检查模型 ID、服务地址及账号。[手动启动步骤](ADVANCED.zh-CN.md#启动)

## 复核实测结果

仓库内原裁判和 Python 3.10+ 标准库即可离线复算，无需 SDK、模型或凭据。在 Linux、macOS 或 WSL 的仓库根目录运行以下命令。Windows 原生 Python 可运行第一条复算，换席测试需要 POSIX 文件锁。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
python3 -B -S "$example/evidence/verify_archive.py"
(cd "$example" && python3 -B -S -m unittest test_stock_replay test_check_result test_check_join test_first_use test_spectator)
```

| 实测批次 | 逐字核对和裁判结果 |
| --- | --- |
| [默认三局 `3798f8fd`](VALIDATION.zh-CN.md#默认桌连续三局) | 一次换席连续三局均双端结算。58 个节点，46/46 条交接逐字一致。小满发言 4 次，违规 0 次。4 张有效票均有公开引文，无弃权、抽签或无效票。平民有机会投中卧底时，首轮命中 2/2，全部命中 3/3。本批没有 PK。 |
| [此前首轮策略 `789bef31`](VALIDATION.zh-CN.md#首轮策略对照) | 连续三局双端结算，58 个节点，46/46 条交接原文一致。小满 4 次发言无违规，4 张有效引文票，其中 3 次可投中卧底，命中 1 次。未触发 PK |
| [默认三局 `9842616d`](VALIDATION.zh-CN.md#默认三局与三人-pk) | 一次换席，3/3 双端结算，85 个节点，公开发言 32/32、选票 35/35 逐字一致。小满发言 6 次无违规，6 张引文票均有效。第三局小满参加 PK 发言和复投，常规及复投均为 2 比 2 比 2 |

[同场重放和盲题](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md#投票决策对照)分别报告。相同六桌两遍重放，能投中卧底的票从 3/14 到 8/14。`789bef31` 三桌再重放为 1/3 到 0/3。首轮旧题从 6/20 到 8/20，新常规首轮题从 46/48 到 43/48，挑战题从 3/20 到 1/20。小样本重复测量，尚不能推断胜率。

### 核验自己牌桌的终局

完整牌局结束后，在第二个终端输入这桌的会话 ID。若 `bcs-cli` 不在 PATH，请在命令末尾加 `--cli ./apps/bcs/target/debug/bcs-cli`。以下命令读取原裁判存档，向 BCS 核对本桌主持身份和会话状态，下载主持人发布的终局文件，并用原版裁判从存档重新生成公开结果逐项比较。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
read -r -p '完整牌局的会话 ID：' game_session
python3 "$example/evidence/check_result.py" --session "$game_session" --runtime "$runtime" \
  --player-log "$runtime/undercover-openai-agents/xiaoman.log"
```

`--player-log` 严格比对同一席的 SDK 日志、BCS 交付编号与原文、裁判存档和公开终局。仅复核结算可去掉此参数。`--counted-votes` 可额外判断改写后的票是否计给同一人，原文差异会保留。[排查未结算或卡住的节点](ADVANCED.zh-CN.md#核验自己牌桌的终局)

### 核对主持人实际收到和记下的原文

在主持机器上，使用上一节的会话 ID 和运行目录，按回合核对全部席位从主持收件到入账的变化。结果只显示席号、判定和统计。若 `all_observed_tallies_match` 为 `false`，需要核查票数、候选或淘汰记录。[解读各项判定](ADVANCED.zh-CN.md#核对主持人实际收到和记下的原文)

```bash
state="$runtime/profiles/undercover-referee/undercover-game/${game_session//:/_}.json"
python3 "$example/audit_referee.py" "$state"
```

## 先在观众席投一票

观众席按版本列出 9 桌默认牌局，全部来自已结算的实际对局。在 GitHub 文件页点右上角的 **Download raw file**，保存为 `spectator.html` 后双击打开。页面离线运行，首次体验无需安装依赖或配置模型。[打开观众席](spectator.html)

建议先玩默认桌 `0c6c6029`。读完发言选一席，锁票后才能看到原桌票型和小满引用的两句原话。下一步进入三人 PK，能回看常规发言。你的选择单独记分，后续轮次沿原桌推进。终局只统计有机会投中卧底的轮次。若小满是卧底，只展示其实际投向。每桌进度在本次打开期间保留。[默认三局与引用](evidence/stock-dec15.json) · [投票版本实桌](evidence/stock-votes.json) · [两批独立出题和未命中记录](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md#投票决策对照)

## 接入笔记

- [main.py](main.py) 恢复原 Bot 身份。[bcn.py](bcn.py) 处理 V3 投递，按会话和运行 ID 取消，终态开始写入后，在同一进程保留的最近 1024 条记录内，相同运行 ID 不再重发。已到期的节点不会启动模型。
- [player.py](player.py) 检查字数、牌词和部分格式。描述是否自然、是否间接泄密仍需人工判断。[ballot.py](ballot.py) 核对引文与投票目标。普通投票仅在缺少可用描述或合法目标时弃权。模型无法完成判断时，备用票单独记为抽签，不计引文票。PK 禁止弃权，只有本轮候选发言齐备时才允许唯一候选直投或超时抽签，日志分开记录。
- [接入协议、备用策略和测试](ADVANCED.zh-CN.md#接入笔记) · [原版 Bot 接入指南](../../../../docs/bot-integration.zh-CN.md)
