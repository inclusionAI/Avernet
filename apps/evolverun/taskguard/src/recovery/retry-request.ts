export type RecoveryRetryAdmission = Readonly<{ requestId: string; nodeId: string }>;

export type RetryCommandOptions = {
  nodeId?: string;
  flowId?: string;
  reason?: string;
  useCurrentDef?: boolean;
  debug?: boolean;
  inputOverrides?: Record<string, string>;
  recoveryEpoch?: number;
};

export function isRecoveryRequestId(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(value);
}

export function isRecoveryRunToken(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_][A-Za-z0-9_.:~-]{0,254}$/.test(value);
}

type RecoveryRetryRequest = RecoveryRetryAdmission & { flowId: string; expectedEpoch: number };
const USAGE = "用法: retry --node <id> --flowId <id> --recovery-epoch <epoch> --reason cortex-recovery:<requestId>";
const REASON_PREFIX = "cortex-recovery:";

/** Also used by the controller: callers may supply a typed action without using the parser. */
export function requireRecoveryRetryRequest(params: RetryCommandOptions): RecoveryRetryRequest {
  const { flowId, nodeId, reason, recoveryEpoch } = params;
  const requestId = typeof reason === "string" && reason.startsWith(REASON_PREFIX) ? reason.slice(REASON_PREFIX.length) : undefined;
  if (!isRecoveryRunToken(flowId) || !isRecoveryRunToken(nodeId) || !isRecoveryRequestId(requestId)
      || typeof recoveryEpoch !== "number" || !Number.isSafeInteger(recoveryEpoch) || recoveryEpoch < 0
      || recoveryEpoch >= Number.MAX_SAFE_INTEGER
      || params.useCurrentDef !== undefined || params.debug !== undefined || params.inputOverrides !== undefined) {
    throw new Error(USAGE);
  }
  return { flowId, nodeId, requestId, expectedEpoch: recoveryEpoch };
}

export function parseRecoveryRetryArgs(parts: string[]): RetryCommandOptions {
  const options = new Map<string, string>();
  for (let i = 0; i < parts.length; i += 2) {
    const flag = parts[i];
    const value = parts[i + 1];
    if (!["--node", "--flowId", "--reason", "--recovery-epoch"].includes(flag)
        || !value || value.startsWith("--") || options.has(flag)) throw new Error(USAGE);
    options.set(flag, value);
  }
  const epoch = options.get("--recovery-epoch");
  if (epoch === undefined || !/^\d+$/.test(epoch)) throw new Error(USAGE);
  const params = {
    nodeId: options.get("--node"), flowId: options.get("--flowId"),
    reason: options.get("--reason"), recoveryEpoch: Number(epoch),
  };
  requireRecoveryRetryRequest(params);
  return params;
}
