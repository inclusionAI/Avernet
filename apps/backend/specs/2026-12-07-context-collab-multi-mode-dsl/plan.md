# 多协作模式 DSL：分阶段实施与验证计划

状态：**公共可选引擎已实施，本地验证与部署边界见 [实施记录](implementation.md)**。主方案：[spec.md](spec.md)；基线证据：[research.md](research.md)。

## P0：锁定兼容基线与协议

- 建立旧 ProductProfileService 的 name/stages 位置调用、同名返回、候选技能通知、默认 composition、config@1/@2、查询/交互/报告/G2 及持久化回归基线；collaboration=None 的旧定义路径必须保持原结果。
- 复用现有 ProductProfileServiceProtocol / API re-export / HTTP 路径，在 create_product_profile 与 create_product_collet 各增加 keyword-only collaboration=None；定义模板/DSL 参数、产品键、绑定和可选 request_id，Profile 默认/Collet 覆盖矩阵及结果判别分支，不新增产品 API/路由。内部声明模板仓库/受控管理命令、L5 IR/执行端口及 L4 Task/Handoff/skill 报告协议。
- 定义平台 HandoffSkillBindings 的四个配置槽位、精确版本/操作协议与配置快照；模板/DSL/renderer 不硬编码实际 skill 名称。
- 明确 `max_rollout_num` 为根候选数上限；初始数量默认取上限；successor 有独立总预算。
- 确认首棒 open、group、planner 与 skill 的真实可用能力；缺失时准入失败，不用旧执行器降级。
- 更新实现涉及的 Context Boundary、API re-export 和契约测试映射；本 spec 不等于已接受 ADR。

完成条件：统一入口的增量输入/结果、继承/覆盖矩阵及契约测试冻结；旧调用方式和 codec 样例保持原结果，无新增产品 API。

## P1：纯编译与模板注册

- 实现四个不可变系统模板初始化定义和产品自定义模板的同一 DSL/参数校验；按 origin/产品归属/key/version 精确选择；内存定义仅用于校验/测试与显式安装，不作线上执行 fallback。
- 实现非 eval 的表达式 parser、规范 AST、结构化参数展开、类型/能力/预算检查与确定性 digest。
- 实现 config@3 独立 codec 与 CollaborationOptions 的模板/DSL 选择；沿现有方法写入，stages/绑定双 authority 拒绝。冻结产品键、模板精确引用、输入/编译结果及逻辑 skill 协议；Collet 覆盖另存基础 Profile 来源与有效定义、不改 Profile，实际 skill 在准入冻结。
- 支持 seq、parallel、map、swarm.stage_body 的嵌套组合；拒绝无界/错误类型组合。

完成条件：语法、类型、无效参数、资源上限及恶意输入测试；同一模板展开与等价自定义 DSL 得到同一规范语义。

## P2：兼容增量存储与引擎隔离

- 对真实 schema 做只读核对，再编写带列注释的 MySQL/OceanBase 兼容增量迁移和新安装 schema；不重复创建现有 Task 表。
- 新增 `ac_context_collab_collaboration_template` 系统/产品自定义模板共用表（origin、非 NULL owner_product_key、命名空间联合唯一键）及 dispatch 表；Task 增量字段、Stage active-task 指针、Collet/Profile 执行引擎标识及 rollout lineage 字段。
- 实现统一模板仓库及两类管理授权、ONLINE 精确 origin/owner/key/version/digest 选择、产品模板 DRAFT 校验/发布与四系统模板显式原子安装；同命名空间唯一键同摘要幂等，不同摘要冲突；不启动/请求自动 seed、不代码 fallback，系统安装不触碰 product_custom 行。
- 验证来源/产品归属组合及身份不可变、同名模板显式选择、跨产品隔离、模板 ONLINE 后不可变、新版本、下线、Profile 完整定义快照与旧实例继续读取的边界。
- 在现有 Event 上实现新命名空间下的编排 journal/receipt/lease；通过唯一逻辑事件键与 CAS 确保幂等，不用进程内字典恢复。
- 统一门面接入新内部适配；旧仓库/worker/G2 排除 DSL Collet，新仓库拒绝旧实例。不能用 Profile.engine 推断 Collet.engine，覆盖实例也必须隔离；旧行不填充新状态。
- 在既有 create_product_collet 新分支一次事务创建 N 根、各自输入及首批就绪 Stage/Task/dispatch intent；有 collaboration.request_id 的同请求重放不增根，无键独立调用不假设去重。

完成条件：真实 SQLite 集成测试覆盖迁移前旧数据读取、事务回滚、跨域拒绝、并发创建与读一致性；另在目标数据库验证 DDL 与锁，不能拿 SQLite 通过代替。

## P3：先交付新引擎 workflow 纵切

