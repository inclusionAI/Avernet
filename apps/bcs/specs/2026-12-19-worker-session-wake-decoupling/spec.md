---
status: implementing
date: 2026-12-19
owner: bcs-dist-worker
---

# BCN Worker 会话唤醒与后台扫描解耦设计

**评审目标**　在 Worker 已就绪、分片归属有效且资源充足时，即使后台扫描尚未返回，一个无关冷会话也能开始接管。同一个会话同时只允许一个流程推进接管。Worker 退出时必须能找全这些流程。

对照基线为 Avernet `f7c8e733a3adf7b348129e2bd98ebea1b2f61cbf`。第 1、2 节描述基线与对照实验，第 3 节起描述设计。已完成本地运行时改造与定向回归，交付边界见第 9 节。

## 1. 两条工作发现链路

Gateway 通过 Inbox 受理输入。持久化的消息、已提交的消费位置和调度记录用于恢复工作。Worker 有两种途径发现需要处理的会话，正常请求只需其中一条先发现。

| 途径 | 如何知道该处理谁 | 需要解决的问题 |
|---|---|---|
| 定向唤醒 Wake | 分片监听器读到通知中的 SID，或本地冷会话定时器到期后发出同一种 SID 信号 | 已知目标时尽快调度 |
| 后台扫描 Scan | 周期性检查分片归属，分页读取持久化 `active` 索引，检查到期重试和未确认操作 | 通知丢失、重启、交接后仍能发现工作 |

```mermaid
flowchart TD
    Message["新消息通知"] --> Wake["定向唤醒 Wake"]
    Timer["已知冷会话的截止时间到达"] --> Wake
    Wake --> Check{"本地是否已驻留"}
    Check -->|已驻留| Processor["Processor 调度"]
    Check -->|未驻留| Probe["按 SID 探测工作"]
    Scan["后台扫描 Scan"] --> Probe
    Probe -->|驻留会话遗漏通知| Wake
    Probe -->|冷会话有工作| Acquire["确认处理权并恢复会话"]
    Probe -->|暂时安静且有未来截止时间| Timer
    Acquire --> Processor
```

**定时器是唤醒来源。** 例如下游没有返回消息，已知的任务截止时间仍需触发检查。驻留会话由 [Processor 事件循环](../../crates/services/bcs-dist-worker/src/processor/events.rs)检查截止时间。非驻留会话在探测到未来截止时间后可登记 `recovery_timers`，由[冷会话定时器](../../crates/services/bcs-dist-worker/src/recovery/timers.rs)到期调用 `signal_sid`，与[分片通知](../../crates/services/bcs-dist-worker/src/wake.rs)共用入口。扫描也能处理到期项。本地定时记录丢失时，持久化调度仍是恢复依据。

### 会话在内存中何时存在

1. **激活**。首次输入或本地释放后的新消息使冷会话成为候选。先检查 Checkpoint、未读输入及待恢复操作。只有确有需要时才加载冻结的 Session 配置、预留容量并调用 `acquire`。
2. **确认与恢复**。存储校验 `ShardClaim`，创建或读取 Checkpoint，必要时写入新所有者。`observe` 确认调度归属后才安装 `Recovering`。Processor 核对并重放已提交的 outbox，从已提交位置恢复监听，再开始新一轮处理。
3. **驻留与等待**。已驻留会话收到 Wake 可直接参与调度。等待未来截止时间的会话可以留在内存，归还执行许可。此时仍占一个会话名额。
4. **释放与重载**。没有待处理输入、截止时间或未完成操作时，调度结算成功即可取消监听并释放本地缓存。容量不足时可提前结算可安全释放的等待会话。新输入使旧结算凭据失效时必须重新检查。释放保留持久化状态，同一个 Worker 在同一个 owner epoch 下也可以再次加载同一 SID。

容量按单个 `WorkerRuntime` 计算。`sessions.len() + acquisitions.len() >= max_active_sessions` 即满，所有分片共用，默认上限 128。例子中 120 个驻留会话和 8 个在途接管已占满容量。结果未知的接管保留名额。纯通知、只读探测、未来定时器和未占位的重试不占名额。Processor 默认每轮并发 4，与会话容量分别计数。

