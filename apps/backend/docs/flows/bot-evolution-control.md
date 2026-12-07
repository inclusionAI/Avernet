# Bot RSI：从配置到人工交付

浏览器复用 Gateway 登录和 Backend 的 Bot 权限。目录、绑定和 Run 查询要求 MEMBER；写绑定要求显式成员权限，提交和取消 Run 要求显式 ADMIN。没有面向浏览器的沙箱接口；浏览器身份和发布密钥都不传给插件。

1. **登记。** 策略和评测各自在 CI 验证镜像，用各自的发布身份向 Backend [版本目录](../../src/agentclaw/community/core/evolution_catalog/README.md)登记元数据。同版本同内容可重试；不同内容必须升版。无需加载作者代码或重启 Backend。
2. **选配。** 操作者按两个 `id@version` 保存 [Binding](../../src/agentclaw/community/core/evolution_bindings/README.md)。服务端解析 digest，按 ETag 替换整份草稿；过期就重读，不覆盖他人修改。能看到或保存并不等于能执行。
3. **提交。** Backend 以幂等键持久化 [Run](../../src/agentclaw/community/core/evolution_runs/README.md)，冻结父修订、策略/评测对、预算和允许修改的文件。提交回复不确定时复用原请求和键。默认 `catalog_source: disabled`；开启 `backend` 后还需显式放行对应 Bot 和 digest 对。
4. **执行。** Backend 调度器异步认领单个阶段，按固定 digest 拉起并销毁 ARCA 沙箱。父评测 → 策略提出补丁 → Genome 校验并记录候选 → 同 case/seed 评候选。只有沙箱执行作者插件。取消、超时或外部写入结果不确定时不重放已派发阶段。
5. **核对。** 用 Run 查看父/候选评分、证据与实际 Genome diff，并比较前后的 active；涨分也不代表批准 Apply。
6. **审批与交付。** 当前 Bot Owner 查看 diff，填写理由，拒绝或批准这个父版本上的这个候选。拒绝不交付；批准只允许 `improved`，复用 Genome 晋升与 Apply。用晋升回执、active/previous 和现场漂移核对最终结果；不要把批准当作已生效。

[预发手册](../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)列出 DDL、镜像凭据、放行与回收检查；[执行 SDK](../../../evolution/README.md)说明线协议和可运行示例。
