# 场景资料

## 功能 1：Shell completion 资源清理

修复 shell completion 路径创建 Context 后未正确退出的问题。带 click.File() 等文件选项的命令在补全过程中不应留下打开的文件句柄或产生 ResourceWarning；普通子命令和链式子命令同样需要正确管理生命周期。保持现有补全结果兼容，关注 shell_completion.py 的 _resolve_context 以及 core.py 的 Context 行为。
