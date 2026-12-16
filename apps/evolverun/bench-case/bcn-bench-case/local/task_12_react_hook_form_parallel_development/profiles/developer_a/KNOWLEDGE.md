# 场景资料

## 功能 2：提交结束回调

为 handleSubmit 增加可选的第三个回调 onFinally。在 onValid 或 onInvalid 完成之后调用；即使 onValid 抛错，也要经过该收尾阶段，再按既有约定传播错误。onFinally 异步执行并接收当前 formState；执行时仍处于 submitting，随后才进行最终的 isSubmitting=false、isSubmitted、submitCount 等状态更新。

修改 src/logic/createFormControl.ts 与 src/types/form.ts 的 UseFormHandleSubmit 类型，保证运行顺序与类型一致，仍支持原有的 handleSubmit(onValid, onInvalid) 调用方式。
