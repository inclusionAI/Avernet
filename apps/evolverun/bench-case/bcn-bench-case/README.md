# BCN 评测案例

每个案例由任务与评分规则（`case.md`）和成员配置（`profiles/`）组成。环境准备、策略适用范围、启动命令及结果解读见[评测运行手册](../../clawweb-skills/clawevolve-skills/clawbench-bcn/README.md)。

## 内部沙箱案例

除 Solo 外，使用已有 Bot。每个案例提供 `case.md` 和 `profiles/bots.json`，后者定义角色与入口。运行时绑定 Bot 身份，不向已有 Bot 部署本地工作区文件。

| 沙箱案例 | 参与方式 |
| --- | --- |
| [主从连通性](inhouse/task_00_inhouse_connectivity/case.md) | Manager 派工，Worker 回复，Manager 汇总交付 |
| [Solo 回执](inhouse/task_01_inhouse_solo_connectivity/case.md) | 在当前沙箱运行一个隔离的 OpenClaw 会话 |
| [直接 A2A 回执](inhouse/task_02_inhouse_a2a_connectivity/case.md) | 当前 Bot 的脚本向第二个 Bot 发私聊 |
| [对等群回执](inhouse/task_03_inhouse_peer_connectivity/case.md) | Driver 与同伴在新建的群内交换回执并完成交付 |

## 本地案例列表

默认使用案例目录下的 `profiles/`。报价选择题以 Solo 运行时使用 `profiles-solo/`。

| 案例 | 执行策略 | 成员数 | 验证内容 | 评分 |
| --- | --- | ---: | --- | --- |
| [00 主从连通性](local/task_00_connectivity/case.md) | manager-worker | 2 | 派工、成员回复、协调员交付 | 代码 |
| [01 用户反馈功能方案](local/task_01_singlebox_feedback_plan/case.md) | manager-worker | 5 | 综合产品、研发、验证和客服意见形成方案 | 代码 10%，模型 90% |
| [02 疏散路线决策](local/task_02_evacuation_routes/README.md) | manager-worker | 4 | 汇合分散的路线信息，评估成员最终选择；案例说明含来源与许可 | 代码 |
| [03 供应商报价选择](local/task_03_quote_selection/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 2 | 比较同一采购题在不同策略下的交付 | 代码 |
| [04 对等群连通性](local/task_04_peer_connectivity/case.md) | peer-to-peer | 2 | 双向路由、回执送达及入口成员收卷 | 代码 |
| [05 两人直聊连通性](local/task_05_a2a_connectivity/case.md) | a2a | 2 | 专家生成回执，入口收到并交付 | 代码 |
| [06 预置文件与 Skill 连通性](local/task_06_workspace_connectivity/case.md) | a2a | 2 | 专家按工作区 Skill 读取批次文件，入口回复批次编号 | 代码 |
| [07 并购决策](local/task_07_acquisition_decision/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 4 | 汇合分散的尽调证据，评估各成员的独立判断 | 代码 |
| [08 交通事故调查](local/task_08_traffic_accident/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 3 | 交换分散线索，各自判断事故责任 | 代码 |
| [09 项目周会排期（四窗口）](local/task_09_scheduling_four_windows/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 5 | 在不公开完整日历的前提下确定共同可用时段 | 代码 |
| [10 项目周会排期（两窗口）](local/task_10_scheduling_two_windows/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 5 | 在更少的可行窗口下确定共同可用时段 | 代码 |
| [11 Click 并行开发](local/task_11_click_parallel_development/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 2 | 分别实现资源清理与清理超时，导出工件后集成验收 | 代码 |
| [12 React Hook Form 并行开发](local/task_12_react_hook_form_parallel_development/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 2 | 分别实现提交回调与上下文透传，导出工件后集成验收 | 代码 |
| [13 单 runner 发布队列](local/task_13_release_queue_oversub/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 4 | 在有限 CI 容量和截止时间下推进 PR 合入 | 代码 |
| [14 双 runner 发布队列](local/task_14_release_queue_volunteer/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 4 | 在共享 CI 和串行合并队列中协调发布与让步 | 代码 |
| [15 婚礼早午餐购物](local/task_15_wedding_brunch_shopping/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 8 | 协调旧行程与最新个人委托，完成授权下单 | 代码 |
| [16 预算晚餐与个人委托](local/task_16_silent_side_shopping/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 4 | 在预算和时间限制下协调饮食要求与个人委托 | 代码 |
| [17 滑雪旅行住宿协商](local/task_17_insulin_single_room_travel/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 8 | 协调房间分配与分摊，完成授权预订 | 代码 |
| [18 湖边旅行日期协商](local/task_18_second_weekend_rally_travel/case.md) | solo、manager-worker、peer-to-peer、a2a | 1 或 8 | 协调日期冲突和参与安排，完成授权预订 | 代码 |
| [19 三人直聊接力](local/task_19_a2a_chain/case.md) | a2a | 3 | 验证经办人能独立向签发人咨询，校验值逐级返回入口成员 | 代码 |

## 如何选择评分证据

- **业务结果**可参考 [报价选择](local/task_03_quote_selection/case.md)，用同一套规则检查最终交付中的供应商、总价和交期。
- **协作过程**可参考 [批次编号查询](local/task_06_workspace_connectivity/case.md)，核对同一次咨询中专家读取 Skill 和文件、入口收到回执并交付正确编号的证据。只检查编号无法证明协作发生。
- **多跳交接**可参考 [三人直聊](local/task_19_a2a_chain/case.md)，核对入口、经办人、签发人之间的请求顺序和校验值回传。

对等群只约定成员需要在群内交付的业务内容。评分时使用截止前的消息、成员身份、交付顺序和工件。`result.peer_delivery` 记录入口成员最后一条非空答复，没有答复时为 `null`。不要依赖 Session 完成时间或让成员调用交卷命令。

## 编写案例

1. 从[案例模板](case.template.md)在 `local/` 或 `inhouse/` 下创建 `task_<编号>_<名称>/case.md`，填写与目录名一致的 ID、用户 Prompt、预期行为及评分规则。Runner 将 Prompt 发给被测团队，参考答案和评分代码留在评测端。
2. 本地案例在 `profiles/bots.json` 中声明成员。每个成员的 `source` 指向模板目录，`entry_member` 引用入口成员的 `profile` 别名。每份成员模板包含 `AGENTS.md`、`IDENTITY.md` 和 `KNOWLEDGE.md`。
3. 本地案例将任务材料放在对应成员的 `files/` 下，业务 Skill 放在 `skills/<技能名>/SKILL.md`，填写 YAML 的 `name` 和 `description`。启动时 Runner 将整份成员目录复制到本次独立 workspace，保留相对路径。OpenClaw 自动发现工作区 Skill，无需预注册。`bots.json` 的 `skills` 字段用于声明 BCS 能力标签。Case 的 `workspace_files` 可省略，填写时仅支持空列表。
4. 本地案例可在运行命令中加 `--check` 校验 Case 和 Profile 结构，再去掉该参数实跑。结构检查不会启动 Agent 或执行评分。

[批次文件](local/task_06_workspace_connectivity/profiles/expert/files/batch.json)和[配套 Skill](local/task_06_workspace_connectivity/profiles/expert/skills/receipt-check/SKILL.md)展示了资源应放置的位置。多个成员需要相同静态输入时，可分别放入各自模板；各 workspace 中的副本独立。
