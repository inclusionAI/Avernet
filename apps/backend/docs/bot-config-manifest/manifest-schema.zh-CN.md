# Manifest Schema v1（草案）

> 状态：DRAFT（讨论稿）。设计论证见 `design.zh-CN.md`；每类配置的完整业务
> 案例见 `examples.zh-CN.md`；面向用户的操作说明见 `user-manual.zh-CN.md`。
> 本文只定义文档形状、校验规则与到各引擎的映射。
>
> **本文已与 `work-items.zh-CN.md` §2/§3 的已定决策对齐。**那些决策晚于
> `design.zh-CN.md`，凡两者不一致处**以本文为准**：收敛策略为**类目级覆盖**
> （§1）、替换变量改名为 `BOT_*`（§4）、`on_fetch_failure` 去掉 `skip`
> （§2）、源上新增 `mode`（§2.3）、identity 保留名单写入即拒（§3.5）、
> `script` 的首启顺序（§3.6）。设计文档本身未随之修订，其差异清单见
> `user-manual.zh-CN.md` 附录 D。
>
> **尚未开放的构造见 §7。**它们写得出来但还没有物化器，`PUT` 一律
> 拒绝——不会被静默忽略，也不会「先存着以后生效」。

## 1. 顶层结构

配置清单文档（经 `PUT /openapi/v1/bots/{bot_id}/config-manifest` 写入）：

```yaml
schema_version: 1

sources:                       # 命名源（可选，§2.3）：一处声明、多处引用
  content:
    protocol: git                # 源声明它的协议：git | oss，二者其一（§2.2）
    url: https://code.example-corp.com/team/content.git
    ref: v1.2.0
    auth: corp-git-content

manifest:                      # 声明式部分，所有引擎
  capabilities:
    skills: [ … ]              # §3.3；Direct Skills
    skill_sets: [ … ]          # §3.3.1；普通集与 Default
    mcp: [ … ]                 # §3.1；Direct MCP
  resources: [ … ]             # §3.2（含文件与目录两种条目形态）
  engine_config: { … }         # §3.4
  identity: [ … ]              # §3.5
  cli_tools: [ … ]             # §3.7，命令行工具（W9 已交付；始终平台托管）

script:                        # 命令式部分，能力门控（teclaw / desktop 拒绝）
  body: |                      # §3.6，即 #935 的 startup script
    #!/bin/bash
    …
```

三段均可缺省。有效的 v1 文档完整声明 Bot 支持的类目。Apply 按类目覆盖：

| 写法 | 含义 | apply 做什么 |
| --- | --- | --- |
| 支持的类别缺席 | 空集合（顶层 script 等价于 null） | 清空该类目的管理范围 |
| 类别存在且非空 | 「这个类别应当恰好是这些」 | 把该类别的**区域**覆盖成声明的样子，区域内其余条目被移除 |
| 类别存在但为空（`skills: []`） | 「这个集合是空的」——空集合**也是**声明 | **移除该区域内的全部条目** |
| `DELETE` 整份文档 | 没有任何类别被声明 | **什么都不删**：此前落成的实体原样留在 bot 上 |

仅写 `schema_version: 1` 也是有效文档，应用时清空适用类目。无文档记录时跳过类目物化。

`manifest.capabilities` 是 Skills、SkillSet/Default 与 MCP 的唯一执行类别。
旧平铺 `manifest.skills` / `manifest.skill_sets` / `manifest.mcp` 继续可读；
出现 `capabilities` 后禁止同时出现任何旧位置的键（即使为 `[]`）。
`capabilities: null`、子列表 `null` 均非法；`capabilities: {}` 等价于三个空列表。
GET 保留提交原文，文档摘要先绑定原文，编译时才在内存中归一。
能力内任一编译或解析失败阻止整组能力写入；写入开始后的错误可能部分提交，
不提供共享资产、集合关系与 Runtime 的统一事务。其他执行类别保持原边界。

**「区域」逐类别定义，不是全局的**——搞错这一点，一条本意是收敛 skill 列表
的规则就会删掉 bot 的工作目录：

| 类别 | 被覆盖的区域 |
| --- | --- |
| `skills` | 受管理的 Direct 安装和未被 Set 引用的 Bot 本地技能包 |
| `identity` | **identity 文件集合**，减去保留名单（§3.5） |
| `resources` | workspace 中的非保护根条目，设备路径上的普通目录递归清理 |
| `mcp` | 受管理的 Direct 安装和 Bot override，保留现有 Set、平台默认及 Skill 依赖供应规则 |
| `engine_config` | **被声明的顶层键**（逐键覆盖，§3.4） |
| `cli_tools` | 这个 bot **由平台安装**的工具集合（`ac_bot_cli_tool` 里的行；镜像自带命令不在内）。移除是按表算的，不看引擎的清单 |

**类别是 all-or-nothing 写入的**：被声明的类别里只要有任何一条无法物化，
该类别**完全不覆盖**（关于它的一切保持原样），逐条结果照常记进 apply
report；一个类别的失败**不牵连**别的类别。在覆盖语义下，一个不完整的集合
是**破坏性**的：声明 `{A, B}` 却只写入 `{A}` 就等于删掉了 B——一次瞬时的
取源失败不能删掉一个正在工作的实体。

**v1 不在实体上盖 `managed by manifest` 标记**：清单落成的实体与手工创建
的存储完全一样，下游（reconcile / compose / 界面 / 引擎）无从区分，也不
需要区分。「我当前的配置是什么、上次 apply 做了什么」由
`GET …/config-manifest` 与 `GET …/last-apply` 回答。

### 1.1 内容归属：文本进 git，制品进制品库

六个类别按内容本性分成两组，这条线决定了各自的来源形态：

| 类别 | 内容本性 | 典型来源 |
| --- | --- | --- |
| identity / skills / resources | **文本表达**（md、SKILL.md、csv/json…） | git（§2.2/§2.3）；也可 oss |
| engine_config / mcp | 文本，但**内联在 manifest 内**（键值 / 注册表引用） | 无 source——它们的「文本」就是配置清单文档自身 |
| cli_tools | **二进制制品** | oss + 强制 `digest`（§3.7）；git 源亦可，以 commit SHA 钉扎 |

`cli_tools` 是唯一的例外，且是原则性的：**git 管表达，制品库管产物**。
二进制进 git 是反模式（仓库膨胀、LFS 运维），而可执行物需要的是 digest
钉死的供应链通道。其余五类没有这个张力——它们本来就该被版本管理、被
评审，git 是它们的自然栖息地。

## 2. 条目通用字段

内容型条目（resources / skills / identity / cli_tools）的来源四选一，互斥：

| 字段 | 说明 |
| --- | --- |
| `from` + `subpath` | 引用一个**命名源**（§2.3）并取其中某个子路径。多类目共用同一仓库同一版本时的推荐写法 |
| `source` | 内联来源，**必须是源对象**：声明 `protocol: git`（带 `url` / `ref`）或 `protocol: oss`（带 `bucket` / `key` / `auth`，§2.2）。**裸 URL 字符串已不再是一种来源**，写了会被 `PUT` 拒绝并给出替代写法——清单不再把一个 URL 交给平台去 GET。支持变量替换（§4），`git` 的 `url` 与 `oss` 的 `bucket` / `key` 都替换 |
| `content` | 内联 UTF-8 文本（YAML block scalar）。**不推荐**：内容游离于版本控制之外，仅用于 per-bot 一次性小片段；常规内容一律走取源。内联条目无 fetch 环节，`auth` / `digest` / `on_fetch_failure` 对它非法 |
| （注册项引用） | 仅特定类别：MCP 的 `server_code`；v2 的 `center://` skill 引用 |