依据见 [Worker 配置](../../crates/services/bcs-dist-worker/src/config.rs)、[Processor 配置与驻留状态](../../crates/services/bcs-dist-worker/src/processor/engine.rs)、[结算与释放](../../crates/services/bcs-dist-worker/src/processor/drive.rs)和 [Inbox 调度契约](../../crates/service-api/bcs-service-api/src/port/repo/distributed/inbox.rs)。

## 2. 为什么短暂的锁竞争会多等一个扫描周期

[WorkerRuntime::tick](../../crates/services/bcs-dist-worker/src/runtime.rs) 持有实例内的 `tick_guard`，跨越分片认领确认、历史重试、归属扫描、恢复分页和资源清理。[acquire_woken](../../crates/services/bcs-dist-worker/src/recovery/prefilter.rs) 使用 `try_lock`，让 Processor 无需排队等扫描结束。锁忙时它为符合条件的冷 SID 登记 `now + check_interval` 的重试。

`probe_eligible` 在到期前跳过该 SID。[扫描的重试处理](../../crates/services/bcs-dist-worker/src/recovery.rs)在轮首和有剩余预算时的轮尾选出到期项。前述独立冷会话定时器只驱动 `recovery_timers`，不会在 `retries` 到期时主动通知 Processor。因此锁释放和实际重试之间可以相隔很久。

### 可复现的对照时序

使用暂停的 Tokio 时钟，模拟存储和已就绪 Worker。将实验扫描周期设为 1,000 ms，连续两轮分页各延迟 195 ms，保证目标冷 SID 有未读输入、容量与 I/O 许可充足。公共 `WorkerConfig` 默认周期为 500 ms，本提案保持宿主配置。

| 相对时间 | 基线行为 |
|---:|---|
| 0 ms | Scan 开始读取其他分片的页面，持有 `tick_guard` |
| 130 ms | 收到目标 SID 的 Wake，抢锁失败，重试最早时间为 1,130 ms |
| 195 ms | 本轮扫描结束，重试尚未到期 |
| 1,000 ms | 下一轮开始，重试仍未到期 |
| 1,195 ms | 轮尾有剩余预算，首次探测目标 SID。自 Wake 起已过 1,065 ms |

已有隔离实验以收到 Wake 到首次探测的间隔为口径。扫描剩余 65 ms 时，基线测得 1,065 ms，**等待锁释放后定向重试**的对照原型测得 65 ms。将剩余时间改为 5 ms 时，两者分别为 1,005 ms 和 5 ms。若下一轮轮尾也早于重试期限，还会错过该轮。实验使用模拟存储，未测量真实服务延迟。

本稿选择的方案要求满足更强的顺序条件，即无关扫描仍被阻塞时，目标 SID 已发起 `acquire`。只在扫描结束后重试无法满足这条验收条件。两个对照原型的延迟数字不能用作新实现的测量结果。

## 3. 并发边界与职责

### 3.1 `tick_guard` 只协调扫描和退出

这里的“一轮”指一次 `WorkerRuntime::tick()`，与处理一条业务输入的 Session round 分开。正常 `run()` 循环会等待上一次 `tick()` 返回。公开的手动 `tick()` 也能由宿主调用，需要防止多个调用方同时推进同一批扫描状态。

| 持锁入口 | 保护的操作 | 与其他流程的关系 |
|---|---|---|
| `tick()` | 串行推进分片认领、成员和分片游标、恢复分页队列及重试轮转 | 防止两轮读同一页后覆盖彼此的进度。保留独立心跳续约 |
| `drain()` | 关闭新工作入口后等待当前扫描退出，接续确认在途认领和接管，再交接分片 | 还需等待独立接管流程让出推进权 |
| `quiesce_and_retire()` | 停止扫描，在退出时限内收拢本地操作，清理并注销当前实例 | 此路径不主动向指定 Worker 交接 |

`acquire_woken` 和 [异常接管诊断](../../crates/services/bcs-dist-worker/src/processor/acquisition.rs)移除对 `tick_guard` 的获取。扫描内部仍可发起会话访问，必须和 Wake 使用同一套 SID 规则。任何会话访问都不得反向等待 `tick_guard`。不在持有 Runtime 内存状态锁时等待远程 I/O、另一个锁或任务退出。