- 新 L5 引擎、显式 worker 生命周期、预算、lease/fence、dispatch 预留/发送/落 route、报告/验收/人工审核。
- 新 L4 TaskHandoffPayload → 纯文本 renderer → 现有 L1 delivery capability 的窄 adapter。
- 实现四类 skill 名称/精确版本配置、受控解析与能力校验；同一 revision 的绑定在 Collet/dispatch 冻结，文本从 Payload 取值；配置改名只影响新 Collet，动态 Bot 投递前复核可用性。
- 同目标失败仅增 dispatch；目标变化才增 Task；UNKNOWN 经实际 provider reconcile，不能自动重发。
- 在既有 query_collet_rollout 内按实例 engine 分流：DSL False 返回各根 heads、True 返回全部历史；旧实例保留原行为/默认值。原 response codec 显式支持 DSL 判别结果/null current 指针，不新增 view/cursor/API。

完成条件：新 workflow 多根并行可恢复；旧 workflow 不产生新 Task/dispatch 行；首次发送前后崩溃注入、过期回报和文件产物契约测试通过。

## P4：relay_central / relay_distributed / open_discuss

- 中心 planner 输出 typed StageProposal；当前 worker 通过新 skill 提交 typed NextStageProposal；二者都经平台校验后落库。
- 公开招募的发布/申请/准入/超时与 receipt；group roster、每成员 delivery 与 completion policy。
- 分布式首棒使用 open admission 的真实选中人；禁止 swarm 再随机选一次。
- single roster fan-out 到各自 Stage/Task；group 一个 Stage/Task、多个成员 delivery；group 重试的 accepted-member 证据显式继承。
- 新报告/接力 skill 的发行、授权、激活与版本检查单独按 Skill Center 规则实施。

完成条件：四模式均有无外网的 recording adapter 契约测试及一条失败路径；真实 provider 的招募/群聊/Agent/skill 验证单列，不虚构在线能力。

## P5：交互、恢复、灰度与交付知识

- rollout 总体干预：链内新 successor；Stage 精确干预：新 Task，不生新 rollout；下游依赖失效传播、过期提案 fence。
- 两个并发干预、重复 next、stop/迟到回报、group 部分投递失败、预算耗尽、root head 失败/运行中的查询回归；覆盖两个创建方法的省略/None/模板/DSL、默认继承/完整覆盖不回写、同名冲突、stages 条件校验、跨产品拒绝与原 URL/结果兼容。
- 覆盖配置改名后的新旧 Collet/attempt/successor、上报同 skill 或分离 skill、缺配置/协议不兼容/名称冲突与模板缺行/跨域/摘要冲突测试；覆盖 origin 必填/无效组合、非 NULL owner 唯一性、跨产品列表/record ID 访问、同名不同来源及管理权限隔离。
- 新 supervisor 经现有门面的查询/交互分支操作多根；审核/Stage 明细同步按真实实例 engine 分流。旧 G2 保持旧行为，共享纯规则须有协议适配，不共享旧 current 指针解释。
- 灰度前核验协作模板表、两类来源/产品授权、四系统模板及 skill/真实能力；最后开放现有创建方法的 collaboration 分支（含 DSL Profile 继承和旧 Profile 本次覆盖）。停新写后保留模板历史、新 reader、dispatch reconcile/cancel worker 与旧执行路径。
- 推广已验证契约到 owning README/Context Boundary、存储契约、API schema、运维说明；spec 附真实执行/合入/集成/部署证据。

完成条件：验收矩阵完成，目标数据库验证、真实外部链路与未验证项分开记录；没有运行态迁移或旧默认值变化。

## 设计期建议的实施验证命令（2026-12-07 未执行）

以下保留设计期建议；2026-12-08 的实际命令、路径和结果见 [实施记录](implementation.md)。
从 `apps/backend/` 执行；设计期尚未创建 DSL suite：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/core/task/context_collab/multi_rollout \
  tests/community/repository/task/context_collab/product_relational

DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/architecture

# 实施现有 HTTP 请求/响应的增量契约后运行完整快速 HTTP gate；最终保留完整 CI。
bash scripts/ci_test.sh
```

新端口增加 consumer↔Protocol happy/failure 契约测试，断言真实调用 recording/local adapter；持久化断言使用真实隔离数据库。外部 E2E 单独记录所用 revision、provider 能力与验收事实。


## 2026-12-08 进展（不是部署完成声明）

- P0/P1：已落地统一门面/HTTP 的增量契约、旧类型隔离、纯 parser/compiler、模板/配置 codec 和技能冻结协议。
- P2：已落地增量 schema、独立 SQL UoW/journal/receipt、四模板显式安装与产品模板管理、原子多根创建；SQLite/DDL 形状验证已执行，目标 MySQL/OceanBase schema/锁未验证。
- P3/P4：已落地新执行/worker/报告与四模式、宿主 Protocol/recording consumer 契约；未发行或激活实际技能，未运行真实宿主链路。
- P5：已落地 lineage/Task 干预、恢复/UNKNOWN 保护、engine-aware 读投影和 owning 文档；实际集成/灰度/部署尚未执行，全部验收矩阵不能一概勾选完成。
- 逐项命令和真实通过/失败结果见 implementation.md；本计划原“完成条件”继续用于尚未验证的集成工作，不因文档或局部测试通过自动关闭。