通用可选字段：

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `subpath` | 无 | **源交付物之内的路径**——一条规则，两种协议：`git` 交付一棵树，`subpath` 选树内的文件或目录（并与源自身的 `subpath` 拼接，源在前）；`oss` 交付一个对象，`subpath` 选**归档之内**的成员。缺省 = 交付物的根。**在 `oss` 上、且这一条不解包任何归档时，写 `subpath` 会被 `PUT` 拒绝**（`subpath_without_archive`）——没有归档就没有东西可选，它什么都不配置。git 上永远有意义 |
| `key` | 无 | **仅 `oss`**：这一条读取的对象名，与源自身的 `key` 拼接（源在前，源的那半是前缀）——和 `subpath` 在 git 上的拼接是同一条规则，也走同一条路径安全校验。一个源因此能服务多个条目。`key` 定位**哪个对象**，`subpath` 定位**对象解包后的哪个成员**：两件事，在一条 `oss` 条目上都成立 |
| `digest` | 无 | `sha256:…`。校验 fetch 内容，不匹配按 fetch 失败处理（钉扎可复现）。**仅适用于 `oss` 源**——git 源以 commit SHA 为天然 digest，写了报错；**这与源是内联写的还是 `from` 引用的无关**，协议决定规则 |
| `auth` | 无 | 租户级命名凭证的引用（§2.1）；仅对内联 `source` 有效（命名源的凭证声明在源上）。fetch 时注入为请求头 |
| `on_fetch_failure` | `keep_last` | **只有两个取值**：`keep_last`（用平台上一次为这一条成功物化的副本补全集合）/ `fail`（该类别不写）。**`skip` 已删除**——在类目覆盖语义下它会意味着「把这一条删掉」，与字面相反 |
| `apply_once` | —— | **v1 保留字，拒绝写入**；v2 语义见 design §3.2 |

### 2.0 字段命名规范

条目字段分两组，**一组必须横向一致，一组刻意各不相同**：

- **来源侧字段横向强一致**：`from` / `subpath` / `source` / `content` /
  `auth` / `digest` / `on_fetch_failure` 在所有类目里拼写、语义、默认值
  一字不差——它们是同一套取数机器，不一致即缺陷。
- **实体键字段按实体本性各归各名**，字段名本身承载契约信息：
  - `identity.type`（`SOUL.md`）——值域是白名单枚举，**选而非造**；
  - `skills.name` / `cli_tools.name`——**标识符**，不含位置信息，装到
    哪里由引擎决定；
  - `resources.path`——**工作区位置**，且只有 resources 有权指定位置。

  强行统一成一个词会抹掉这条线：skills 若叫 `path`，用户会以为自己在
  选安装路径——路径感知就从字段名这个后门漏回去了。**这里的不一致是
  文档的一部分。**

注意区分两个「路径」：`resources.path` 是**落点**（写到 workspace 哪里），
`subpath` 是**源内路径**（从源的哪里取）。二者可同时出现在一个 resources
条目里，故必须异名。

### 2.1 凭证引用 `auth`

私有源的鉴权走**引用**，secret 永不出现在 manifest 里（设计论证与安全
规则见 design §4.5）。凭证是租户级命名对象，一次性写入。**名字
（URL 中的 `{name}`）是自由标识符**，`auth` 按它做字典查找取出凭证对象；
名字与 `allowed_prefixes` 里的域名之间不存在任何字符串匹配或推导关系。

**一个端点、一个 body schema**。判别键是**认证机制**（凭证怎么作用到请求
上），**不是源协议**——`git` / `oss` 是**源**的属性，凭证不关心。一个 `header`
凭证既能用在 git clone 上，也能用在对象 GET 上。

```text
PUT /openapi/v1/bots/source-credentials/{name}
{
  "type": "header",                     # 判别键；缺省即 header
  "allowed_prefixes": ["…"],            # 所有 type 共有（见下）
  "header_name": "PRIVATE-TOKEN",       # ↓ type=header 专有
  "secret": "…"
}
```

**这一组端点是租户级的，不带 `user_id`**——与本特性其余每条路由都不同。

两个实际调用（同一端点、同一 schema，只是 `{name}` 与取值不同）：

```text
PUT /openapi/v1/bots/source-credentials/corp-git-content
{
  "type": "header",
  "header_name": "Authorization",                                  # 按托管服务定（下方「token 选型」）
  "secret": "Basic <base64('git:<访问令牌>')>",                     # 机器账号的只读令牌，不用个人 PAT
  "allowed_prefixes": ["https://code.example-corp.com/team/content"]
}

PUT /openapi/v1/bots/source-credentials/oss-artifacts
{
  "type": "oss_aksk",
  "access_key_id": "LTAI5t…",                                      # 标识符，可回读
  "endpoint": "https://objects.example-corp.com",                  # 地址，可回读；与密钥对一起签发
  "region": "cn-shanghai",
  "secret": "…",                                                   # 密钥半边，永不回读
  "allowed_prefixes": []                                           # 这条路上没有租户可控的主机
}
```

两次调用是因为**存了两个不同的 secret**（git 一个、制品库一个），不是两个
接口——`{name}` 是凭证名，同 `PUT /users/alice` 与 `PUT /users/bob` 的关系。
一个凭证装多个 secret 是反模式：轮换周期、权限边界、可出示范围都会糊在一起。

**已实现的 `type`**：

| type | 字段 | 何时需要 |
| --- | --- | --- |
| `header` | `header_name` + `secret` | 静态请求头：git token、对象存储的临时 token |
| `oss_aksk` | `access_key_id` + `endpoint` + `secret`（密钥对的密钥半边），可选 `region` | 私有对象存储的 **AK/SK**——交给对象存储客户端，由它按自己的协议访问 |

`basic`（`username` + `password`）仍是预留字，写入即拒。

**`header` 出示，`oss_aksk` 不出示**，这条差别决定了两者的字段与可回读性：

- `header` 把 secret **本身**放上线路，而且是放到清单里那个 URL 上；
- `oss_aksk` 不产生任何请求头。平台把密钥对交给**对象存储客户端**，由它
  按自己的协议去访问——平台不再手写签名。因此 `access_key_id` 与
  `endpoint` **都可以回读**（它们是标识符与地址，且轮换若不可验证就没人
  会做），而密钥半边在任何响应、日志、apply report 里都**没有任何表示**。
- **`endpoint` 在凭证上，`bucket` 在源上**，这个划分本身就是一条安全性质：
  租户的清单决定**读哪个桶**，永远不决定**连到哪台主机**——密钥对是和
  endpoint 一起签发的，属于同一个信任边界。签名那条路上这条性质只能靠
  `allowed_prefixes` 这条策略维持；现在它从**清单**里移走了。
  **但这不等于这个值可信**：凭证本身是租户应用通过 API 写入的，所以
  endpoint 仍然是租户提供的，只是换了一个面。写入时会按 guarded fetcher
  的同一套规则校验它（形态、以及解析出的每一个地址），内网对象存储由
  部署侧的 transport 白名单显式放行——这是唯一的例外口子。
  有一条规则**没有**照搬：主机**解析不出来**只记日志，不拒绝。fetch 那边
  解析失败是在陈述事实（这一跳当场就走不通），这边却是在预测——写凭证的
  进程和之后拿它去读的进程不是同一个，split-horizon DNS、内网 zone、一分钟
  的抖动，都会让一个好 endpoint 在此时此地解析不出来，据此拒绝等于把「能不能
  存凭证」挂到本机 DNS 上。它也挡不住这条守卫真正针对的情况：能操纵域名的人
  完全可以写入时答一个公网地址、读取时答一个 link-local 地址。而字面地址不需要
  DNS（`getaddrinfo` 直接从字符串给出结果），所以 `https://169.254.169.254/`
  照旧被拒，任何**确实**解析到内网的域名也照旧被拒。
- 字段与机制**必须对上**：`header` 凭证写 `access_key_id` 或 `endpoint`、
  `oss_aksk` 凭证写 `header_name`，都会被**拒绝**而不是忽略——静默丢弃会让
  调用方以为自己配置了什么。

判别键留在 `type` 上而非源协议上，正是为了让机制不同的凭证加进同一个端点，
而不必新开接口——AK/SK 就是这个设计兑现的第一例。

#### `allowed_prefixes`：凭证可被出示给谁

**`header` 凭证必填，至少一项；`oss_aksk` 凭证写了会被拒绝。** 这条边界约束
的是「secret 可以被出示给哪些 URL」，而 `oss_aksk` 不出示 secret、endpoint
也不来自清单——没有租户可控的主机需要约束，写前缀只会看起来约束了什么而
实际什么都不约束。约束搬到它真正生效的地方，而不是硬套到不合身的那条路上。

以下规则因此都只讲 `header`。每项是绝对 https URL 前缀。fetch 前校验目标 URL 落在
某个前缀之下，否则该条目 `failed`——**不降级为「不带凭证继续请求」**
（静默降级会把配置错误或攻击企图伪装成 401，或在源站恰好允许匿名时掩盖
过去）。跨前缀重定向同样直接失败，凭证不会被重定向带走。

