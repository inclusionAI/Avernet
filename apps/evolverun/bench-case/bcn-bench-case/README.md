# BCN 评测案例

每个案例包含一份任务与评分规则（`case.md`），以及一套被测 Agent 的成员模板（`profiles/`）。首次验证成员间通信可运行两人直聊案例；验证文件分发与工作区 Skill 可运行批次编号查询；比较不同协作策略可运行报价选择。

## 内部沙箱案例

原生 Singlebox 的动态 OpenClaw Profile 要求 `AGENTS.md`、`IDENTITY.md`、`KNOWLEDGE.md`，启动时将它们复制到成员工作区。当前 in-house Case 只需 `case.md` 和 `profiles/bots.json`。评测 Skill 用成员清单绑定角色和入口，未约定 Agent 主动读取 Case 附带的这三个文件，也不会把它们部署到已有 Bot。

[in-house 主从连通性](inhouse/task_00_inhouse_connectivity/case.md)使用两个已有 Bot，通过代码和 LLM Rubric 评分。打包时将仓库 `inhouse/` 下选中的案例目录复制到沙箱包的 `bench-cases/` 下。

| 沙箱案例 | 参与方式 |
| --- | --- |
| [Solo 回执](inhouse/task_01_inhouse_solo_connectivity/case.md) | 在当前沙箱运行一个隔离的 OpenClaw 会话 |
| [直接 A2A 回执](inhouse/task_02_inhouse_a2a_connectivity/case.md) | 当前 Bot 的脚本向第二个 Bot 发私聊 |
| [对等群回执](inhouse/task_03_inhouse_peer_connectivity/case.md) | Driver 与同伴在新建的群内交换回执并完成交付 |

## 本地案例列表

下表列出案例设计对应的策略。除 Solo 报价案例外，均使用案例目录下的默认 Profile。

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

## 运行批次编号查询

在 Avernet 仓库根目录执行。首次使用请先完成[环境准备](../../clawweb-skills/clawevolve-skills/clawbench-bcn/README.md#环境准备)。Backend 和 BCS 已健康时可直接运行评测。

```bash
BENCH=apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/scripts/bench.py
CASES=apps/evolverun/bench-case/bcn-bench-case/local
python3 "$BENCH" run --mode local --strategy a2a --bench-dir "$CASES/task_06_workspace_connectivity"
```

用户问“这批货的批次编号是什么？”入口成员 lead 咨询 expert。expert 读取本地 Skill 和批次文件，返回编号，lead 随后向用户交付。该案例得 1 分要求评分器在同一次咨询中找到专家成功读取两个文件的记录，并核对回执送达和最终答案。

以下为一次实测输出节选：

```text
[10:39:04] 执行结果: completed
[10:39:05] 本次Bot已停止，端口退出检查通过
[10:39:05] 执行代码评分
[10:39:06] 执行=completed；评分=completed；得分=1.0
[10:39:06] evaluation-request.json 已就绪；等待独立评测 Agent 生成报告
```

终端会打印运行目录。查看 `result.json` 可确认本次得分，`artifacts/final.md` 保存正式交付，`artifacts/transcript.json` 可用于核对成员调用和回复。详细报告另行生成。四种策略的启动命令和评分状态见[运行手册](../../clawweb-skills/clawevolve-skills/clawbench-bcn/README.md)。

## 编写案例

1. 从[案例模板](case.template.md)在 `local/` 或 `inhouse/` 下创建 `task_<编号>_<名称>/case.md`，填写与目录名一致的 ID、用户 Prompt、预期行为及评分规则。Runner 将 Prompt 发给被测团队，参考答案和评分代码留在评测端。
2. 在 `profiles/bots.json` 中声明成员。每个成员的 `source` 指向模板目录，`entry_member` 引用入口成员的 `profile` 别名。每份成员模板包含 `AGENTS.md`、`IDENTITY.md` 和 `KNOWLEDGE.md`。
3. 将任务材料放在对应成员的 `files/` 下，业务 Skill 放在 `skills/<技能名>/SKILL.md`，填写 YAML 的 `name` 和 `description`。启动时 Runner 将整份成员目录复制到本次独立 workspace，保留相对路径。OpenClaw 自动发现工作区 Skill，无需预注册。`bots.json` 的 `skills` 字段用于声明 BCS 能力标签。Case 的 `workspace_files` 可省略，填写时仅支持空列表。
4. 用对应运行命令加 `--check` 校验 Case 和 Profile 结构，再去掉该参数实跑。结构检查不会启动 Agent 或执行评分。

[批次文件](local/task_06_workspace_connectivity/profiles/expert/files/batch.json)和[配套 Skill](local/task_06_workspace_connectivity/profiles/expert/skills/receipt-check/SKILL.md)展示了资源应放置的位置。多个成员需要相同静态输入时，可分别放入各自模板；各 workspace 中的副本独立。