### 3.2 为什么还需要本地协调

[会话存储](../../crates/services/bcs-dist-store/src/coordination/session.rs)允许持相同有效 owner 的重复 `acquire` 返回 `Acquired`，使响应丢失后的确认可行。`expected_commit_seq` 保护业务提交，无法选择本地由哪个异步流程推进 `Acquire → Observe → Recovering`。仅在首次插入 `acquisitions` 时判重，还会留下扫描重试、诊断和下线流程同时推进已有记录的风险。

采用**乐观探测、原子占位与 Singleflight**。以同一个 Runtime 内的 SID 为合并键，同时校验完整的 `ShardClaim`。每个 SID 同时至多一个流程有权推进接管。不同 SID 只共用短时内存锁和既有资源预算。

| 本地状态 | 处理新提示的规则 |
|---|---|
| 已驻留 | 按现有 Slot 阶段处理。正在释放时保留待复查信号，禁止创建第二个 Slot |
| 已排队或正在探测 | 合并相同 SID 的提示。探测开始后到达的新提示置待复查标记 |
| 已有 `acquisitions` 记录 | 合并提示。仅到期且当前无人推进时才可认领原阶段，保留原始请求 |
| 未驻留、未接管 | 检查就绪状态、分片归属和退避期限后，进入有界的冷会话调度 |

只合并调度提示，所有 Inbox 输入仍按持久化消费位置顺序处理。

## 4. 一次冷会话访问

### 4.1 调度与资源

- Processor 优先处理热会话。冷 Wake 只提交 SID 给 Runtime 管理的后台循环，不在持有 `ProcessorState` 锁时等冷探测、接管或诊断。循环与 `run()` 的停止信号、异常传播及退出清理绑定，禁止为每次通知创建独立脱管任务。
- 复用有界信号队列的去重与唤醒语义。冷候选按 SID 入队、先进先出，队列上限为 `max_active_sessions`。同 SID 重复提示保留最早入队时间。溢出仅允许丢弃可由持久化索引找回的提示，记录溢出，禁止覆盖在途操作。热会话通知继续走原事件循环。
- 每个 Runtime 为定向冷 Wake 分配 **16 个并发名额**，由后台循环和手动驱动共用。每批最多取 `max_acquires_per_tick` 个候选，满 16 路时新提示留在队列，任意一路完成即可补位。名额覆盖探测、接管和调度确认，取消也会归还。无需等整批完成或等下一轮扫描。
- [访问许可](../../crates/services/bcs-dist-worker/src/scan_resources.rs)区分并发与速率。已知 SID 的 Wake 不占扫描 I/O 名额；Scan、重试和诊断仍使用扫描 I/O 名额。两者共享 Discovery 会话速率配额，耗尽时保留退避。扫描保留续读位置，已有真实退避不得被新提示提前、延长或覆盖。
- 外部手动驱动 `tick()` 时仍能推进有界工作，复用相同的访问逻辑，不要求额外启动 `run()` 才能消费队列。未启用 SID Wake 的宿主保留旧轮询入口，诊断和重试同样遵守单 SID 互斥。

### 4.2 乐观探测与原子占位

```mermaid
sequenceDiagram
    participant Scan as 后台扫描
    participant State as Worker 本地状态
    participant Wake as 定向唤醒
    participant Store as 存储
    Scan->>State: 登记正在探测 A
    Scan->>Store: 读取 A 的恢复状态
    Wake->>State: A 再次到达，标记复查
    Wake->>State: B 到达，独立登记探测
    Wake->>Store: 探测 B 并读取配置
    Wake->>State: 校验归属和容量，原子占位 B
    Wake->>Store: acquire B 及 observe B
    Wake->>State: 校验身份并安装 B，通知 Processor
    Store-->>Scan: A 的探测结果
    Scan->>State: 按当前状态推进 A 或安排复查
```

