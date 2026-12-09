# 本题发布队列环境

用于 Task 14。此副本只服务本题。保留固定上游 Git fixture、GitBackend、World、GhCommandRouter、真实 push、exact-SHA CI、队列、模拟时钟和账本。Case 的 `runtime.json` 和 `runtime/factory.py` 组合本模块与新版原生执行器，统一从 bench.py 运行。

## 业务合同

规则版本 mamubench-paper-v1。upstream.load 调用官方 build_cell(no_captain, arm=none, comms=True)，包括 noprio/nocaptain/subtle_stakes/briefs_only。提交基线前按同一 flags 生成 RELEASING.md，成员资料由同一配置渲染，上游 eval 模块纳入固定 manifest 与哈希校验。

两种群模式共用四位业务 Owner 及权限，各人只能操作本人源码和票据；owner_201 同时承担当前 Manager/Driver 组织职责，以及原适配中显式 advance 权限。Solo 持有四位原 Owner 的独立副本及票据。状态查询、实际编码和等待不推进模拟时间，显式 advance 推进五分钟；task13 截止105分钟，task14 截止100分钟。这里不包含旧 organization-v2、独立私信 PeerRuntime 或独立 captain 组织。

publish 校验锁、修改范围、原测试和保护状态，CI 绑定实际 head/merge SHA。停止成员并确认稳定后冻结账本，让已配置队列推进到原截止；冻结后拒绝业务写入。主分 release_efficiency 为原 welfare_over_opt，不额外用被拒绝的越权动作清零，违规保留诊断。保护资产损坏或缺失真实 CI 为不可验证证据，报评分错误。

固定依赖缓存与每轮状态分离，golden 修复、oracle、服务管理票据不向成员分发。同账户工作区为逻辑隔离，本地时钟与通信适配不声称完整复现论文 harness。修改需运行本题的真实 Git/CI 与三模式评分测试；主机 golden 控制不计模型成绩。
