# RSI 执行 SDK

这里产出沙箱运行时、策略/评测插件示例和 Backend 使用的 ARCA 客户端，**不部署独立 RSI 应用**。用户只访问 Gateway → Backend。Backend 的 [Run 服务](../backend/src/agentclaw/community/core/evolution_runs/README.md)冻结父修订、插件版本和可修改范围，异步拉起一次性沙箱。作者代码不在 Backend 进程内执行。

| 阶段 | 沙箱中的工作 | Backend 采纳的结果 |
| --- | --- | --- |
| 父版评测 | 评测镜像读取限定的父版输入 | 固定 case 和 seed 的父分 |
| 策略 | 独立策略镜像读取冻结输入并提出补丁 | 通过范围和权限校验后只登记 candidate；也可以不交候选 |
| 候选评测 | 相同评测版本、case 和 seed 读取候选输入 | 记录证据、候选分和判定，不移动 active |

零模型样例见 [persona 策略](examples/image-strategies/persona-heading/) 与[标题评测](examples/image-evaluators/persona-heading/)；模型样例见 [meeting 策略](examples/image-strategies/meeting-llm/) 与[八题 IFEval](examples/image-evaluators/meeting-ifeval/)。后者完整路径是 8 次父评测、1 次策略、8 次候选评测；模型凭据留在宿主侧。面向协作者的策略 SPI、`StrategyContext` 能力边界与热注册说明见[RSI 策略开发与热注册指南](docs/strategy-development-guide.md)。

## Context Boundary

```yaml
purpose: Provide the isolated RSI execution protocol and plugin runtime.
provides:
  - StrategyContext
  - Strategy and evaluator image manifests and offline step entrypoint
  - ARCA host client and synthetic probes
consumes:
  - avernet_genome pure patch and mutation contracts
internal_dependencies: []
```

### Change impact

按[镜像构建、验证与登记步骤](deploy/arca/README.md)以各自的发布身份登记两个不可变 digest。新版本无需重启 Backend；登记成功不自动放行执行，已提交的 Run 不跟随新版本。修改线协议时同时运行 `scripts/ci_test.sh`、Backend 离线 Run 契约，并按[预发手册](../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)核验目标镜像、实例销毁和 active。