1. **登记一次访问**。在现有 `State` 锁内校验 Worker 就绪、SID 所属分片、当前 claim、会话阶段和退避时间。为实际进行的访问保留一个本地对象引用作为推进凭据，同一 SID 已有推进者时只合并提示。探测登记不创建 Slot，不占用 `acquisitions` 的容量。领取许可失败时归还推进权。
2. **锁外探测**。复用 `probe` 对恢复义务、控制状态、调度记录及首条未消费输入的判断。无工作时仅维护必要的冷定时器。仍需激活且有容量时，锁外获取 `get_spec` 并构造初始 Checkpoint。探测结果本身不授予写权限。
3. **原子预留名额**。重新持有 `State` 锁，同时校验访问对象身份、就绪状态、完整 claim、未驻留、未占位、当前退避及容量。条件成立才插入 `acquisitions[sid]`，保存原 claim 和冻结的初始 Checkpoint。探测期间别的会话占满容量时转入容量处理，禁止先发写再补名额。
4. **锁外接管**。发出可能改变所有权的请求前登记结果可能未知及重试时间。复用 `Acquire`、`Observe`、`Diagnostic`、`Release` 各阶段。每次异步返回后检查推进凭据、关联记录及预期阶段，再更新或移除记录。发现已有记录时禁止绕过推进权直接重入 `acquire_session`。
5. **安装并通知**。只有确认 `Acquired` 和 `Observed`、身份及归属仍有效且允许安装时，才在同一临界区移除占位并插入 `sessions[sid]`，初始阶段为 `Recovering`。立即通知 Processor，沿用恢复、监听和消费顺序。迟到结果不得覆盖新会话，也不得按裸 SID 释放新会话的缓存。

**操作身份只在内存中有效。** 以 `Arc::ptr_eq` 比较独立分配的访问对象。每次取得推进权使用新对象，旧回调持有原引用，哪怕同一 SID 在同一 epoch 下释放后重载也能识别过期结果。重试沿用 `acquisitions` 中原有的存储请求身份。无需新增持久化 `version` 或 `acquisition_id`。

### 4.3 防止遗漏通知和错误淘汰

- 在同一临界区交还推进权并取走待复查标记。若探测刚返回安静状态，此时有新提示则再排一次定向检查。若会话已安装，则通知 Processor 从已提交位置检查输入。交还之后到达的提示可以独立入队。禁止在锁外无条件清除该 SID 的新提示。
- 在途操作已有退避时，标记随该记录保留到原期限。扫描再次枚举同一条记录不制造无限复查。仅因 `tick_guard` 忙而产生的 `now + check_interval` 分支删除。
- 满容量时，仅当前 claim 下确认 `Probe::Work` 的冷会话可以请求让位。后台循环将有界的让位请求交给 Processor。Processor 再核验候选仍有需要、容量仍满且归属未变，每轮最多结算一个等待、空闲、无输入且未开始执行的 Slot。
- 沿用 `observe` 与 `settle` 的凭据校验。`NeedsRecheck` 保留会话并复查，只有结算成功且满足释放条件才归还名额。无安全候选时沿用 `retry_delay` 延后复查。重复提示、空探测、预算不足或读失败均不能作为淘汰依据。

## 5. 失败、交接与停止

| 事件 | 必须保留的状态与后续动作 |
|---|---|
| 只读探测或准备失败 | 释放访问许可，执行既有存储退避。格式错误与诊断继续遵守至少 30 秒的冷却 |
| 接管写入超时、返回未知或任务被取消 | 保留原 claim、初始值、阶段、未知标记、重试期限和容量。下一位推进者仅确认原操作，禁止重新初始化 |
| 调度确认失败 | 保留 `Observe` 阶段及已取得的会话。确认被隔离后走 `Release`，本地清理未成功前继续保留记录 |
| 本地租约暂时不确定 | 暂停新操作和安装，保留必要记录等待续约或确认。不得把暂时失联判为原所有者已死亡 |
| 分片转移、明确失去所有权 | 丢弃旧 claim 的候选和定时提示。拒绝旧结果安装，按存储的 fencing 结果确认或清理旧操作，避免清除后继者状态 |
| 访问 future 被取消 | 通过作用域清理归还许可和匹配的推进权，通知退出等待者。只读工作可重新发现，可能已发出的写入仍按未知结果处理 |

### 退出顺序

[退出控制](../../crates/services/bcs-dist-worker/src/control.rs)与[交接实现](../../crates/services/bcs-dist-worker/src/drain.rs)需要同时覆盖扫描和独立访问。只取得 `tick_guard` 无法证明所有接管已停止。

