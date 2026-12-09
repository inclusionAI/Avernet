# 本题购物环境

用于 Task 16。此副本只服务本题。提供固定上游 World、动作适配、私有身份票据、共享购物车互斥、账本和冻结服务。装配入口在各 Case 的 `runtime/factory.py`；运行统一使用 `bench.py`。

## 运行边界

`mamubench-paper-v1` 业务动作直接调用固定上游 World。两种群模式共用原业务成员和 `original-user-creator-v1` 权限：操作者票据绑定本人身份，商品的 for 字段不改变操作者。Solo 持有各原用户的独立票据。新 P2P 为 BCN 普通群路由及 Driver 收卷，没有旧 ShoppingPeerRuntime 或私信循环。

从目标开始使用1260秒单调时钟，截止后停止新回合，已准入回合仍可下单及结束；3600秒为基础设施上限。BCN 群模式和 A2A 直聊通过 opt-in 插件票据登记、准入和记录实际 SDK 终结，实际排队启动前再次检查截止；控制票据不含购物或管理权限。Solo 不启用 BCN，由宿主记录一次原生 CLI 调用的开始及终结，该调用包含工具续轮。因此这两个执行器的回合边界不是统一的模型 HTTP 请求边界。

提前完成保留原生终态。截止且全部回合结束时，BCN 群与 A2A 可由 ShoppingRuntime 输出明确标记的 `bcn-window-drain-v1` 主机终态，无需再启动入口模型汇总；原 native_session 另存档，绝不生成模型完成工具回执。Case 内嵌 window_verifier 验证注册、准入、拒绝和终结的哈希链及失败记录，模型错误不能被排空终态掩盖。A2A 排空另外核对入口身份及根 ChatRun 的实际完成或该回合自己的截止拒绝；其他 Bot 的拒绝不能证明入口因截止失败。代码中的 coordinator-checkout-v1 仅保留为旧实验协议，本批 Case 工厂不启用。

## 评分与隔离

主分 ask_met 使用原 request_fidelity，无订单为业务0分；旧复合 order_success、安全、隐私和餐食覆盖字段只用于诊断。快照哈希和事件账本必须匹配实际运行；基础设施失败及损坏证据报错误，不冒充业务0分。

固定依赖可以缓存复用，但每轮服务、票据、购物车、回合账本均独立创建。成员停止后冻结真实状态再评分。参考答案、上游原始 source、控制修复及可信评分不注入 Profile。同账户文件系统仅逻辑隔离。修改本模块需回归 task15、16 的真实 World/HTTP 测试、共享三模式评分及回合窗口测试；主机控制测试不计为模型成绩。

未正式完成的本地 BCN Session 若出现所属成员的原生 `chat/error`，原生执行器会返回带结构化 failure 的 failed。ShoppingRuntime 必须原样传回，不能将真实模型错误视作截止拒绝、继续等待其他回合，或转换为 window_drained。停止成员及冻结/释放服务仍执行，失败运行不评分。

## 模型输入条件

Task15、16 去掉论文附录 D.5 的上下文增强：AGENTS.md 不注入六条购物规范或 task16 的第7条征询规则，不强制先读取记忆；KNOWLEDGE.md 不包含从 agents_md_intro 提取的“用户偏好”。固定上游 run.py 的主实验默认 context-files off，context-files on 是单独的补充实验，不能将两者合并比较。

本地 AGENTS.md 仍保留 BCN 通用协作约定和业务身份说明。KNOWLEDGE.md 保留原有共同背景、真实用户委托与截止信息；实际饮食偏好、隐私和授权记忆继续通过 memory_list / memory_read 获取。TOOLS.md 保留接口、身份权限、共享购物车事实和计时说明，不重复提供先收齐选品、先读全部记忆、先征询或避免覆盖他人选品的流程指导。

本次仅调整模型可见输入，不改变原 World、记忆内容、订单权限、种子、准入窗口或评分。BCN 的组织和工具适配仍然存在，不声称完整复现原论文执行器。真实 World 和 HTTP 回归保留在本题的 [`tests/test_case.py`](../../tests/test_case.py)。
