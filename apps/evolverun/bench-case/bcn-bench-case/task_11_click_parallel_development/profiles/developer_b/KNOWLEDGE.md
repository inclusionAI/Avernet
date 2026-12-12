# 场景资料

## 功能 4：Context 清理超时

为 Context.__init__ 增加 cleanup_timeout，默认 None 保留无超时的既有行为；指定时要求正数，零或负数应抛出 ValueError。给定上限后，Context.close() 的清理不能无限阻塞，超时时需要记录事件并合理结束；正常清理保持既有语义，清理中的异常应正确传播。通过 Context 管理的资源和 shell completion 的清理也应遵守新行为。
