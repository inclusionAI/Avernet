# 场景资料

## 功能 6：提交 context 透传

扩展 handleSubmit 返回的提交函数，使其支持 (event?, context?)，context 可为任意类型。内部调用按 onValid(data, event, context)、onInvalid(errors, event, context) 和 transformData(data, context) 传参；未提供 context 时，该参数位置仍传入 undefined。支持通过可选配置提供数据转换。

在 src/types/form.ts 的 UseFormHandleSubmit、SubmitHandler、SubmitErrorHandler 和转换配置中表达可选的 context 参数及其类型，可使用带默认值的 TSubmitContext = unknown 泛型或等价的类型推断方案；类型与实现应一致。相关实现位于 src/logic/createFormControl.ts。

转换配置通过 handleSubmit(onValid, onInvalid, { transformData }) 提供。

onValid 和 onInvalid 均允许缺省；即使二者均为 undefined，返回的提交函数仍应可调用，不能仅因缺少回调而抛错。已提供回调时，继续遵守前述传参和错误传播约定。
