/** Safe, allowlisted wording. Exception message/body is never a display fallback. */
const errors: Record<string, string> = {
  EXECUTION_DISABLED: '补偿执行尚未启用，当前只能预览。',
  INVALID_FLOW_SELECTION: '请选择 1–100 个不重复的有效运行 ID。',
  INVALID_COMPLETION_RANGE: '请选择有效且不超过 31 天的绝对时间范围。',
  AMBIGUOUS_RANGE: '请选择时间范围或运行 ID，不可同时提交。',
  CONFIG_REQUIRED: '请选择接收配置。',
  CONFIG_NOT_FOUND: '所选接收配置已不可用，请重新预览。',
  INVALID_INPUT: '补偿请求格式不正确，请检查输入。',
  INVALID_CURSOR: '预览分页标识无效，请从当前范围重新生成预览。',
  INVALID_PAGE_LIMIT: '预览每批数量无效，请使用 1–50 项。',
  ITEM_SNAPSHOT_DRIFT: '预览指纹已变化，本项未发送，请重新预览。',
  COMPENSATION_AUDIT_FAILED: '补偿审计未确认落库，投递结果未知；请人工核实接收方和现有回调日志，不会重试。',
  REASON_TOO_LONG: '补偿原因最多 500 字。',
  INVALID_ITEM_SELECTION: '请选择有效的补偿项。',
  SELECTION_NOT_ELIGIBLE: '所选项已不符合补偿条件。',
  CALLBACK_LOG_EXISTS: '该运行已有终态回调记录，请重新预览。',
  PREVIEW_EXPIRED: '预览已过期，请重新预览；结果未知项请先人工核实。',
  PREVIEW_NOT_FOUND: '预览不存在或当前身份不可访问。',
  RUN_NOT_FOUND_IN_WORKFLOW: '所选运行不属于当前工作流或不可访问。',
  DATABASE_UNAVAILABLE: '补偿服务存储暂不可用，请先核实现有回调日志，再重新预览。',
  SERVICE_CLOSED: '补偿服务暂不可用，请先核实现有回调日志，再重新预览。',
  COMPENSATION_UNAVAILABLE: '补偿服务暂不可用，请先核实现有回调日志，再重新预览。',
  COMPENSATION_SECURITY_NOT_MOUNTED: '补偿服务安全验证尚未就绪。',
  COMPENSATION_ADMIN_REQUIRED: '当前身份无补偿管理权限。',
  IDENTITY_REQUIRED: '当前身份未通过补偿管理验证。',
  UNAUTHENTICATED: '请先完成登录验证。',
  CSRF_REJECTED: 'CSRF 请求验证未通过，请联系管理员核对补偿请求安全配置后重试。',
  ORIGIN_NOT_ALLOWED: '当前页面来源未加入服务端允许列表，请联系管理员核对补偿服务来源配置后重试。',
};
const reasons: Record<string, string> = {
  ...errors,
  NOT_TERMINAL: '运行尚未进入终态',
  TERMINAL_EVENT_NOT_SUBSCRIBED: '配置未订阅该运行对应的终态事件',
  NO_TERMINAL_CALLBACK_LOG: '未找到该运行的终态回调记录，可补偿',
  EXPLICIT_RUN_RESEND: '按运行 ID 显式重发终态回调（不受已有终态回调记录限制）',
  // Historical success-only snapshots retain their original meaning, not new eligibility rules.
  NOT_SUCCEEDED: '运行尚未成功结束',
  TRIAL_RUN: '试运行不允许补偿',
  RUN_ENVIRONMENT_UNVERIFIED: '运行环境尚未验证',
  COMPLETION_TIME_MISSING: '缺少可信结束时间',
  RETRY_EPOCH_UNVERIFIED: '运行重试代次尚未验证',
  NODE_OWNERSHIP_MISMATCH: '节点与运行归属不一致',
  RESULT_MISSING: '缺少运行结果',
  INVALID_RUN_JSON: '运行数据结构无效',
  INVALID_STATE_JSON: '运行状态结构无效',
  FANOUT_REQUIRES_REVIEW: '并行分支运行需要人工核实',
  CONFIG_DISABLED: '接收配置已停用',
  SUCCESS_EVENT_NOT_SUBSCRIBED: '配置未订阅成功事件',
  INVALID_SUBSCRIPTION: '事件订阅配置无效',
  UNSAFE_TARGET: '接收地址不满足安全条件',
  CONFIG_DRIFT: '接收配置已变化',
  ITEM_SNAPSHOT_DRIFT: '预览指纹已变化，本项未发送，请重新预览。',
  EXECUTION_HALTED: '本次执行已暂停，后续项未发送',
  CALLBACK_LOG_EXISTS: '该运行已有终态回调记录',
  NO_SUCCESS_CALLBACK_LOG: '未找到 workflow_succeeded 回调记录，可补偿',
  RUN_SNAPSHOT_DRIFT: '运行快照已变化',
  RUN_MISSING: '运行记录已不可用',
  ADMIN_STOP: '管理员已停止尚未发送的通知',
  ADMIN_STOP_BEFORE_POST: '通知发送前已被管理员停止',
  HTTP_OUTCOME_UNKNOWN: 'HTTP 投递结果未知，不可重发',
  HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION: 'HTTP 已接收，不代表业务成功',
};
export function callbackCompensationErrorStatus(error: unknown) {
  return error && typeof error === 'object' && 'status' in error ? error.status : undefined;
}
export function callbackCompensationErrorCode(error: unknown) {
  if (!error || typeof error !== 'object') return undefined;
  const data = 'data' in error ? error.data : error;
  return data && typeof data === 'object' && 'code' in data ? data.code : undefined;
}
/** Request security configuration is not identity revocation; all other 401/403 errors fail closed. */
export function callbackCompensationAuthorizationDenied(error: unknown): boolean {
  const status = callbackCompensationErrorStatus(error);
  if (![401, 403].includes(Number(status))) return false;
  const code = callbackCompensationErrorCode(error);
  return status !== 403 || (code !== 'ORIGIN_NOT_ALLOWED' && code !== 'CSRF_REJECTED');
}
export function callbackCompensationErrorMessage(error: unknown, fallback: string): string {
  const code = callbackCompensationErrorCode(error);
  return typeof code === 'string' && Object.prototype.hasOwnProperty.call(errors, code) ? errors[code] : fallback;
}
export function callbackCompensationReason(code: string): string {
  if (Object.prototype.hasOwnProperty.call(reasons, code)) return reasons[code];
  return '服务端尚未确认安全投递条件';
}