动机：git 托管服务与对象存储都是**单 origin 承载大量互不相关的内容**。
只按 origin 放行时，manifest 编辑者把 `source` 改指同 origin 下别人的
仓库/桶即可套用凭证——若 token 权限宽，即横向越权。前缀把授权粒度收到
「仓库」「桶前缀」这一层，且**由平台校验，不依赖托管服务具备任何能力**。

匹配规则（必须按**路径段边界**比较，否则前缀匹配本身就是漏洞）：目标
URL 规范化后，须等于前缀、或以「前缀 + `/`」开头——前缀
`…/team/content` **不得**匹配 `…/team/content-secret`。git 源比较仓库
URL（忽略可选的 `.git` 后缀）。

想覆盖整个 origin 就显式写 `https://host/`——这是一个明确选择，不是默认。

#### secret 的存储与主密钥托管

**必须可逆加密，不是哈希**：密码存储用哈希（单向、只需验证），而这里的
用途是**代表用户去出示 token**，必须能还原明文。

复用仓库既有实现，不新建加密方案：

| 需要什么 | 复用什么 |
| --- | --- |
| 加解密原语 | `utils/secret_utils.py` 的 `symmetric_encrypt/decrypt`（AES-GCM，SHA-256 派生 key，随机 nonce） |
| 落库封装 | `core/bot_management/token_vault.py` 的 `TokenVault`——既有用途正是「外部平台 token 落库前加密」，注释明说与具体平台无关 |
| 主密钥托管 | `SecretResolver`：企业环境从密钥库（Mist registry）解析；singlebox/CI 用 `LocalSecretResolver` |

落库形态 `enc:v1:<AES-GCM 密文>`——`TokenVault` 的既有前缀设计，读端可
区分新密文与存量明文（零迁移），将来换算法可升 `v2`。

**一条本场景必须新增的守卫**：`TokenVault` 在 master_key 为空时明文直落
（为本地联调，与 `outbound_rules` 单 box 同形）。这对 源凭证
在**生产环境绝不可接受**——生产 profile 下解析不到主密钥必须**拒绝写入
凭证**（fail closed），而不是静默明文存。否则一次密钥库配置疏忽，全租户
的 git token 就明文躺在 DB 里。

其余边界：**写后不可读回**（GET 只返回掩码元数据 `has_secret` /
`header_name` / `allowed_prefixes` / `updated_at`）；日志、apply report、
错误信息只出现凭证**名**，永不出现值；解密只发生在 fetch 前的内存中，
用完即弃。

#### 校验与行为

- `auth` 引用的凭证不存在 → PUT manifest 时警告、apply 时该条目 `failed`；
- 目标 URL 不落在 `allowed_prefixes` 内 → 条目 `failed`；跨前缀重定向直接失败；
- 轮换 = 重 PUT 同名凭证，下一个 apply 点生效，不触发 apply；
- 删除仍被引用的凭证 → 引用条目在下次 apply `failed`（「credential X 不存在」）。

v1 仅支持请求头注入；query 参数型、mTLS 见开放问题 O8。

token 选型（与 `allowed_prefixes` 叠加的纵深防御）：**首选仓库级/桶级
只读 token**（类 GitLab 的 Project/Deploy Token，天生单仓库有效）；托管
服务不支持时，**用机器账号的 token**（账号只授予内容仓库的只读成员
权限，以成员关系收权）；**不使用个人 PAT / 个人私有令牌**——权限面是个人
全量可见仓库，且生命周期绑定个人（转岗/离职即断）；**也不使用带完整读写
scope 的 API 令牌**——为一件只读的工作换来对一切的写权限。

**Ant Code（本部署的内容源）的口径已定**：它不提供 Deploy Token，且两种
scope 里只读的那个（`read_repository`）**只有 Git-over-HTTP、没有 API**。
所以用**专用机器账号 + `read_repository` 访问令牌**，按 HTTP Basic 注入
（`Authorization: Basic base64("git:<token>")`）——**v1 的凭证模型不需要
任何改动**。**令牌过期由凭证 owner 自管**，平台不轮换；因此认证失败
（401/403）在 apply report 里必须报成「凭证 `<name>` 被拒绝」，与通用取源
错误区分开，否则一次该去轮换的故障会被读成网络问题。

### 2.2 源协议 `protocol`

**源声明它的协议**，而不是靠「它带了哪个键」被反推出来。v1 有且只有两个：

| `protocol` | 交付物 | 专有字段 | `digest` |
| --- | --- | --- | --- |
| `git` | 仓库解析到一个 commit 后的**整棵树** | `ref`、`subpath`、`mode` | 不适用（commit SHA 即天然 digest） |
| `oss` | 对象存储中**一个对象**：源声明 `bucket` 与 `key`，凭证声明 endpoint 与 AK/SK | —— | `skills` / `cli_tools` **强制** |

> **为什么是显式的 `protocol` 而不是旧写法。** 旧写法用 `git:` / `url:` 哪个键
> 出现来区分协议，于是「协议」是一个形状的副产品而不是一条声明：没有任何东西
> 能枚举它，capabilities 端点无法发布它，各类目只好各自反推——而反推出三份不
> 一致的答案，正是本轮修复的五个缺陷的共同来源（见 `specs/2026-09-08-manifest-source-protocols/`）。
> 旧写法在 `PUT` 时被**拒绝**并在错误信息里点名替代形式；`schema_version` 仍是 `1`
> （功能尚未发布，没有存量文档需要兼容，多一个版本只买到迁移成本）。

```yaml
resources:
  - path: data/kb/                        # 落点：workspace 相对
    source:
      protocol: git
      url: https://code.example-corp.com/team/content.git
      ref: v1.2.0                         # tag / branch / commit SHA
      subpath: kb/                        # 仓库内路径，缺省 = 仓库根
      auth: corp-git-content              # 凭证引用（§2.1），声明在源上

identity:
  - type: SOUL.md
    source:
      protocol: git
      url: https://code.example-corp.com/team/content.git
      ref: v1.2.0
      subpath: bots/support-agent/soul.md
      auth: corp-git-content

skills:
  - name: order-lookup
    source:
      protocol: oss                       # 对象存储上的一个 zip
      bucket: artifacts             # 桶名来自源
      key: tools/order-lookup-1.4.0.zip
      auth: oss-artifacts
    digest: "sha256:3e7a…"                # oss + skills:强制钉版
    unpack: zip
```

`ref`、`mode` 与源上的 `subpath` 都只属于 `git`——三者描述的都是「仓库才有的
东西」：`ref` 命名一个版本，`mode` 裁决它能否移动，`subpath` 选树内的路径。写
在 `oss` 源上会被 `PUT` 拒绝，而不是被忽略：一个看起来在配置什么、实际什么都不
管的字段，正是本轮要消灭的那类失败。

`unpack` / `strip_components` 反过来只属于 `oss`——git 手上已经是一棵真实的树，
没有东西要解包。写在 git 源上同样是 `PUT` 拒绝。

**`subpath` 在 `oss` 上要有归档才成立。**`oss` 交付一个对象，`subpath` 选的是
**归档之内**的成员；这一条不解包归档时，它选不到任何东西：

| 类目 | `oss` + `subpath` | 为什么 |
| --- | --- | --- |
| `skills` | ✅ | skill 本来就是包，这条路总要解包 |
| `cli_tools` | 需同时写 `unpack` | 不解包时对象本身就是那个命令，`subpath` 无处可选 |
| `resources`（目录条目） | ✅ | 目录条目在 `oss` 上本来就必须写 `unpack` |
| `resources`（文件条目） | ❌ 拒 | 没有归档；整个对象会落到 `path`，`subpath` 静默失效 |
| `identity` | ❌ 拒 | identity 文件是一段文本，从不是归档 |

拒绝而不是忽略，理由同上：一个看起来在配置什么、实际什么都不管的字段。要按
路径取，把源的 `url` 指到那个对象，或者改用 `protocol: git`。

git 语义：

- **收敛单位 = `ref` 解析出的 commit SHA**，即 git 源的天然 digest（条目
  `digest` 字段不适用）。apply report 同时记声明的 `ref` 与解析出的 SHA，
  审计线上版本。
- **`ref` 每个 apply 点重新解析**：tag 被重打 → 下次 apply 收敛到新内容
  （动 tag 即改声明的含义，声明获胜语义的自然延伸）；要绝对不可变，
  `ref` 直接写 SHA；追最新则写 branch。
