export class SessionRecoveryError extends Error {
  constructor(public readonly status: number, public readonly code: string, message: string) { super(message); this.name = "SessionRecoveryError"; }
}

type CallbackFailure = "http" | "timeout" | "network" | "invalid_ack";

/** Fixed diagnostics only; never retain provider bodies, credentials, URLs or raw exception text. */
export class RecoveryResultCallbackError extends SessionRecoveryError {
  constructor(readonly logFields: { errorCode: string; reason: string; failureKind: CallbackFailure;
    httpStatus?: number; upstreamCode?: string; transportCode?: string }) {
    super(503, "recovery_result_unavailable", logFields.reason);
  }
}

export const scheduleUnavailable = () => new SessionRecoveryError(503, 'recovery_schedule_unavailable', '自愈调度数据未就绪，保留任务等待处理');
export const scheduleConflict = () => new SessionRecoveryError(409, 'recovery_schedule_conflict', '自愈调度状态已变化，请重试');
