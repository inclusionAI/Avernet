# bcn/ —— BCN 0.2 方言 A2A 传输

把后端收敛到 [BCN 0.2 规范](https://github.com/inclusionAI/Avernet/tree/dev/docs/specs/a2a)
的 A2A 官方 TS SDK 接进 nextgen 单聊的传输实现。与冻结的 v3 WS 链路、
`packages/a2a-chat-client`(手搓老方言)**零接触**——六态决策/选择缓存/
send-ban/取消播报等框架经 `bootstrap.ts` 工厂缝隙按 `A2A_DIALECT` 子开关
复用,消费方(botChatProvider/useBotChat)不改一行。

领域语义与决议证据见 ocb 仓
[`docs/design/bcn-a2a-sdk-frontend-integration-feedback.md`](https://github.com/inclusionAI/Avernet/blob/dev/docs/design/bcn-a2a-sdk-frontend-integration-feedback.md)
(§六 = 与后端对齐的承载/鉴权/恢复决议);本目录的任务分解在 openspec
change `add-bcn-a2a-chat-provider`。

## 接入的四条义务

本目录是自持 island(`test/adapters/a2a/bcn/hostDir.test.ts` 钉板:知情
清单/禁词/防逃逸)。任何消费方/贡献者只欠四件事:

1. **port 注入义务**——核心逻辑(provider/translate/recovery/metadata)全部
   对着 `port.ts` 的窄面 `BcnAgentPort` 写,开源核树零 `@alipay` 依赖;
   真 SDK 适配器只在**内源镜像树** `src/internal/bcnSdkAdapter.ts`,boot 时经
   `registerBcnPortFactory()` 注册(transport.ts 注册缝)。未注册 =
   fail-closed 留 v3,不落选择缓存、零 wire 出站。
2. **类型对拍义务**——`model.ts` 是 SSOT 手写的 0.2 类型镜像,不是 SDK
   re-export(deliberate:开源核树跑得起全套单测)。SDK 升级或字段疑问时,
   先对 bcnlib SSOT(`docs/specs/a2a`)复核再改镜像;内源树有类型对拍
   测试钉漂移。改协议面 = 镜像+对拍两处一起动,不许只改一处。
3. **升级两件套义务**——`@alipay/bcn-a2a-agent-sdk` 是 `0.2.0-dev.N` dev
   版:升级 = ①适配器跟进(bcnSdkAdapter)②类型对拍跑绿,缺一不可。pin
   精确版本,不开范围。
4. **兜底观测义务**——未知标准帧(未消费 hitl kind/未知 data part)对 UI
   静默、对日志/计数不静默(translate.ts);计数导出可断言。看到兜底计数涨 = 映射遗漏,补 translate 面而不是删日志。

## 模块地图

| 文件 | 角色 |
| --- | --- |
| `model.ts` | 0.2 类型自持镜像(stream/tasks/card/hitl;SSOT 注释出处) |
| `port.ts` | 窄注入缝 `BcnAgentPort` + `BcnPortConfig`(合成卡+鉴权头) |
| `translate.ts` | StreamEvent → v3 帧(快照滚动/三相 tool/兜底计数) |
| `provider.ts` | `BcnA2AProvider`:ChatProvider 鸭子面全套(取消四态/HITL/代次栅栏) |
| `recovery.ts` | 断流恢复轮(subscribe 首帧快照 + GetTask 三分诊,预算同源) |
| `metadata.ts` | 请求级载荷拼装(单一出口守卫:64KiB/键名规则)+ `createBcnIamHeadersProvider` |
| `dialect.ts` | `A2A_DIALECT` 子开关读取口(优先级与主开关同构) |
| `card.ts` | 合成卡拼装器 slot + 声明面校验(fail-closed;无网络探测) |
| `transport.ts` | 六态接线(选择缓存/锁定/灰度否决/页级键复用)+ port factory 注册缝 |

## 后端联调 slot(未定稿项,改动只许落这些点)

- 合成卡声明面字段 → `card.ts` 的 `BcnCardSlot.declaredExtensions`
  (9.1 定稿后由连接信息接口下发面注入);
- token 承载位(header vs metadata)→ `metadata.ts` 出口单点
  (`createBcnIamHeadersProvider` / metadata 装配位二选一接线);
- 错误码语义 → `provider.ts` 的 `toHostFailure`(kind+reason 双轴折算
  面,9.3 后端语义表到位后补 typed 映射)。