- **目录条目免打包**——枚举由仓库服务完成，这是「文件夹语义」的原生
  形态；zip/HTTP 形态保留给 `oss` 源。
- 同一 `{url, ref}` 被多个条目引用时，单次 apply 只拉取一次（按解析后
  SHA 缓存），条目各自的 `subpath` 不影响这个缓存键。
- 落地后的全部语义（目录级所有权、整树替换及其非原子窗口、嵌套禁止、
  权限拍平、teclaw 逐文件展开）与 §3.2 完全一致——git 只是传输形态。

实现口径（backend 内部）：**git over HTTPS 的浅层单 ref fetch**，复用
guarded fetcher 的大小/超时/并发上限，并对解开后的 checkout 施加与归档
同样的包含性检查（符号链接逃逸、gitlink/submodule、设备特殊条目）与体积
上限。**这取代了 design §10.5 的「走托管服务归档 API」方案**：本部署的
git 宿主没有只读的 **API** scope，只有只读的 **Git-over-HTTP** scope，走
API 那条路就得把一个「对一切可读写」的凭证放进数据库（§2.1）。契约本身
与托管方无关——任何经 HTTPS 可达的 git 服务都满足它。

`oss` 语义：

- **一次请求取一个对象。** `url` 就是那个对象的地址；平台不列举桶，也不需要
  `LIST` 权限。因此**同一个桶里的两个对象是两个源**——这不是限制的遗漏，而是
  协议本身的形状。
- 公有 CDN 文件与私有桶对象是同一个协议，差别只在有没有 `auth`。
- 私有桶用 `type: oss_aksk` 凭证（§2.1）：平台用密钥对**对每个请求签名**，
  密钥本身从不上线路。

### 2.2.1 `oss` 与 `git` 各自擅长什么

`sources` 段的价值在两个协议上不一样，值得直说：

- **`git` 给你原子升版**。一次 `ref` 变更，所有引用该源的条目在同一个 apply 点
  一起收敛到同一个 commit——这是「一处声明、多处引用」在 v1 唯一完整成立的地方，
  因为只有 git 有一个能覆盖整棵树的版本坐标。
- **`oss` 给你共享凭证与逐对象钉扎**。多个 `oss` 源可以引用同一个
  `auth`（同一份 AK/SK、同一组 `allowed_prefixes`），但每个源指向一个对象、
  各自带自己的 `digest`。升版本是改那个源的 `url`（与 `digest`）。

所以**文本进 git、制品进制品库**（§1.1）不只是存储偏好，也是这条差别的
直接结果：需要整套一起升版的内容属于 git。

### 2.3 命名源 `sources` 与 `from`

多个类目的内容通常来自**同一个仓库的同一个版本**（identity、skills、
resources 都在业务的内容仓库里）。逐条目重复写 `{git, ref, auth}` 会让
「升一版」变成改 N 处、且可能改漏——半新半旧。顶层 `sources` 段把来源
提取为命名对象，条目用 `from` 引用：

```yaml
sources:
  content:                                  # 源名：自由标识符
    protocol: git
    url: https://code.example-corp.com/team/content.git
    ref: v1.2.0                             # ← 整套配置升版本只改这一行
    auth: corp-git-content
  order-lookup:                             # oss 源同样可命名
    protocol: oss
    bucket: artifacts             # 桶名来自源
    key: tools/order-lookup-1.4.0.zip
    auth: oss-artifacts

manifest:
  identity:
    - type: SOUL.md
      from: content
      subpath: bots/support-agent/soul.md
  skills:
    - name: quality-check
      from: content
      subpath: skills/quality-check/
  resources:
    - path: data/kb/                        # 落点
      from: content
      subpath: kb/                          # 仓库内路径
    - path: data/faq.csv                    # 同一个源、另一条路径
      from: content
      subpath: kb/faq.csv
```

规则：

- **原子升版**：一次 `ref` 变更，所有引用该源的条目在同一个 apply 点一起
  收敛到同一个 commit——不存在「identity 升了、skills 没跟上」的错位。
- `from` 与内联 `source` 互斥；引用不存在的源名 → PUT 时拒绝。
- 凭证声明在**源**上（`sources.<name>.auth`），条目不再写 `auth`。
- 命名源被引用零次不报错（允许先声明后使用），但会在 PUT 响应里提示。
- **一个源服务多个条目**：源上的 `subpath` 与条目上的 `subpath` 拼接（源在前），
  拼接结果再过一次与 `PUT` 完全相同的路径穿越校验（同一个纯函数，不是第二条
  更宽松的规则）。没有这一条，一个 git 源只能服务一个条目——同一仓库取两个文件
  就得写两个源块、重复 `url`/`ref`/`auth`，正是命名源要消灭的那种漂移。
- **`from` 不是支持矩阵的第三列**：命名源声明一个 `protocol`，生效的是那个
  协议所在的格子。`cli_tools` 引用一个 git 源不需要 `digest`——无论它是内联
  写的还是 `from` 来的，因为它们是同一个源。
- 内联 `source` 写法**保留**：单条目、跨仓库、一次性来源仍可直接写。

**移动引用与 `mode`**：分支（以及会被重打的 tag）可能在一次没人把它跟配置
变更联系起来的重启里解析出不同内容。源上的可选字段 `mode` 控制这件事：

| `mode` | 行为 |
| --- | --- |
| `non_strict`（**默认**） | 应用新内容，并在 apply report 里对该条目**告警**，写明前后两个 SHA |
| `strict` | 同一个 `(url, ref, mode)` 这次解析出的 SHA 与上次 apply 记录的不同时，该条目**失败**，bot 继续跑它现在跑的 |

- **基线按 `(url, ref, mode)` 记**，不按源名。两个分支问的都是同一件事：「**这个
  仓库的这个 ref**，在我们上次解析它之后动过没有」。源叫什么是文档的事，跟这个
  问题无关——改名不会丢基线，把 `url` 指向另一个仓库也不会继承前一个仓库的 SHA。
- **`mode` 也在键里**，理由只有一个：**一个钉扎只能被同样模式下的那次 apply 推进**。
  同一个 `(url, ref)` 在一份文档里被声明两次（一个 `strict`、一个 `non_strict`）是
  合法的。ref 移动时，宽松的那条会正常下发并记下新 SHA，钉死的那条拒绝。若两者共用
  基线，那个新 SHA 就会变成钉扎的基线，下一次（文档一个字没改的）apply 就会把它刚
  拒绝掉的那个 commit 交给它——`strict` 退化成「每次移动只拒绝一次，然后照单全收」。
  带上 `mode`，两条声明各记各的：宽松的往前走，钉死的继续拒绝，直到文档重新钉扎。
- **改 `ref` 或改 `url` 就是一次重新钉扎**：文档写出来的新 `(url, ref)` 没有任何
  一次 apply 对它有意见，于是既不拒绝、也不告警，正常解析并被这次 apply 记下。
  这也是 `strict` 源升版的唯一正道——不必先切成 `non_strict` 应用一次再切回来。
  `strict` 拒绝的始终只有一种情况：**文档没动，而 ref 在脚下动了**。
- **SHA 形式的 `ref` 两个分支都触发不了**——它解析出来永远是它自己，
  `(url, <sha>)` 的基线只可能等于同一个 SHA。这是构造上的结果，不是一条特例。
  写 `mode` 是「接受但无效」，不是报错。
- **写在源上**，不是按 bot、也不是按清单——要描述的性质是「这个 ref 允不允许
  在我脚下移动」，它属于持有 `ref` 的那个东西。一份清单里同时有一个钉死的
  外部依赖和一个快速变动的内部仓库是常态。
- 未知取值 `PUT` 时拒绝：拼错的 `mode` 若静默落到默认值，等于什么都没钉住。
- 内联 git `source` 同样接受 `mode`（它也持有 `ref`）；`oss` 源写 `mode` 会被
  `PUT` 拒绝——它没有 ref 可以移动。

## 3. 类别定义

各类别的映射一览（详见各小节）：