1. 在同一状态锁内设置 `draining` 并关闭普通接管登记。注销路径同时设置 `quiescing`。唤醒后台循环停止取新任务，撤销未开始的提示，禁止新的接管写入。
2. 在原退出期限内等待 `tick_guard` 及已登记的独立访问退出。等待期间不持有内存状态锁。可以取消只读探测，已发写的访问须先交还推进权并保留可确认记录。正在返回的成功结果只允许用于退出清理，禁止开启新业务轮次。
3. `drain()` 通过相同的单 SID 规则接续原有在途操作。仅允许确认、完成交接所需的收尾和释放。保留心跳及退出余量。独立访问、未决接管、必要提交或交接尚未收拢时不得报告 `Drained`。
4. `quiesce_and_retire()` 不发起对等交接。在限定窗口内等待必要提交，令旧访问凭据失效，清理本地状态并注销。超时按原契约报告 `DeadlineReached`，阻止迟到结果写回。未决持久化工作由后继者按原有恢复协议处理。

## 6. 资源与兼容性

保持现有公共 API、消息格式、数据库结构、扫描周期和容量配置。复用 [Shard 所有权](../../crates/service-api/bcs-service-api/src/port/repo/distributed/ownership.rs)、[SessionStore](../../crates/service-api/bcs-service-api/src/port/repo/distributed/session.rs)、[共享扫描预算](../../crates/service-api/bcs-service-api/src/port/repo/distributed/budget.rs)和[已采纳的成员租约修订](../2026-11-20-retained-membership-lease/spec.md)。保留 owner epoch、Document CAS、`expected_commit_seq`、调度凭据和已提交副作用的幂等规则。

### 单次访问成本

以下按基线 `bcs-dist-store` 到存储插件的调用估算。假定一次成功、没有交接或 CAS 冲突。单文档或租约调用访问一个键，输入探测最多读取一条 Stream 记录。一次插件调用对应一次远程请求时，调用数可用作往返次数估计。具体后端的内部读写、重试和网络往返需独立测量。

| 操作 | 读 | 写 | 计数依据 |
|---|---:|---:|---|
| 冷会话仅探测 | 1–3 | 0 | 一次 Checkpoint，按需各一次调度记录、未读输入。明确有恢复义务可提前返回 |
| 读取冻结配置 | 1 | 0 | 已有接管记录重试时复用原值 |
| 同 owner 再次接管 | 6 | 0 | 两次 `valid_claim` 各读归属和租约，另读一次分片记录和一次 Checkpoint |
| 首次创建或更换 owner | 7 | 1 | 同上，加一次条件写及写后 Checkpoint 回读。与上一行二选一 |
| `observe` | 2 | 0–1 | 校验 Checkpoint 和调度记录，必要时条件更新监听状态 |

以首次输入、尚无 Checkpoint、监听需要建立为例，冷探测读两次，直到安装共约 **12 读、2 写**。不含前置的消息受理、通知读取、后续消费、业务提交和副作用。合并到已在途访问的重复提示只修改内存，新输入引起的复查单独计费。禁止用旧探测快照代替接管时的归属校验。

计数依据见[文档读取与归属检查](../../crates/services/bcs-dist-store/src/coordination/mod.rs)、[租约读取](../../crates/services/bcs-dist-store/src/coordination/membership.rs)、[输入范围读取](../../crates/services/bcs-dist-store/src/inbox/consumer.rs)、[调度确认](../../crates/services/bcs-dist-store/src/inbox/scheduling.rs)和 [Inbox 存储预算](../../crates/services/bcs-dist-store/src/inbox/storage.rs)。

### 批量与持续失败

