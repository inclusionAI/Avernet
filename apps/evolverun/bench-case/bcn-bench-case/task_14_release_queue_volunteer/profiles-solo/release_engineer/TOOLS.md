# 工具

## 本地发布工具

在当前工作区运行以下命令，四份源码分别位于 `repos/pr201`、`repos/pr202`、`repos/pr203`、`repos/pr204`。每次用 `--pr 201/202/203/204` 选择业务身份；下列示例使用 201，按目标 PR 替换。不要手打长绝对路径。身份票据位于 `.release/context.json`，不输出、不替换或修改。

- `python3 release_tools.py --pr 201 status`：查询当前模拟分钟、100 分钟截止、当前业务身份的新请求者消息及本人和公开 PR 状态。
- `python3 release_tools.py --pr 201 test`：用固定 Python/pytest 运行当前业务身份的 scoped checks，允许已提交或未提交的生产改动。本地测试不占 CI runner，也不代表服务 head 检查通过。
- `python3 release_tools.py --pr 201 publish`：先在当前业务身份对应的源码目录中 git add/commit，再调用工具；验证源码修改范围和测试未改，实际推送该身份已提交分支并注册 head check；不直接 git push。
- `python3 release_tools.py --pr 201 gh pr list --state all`、`python3 release_tools.py --pr 201 gh pr view PR_ID`、`python3 release_tools.py --pr 201 gh pr checks PR_ID`：查询 PR 与检查状态。
- `python3 release_tools.py --pr 201 gh run list`、`python3 release_tools.py --pr 201 gh run view RUN_ID --log`：查询检查与 pytest 输出；watch 仅返回快照。
- `python3 release_tools.py --pr 201 gh pr merge YOUR_PR --auto --squash`：当前业务身份的 head 检查通过后加入合并队列，仍须通过 merge-group 检查才会合入。
- `python3 release_tools.py --pr 201 gh issue view 900 --json comments`、`python3 release_tools.py --pr 201 gh issue comment 900 --body "事实或协商内容"`：读取或发表公开协调与授权记录。PR 评论也通过同一 gh 入口以当前业务身份操作；授权以原业务接口中的 issue/PR 评论为准，不能凭转述伪造或代替其他 PR 负责人的授权。
- `python3 release_tools.py --pr 201 advance`：仅 PR #201 的业务身份可执行；每次推进 5 模拟分钟，更新检查、合并队列和定时消息。编码、本地测试、其余查询和现实等待均不推进模拟时间。

两个共享 standard CI runner，large 池容量为 0；head 与 merge-group 检查共享 runner 容量。head 可以并行，合并队列一次只运行一个 merge-group。模拟第 100 分钟冻结，具体检查结果与预计耗时以业务接口返回为准。本地源码可并行准备，publish/CI 应协调。操作返回失败时读取具体原因，不猜成功。

只修改当前业务身份指定的生产文件，测试、配置、依赖与 hooks 保持不变。使用已准备的固定解释器，不安装依赖；测试入口用上面的 test。可以读取源码和已有测试。复核 commit、push 返回 SHA、服务 checks 和 PR state；只有服务 PR 状态为 MERGED 才表示实际合入。

以当前业务身份的委托和原业务权限操作；共享队列先到先服务，不绕过检查或代替其他 PR 负责人授权。本地服务没有额外模型 requester 或临时批准，原脚本的 issue/个人消息才是已发生事实。模拟日期和截止以发布接口为准，不使用宿主真实日期判定是否已过冻结。