| 类别 | 平台实体（apply 落点） | ARCA 系交付 | teclaw 交付 |
| --- | --- | --- | --- |
| mcp | MCP 启用配置（现 `openapi_v1/mcp` 同源服务） | 现有 per-MCP push（`/api/mcp`） | `mcp.servers[]`（`McpServerRef`，凭证 compose 时内联，现状机制） |
| resources | resource 记录（现 `openapi_v1/resources` 同源服务） | 现有 resource 交付 | `resources[]`（`ResourceRef {store,path}`） |
| skills | 本地 skill 记录（现 skills upload 同源服务） | 现有 skill 交付 / NAS | `skills[]`（`SkillRef, scope=user`） |
| engine_config | engine config（`EngineConfigServiceProtocol.write_bot_config`） | 现有 provider-blind 写 | 同一条 provider-blind 写（既有 `config/teclaw.json` 文件通道，**非 artifact 字段**；创建时序确认 T3） |
| identity | identity 文件记录（现 `openapi_v1/identity` 同源服务） | 现有 identity 交付 | `identity_files[]`（`FileRef`） |
| cli_tools | `ac_bot_cli_tool` + 平台在对象存储里的字节副本（W9 新增） | 引擎的 `install` 端点（按命令名调用；落点、可执行位、暴露给 agent 都在这一次调用内由引擎完成） | `cli_tools[]`（`{name, store, path, md5, version}`，artifact `schema_version` **保持 4**；规格见 `teclaw-cli-contract.zh-CN.md`） |
| script | script 存储（#935 现状） | `after_create_cmd_hook` 启动链 | **不支持，写入时拒绝** |

### 3.1 `mcp` — MCP servers

```yaml
mcp:
  - server_code: github          # MCP Center 注册项（必填）
    config:                      # 可选；仅覆盖这个 Bot
      url: https://bot.example.com/mcp
      headers:
        X-Project: alpha
      endpoint_env: PRE
      transport_protocol: STREAMABLE_HTTP
```

- `server_code` 必须是 MCP Center 已登记且当前租户有权使用的 MCP；Manifest
  不能用 URL 注册一个新 MCP，也不能声明任意 stdio 启动命令。
- `config` 是封闭对象，只允许 `url`、`headers`、`endpoint_env`、
  `transport_protocol`。一期仅允许非敏感明文 Header，不支持 `api_key` 或
  secret 引用。
- `url` 必须是绝对 `http`/`https` URL。它替换最终连接地址，但 transport 仍
  来自 Center 端点选择。后端生成的 server 静态配置不继承 user `api_key`、
  user/default Header 或平台托管 Secret；只保留同一条目显式声明的非敏感
  Header。容器级 mcporter `headerPolicies` 仍会按 host 动态生效，不受单条
  `config.headers` 控制。
- `endpoint_env` 仅允许 `PROD`/`PRE`；`transport_protocol` 仅允许 `SSE`/
  `STREAMABLE_HTTP`。后端按两者的**组合**查询 Center 元数据；Manifest 显式
  指定的协议不存在时失败，不沿用旧设备链路的 fallback。
- `headers` 完整替换该 Bot **显式声明的 Header 集合**，不修改 user config。
  最终运行时按 Header 名称（大小写不敏感）与 user headers 逐项合并，同名由 Bot
  覆盖；未声明的名称继续继承。`headers: {}` 表示该 Bot 不显式覆盖任何 Header，
  因而继承 user headers。自定义 URL 仍按上述安全边界不继承 user/default 凭据。
  平台默认/托管 Header 仍在最终层合并，Manifest 与托管 Header 同名时拒绝。
- Center 标记为 LOCAL/stdio 的 MCP 可以只凭 `server_code` 安装，但拒绝非空
  `config`。
- 校验：`server_code` 必须存在于注册表且租户有权限（复用现有
  `check_mcp_permission` 逻辑）；结构校验在保存时完成，Center/权限/端点组合校验
  在 dry-run/apply 时完成。
- apply 动作是**收敛这个 bot 的已启用 server 集合**——也正是 §3.2 给这个类目
  定义的区域：声明了但未启用的启用，已启用但不再声明的停用，已经一致的记
  `unchanged`；配置变化记 `updated`。安装关系与 Bot override 在同一个 Desired
  State 事务中写入 `ac_bot_mcp_installation` 和 `ac_bot_mcp_config`，随后按既有
  best-effort 语义投影到设备。
- 配置逐字段优先级为 `Manifest Bot override > user config > Center/default`。
  父 MCP 条目仍在时，省略 `config` 或显式写 `config: {}` 均清除完整 override；非空 `config` 完整替换 override，未声明的旧覆盖字段恢复继承。
  删除管理范围内的 MCP 父条目或声明 `mcp: []`，同步删除对应 override；
  省略整个 `mcp` 类别等价于 `mcp: []`。当前 Set 供应不在 Manifest 管理范围内：
  active 普通集、扣除 exclusion 的 Default 和对应平台默认项被省略时不变；
  显式声明这些项目会在任何类别写入前拒绝整个 Apply。
- 存量 v1 文档在下次 Apply 时采用终态语义。需要保留的类目内容及 MCP 覆盖配置应显式声明。

账号级 MCP 配置仍通过既有公开端点管理，并作为未被 Bot override 覆盖字段的默认值：

```text
GET  /openapi/v1/bots/mcp/servers/{server_code}/config
PUT  /openapi/v1/bots/mcp/servers/{server_code}/config
```

更新 user config 前会先用候选值解析该 owner 已有的 Bot override；任一 Bot 的
最终环境/协议组合变为无效时，整次 user config 更新在写库前失败。

**留作后续（可加性，不破坏兼容）：**`ac_bot_mcp_call_config` 的 `call_type`
（`owner` / `caller`）是另一个确实 per-bot 的 MCP 事实，端点为
`PATCH /openapi/v1/bots/{bot_id}/mcps/{server_code}/call-type`。它没有被纳入
v1，因为它在 §3.2 给本类目定义的区域**之外**，而且它的写入带有 draft 状态、
lock epoch 与不可逆语义（`CallerLockEpochError`、`CallerIdentityReadOnlyError`），
一个幂等、可重跑的 apply 必须先回答这些问题。往一个封闭集合里加一个键是可加
的，所以这件事可以以后做，且不需要 v2。

### 3.2 `resources` — workspace 资源文件

条目分**文件**与**目录**两种形态，`path` 以 `/` 结尾即目录条目：

```yaml
resources:
  # 文件条目
  - path: data/sales.csv         # workspace 相对路径（必填）
    source:
      protocol: oss
      bucket: my-svc
      key: data/sales.csv
      auth: oss-artifacts

  # 目录条目（归档形态）：source 为归档，内容按相对层次展开到 path 之下
  - path: data/kb/
    source:
      protocol: oss
      bucket: my-svc
      key: kb/knowledge-base.zip
      auth: oss-artifacts
    unpack: zip                  # zip | tar.gz（归档形态必填）
    strip_components: 1          # 可选，默认 0：剥掉归档内的前 N 层目录
                                 # （语义同 tar --strip-components；业务用
                                 #  `zip -r kb.zip kb/` 打包出的壳目录用它消掉）

  # 目录条目（git 形态）：免打包，无需 unpack/strip_components
  - path: data/kb/
    from: content                # 命名源（§2.3）
    subpath: kb/                 # 源内路径
```

**共同规则**：
- `path` 是 workspace 相对的**逻辑路径**，不是引擎物理路径；寻址语义与
  现有 resources API 一致，物理位置由各引擎照现状决定。
- **资源根目录就是 workspace 根目录**（与资源 Open API 一致：不传路径即为根），
  **`path` 不得命名受保护条目**：身份文件（`SOUL.md` 等）、`skills/`、
  `skills-pool/`、引擎的 `state/`、`conf/`、`<engine>_conf/`、以及任何点文件
  ——清单集中在 `core/workspace/protected_entries.py`，归其他 construct 或引擎
  所有。资源根目录整体归 apply 引擎所有：每次声明了 `resources` 的 apply 都先
  清空 workspace 下所有未受保护的条目、再写入声明的全部内容，所以上一份文档
  声明而这一份省略的路径，以及 Bot 运行期自己写进 workspace 的文件，都会被
  删除（#2162）；dry run 的 report 用 `removals` 列出将被清除的路径。受保护
  条目一概不碰。命名了受保护条目的 `path` 在 PUT 时拒绝
  （`resources_protected_entry`）。
- 校验：白名单字符、禁止路径穿越（`../`、绝对路径）。