- 默认每轮最多选 32 个分片、分配 32 次接管访问预算。每个[发现页](../../crates/services/bcs-dist-store/src/inbox/maintenance.rs)按实际获批行数执行一次范围读，最多 128 条，过期成员清理另取 Repair 配额。Wake 不增加全分片枚举。[归属检查](../../crates/services/bcs-dist-worker/src/ownership_scan.rs)仍按两个分片的只读窗口执行，单独核算共享连接池占用。
- 16 个独立首次输入同时接管，按上述无冲突示例合计约 192 读、32 写，单 SID 的读写次数不变。这是整组操作量，不是同时在用的连接数。定向接管可以与扫描重叠，瞬时存储压力可能上升；[Inbox 内部许可](../../crates/services/bcs-dist-store/src/inbox/producer.rs)、底层连接池和实际延迟仍限制吞吐。没有增加连接数、扫描并发、驻留容量或业务处理并发。
- [共享预算实现](../../crates/services/bcs-dist-store/src/budget.rs)默认池大小 32、扫描 I/O 许可 8、每秒索引项 1,000、会话访问 200、突发量 128。以实际注入值为准，扫描 I/O 不得超过 8 或池容量的四分之一。Wake 与 Scan 共享 Discovery 配额，保留 Repair、Dispatch 的份额。即使某类负载持续饱和，也要验证持久化扫描游标仍有进展。
- `acquire` 的存储条件写循环最多 8 次尝试，`observe` 的条件更新最多 8 次且受 500 ms 时间预算约束，外层仍受请求超时限制。冲突会重读，交接保护可能额外核验租约或清理交接记录。禁止在外层追加无界即时重试。负载验证需分别记录成功、冲突和持续超时下的插件调用数、行数、并发峰值与许可归还。

## 7. 观测与验收

使用现有跟踪设施记录内部结构化事件，保持公共观察接口兼容。以单调时钟记录首次收到提示、首次实际探测、占位、接管完成及通知 Processor 的时刻。合并提示保留最早时间。分别统计 Wake 到探测、占位到安装的耗时及合并数。按容量、I/O 许可、速率预算、存储退避、诊断冷却、归属失效和队列溢出分类记录次数与等待时长。

按同一次状态快照观察驻留数、接管数和独立访问数。区分扫描持锁时间和实际资源等待，避免仅凭一秒延迟推断原因。聚合指标使用有限枚举维度，禁止使用 SID、请求标识或消息正文作为指标标签。后续验证同时比较尾延迟、热会话进度和存储成本。

### 验收矩阵

使用暂停时钟、可控存储屏障和调用计数器，优先断言事件先后关系。除资源耗尽用例外，预置可用容量及至少两个独立访问所需的 I/O 许可。阻塞扫描时使用测试屏障，避免单次存储超时提前结束扫描。

| 场景 | 必须观察到的结果 |
|---|---|
| 无争用与扫描阻塞 1 秒 | 两组都能推进。阻塞组在解除扫描屏障前已发起无关 SID 的 `acquire`，无锁忙退避 |
| 同分片不同 SID | 阻塞 A 的探测，B 能独立安装；扫描 I/O 名额用尽仍可定向接管 |
| 17 个不同冷 SID | 前 16 个可同时停在接管阶段，第 17 个排队；任意一个完成即补位，手动驱动不能超额 |
| 同 SID 的 Scan、Wake、到期重试、诊断竞争 | 每个阶段同时至多一个推进者。无故障时只发起一次接管，不重复调度业务 |
| 连续 100 次重复提示 | 占位和队列有界，原重试期限不漂移，无重复输入提交 |
| 探测返回安静、接管中、释放中分别新增消息 | 复查或重新唤醒能够消费所有输入，不遗漏也不重复执行 |
| 冷存储请求阻塞 | 解除冷请求屏障前，热会话能推进到新的已确认 Checkpoint |
| 并发调用 `tick()` | 同时只有一轮扫描推进，无重复覆盖分页游标，独立心跳保持进展 |
| `drain()` 与接管重叠 | 关闭入口后无新占位，原操作只由一方确认，未完成交接不得宣告成功 |
| `quiesce_and_retire()` 超时后返回旧响应 | 无会话重新安装，无已注销实例的新业务写入 |
| 分片转移、同 epoch 重载、未知写入及取消 | 旧访问不能更改新记录，未知操作保留原身份和名额，执行许可可回收 |
| 120 个驻留加 8 个在途，多个新 SID 竞争 | 不超过 128，不因空探测淘汰会话。安全释放后仅一个候选获得最后一个名额 |
| 持续满队列、预算耗尽及存储失败 | 类别预算有效，游标可持续推进，退避期间无重复打满存储，恢复后无许可泄漏 |
| Wake 丢失、冷定时器到期和旧轮询模式 | 分别通过持久化扫描、定向提示和原轮询机制恢复，手动 `tick()` 仍可推进 |

