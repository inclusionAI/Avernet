# 在 OCB 建 RSI 预发流水线

**只新增两条 OCB 流水线；流水线数不是产物数。** Backend 控制面使用原 Backend 镜像定义和发布流水线，随本次代码重新构建部署；Gateway 和 Frontend 也沿用各自发布。不要另建 Evolution 控制面应用。下面是建议的平台配置，而非已创建的任务。

| 新建流水线 | 触发与产物 | 不做什么 |
|---|---|---|
| `rsi-execution-release`（维护者） | `agent` job 构建、推送并独立部署 execution-agent。首次或沙箱运行时/SDK 升级时，另选同一条线的 `base` job，用干净的 ARCA terminal 基座生成插件共用的 RSI 运行时，记录不可变 digest。两个 job 独立，无需每次都跑。 | `base` 只是插件的 `FROM`，不部署；`agent` 本身不是插件的基座。 |
| `rsi-plugin-publish`（协作者） | 从受保护的插件列表选择一个 `UNIT`。每次只构建该插件一张镜像，校验后按类型登记。策略和评测各自版本、digest、回执和发布权限独立。 | 不把两类插件打进同一镜像，不重发 Backend 或 agent。 |

**首次最短路径：** 发布新 Backend/Gateway 等既有应用 → 第一条线构建 `base` 和 `agent`，部署宿主但暂不开放领单 → 第二条线先后选 `persona-strategy`、`persona-evaluator` 各跑一次 → 用这两个 digest 探测 ARCA，成功后才给测试 Bot 放行。后续若只改一个插件，只触发第二条线一次。给出的 OpenClaw 镜像流水线仅作构建组件参考，不是新增的服务或必选基础镜像。

## 1. 构建（同一模板，独立产物）

以用户已有的 x86_64 `docker-image-build` 任务为基础，将 [build.linkex.yml](build.linkex.yml) 作为上述两条**私有**流水线的构建 job 模板（不含部署或登记 job）。选择 Linux x86_64 构建节点；job 名本身不约束架构。由受审 job 映射为每行固定 `UNIT` 和独立的 `TARGET_IMAGE`（完整仓库名但不含 tag），所有参数由流水线管理员固定，不允许触发人输入任意 shell 文本。为对应仓配置最小推送权限和 Secret，`BEFORE_SCRIPT_IMAGE` 使用可信 Linux 构建工具镜像。不要把镜像仓密码当作 ARCA API key。

| UNIT | 必填输入（镜像均为 `registry/repository@sha256:…`） | 去向 |
|---|---|---|
| `base` | `ARCA_TERMINAL_BASE`：平台认可的干净 envd 镜像；`UV_BASE`：含 `/uv` 的固定 uv 镜像 | ARCA RSI 基础镜像；记下 digest 供以下四个插件使用，不作为服务部署 |
| `agent` | `PYTHON_BASE`：可运行现有宿主 Dockerfile 的 Python 3.12 slim；`UV_BASE` | 部署到能访问 Backend 与 ARCA 的**独立预发服务**，不是 Backend 里的进程。保持镜像默认入口 |
| `persona-strategy` / `persona-evaluator` | `RSI_ARCA_BASE`：第一条线 `base` 产物的目标 digest | 分别推入策略/评测授权仓，零模型冒烟 |
| `meeting-strategy` / `meeting-evaluator` | 同上；后者额外固定 `IFEVAL_INPUT` 为 beforeScript 容器可读的原始数据文件路径 | 会议 Skill 修改 / IFEval，仍是两张镜像 |