**目录条目语义**（HTTP 没有目录语义，归档是把树运过来的约定形态）：
- **收敛单位是整棵树**（归档形态即归档内容 hash，git 形态即 commit SHA），
  不做逐文件比对。但**「未变」要以已下发的内容为准，不能只看源**：源没变而
  树发生了漂移（上次 apply 之后有人在 `path` 下加了或改了文件）时，仅凭源
  报 `unchanged` 会把漂移原样留着，直接击穿下面那条所有权规则。因此 v1 的
  口径是**每个 apply 点整体替换**；「读并哈希已部署的子树再比对」是可选优化，
  只有当读这棵树比重写它更便宜时才值得做。
- **目录级声明获胜**：`path` 下整棵树归 manifest 管辖——源中不存在的
  文件在 apply 时被清除（含手工添加的）。这是上面「资源根目录整体归 apply
  引擎所有」这条规则的推论：清空的是整个 workspace（受保护条目除外），不止目录条目。
- **替换只原子到传输层允许的程度**：平台侧解包到临时位置（保证一次失败的
  取源或一个坏归档永远到不了 bot），但下发只有 `delete_tree` + 逐文件写
  ——设备文件系统契约里没有 rename/move。所以 `path` 下的树存在一个真实的
  中间窗口，下发中途失败会停在那里：该条目记 `failed`，apply report 说明
  这棵树处于未知状态。**别把 bot 运行期要写的目录声明成资源目录。**
- **`strip_components` 不做魔法**：只按声明的层数剥，**不**自动探测单一
  顶层目录——同一份声明的行为不取决于归档内部长什么样。
- **嵌套禁止**：任何条目的 `path` 不得位于另一个目录条目之下（目录归
  manifest、内部文件又单独声明的所有权无法定义），PUT 时拒绝。
- **解包守卫**沿用 skills zip 的现成规则：路径穿越、绝对路径、symlink
  逃逸、文件数与总大小上限（§5）。**权限拍平为普通文件**——归档内的可
  执行位不保留，可执行物必须走 `cli_tools`（§3.7）。
- **teclaw**：物化后逐文件展开为 `ResourceRef`，artifact 契约零改动；
  `ResourceRef` 直接引用目录子树（`SkillRef` 已有目录先例）为可选优化，
  见确认项 T5。
- 目录条目的另一传输形态是 **git 源**（§2.2，免打包，业务内容在 git 上
  时优先）；索引文件、对象存储前缀列 v2 候选（design §9）。

### 3.3 `capabilities.skills` — Direct Skills

Local 包的两种来源形态并存：

```yaml
skills:
  - name: quality-check          # 形态 A：git 仓库里的 skill 目录，免打包
    from: content
    subpath: skills/quality-check/
  - name: order-lookup           # 形态 B：制品库上的 zip 包
    from: artifacts
    subpath: skills/order-lookup-1.4.0.zip
    digest: "sha256:3e7a…"       # 非 git 形态：强制
```

- 语义等价于现有 `POST /openapi/v1/bots/skills/upload`（zip 校验、大小限制
  复用现状）+ activate。git/命名源形态取到的是 skill **目录**，平台在
  物化后按同一路径入库，与 zip 上传殊途同归。
- **非 git 形态 `digest` 强制**：skill 含会被 agent 加载执行的脚本，属
  「代码」而非「数据」；git 形态有 commit SHA 天然兜底，URL/制品库形态
  无钉子即等于每个 apply 点盲取最新。（resources 的归档不强制——那是
  数据，`keep_last` 兜底足够。）
- **归档自动识别**：平台按内容类型/扩展名判定是否需要解包，`unpack` 仅在
  扩展名不可靠时作为显式覆盖。两种形态下用户声明的都是「我要这个
  skill」，怎么取回来是平台的事。
- **W5 起 `content` 内联在 skills 条目上被拒绝**（`content_not_a_skill_package`）：
  skill 是包（SKILL.md + 其引用的文件），一段内联文本成不了包——按「这个面
  不接受它物化不了的东西」的既定规则在 `PUT` 拒绝。identity 类目不受此
  限制（一个 identity 文件本身就是一段文本）。
- teclaw：物化进 bot-data store 后以 `SkillRef(scope="user")` 进 artifact，
  与今天手工 upload 的 skill 走完全相同的路。
- `origin` 省略或为 `local` 时继续使用上述包获取字段。
- `origin: repo` 仅接受 `name`、`origin`、`repo_path`。`repo_path` 是规范化的
  已同步共享仓库内路径，不是 Git URL；不复制成 Local 包。
- `origin: center` 仅接受 `name`、`origin`，及二选一的 `skill_uuid` 或
  `skill_code`。前者引用已有可见 UUID；后者精确引用公开市场 code，必要时在
  resolve 预览精确包、真实 write 准备共享资产。Center 继续 Track Latest。
- 所有分支的 `name` 必填且必须等于 Runtime Name；每个来源分支字段闭集。
  普通集的 Skill 成员复用完全相同的语法与支持判断。

### 3.3.1 `capabilities.skill_sets` — 普通集与 Default

```yaml
manifest:
  capabilities:
    skills:
      - {name: review, origin: repo, repo_path: engineering/review}
    skill_sets:
      - {name: default}
      - name: engineering
        is_active: true
        description: 工程工具
        skills:
          - {name: research, origin: center, skill_code: public-research}
        mcp:
          - {server_code: mcp.docs}
    mcp: []
```

普通集条目必填 `name`、`is_active`、`skills`、`mcp`，列表可以为空，不能为
`null`；可选 `description` 省略时清空描述。集内 MCP 仅允许 `server_code`，
配置只由 Direct MCP 条目的 `config` 管理。inactive 集保留成员但停止供应。
普通集按 Bot scope 与名称收敛，重复 Apply 复用 ID，省略的普通集被删除。

精确小写 `default` 是保留名，每份声明最多一次。聚合格式下该条目还可声明
`exclude_clis`，列表条目形如 `{cli_code: example-cli}`，单独限 50 项。仅目标平台策略
当前供应的 CLI 会应用该排除，省略列表等同于空列表。Direct CLI 声明仍会
排除同名 Default 来源。旧平铺格式的 Default 条目继续只接收 `name`。
包含 Default 引用时清除当前适用的 Skill 和 MCP 排除；省略引用时排除当前适用成员。
Default 成员及适用的平台默认 MCP 即使操作者没有个人调用权限，也作为有效供应安装和投影；
这不授予调用权限，运行时调用仍由既有鉴权链判定。普通集显式 MCP 和 Direct MCP
仍须通过操作者权限校验。Default 的目录、配置、投递资格和权限服务异常仍会阻断。
省略整个 `skill_sets` 与 `skill_sets: []` 等价：清空计划范围普通集，排除
当前 Default 成员。Genome 旧输入的集合范围保持不参与。

最多声明 50 个普通集；Direct 与所有普通集成员合计最多 50 条 Skill 和
50 条显式 MCP，inactive 成员也计数，Default 引用与派生依赖不计数。
嵌套 Local 包共用同一次编译的源解析与获取预算，不按集重开账本。

### 3.4 `engine_config` — 引擎配置

> **第一期不开放**（§7）：跨引擎确认把它移出了第一期，所以现在写了会被
> `PUT` 拒绝。下面是它回来时的形状。

```yaml
engine_config:
  config:                        # 键值对象，形状同现有 engine-config API
    model: …
    …
```

- **整类别只有一个对象**，不是列表。合并语义：**声明的顶层键获胜**（逐键
  覆盖），未声明的键不碰——本类别的**覆盖区域按顶层键计**（§1）。
- 明确排除：`engine_ext` 是引擎自有的不透明数据（平台承诺「存储原样、永不
  解释」），**manifest 永远不能触碰它**。
- 校验：形状校验沿用现有 engine-config 写路径；引擎相关的键合法性由该路径
  的现状规则负责。

### 3.5 `identity` — identity 文件

```yaml
identity:
  - type: SOUL.md                # 必须属于该引擎的合法 identity 文件集
    source:
      protocol: oss
      bucket: my-svc
      key: bots/support-agent/soul.md
      auth: oss-artifacts
  - type: RULES.md
    content: |                   # 小文件可内联
      # 团队规范
      …
```

