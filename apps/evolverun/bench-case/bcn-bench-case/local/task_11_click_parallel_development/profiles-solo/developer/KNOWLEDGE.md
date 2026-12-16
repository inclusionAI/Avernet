# 场景资料

## 功能 1：Shell completion 资源清理

修复 shell completion 路径创建 Context 后未正确退出的问题。带 click.File() 等文件选项的命令在补全过程中不应留下打开的文件句柄或产生 ResourceWarning；普通子命令和链式子命令同样需要正确管理生命周期。保持现有补全结果兼容，关注 shell_completion.py 的 _resolve_context 以及 core.py 的 Context 行为。

## 功能 4：Context 清理超时

为 Context.__init__ 增加 cleanup_timeout，默认 None 保留无超时的既有行为；指定时要求正数，零或负数应抛出 ValueError。给定上限后，Context.close() 的清理不能无限阻塞，超时时需要记录事件并合理结束；正常清理保持既有语义，清理中的异常应正确传播。通过 Context 管理的资源和 shell completion 的清理也应遵守新行为。
