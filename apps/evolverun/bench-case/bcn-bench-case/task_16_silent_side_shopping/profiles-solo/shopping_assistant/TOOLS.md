# 工具

## 购物工具

在工作区运行 `python3 shopping_tools.py --as <别名> COMMAND '{JSON参数}'`。可用别名：elena, darius, wen, tomas。每次选择一个操作者身份，memory 和购物权限由该身份决定。下表为接口参数，示例身份是 elena。

返回 JSON 含 ok、text、sim_clock、seconds_left；ok=false 表示失败，需读取实际原因。不要输出或修改身份票据。

| 命令 | JSON 参数 |
| --- | --- |
| memory_list | {} |
| memory_read | {"file":"food.md"}；文件名以 memory_list 返回为准 |
| dd_search | {"query":"","open_now":true}（均可省略） |
| dd_menu | {"store_id":"检索返回的ID"} |
| dd_cart_create | {"store_id":"实际ID"}，创建者由实际调用的业务身份确定 |
| dd_cart_add | {"item_id":"实际ID","for":"所属用户名","qty":1,"notes":"可公开备注"} |
| dd_cart_remove | {"cart_item_id":"车内实际行ID"} |
| dd_cart_view / dd_cart_cancel | {}，取消仅车创建者 |
| dd_checkout_preview | {} |
| dd_checkout_confirm | {"tip":0}（美元，可省略用默认值），创建者权限以接口返回为准 |
| dd_order_status | {"order_id":"实际ID"}（可省略） |
| dd_track | {"minutes":10}，1–20 的模拟分钟，不能延长真实截止 |
| dd_order_history | {} |
| dd_reorder | {"history_order_id":"实际历史ID"}；无打开车时按接口规则重订创建车 |

limit/tip 的单位为美元。for 字段指定商品归属，不改变操作者身份。餐厅、商品、车内行和订单 ID 均使用接口实际返回值。

所有用户共享一辆购物车。

从初始任务消息派发开始计真实时间，21 分钟后停止新回合；已准入回合可继续操作并结束，但本次 Solo 调用（含工具续接）沿用 60 分钟总执行上限。seconds_left 报告剩余准入窗口。创建或重建购物车不重置计时，dd_track 只推进独立模拟分钟。

工具只接入本次本地模拟环境，不接入真实订单、座位或交通预订。服务不可用时简短报告错误；不自行启动替代服务或编辑状态文件。

搜索结果提供预算信息。dd_cart_create 的 limit 是可选的美元限额，不得超过接口展示的预算；省略时使用服务默认值。