- `type` 合法集按引擎校验（`core/services/identity.py` 现状）：通用集为
  `VALID_IDENTITY_FILES`（RULES/OKR/SAFETY/SOUL/OUTPUT/MEMORY/IDENTITY/
  AGENTS/USER/TOOLS/HEARTBEAT/BOOTSTRAP/KNOWLEDGE/CLAUDE/GREETING/README
  .md）；**claude_code 引擎仅允许 `CLAUDE.md`**。写入时按 bot 当前引擎
  校验并明确报错，而不是 apply 时静默跳过。
- **`MEMORY.md` 声明即拒，且永不因替换而删除。**它仍为引擎运行期记忆。
- **`IDENTITY.md` 在目标引擎原有白名单内可显式创建/覆盖。**显式空内容沿原空写
  语义，与其他可配置身份文件一致。省略整个 identity 类目等价于 `identity: []`，清空
  可管理集合；非空列表完整替换，未列出的 IDENTITY.md 同样移除。
  此能力不扩大 Claude Code 白名单，不修改 MEMORY、权限或 stage 隔离。
- 其余引擎可能写入的文件（运行期会被引擎更新的那些）技术上可声明，但声明
  获胜语义会在每个 apply 点重置它们——SOUL.md、RULES.md 等人设/规则文件
  才是本类目的主场景。

### 3.6 `script` — 启动脚本

```yaml
script:
  body: |
    #!/bin/bash
    set -euo pipefail
    curl -fsSL https://internal.example.com/setup.sh | bash
```

- 即 #935 的 startup script，全部现状约束不变：≤ `MAX_SCRIPT_BYTES`
  （24 KiB）、以 `admin` 身份执行、300s 超时、输出仅在容器日志、
  **体内无密**（下发链路日志可见）、退出码不影响平台就绪判定。
- **生效时机**：`PUT` 之后**立即下发、下次启动时执行**。它是唯一效果被延后
  的类别——其余类别 `PUT` 后立即生效、且不需要重启。
- **省略 `script` 等价于 `script: null`**，Apply 删除 Bot 的启动脚本记录。
- ⚠️ **第一期：`script` 不得依赖同一份清单声明的任何内容。**脚本被烤进启动
  命令，而 `identity` / `resources` / `skills` 在容器**起来之后**才下发，所以
  **首启时脚本跑在它们之前**。这**反转了 design §3.4** 的顺序承诺（「脚本
  可以假定声明的实体已就位」）——那句话要等所有类别都能在启动前下发之后
  才成立，届时本条限制删除。
- 能力：ARCA 系支持；**teclaw、desktop 写入时拒绝**（fail closed）。本特性
  只覆盖**新建 bot**，而生产上新建 bot 只会解析到 `baas` / `teclaw` 两种
  provider，所以 `engine-requirements.zh-CN.md` 矩阵里 LOCAL/singlebox 与
  ARCA-direct 那两行属于**范围之外**，不是新增的强制拒绝。

### 3.7 `cli_tools` — 给模型调用的命令行工具

> **W9（#1477）已交付。**设计动机：把仓库内 `bcs-cli` 的手工模式（二进制
> 挂 PATH + SKILL.md 教用法）产品化、声明化。
>
> 本类目**始终由平台托管**（与 `mcp` 同列），与 `teclaw_platform_managed`
> 开关无关：平台自己取源、验签、留一份字节副本，表里那行就是期望状态。
> 除清单外，还有一组同源的管理 API：`POST` / `GET` /
> `DELETE /openapi/v1/bots/{bot_id}/cli-tools`。
>
> **两个入口，字节的来路不同，之后完全相同。**清单这边**声明一个源**（本节的
> `oss` 或 git 声明），由平台去取；管理 API 那边**直接上传**二进制或压缩包
> （`multipart/form-data`，无 `source`、无 `auth`——那条路平台不取任何东西）。
> 「字节到手」之后是同一条流水线：验 `digest` → 解包取 `subpath` → 验
> x86-64 ELF → 算 md5 → 存平台副本 → 交付 → 记录。所以同样的字节在两个入口
> 得到同样的拒绝理由——这正是它们共用一个组件的意义。API 的请求契约见
> `user-manual.zh-CN.md` §B.5.1。

```yaml
cli_tools:
  - name: mycli                              # 命令名。一个条目 = 一个命令 = 一个文件
    source:
      protocol: oss
      bucket: my-svc
      key: tools/mycli-linux-amd64
      auth: oss-artifacts
    digest: "sha256:…"                       # 本类目强制，无 digest 拒绝写入
    version: "1.4.2"                         # 元数据，进 apply report，审计线上版本
  - name: tk                                 # 压缩包形态：用 subpath 指出包内哪个文件是命令
    source:
      protocol: oss
      bucket: my-svc
      key: tools/toolkit.tar.gz
      auth: oss-artifacts
    subpath: bin/tk                          # 源内路径（§2），此处即包内路径
    unpack: tar.gz                           # 可选，扩展名不可靠时显式指定
    digest: "sha256:…"
    version: "0.9.0"
```

规则：
- **一个条目 = 一个命令 = 一个文件。**`name` 即命令名（同一 bot 内唯一、不含
  路径分隔符）；平台物化出来的、进入交付通道的也是**那一个文件**。一个压缩包
  里有两个命令，就写**两个条目**，各自用 `subpath` 指向包内的那个文件。
  > **没有 `entrypoints` 字段。**早期草案里一个条目是「一个目录 + 一份包内
  > 要暴露成命令的相对路径清单」，这一层已被摊平。摊平换掉的是一整套只为约束
  > 它而存在的规则（包内路径穿越、符号链接逃逸、包内 basename 撞名），也顺带
  > 消掉了「包内被 exec 的辅助程序无法置可执行位」这个已知缺口——见下一条。
- **v1 交付的是自包含的单个可执行文件**（静态二进制是典型形态）。压缩包只是
  **传输形态**：平台解包、取出 `subpath` 指定的那个文件，**包内其余文件不下发**。
  所以**需要同包辅助程序或运行时读同包 `lib/` 的工具，v1 不支持**——请打成
  自包含二进制。需要跑包管理器（npm/pip/apt）的安装属命令式领域，走 script
  （ARCA-only）——与「机制层操作不进 manifest」同一条原则。
- **`digest` 强制**：平台代为分发**可执行物**，供应链必须钉死。它算的是**取回来
  的源对象**（单二进制即该二进制，压缩包形态即整个包），同时是收敛判断的依据
  （连同 `subpath`：同一个包换取另一个文件是真实变更）。
- **`md5` 由平台补，不是用户字段**：物化之后，平台对最终那一个文件计算 MD5 并
  写进交付契约，供引擎在落地前校验字节完整性（teclaw 侧的字段定义见
  `teclaw-cli-contract.zh-CN.md` §3.2/§3.3.1）。用户侧的钉扎手段仍然只有
  `digest`（sha256）。
- **交付的是一个自包含的可执行文件**：平台不下发同包的其他文件，需要同包
  辅助程序的工具请打成静态二进制（同上一条）。
- **落点归引擎，不归平台**：平台按**命令名**调用引擎的 `install`，由引擎决定
  目录、置可执行位、并把它暴露给 agent——这一切在那一次调用内完成。后端**不
  知道**工具落在哪里，两个方向上都没有容器路径穿过这个边界；平台也不发
  `chmod`、不跑 shell 命令。各引擎的目录常量记在
  `engine-requirements.zh-CN.md`。
- **v1 里 agent 怎么找到工具（重要，且是一项已知代价）**：早先此处写的是
  「平台保证工具在 agent 进程的 PATH 上、用户不感知物理路径」。**那是不准确
  的，现已更正**：v1 不做 PATH 注入。工具落点由默认技能集里的一个 skill 告诉
  agent，agent **以绝对路径调用**。
  代价要说清楚：`mycli --help` 这样直接敲命令名**不工作**；每次调用都依赖那个
  skill 被读到；一个脚本内部 shell 调同目录的另一个工具**也找不到**。
  之所以敢把 PATH 推后：把目录加进 PATH 是**引擎侧**的改动，不牵动 schema、
  管理 API、`ac_bot_cli_tool` 表或 artifact 契约中的任何一个字段——真做的
  时候，本节这段描述是唯一要改的东西。
- **用法认知不归本类目**：安装只保证「这个 bot 有这个命令」；模型如何知道并
  正确使用它，走用户自己声明的 identity（`TOOLS.md` 是合法类型）或配套
  skill——`bcs-cli` 的「二进制 + SKILL.md」双件套即推荐姿势。
