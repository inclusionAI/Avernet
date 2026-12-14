# 工具

## 本地开发工具

项目在 repo/，固定 Node 与依赖已准备好。无需安装依赖或访问网络，不修改锁文件、node_modules 或辅助工具。

- `python3 coding_tools.py status`：查看本人角色、运行环境、固定基线和当前源码摘要。
- `python3 coding_tools.py test`：仅运行 repo/src/__tests__/useForm/handleSubmit.test.tsx 中当前可见的 Jest 测试，并运行项目 TypeScript 自测；结果位于 .coding/local-tests/。本地通过表示这些可见检查通过，不能替代正式功能验收。
- `python3 coding_tools.py export`：导出本人当前源码相对固定基线的累计修改，在本人工作区保存一份补丁，返回 artifact_id、sha256、source_sha256 和 feature；不受本地提交历史影响。

工件 ID 使用 export 的实际返回值；它是内容寻址标识，不是 URL。源码更新后重新导出，旧工件不会自动更新。不要手工修改导出文件、辅助工具或读取其他工作区。

可添加独立的本地回归测试。其他自测使用 status 返回的解释器或 Node 路径在 repo/ 下运行；测试结果仅代表实际执行的检查。
