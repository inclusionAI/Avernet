# #2611 验收记录

基线为 oss-camp2026 的 86252c1e9。牌桌是原版 OpenClaw 主持人、四个原版 OpenClaw 玩家、一个使用 OpenAI Agents SDK 的话痨小满，以及一个真人输入席位。主持人仍通过原版裁判脚本处理游戏规则。

[本版三局](#默认桌连续三局) · [三人 PK](#默认三局与三人-pk) · [无缓存试接](#无缓存自助试接) · [历次实验与失败记录](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md)

## 默认桌连续三局

[运行提交 `3798f8fd`](https://github.com/cai-56/Avernet/tree/3798f8fdb39f9b8060be78e7b983c1412df697f4)配套 [BCN 源码插件](https://github.com/cai-56/Avernet/tree/3798f8fdb39f9b8060be78e7b983c1412df697f4/apps/bcs/crates/plugins/openclaw-channel-bcn)。原主持、其他玩家及 BCS 服务端保持不变。使用默认规则、随机牌词与身份，六席使用 Spark-X2.6，本机转发器负责鉴权。真人席由程序代答，每局只在主持邀请后发一次「开始」，此后只答派给自己的节点。正式局复用依赖，另做[空缓存试接](#无缓存自助试接)。

**本版一次换席、连续三局，均双端结算。** 没有人工解卡，未从多批中挑选。投票修复后的前两批均在第三个会话未能开牌，后文保留[六个会话的结果](#主持身份核查)。各版的尝试明细见[试接与牌局清单](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/session-checks.json)。

58 个节点，46/46 条交接可追踪且原文一致。小满发言 4 次，违规 0 次。4 张有效票，弃权 0 次，无效票 0 张，4 票有公开引文。本批未触发 PK。

| 会话后缀 | 用时 | 完成节点 | 逐字一致 | 小满身份 | 按顺序投给 | 终局 |
| --- | ---: | ---: | ---: | --- | --- | --- |
| `2346772e` | 355.8 s | 15 | 12/12 | 4 号卧底 | 2 | 4 号，平民胜 |
| `942c8d41` | 474.8 s | 28 | 22/22 | 4 号平民 | 2、2 | 2 号，平民胜 |
| `e2a597bb` | 272.5 s | 15 | 12/12 | 3 号平民 | 6 | 6 号，平民胜 |

小满在首轮命中 2/2，所有轮次合计命中 3/3。本批有 1 次常规投票进入简短引文重试，抽签 0 次。命中只统计小满是平民且卧底在候选中的机会。引文可核对原话和作者，无法证明模型推断正确。

三局的初始消息都带有接收者字段，主持首次执行 `begin` 时均使用当局会话和自己的正式 ID。首局小满是卧底，首轮得五票出局。第二局 `942c8d41` 小满是 4 号平民，第二轮两份草稿都未通过检查。简短重试选出 2 号的 `E8`，主持按原票计入，终局确认 2 号是卧底。这一例验证了补交路径。三局不足以估计长期胜率。

### 主持身份核查

`259380ef` 仅修正投票和恢复复查，沿用 `6bab7e72` 的插件。连续测试两批，原席均已恢复，两批都在第三个会话停于开牌前。每个未开牌会话等待 230 秒，程序未观察到主持邀请，未发送「开始」。BCS 状态为 `running`，没有工作流，未收到 SDK 任务。

| 批次 | 会话后缀 | 完成节点 | 逐字一致 | 小满投票 | 观察结果 |
| --- | --- | ---: | ---: | --- | --- |
| 1 | `937fd8ea` | 54 | 42/42 | 3、3（PK）、3、5 | 卧底 6 号，四张引文票均未命中 |
| 1 | `9442385f` | 15 | 12/12 | 5 | 首轮投中 5 号 |
| 1 | `6eb1cc00` | 0 | 无 | 无 | 未开局，具体原因未确认 |
| 2 | `a01f280e` | 15 | 12/12 | 6 | 首轮投中 6 号 |
| 2 | `68f702a5` | 28 | 22/22 | 2、2 | 两轮均投中 2 号 |
| 2 | `d972f78b` | 0 | 无 | 无 | 主持错误地用系统发送者身份调用开局命令 |

`937fd8ea` 中 3、6 号各得两票，补充发言后复投 3 比 3，均保留到第二轮。小满是 2 号，常规票和复投都错投 3 号。四局小满发言 7 次，违规 0 次，8 票均有引文，可投中时命中 4/8。`68f702a5` 的真人席节点比牌词消息早启动 33 毫秒，节点完成前 2701 毫秒已出现牌词消息。两个未开局的会话没有产生对局摘要，后续发言采集也报错。

`d972f78b` 的初始消息列出了主持名字，缺少技能引用的 `GroupContext.recipient` 字段名。主持把发送者 `bcs-system-message` 传给了 `--referee-uuid`，原脚本拒绝开局。修复仅在系统向本机主持发送默认「谁是卧底」开局消息时，核对连接身份、群和会话，向 `BodyForAgent` 补充已核对的接收者和会话标识。用户消息、其他角色和不同群名不走这条路径。插件不执行主持命令，原裁判仍会检查身份。相同条件的纯 OpenClaw 桌也会收到提示。群名或系统消息格式变化可能导致提示不出现。

**核对方法**

- [本批逐轮记录](evidence/stock-votes.json)包含原始票面、公开发言、引文编号与逐席校验。三局的 BCS 会话均为 `completed`，裁判为 `FINISHED`。核对终局公布、结果附件和复查回执。[试接与牌局清单](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/session-checks.json)保留之前未完成的会话。在本目录运行 `python3 -B -S evidence/verify_archive.py`，核对会话、节点、逐席文本摘要、投票、淘汰和引文。离线检查限于已发布的数据。
- 历史会话 `d4a1448b` 第二轮有四个合法目标，小满两次交稿失败后弃权。新版在两次交稿失败后，若有时间请模型从可投席最近的公开引文里选一个编号。有可用发言和合法目标，但剩余时间不足或仍无法判断时，按会话、轮次和节点抽签。引文和抽签分开记录。测试覆盖旧引文、自引、迟到和模型故障，见 [选票测试](test_ballot.py) 与 [超时测试](test_bcn_websocket.py)。原存档的弃权仍按未命中计算。

## 首轮策略对照

本目录收录三个批次，每批均按原始次序保留三局。早期首轮策略版本 `789bef31` 的三局中，小满有三次可投中卧底，命中一次。这个批次用来复核首轮自引的过滤。旧版三人 PK 局用来复核并列与复投。本版三局没有 PK。不同批次牌词、身份和场面都可能不同，不能据此推断胜率。

[此前全部对照、未完成会话和单节点断线实测](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md)保留各批次的条件与失败详情。要离线复查这些补充记录，请使用该提交的完整目录。

## 默认三局与三人 PK

固定提交 [`9842616d`](https://github.com/cai-56/Avernet/tree/9842616df4926c7b56a95d7c323f9dd7b1e710d7)，原版主持、裁判和其余玩家使用同一套六席部署。一次 `join_table.sh --play` 连续开三个默认会话，模型为 Spark-X2.6。真人席由程序模拟，每桌只发一次开始，之后只答分配给它的节点。开始前固定三局，不指定词、席位、并列或赛果。三桌均双端结算，无救场，终局附件复读一致。恢复后核对原席身份、模型配置和其他五个进程。后续缓存修复在这组测试启动后提交。

| 会话后缀 | 小满 | 用时 | 完成节点 | 逐字一致 | 小满依次投给 | 终局 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| `e74df414` | 2 号 | 308.6 秒 | 15 | 12/12 | 4 | 首轮 4 号卧底出局 |
| `3da67042` | 3 号 | 297.6 秒 | 15 | 12/12 | 5 | 首轮 1 号卧底出局 |
| `0c6c6029` | 5 号 | 863.9 秒 | 55 | 43/43 | 1、4（PK）、2、2 | 第三轮 2 号卧底出局 |

**第三局第一轮**，1、4、5 号各得 2 票。三位并列者发言，六位存活者复投，仍各得 2 票，当轮无人出局。小满的 PK 发言为「握住硬边细修，指尖顿时利落起来」。复投引用 4 号常规轮 E4「一按下去那声，比啥都解压」及 PK 的 E8「脏了水洗一下，晾干又接着用」，交付「我投4号」。两句的归属、顺序和实际票向可复核。模型把它们判为矛盾，读者可自行判断理由是否充分。第二轮 1 号出局，第三轮 2 号出局。

[三局公开记录](evidence/stock-dec15.json)覆盖全部 12 个工作流、85 个完成节点。32 句发言和 35 张票与入账逐字一致。小满 6 次发言均无超字数或泄词记录，6 张票全部有效，0 弃权，0 格式错误。其中 5 票发生模型重试，3 票投中卧底。首桌观察脚本首次读取时缺少原裁判文件，补齐观察环境后从同一桌复查，未重开。每个节点只有一次 BCS 派发。

在仓库根目录运行 `python3 -B -S singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/verify_archive.py`。末段逐轮打印票数、投向、引文和淘汰。复算用公开原句重建两端摘要，调用原裁判解析 35 张票，逐轮重建当时可见的引文编号，用玩家的 [投票规则](ballot.py) 复判 6 次选择。没有附上词牌和身份凭据。泄词判定来自当时的原裁判，离线复核无法再执行这项检查，也无法认证原始日志来源。[先在观众席判断](README.md#先在观众席投一票)

## 无缓存自助试接

在已注册的隔离桌上使用 WSL 2、Python 3.10.12 和 OpenClaw 2026.6.1。使用空 HOME 和 XDG 缓存、新建虚拟环境，禁用 pip 缓存。通过镜像下载 39 个锁定版本的包。六席启动另计，搭桌、账号与工具链准备未计入接入时间。程序输入群 ID，此次不计真人独立验收。

| 玩家版本及回执 | 六席启动 | 命令总耗时 | 引导到首张回执 | 引导到恢复复查 | BCS 练习会话 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [`3798f8fd`](evidence/first-use-3798f8fd.json) | 22.5 s | 311.481 s | 308.192 s | 311.432 s | 10.173 s |

**如何复测。** 按公开教程在新的本地运行目录开空闲桌，保留六席正常运行所需的模型配置、身份与 CLI。确认还没有 `undercover-openai-agents` 目录，另开终端，用绝对路径指定原桌的运行目录。首次使用者可按接入说明交互操作。下方只适合自动化，管道输入一行群 ID。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
(
  set -eu
  runtime=$(cd "$runtime" && pwd)
  test ! -e "$runtime/undercover-openai-agents"
  export HOME="$(mktemp -d)"
  export XDG_CACHE_HOME="$HOME/.cache" XDG_CONFIG_HOME="$HOME/.config" npm_config_cache="$HOME/.npm"
  unset PIP_FIND_LINKS PIP_NO_INDEX PIP_EXTRA_INDEX_URL PIP_CACHE_DIR PYTHONPATH VIRTUAL_ENV
  export PIP_CONFIG_FILE=/dev/null PIP_NO_CACHE_DIR=1 PYTHONNOUSERSITE=1
  read -r -p '输入本桌群 ID ' group_id
  printf '%s\n' "$group_id" | bash "$example/join_table.sh" --runtime "$runtime" --first-use
  python3 -B -S "$example/first_use.py" "$runtime/undercover-openai-agents"
)
```

复现前检查 `singlebox/.env.local`。启动脚本会重新读取该文件，里面的离线包目录、缓存配置或相对路径可能覆盖终端设置。新终端需要能访问本桌模型与网络，不要提交本机配置。若切换 HOME 影响本机模型配置，先按[接入笔记](README.md#把小满接到自己的牌桌)配置好牌桌。