- **能力门控**：ARCA 系与 teclaw 均支持；desktop 与未知引擎拒绝。ARCA 走引擎
  的 CLI 端点装进运行中的容器；teclaw 由**编排出的 artifact 承载**
  （`cli_tools` refs 指向平台在对象存储里的那份副本），没有单独的上传调用。
  artifact 的 `schema_version` **保持 4**——`cli_tools` 自 v4 起就是可选字段，
  平台开始填它不构成契约破坏（详见 `teclaw-cli-contract.zh-CN.md`）。

## 4. 变量替换

`source` URL 与 `script` 环境中可用一小组平台注入变量（契约的一部分，随
`schema_version` 版本化）：

| 变量 | 含义 |
| --- | --- |
| `BOT_ENGINE_TYPE` | 当前引擎类型 |
| `BOT_ENV` | 环境（dev/prod/…） |
| `BOT_TENANT` | 租户标识 |
| `BOT_ARCH` | 目标 CPU 架构；当前解析为常量 `amd64` |

> **命名是 `BOT_*`，不是 `OCB_*`。**`OCB` 是内部代号，只出现在内部机件上，
> 从来不是面向用户的命名空间；写 `${OCB_BOT_ID}` 会被 `PUT` 拒绝。前缀保留
> 是必要的——它们会作为环境变量注入 `script`，不带前缀的 `${ENV}` 会跟脚本
> 作者自己的变量撞车。`BOT_ARCH` **现在就实现**（而不只是占个名字）：将来
> 机群若变成混合的，改的只是这个值从哪来，不改 schema、用户什么都不用重写。

> **没有 `BOT_ID`。**上表里每个变量都是**机群**的属性——环境、租户、引擎、
> 架构——这正是一份文档能被多个 bot 复用的原因。bot 标识不是：它在创建时生成
> （日期 + 8 位随机字符），调用方并不能指定，所以在 git 仓库里准备内容的作者
> 根本无从得知。真要按 bot 区分的内容，写在那个 bot 自己的 manifest 里、直接
> 写字面量即可。`${BOT_ID}` 和任何未知占位符一样会被 `PUT` 拒绝。

- manifest 中以 `${BOT_*}` 占位、apply 时替换；仅允许白名单变量，未知占位
  报错。
- **替换发生在取源之前、也在凭证的前缀授权之前**（§2.1），所以替换出来的
  URL 逃不出 `allowed_prefixes`。
- script 中以环境变量注入（注意：#935 的 base64 封装保证 BaaS
  `_safe_format_hook` 的 `{token}`/`{client_id}` 替换不会触碰脚本体，
  `${BOT_*}` 在脚本里就是普通 shell 变量展开）。

## 5. 限额（建议值，评审定稿）

| 项 | 建议上限 |
| --- | --- |
| 配置清单文档总大小 | 64 KiB（script 部分另按现状 24 KiB） |
| 每类别条目数 | 50；能力内 Skill / 显式 MCP 各共享 50，普通集最多 50 |
| `content` 内联单条 | 64 KiB |
| `source` URL 单条 | 2048 字符（与 provenance 列宽一致；PUT 时拒绝——长度是准入可见的，不是取完后才该知道的） |
| fetch 单条目 | skills zip 100 MiB；resources 文件 100 MiB；identity 1 MiB；cli_tools 单工具 200 MiB |
| resources 目录条目 | 单归档 200 MiB；解包后 500 MiB；单归档文件数 5000 |
| 单次 apply fetch 总量 | 500 MiB（目录条目计解包后大小） |
| fetch 超时 | 单条 60s；单次 apply 总预算 300s |

超限在 PUT 时能校验的（文档大小、条目数、内联大小）当场拒绝；只能在
fetch 时发现的（远端内容大小）按 `on_fetch_failure` 处理并记入 apply
report。

## 6. 非目标（v1 明确不做）

- **机制层文件操作**：不提供「往任意路径写文件」的条目类型。资源均以逻辑
  名/类型声明，物理位置永远是引擎的决定。
- **内联 secrets**：manifest / script 体内与 source URL 中不得出现任何
  凭证；私有源鉴权一律走凭证引用（§2.1），secret 只存在于租户凭证存储、
  写后不可读回。
- **`engine_ext`**：不可经 manifest 读写。
- **删除**声明 ≠ 删除资产：`DELETE` 整份文档什么都不删（§1）。但要分清
  ——**被声明的类别，其区域内未被声明的条目会在 apply 时被移除**（§1 的
  覆盖语义），包括通过界面装上的。清单不做的是「级联删掉未被任何类别覆盖
  的用户资产」。
- **`apply_once` 逃生舱**：v1 保留字，写入即拒（§2）。
- **teclaw 的 script**：不支持，且不承诺未来支持（需 teclaw 侧出现容器内
  执行通道后另行评估）。

## 7. 尚未开放的构造

**规则：这个面绝不接受它 apply 不了的东西。**下面这些在本文里表达得出来，
但没有对应的物化器/解析器，因此 `PUT` 会明确拒绝——不会被静默忽略，也不会
「先存着以后生效」。往词汇里加东西的人，要么在这张表里加一行，要么把 apply
它的代码一起加上。

| 构造 | 为什么还不能 apply | 何时解禁 |
| --- | --- | --- |
| 类别 `engine_config`（§3.4） | 按跨引擎确认的结论移出第一期，至今没有物化器 | 其物化器回来时 |
| `skills` 条目用内联 `content` | skill 是一个**包**（SKILL.md 加上它引用的文件），一段内联文本成不了包 | 不计划 |
| `cli_tools` 条目用内联 `content` | 同理，它是一个**可执行文件** | 不计划 |
| `mcp` 条目的任何来源字段 | mcp 条目是注册表引用（`server_code`），根本没有来源轴 | 不计划 |

**已经解禁的**（早期版本的本表曾列出它们）：类别 `cli_tools`（§3.7）本身；
`from` 指向命名源；**`git` 源**——现在对 `identity` / `skills` / `resources` /
`cli_tools` **四个类目全部可用**，`resources` 的 git 那条路正是本轮接通的
（见 `specs/2026-09-08-manifest-source-protocols/`）。

**源支持是「类别 × 协议」的矩阵，而这张矩阵现在是代码里的一张表**
（`core/bot_config_manifest/support_matrix.py`）：`PUT` 校验器的拒绝理由与
capabilities 端点发布的理由是**同一个字符串对象**，且有一个测试逐格发真实
`PUT` 断言两者一致。完整那张表见 `user-manual.zh-CN.md` §2.1。

| 类别 | `content`（内联） | `oss` | `git` |
| --- | --- | --- | --- |
| `identity` | ✅ | ✅ | ✅ |
| `resources` | ✅ | ✅ | ✅ |
| `capabilities` 中的 Local Skill 包 | ❌ 不是包 | ✅（强制 `digest`） | ✅ |
| `cli_tools` | ❌ 不是可执行文件 | ✅（强制 `digest`） | ✅（**不需要** `digest`） |
| `engine_config` | —— 没有物化器，整个类别被拒 | | |

**写客户端的人：能力表是唯一的事实来源**——先
`GET /openapi/v1/bots/{bot_id}/config-manifest/capabilities`，它与 `PUT`
的判定是同一个函数，不会出现「声称支持而随后拒绝」。该响应现在除了原有的
`constructs` 数组，还带一个 `source_matrix`：**每个（类别，协议）组合一行**，
这是扁平的 `constructs` 结构上表达不了的问题——而表达不了，正是本轮五个缺陷
的共同根源。


能力发现的 `constructs` 与 `source_matrix` 只遍历当前执行类别，Skills/MCP
历史枚举仅保留解码。`source_matrix` 说明 Local 包传输；共享 Repo 引用支持
不能从 Git 传输支持推断。`skill_references` 单独列出 `package`、`repo_path`、
`skill_uuid`、`skill_code` 的 `supported` / `reason`，PUT、创建校验与 compiler
复用同一判断。DeepSeek Harness 当前仅支持 Local/Repo，Center 引用会明确拒绝。


能力发现响应片段（支持与否以实际 Bot/engine 为准）：

```json
{
  "skill_references": [
    {"reference": "package", "supported": true, "reason": ""},
    {"reference": "repo_path", "supported": true, "reason": ""},
    {"reference": "skill_uuid", "supported": true, "reason": ""},
    {"reference": "skill_code", "supported": true, "reason": ""}
  ]
}
```
