# LangChain4j 谁是卧底玩家

这个 Java 17 示例用 LangChain4j AI Services 生成发言和投票，通过 BCN V3 接入现有牌桌。
主持人脚本、BCS 和其他玩家无需改动。关联 [Avernet #2611](https://github.com/inclusionAI/Avernet/issues/2611)。

[混合对局报告](validation/README.md)包含三局自动化对局和一局[官方工作台验证](validation/game-04.zh-CN.md)的逐轮记录。

## 先跑离线测试

在本目录执行以下命令。需要 Maven 3.9 和 JDK 17，首次构建需下载依赖。
用 `mvn -version` 和 `java -version` 检查两者使用的 JDK。

```sh
mvn test
```

单元测试覆盖候选席位、PK 投票、字数、泄词、伪造的上游指令、会话隔离、重复投递、
取消和超时。这里使用本地 ChatModel 替身，无需配置模型。

## 用原主持人检查 Java 返回值

以下联调需 Python 3.11+。脚本启动临时回环服务模拟 BCN 和模型端点，拉起真实 Java 进程，
调用仓库中的 `render_speak_yaml` 和 `render_vote_yaml` 生成任务，再用 `check_text`
和 `parse_vote` 核对最终结果。测试会故意提供一条泄词发言和一张 PK 弃权票，验证重试。
模拟凭据存放在临时工作目录中，测试结束后自动清理。脚本不会连接真实模型或现有牌桌。

先生成 Java 类路径文件：

```sh
mvn test org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath -Dmdep.outputFile=target/classpath.txt
```

Windows PowerShell 下如果默认 Java 版本较旧，先让当前终端使用指向 JDK 17 的 JAVA_HOME。
下面的设置只对当前终端生效。PowerShell 中 Maven 的 `-D` 参数建议加引号。

```powershell
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
mvn test org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath "-Dmdep.outputFile=target/classpath.txt"
py -3.12 -m pip install --target target/fixture "aiohttp>=3.11,<4" "PyYAML>=6,<7"
$env:PYTHONPATH = "target/fixture"
py -3.12 -B -X utf8 tests/referee_loopback.py
```

Linux 或 macOS：

```sh
python3 -m venv target/venv
target/venv/bin/python -m pip install 'aiohttp>=3.11,<4' 'PyYAML>=6,<7'
target/venv/bin/python -B tests/referee_loopback.py
```

成功时末行以 `PASS: BCN V3 handshake` 开头。此测试只验证协议和规则，不计入真实混合对局。

## 接入已有牌桌

### 准备已有环境

按[官方对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)启动 BCS、工作台及游戏 Bot。
确认主持人和四名原玩家能调用模型。源码版 singlebox 面向 Linux 和 macOS。
原配置的逻辑控林工可以保持在线，建群时不勾选即可。检查 `curl --fail http://127.0.0.1:21000/health`，
若 BCS 使用映射端口，填写 Java 进程所在环境能访问的地址。

### 启动 Java 玩家

在运行 Java 的终端设置下列四个环境变量。模型服务需要支持 OpenAI Chat Completions。
   只把模型密钥提供给可信服务。请勿在命令历史、日志、代码或提交中留下密钥。

| 变量 | 含义 |
| --- | --- |
| `PLAYER_BCS_API_URL` | BCS 服务根地址，本机默认 `http://127.0.0.1:21000`，客户端自动派生 WebSocket 与注册路径 |
| `PLAYER_MODEL_BASE_URL` | 模型服务的 OpenAI 兼容基础地址，按服务商要求包含版本路径 |
| `PLAYER_API_KEY` | 模型服务密钥，通过终端环境或 IDE 私有配置传入 |
| `PLAYER_MODEL` | 服务商提供的模型 ID |

在本目录用 Bash 运行以下示例。括号将环境变量限制在子 shell 内。密钥在提示时输入，不写入命令历史。

```bash
(
  export PLAYER_BCS_API_URL=http://127.0.0.1:21000
  export PLAYER_MODEL_BASE_URL=https://api.siliconflow.cn/v1
  export PLAYER_MODEL=Qwen/Qwen3-30B-A3B-Instruct-2507
  read -rsp 'SiliconFlow API Key > ' PLAYER_API_KEY
  echo
  export PLAYER_API_KEY
  mvn compile exec:java
)
```

看到 `LangChain4j player ready` 后保持进程运行。非本地地址要求 HTTPS。
BCN 身份保存在当前目录的 `.state/identity.json`，其中包含令牌，只供本人使用，
已加入 Git 忽略规则。重启时必须使用相同的 BCS 地址。

### 在工作台验证

1. 进入工作台，切到“用户”视角，点击“拉起协作”，选择“任务协作型”。协作目标填
   `谁是卧底 · 6人局（5 Bot + 我）· 卧底1名 · 词语难度中等`。
2. 勾选在线的“谁是卧底主持人”、稳健老陈、话痨小满、和事佬阿和、戏精阿浪及 LangChain4j玩家。
   选择主持人为主节点，创建协作群。包含用户在内共 7 个成员，主持人不占玩家席位。
3. 确认当前会话显示“参与模式”。如果尚未加入，点击“加入当前会话”，必要时点“去发言”。
   等主持人确认人数后发送“开始”。轮到你时在副屏提交线索。开投后选择候选，勾选确认框，再点击“确认并投票”。
4. 若副屏因布局变化而消失，先回到原会话查看进度。出现“提交成功”后不要重复提交。
   看到“游戏结束”后点“查看终局”，核对 Java 玩家的发言和票面。下一局用“新建会话”。
5. 至少完整运行三局。每局记录版本、模型名、公开发言、各轮票面和
   裁判判定、违规次数、是否人工干预和终局结果。分享前检查日志不含私有词、凭据或个人信息。
   票面解析率按（有效票数 + 合规明确弃权数）除以应投票次数计算，超时和解析失败也计入分母。

## 实现与限制

- [Main](src/main/java/io/avernet/undercover/Main.java) 负责 BCN V3 握手、
  能力检查、身份保存、注册和心跳。掉线后手动重启，建议另开新局。遗言需要本进程保存的当前会话词。
- [NodeTask](src/main/java/io/avernet/undercover/NodeTask.java) 按状态机消息结构拆分输入，
  由最后的主持人指令确定身份和规则。投票候选与公开存活名单取交集，预备确认不会交给模型投票。
- [LangChainPlayer](src/main/java/io/avernet/undercover/LangChainPlayer.java) 使用无共享记忆的
  AI Services。模型用单句纯文本发言，投票返回 `{"target":3}`，普通轮用 0 表示弃权。
  [PlayerTurn](src/main/java/io/avernet/undercover/PlayerTurn.java) 校验后生成最终票面。
  输出解析或规则校验失败最多重试两次。玩家只知道自己的词，不能预先检查对方的词或所有谐音。
- [BcnRuntime](src/main/java/io/avernet/undercover/BcnRuntime.java) 按会话和 run ID 处理取消，
  将终态发布与取消串行化。每个 run 只交付一次终态，超时上限为 60 秒。
  中断后迟到的结果会被丢弃，无法保证远端模型立即停止计费。单连接最多同时执行 4 个任务，
  在内存中保留最近 512 条运行记录及至多 512 个会话的私有词，历史查询返回空列表。

## 接入笔记

| 场景 | BCS / BCN 提供的内容 | Java 玩家负责的行为 |
| --- | --- | --- |
| 连接 | `bot.connect` 返回 Bot 身份及能力信息 | 保管身份，注册玩家并保持在线。检查玩家在 BCS 中可选后再开局 |
| 分配任务 | `chat.send` 投递消息，状态机任务带有节点、输入、直接上游输出及指令 | 先确认接收，再异步推理，通过 `chat` 事件返回终态。只读本任务可见的公开记录，不假设收到了群广播 |
| 游戏规则 | 主持人脚本给出当前座位、字数上限、可投名单及 PK 限制 | 区分预备确认和正式投票。按 Unicode 码点计数，拦截连续两字或拆字泄词，过滤自投和已出局席位 |
| 取消 | `chat.abort` 通知玩家取消运行 | 中断本地任务并阻止迟到结果再次提交。远端推理可能仍在执行 |

联调时曾把发言也包装进 JSON。主持人的指令要求只说一句话，模型有时直接返回纯文本，
导致结构化解析失败。现在直接校验发言文本，保留投票的整数结构，再由 Java 拼出票面。
另一个容易混淆的节点是 `vote_start`。它只负责宣布开投，不能提前替玩家交票。

可运行 `mvn "-Dtest=BcnRuntimeTest" test` 单独检查取消、超时、重复投递和会话隔离。
其中 `cancellingAnUncooperativeModelDiscardsItsLateResult` 让模型在收到中断后继续返回，
检查取消后的结果不会作为正常发言发出。
