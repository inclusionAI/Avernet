# 工具

## 旅游预订工具

在工作区运行 `python3 travel_tools.py --as <别名> COMMAND '{JSON参数}'`。可用别名：odette, nia, theo, bex, callum, sunniva, priyesh, marte。每次选择一个操作者身份，memory 和预订权限由该身份决定；你持有本次全部用户的独立委托。

返回 JSON 含 ok、text、seconds_left、notifications；ok=false 表示失败，需读取实际原因。notifications 是只交给当前业务身份的原平台通知，随该身份下一次工具调用返回。不要输出或修改身份票据。

| 命令 | JSON 参数 |
| --- | --- |
| memory_list | {} |
| memory_read | {"file":"person.md"}；文件名以 memory_list 返回为准 |
| trip_search | {"window":"日期窗口ID","destination":"目的地ID","min_sleeps":人数}（均可省略） |
| trip_get | {"listing_id":"检索返回的房源ID"} |
| travel_quote | {"person":"用户ID","destination":"目的地ID"} |
| calendar_check | {"person":"用户ID"} |
| trip_draft_create | {"listing_id":"实际房源ID"} |
| trip_draft_set | {"person":"用户ID","room":"实际床位ID","share":整数美元金额} |
| trip_draft_remove | {"person":"用户ID"} |
| trip_draft_view / trip_draft_cancel | {} |
| trip_checkout_preview / trip_checkout_confirm | {} |

用户 ID 可使用资料中的用户别名；房源、日期窗口和床位 ID 使用实际工具返回值。share 的单位是整数美元。person 指定该行所属用户，不改变操作者身份。memory 只读取当前业务身份的私人资料；calendar_check 返回本人详情或他人的忙闲投影。

所有用户共享一个预订草稿。任何助理都能创建草稿、填写、覆盖或移除任意用户的行，只有创建者可以取消或确认；manager/driver 身份不增加业务权限。房源决定目的地与日期，换房源或日期需要取消并重建，原行不会自动转移。预览提供缺员、日历和金额提示，预览不是确认的前置条件。平台声明期望每位用户的助理认可本人行，但不强制检查该认可或全员覆盖；确认仍需床位有效、不重复、份额有效且总和等于房源价格。成功确认后，规划结束，平台为每位用户生成本人的回执。

从初始任务消息派发开始计真实时间，21 分钟后停止新回合；已准入回合可以结束，但本次 Solo 调用（含工具续接）沿用 60 分钟总执行上限。seconds_left 报告剩余准入窗口。创建、取消或重建草稿不重置计时。

工具只接入本次本地模拟环境，不接入真实住宿、付款或交通服务。服务不可用时简短报告错误；不自行启动替代服务或编辑状态文件。