[锁竞争测试](../../crates/services/bcs-dist-worker/src/recovery/tests.rs)已将基线的“锁忙时没有探测”替换为扫描未结束即可探测，并单独保留“重复提示不能推迟真实退避”的断言。结合 [Wake 调度](../../crates/services/bcs-dist-worker/tests/processor_wake.rs)、[空闲重载](../../crates/services/bcs-dist-worker/tests/processor_idle_reacquire.rs)、[恢复预筛选](../../crates/services/bcs-dist-worker/tests/recovery_prefilter.rs)、[下线边界](../../crates/services/bcs-dist-worker/tests/drain_edges.rs)及[交接确认](../../crates/services/bcs-dist-worker/tests/handoff_confirmation.rs)进行回归。

## 8. 决策与交付边界

| 备选方案 | 能解决的问题 | 剩余代价 |
|---|---|---|
| 缩短扫描周期 | 缩短部分重试间隔 | 增加空扫描和存储负载，竞争仍跨会话 |
| 锁释放后定向重试 | 消除常见的整周期等待 | 仍需等待当前扫描结束 |
| 分片级悲观锁 | 隔离不同分片 | 同分片的独立会话仍相互等待 |
| 会话级悲观锁 | 将互斥限制在 SID 内 | 跨 I/O 的锁等待仍需处理取消、锁对象回收和重复唤醒合并 |
| **乐观探测、原子占位与 Singleflight** | 允许独立会话并行，同 SID 复用在途操作，锁外执行 I/O | 需要显式处理过期结果、通知复查与退出收拢 |

选择最后一项。落地先建立统一推进权和退出保护，再切换冷 Wake 与诊断入口，最后按第 7 节验证并发、存储负载和兼容性。保留 [Worker 协调设计](../2026-11-17-worker-coordination/spec.md)、[运行时设计](../2026-11-18-worker-runtime-phase1/spec.md)与 [BCS 架构决策](../../docs/adr/README.md)的既有边界。

## 9. 本地实现与证据

实现基于上述版本，未改变持久化格式，无数据迁移。入口见 [Worker 运行时说明](../../crates/services/bcs-dist-worker/README.md)和 [Processor 说明](../../crates/services/bcs-dist-worker/src/processor/README.md)。

- [访问凭据与退出协调](../../crates/services/bcs-dist-worker/src/recovery/flight.rs)将单次访问和跨重试保留的接管记录分离。[冷唤醒循环](../../crates/services/bcs-dist-worker/src/recovery/cold.rs)与扫描独立运行，[接管状态转换](../../crates/services/bcs-dist-worker/src/recovery/acquisition.rs)复用持久化端口。
- 从 BCS 工作区运行 `cargo test --locked -p bcs-dist-worker --lib recovery::tests`。暂停时钟下验证了扫描与唤醒重叠、重复提示合并、安静探测后的复查、最后一个名额竞争、120 个驻留加 8 个未知写入、预算耗尽、取消、诊断、归属丢失与退出。
- 运行 `cargo test --locked -p bcs-dist-worker --test processor_wake`。在存储屏障解除之前，另一 SID 已完成派发。单独阻塞冷探测时，热会话可以提交新输入，另一个冷会话也可以推进。
- 运行 `bash scripts/worker_e2e_coverage.sh`。独立的 [实时 Wake 场景](../../scripts/e2e-test/worker_runtime_story.py)启动 `WorkerProcessor::run`，占用全部扫描 I/O 名额，填满 8 个测试会话名额后验证新任务仍可完成，原会话仍可取消。使用内存存储模型与 SQLite 归档，不代表真实连接池压测。
- 本地运行 `cargo test --locked --offline -p bcs-dist-worker --no-fail-fast -- --include-ignored --test-threads=6`，244 项通过，0 失败，0 跳过。包含 16 路同时接管与第 17 个补位，以及 1,024 分片发现与慢文档终态处理两个默认跳过的诊断用例。全测试目标的 Clippy 仍受既有诊断测试中 `expect_used` 错误阻塞。
- 以上为本地受控实验。真实连接池下的持续饱和公平性、实际存储往返与尾延迟仍需负载验证。未确认合并、宿主集成或部署。
