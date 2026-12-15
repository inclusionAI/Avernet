# 实施与验收任务

状态：**实施中**。勾选表示已有对应本地实现与测试证据，不代表最终 PR HEAD 已通过；未勾选项尚未完成最终验收；进展和验证证据见 [implementation](implementation.md)，不代表线上部署或回刷完成。

## A. 决议与契约

- [x] A1 落实已确认 spec D1：revision 自增、允许数据库自动时间戳变化，保留 CAS 并发协议。
- [x] A2 落实已确认 spec D2：每次重新生成并写入，不按旧 Card 内容／来源判断、合并或跳过。
- [x] A3 落实 AgentCard 管理回刷路径、token 推导 Provider、V1 envelope 和仅 DB 结果响应；按已确认 spec D4 排除 switch-bot，落实已确认 D5 显式 Card 来源优先。
- [ ] A4 将接口清单／flag 兼容契约交接 Backend 会话；不在本次实现引擎判断或 Backend 改码。
- [x] A5 更新接口与配置契约，确认 URL 由宿主注入、启用 Fuse 时只使用 v2。

## B. bot_info 与模板单测

- [x] B1 对象文本和字符串包裹对象文本得到等价 summary／Card。
- [x] B2 对象中 summary 缺失、JSON null、空字符串、全空白、正常多语言文字分别验证。
- [x] B3 SQL NULL／外层 JSON null 按缺省简介处理；非法 JSON 不按缺省吞掉。
- [x] B4 summary 数字／对象／数组、二次 JSON 非对象、再次嵌套字符串均报错。
- [x] B5 转义引号、换行、反斜杠、Unicode 只由标准 JSON parser 处理；不损坏内容。
- [x] B6 解析函数无 DB 写入；未知字段不被写回或记录到日志。
- [x] B7 模板 version=1.0.0、protocolBinding=JSONRPC、protocolVersion=1.0、streaming=true。
- [x] B8 PRE 与 PROD／其他环境地址选择；测试替身无真实网络请求。
- [x] B9 tenant 完整保留 bcs_bots.bot_uuid，不再次拼 owner，不使用表主键。
- [x] B10 Input/Output modes、skills 和既有 BCS interface normalization 契约均兼容。

## C. BCS 创建与修改（Backend 请求兼容）

- [x] C1 两个入口验证 flag 缺省=false、false、true；null／非布尔值拒绝。
- [x] C2 用 Backend 既有 payload 样本验证 BCS 接收 summary；新参数不要求新增 description、catalog_labels 或自制 Card。
- [x] C3 未提供显式 Card 来源且 true 创建后读到完整模板 Card；Card 写入失败不能返回整体成功。
- [x] C4 未提供显式 Card 来源且 true 修改使用最终资料更新 name／description；已有 Card 不造成 name 保护分支漏更新。
- [x] C5 无显式来源时 false／省略不生成、不删除、不替换已有 Card；显式来源仍按原生契约处理，旧调用兼容。
- [x] C6 注册重放／幂等、存在性、Provider 归属和所有权规则未被新逻辑绕过。
- [x] C7 仅状态修改不触发模板 builder，但仍触发异步 Fuse 通知。
- [x] C8 Plugin／Gateway 及不同 Provider 的组合显式测试；不改变连接模式或放宽旧执行准入。
- [x] C9 BCS 事务错误准确传播；不改 Backend 上层同步失败策略，不声称跨服务原子提交。
- [x] C10 agent_card 与 agent_card_url 分别覆盖 true／false／省略：显式来源优先，模板 builder 调用次数为零，Card 走原生校验／归一化／存储／异步发布。
- [x] C11 同时提供两个来源、非法显式 Card、无效 URL／获取失败沿用既有错误；即使 true 也不回退生成模板，不因“单一合法来源 + true”拒绝请求。
- [x] C12 请求无显式来源但 DB 已有 Card／URL 时，true 仍按 D2 重建；回刷行为不受 D5 影响。
- [x] C13 switch-bot 及其补注册分支保持既有行为，不新增 is_support_a2a，不因共享组件改造隐式触发模板生成。

## D. Card 与窄字段存储

- [x] D1 管理校验接受 description=""，拒绝 Card description 缺失/null/非字符串。
- [x] D2 共享 projection、Card 查询及 Fuse 投影接受同一个空 description，不只验证入口。
- [x] D3 name/version/interface/skill.description 等未授权的校验不放宽。
- [x] D4 回刷前后 bot_info 字节级相同，覆盖两种形态和包含未知子键的输入。
- [x] D5 catalog_labels NULL 不写、读取为对象 {}；已有合法标签不变；非法非空标签不被吞掉。
- [x] D6 name、状态、模式、Provider 绑定、URL、凭据、所有权等禁止字段全部不变。
- [x] D7 按 A1 决议验证 revision 初次写入、递增／冲突与自动时间戳边界。
- [x] D8 回刷与原生 Card 更新、资料更新、软删除、Provider 转移竞争时不覆盖新状态。
- [x] D9 MySQL 内容相同的生成也因 revision 递增发生写入；changed_rows=0 必须检测并发／生命周期条件，不伪装成功。
- [x] D10 实际 MySQL／SQLite／Memory 存储 conformance；缓存读不返回旧 Card。
- [x] D11 覆盖无 Card、旧模板／非模板／URL／损坏旧 Card 均直接生成写入；不变更 agent_card_url；URL refresh 竞争受 CAS 保护。