- checkout OCB 本次提交且初始化 `submodules/avernet`；[prepare.sh](prepare.sh) 核对实际 checkout 与 gitlink SHA，只从 Git 导出选中的源码到全新 `./rsi-context`。不修改 OCB、不 checkout 浮动 `dev`，不使用原 OpenClaw 准备脚本或其 `.external`。`agent` 的生成 Dockerfile 显式选择 `execution-agent`，不会误部署 `evolution serve`。
- ARCA 基础构建在**同一个 terminal 基础镜像**中安装固定 CPython 3.12.12、按 `uv.lock` 安装 SDK，再复制运行时到同一基础镜像的干净 final stage。需要该基础为 Linux/glibc、兼容 uv 管理的 CPython，构建网络可取得锁定依赖及解释器（或提供受信私有镜像代理）。继承基础镜像自己的 USER、CMD、ENTRYPOINT。不能用普通 Python 镜像代替 envd，也不默认复用含 Bot 运行环境、存储配置或凭据的成品。**镜像构建成功不证明 envd 能在平台响应**。
- 新插件的 Python 源码、manifest 和锁定依赖属于自己的镜像；有依赖先在其 Dockerfile 安装并做 import 检查。这里的六个 `UNIT` 是已支持的示例，不从可变参数执行任意协作者目录。添加新协作者目录时，扩展受审的构建映射、fixture、发布命名空间和需要的运行 profile。
- IFEval 数据不入 Git：在私有 runner 装载制品或从受信 google-research checkout 执行 `git show 26d8ccdab6fec61b5c83ad6327ea8bda9e580288:instruction_following_eval/data/input_data.jsonl > "$IFEVAL_INPUT"`。prepare 校验 SHA-256，数据缺失/不符阻断；不要用最新题库替代。确认部署允许分发该数据并保留许可证。
- 模板使用无斜杠的时间戳 tag；仓库禁止覆盖。发布后从**目标仓回执**获取完整不可变引用，记录 OCB SHA、Avernet SHA、unit、tag、digest。你给的任务是直推目标 ARCA 仓：可跳过二次同步。若实际使用中转仓，等同步成功，再从目标仓取 digest。不可仅拿源 digest 或 tag 登记。

## 2. 插件的两个后置任务（不能在 Docker build 中登记）

在同一插件发布线中，策略和评测按受保护的 job 分支分别串联以下两个**必须成功**的步骤。登记 job 只绑定本类型的 Secret；不把两种 token 同时注入共享 job，也不向可修改插件脚本的构建环境暴露 token。平台已有组件只确认了 build；后置步骤使用本团队可用的受信 shell/制品传递组件，不依赖假定的 `docker-image-build` 输出变量。`TARGET_DIGEST_REF` 从本次构建的目标仓结果绑定；`PLUGIN_SHA` 从同一构建记录绑定，不接受用户自由输入。两个环境都从同一受审 gitlink 取得 SDK（例如在 Avernet 根执行 `uv sync --project apps/evolution --frozen --no-dev` 并将 `apps/evolution/.venv/bin` 放入 PATH）。

1. **验证 runner**（Linux amd64，Docker，只读拉镜像，无 publisher/宿主凭据）。cwd 为 OCB checkout 的 `submodules/avernet`。执行：

   ```sh
   set -eu
   bash apps/evolution/deploy/arca/verify-plugin.sh "$UNIT" "$TARGET_DIGEST_REF" "$PLUGIN_SHA" > release.json
   ```

   仅在退出码 0 时归档 `release.json`。脚本按 **最终 digest** 拉取镜像，核对架构、源码 SHA 标签和镜像内 manifest 的字节，再在断网、只读容器中实际验证策略补丁或父/候选评分。meeting 使用合成模型回答，不产生模型费用。

2. **登记 runner**（新工作区、无 Docker、无不受信构建脚本）。只取上一步同一运行的受保护 `release.json`，加载受信发布代码；注入 `BACKEND_INTERNAL_ORIGIN` 和按类型分离的 `PUBLISHER_TOKEN`。策略任务类型固定为 `strategy`，评测任务固定为 `evaluator`，例如：

   ```sh
   python apps/evolution/deploy/arca/register.py strategy release.json
   # 评测登记 job 改为 evaluator；两者绝不共用 token。
   ```

   `201` 新登记，`200` 原样重试，`409` 版本冲突须升版，不能覆盖。成功后刷新 Bot 的 Gateway 目录/RSI 面板即可选配，**无需重启 Backend 或宿主**。切换能执行的 digest 对是独立的预发准入变更。

## 3. 验证顺序与边界

1. **Avernet 功能分支**：跑 contracts、Backend SQL/权限/候选与 UI 测试；可直接在该 SHA 构建并执行镜像内 fixture。OCB 只认已合入 dev 的 gitlink 时，功能分支测试不宣称是 OCB 制品。不要为了测试改公共 dev 或 OCB gitlink。
2. **真实合成探针**：具备目标策略/评测 digest、固定模板和执行面服务身份后，在 execution-agent 镜像里运行 `python -m avernet_evolution.plugins.persona_probe arca`；核对三次创建、精确镜像、终端输出及销毁。不需浏览器 Cookie 或真实 Bot。未通过前不开放领单。
3. **真实预发 Bot**：按 [预发手册 §2、§4–6](../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md) 配置 DDL、身份、隔离和单 Bot 放行，走 Gateway → Backend 入队 → agent 领单 → ARCA → evidence/候选。先验 persona，再验有预算的 meeting（完整路径 17 次沙箱和最多 17 次模型调用）。核对 active 未改、沙箱均已销毁后才算通过。无需把此分支提 PR 的动作交给流水线。