## E. 回刷 REST、压力与错误

- [x] E1 Provider admin token 成功并派生范围；失效 token、runtime/downlink token 拒绝且零写入，Provider 禁用拒绝；其他 Provider 的目标按逐条不可访问处理。
- [x] E2 不存在／跨 Provider／跨环境／human／删除 Bot 不写入，响应不泄露他方数据。
- [x] E3 空列表、非数组、非法项、1001 项在处理开始前失败；1000 项可接受。
- [x] E4 输入顺序和响应顺序一致，重复 ID 按输入顺序重新生成、写入并递增 revision，业务 Card 内容可一致。
- [x] E5 任意时刻最多一条在处理；每 10 项含失败/相同内容写入/重复项暂停 500ms。
- [x] E6 9/10/11/1000 项分别断言暂停 0/1/1/100 次，用可控时钟避免测试真实等待 50 秒。
- [x] E7 sleep 与网络等待期间无 DB 事务／锁；不使用并发 fan-out 或集群锁。
- [x] E8 单条生成／读／写／提交失败被准确返回，后续项继续；旧 Card 保留。
- [x] E9 前缀成功后取消／超时不会声称整批回滚；重试不会破坏既有字段。
- [x] E10 最大批次正常／全失败路径统计真实 DB 读写次数，证明无全表扫描、无限重试或忙循环。
- [x] E11 返回无 Fuse 成功回执字段；DB 失败不通知，每次成功提交（含相同内容）通知既有队列。
- [x] E12 新路径位于 AgentCard 管理路由；V1 envelope／request_id／可选 traceId、body 限制、未知字段、方法与 Accept 错误保持一致。
- [x] E13 身份感知 Provider 的 admin token、无 slug/default_owner、无 Card／损坏旧 Card 的所属 Bot 可以回刷；不借此改变运行时准入。

## F. Fuse 与部署装配

- [x] F1 完整 Card PUT 保留 supportedInterfaces、tenant、version、capabilities 等完整内容。
- [x] F2 普通无 Card Bot 仍发布基础目录信息，flag=false 不导致目录遗漏。
- [x] F3 visibility／user_visibility／status 单独修改均发布最新系统标签。
- [x] F4 已存 labels 合并且 SQL NULL 正常；不以旧事件快照覆盖最新状态。
- [x] F5 v2 PUT/DELETE 路径正确；false/空简介/普通状态更新不新增 DELETE。
- [x] F6 GroupCard 既有投影和移除语义不回归。
- [x] F7 enabled=false 保持隔离；启用时默认 v2、显式 v1 清楚拒绝、v2 故障无 v1 fallback。
- [ ] F8 录制 mock 请求验证注册、更新、状态、删除、发现／推荐均无 v1 调用。
- [ ] F9 standalone 与 TeamClaw 内部宿主验证真实 REST 路由／认证／存储，注入同一有效消费队列，提交后不重复通知；宿主依赖升级与配置分开验收。
- [x] F10 Fuse 不可达时 DB 结果及时返回，既有 worker 重试／耗尽日志可观察。

## G. 系统验收与发布

- [ ] G1 运行 BCS 请求兼容、Service API／Plugin API 契约测试与架构检查；Backend 自身测试交另一会话，不在此宣称完成。
- [ ] G2 运行受影响 BCS／store／Fusion 测试与相关 API conformance；不全局格式化。
- [x] G3 本次链路：模拟 Backend 的真实格式请求（true）→ BCS DB → 异步 mock Fuse v2，含空简介与更新；真实 Backend 联调单列外部发布证据。
- [x] G4 回刷完整链路：两种历史 bot_info → Card-only 写入 → 异步完整发布，保留所有旁路字段。
- [ ] G5 按仓库要求运行跨模块 Singlebox／覆盖率门禁并记录实际产物；未运行项明确说明。
- [x] G6 源文件行数、差异范围、凭证／私有默认地址检查通过。
- [ ] G7 单独记录本地测试、远端 CI、宿主集成和 PRE／PROD 配置／版本，不互相替代。
- [ ] G8 获得真实回刷授权和名单后再执行；逐条 DB 结果与独立 Fuse 日志分别归档。
