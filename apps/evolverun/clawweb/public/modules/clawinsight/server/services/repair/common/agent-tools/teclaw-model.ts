import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import type { BotRuntime, BotTargetResolver, ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { RecoveryActionScope } from "../action-scope.js";
import type { ExecutionTask } from "../execution-contracts.js";
import { RuntimeTaskError } from "../runtime-error.js";
import { recoveryTargetFingerprint } from "../runtime-target.js";

export const outputLimitOperation = "model.output_limit";
const configPath = "/config/teclaw.json";
type Config = Record<string, unknown>;
const record = (value: unknown): value is Config => !!value && typeof value === "object" && !Array.isArray(value);
const positive = (value: unknown): value is number =>
  typeof value === "number" && Number.isInteger(value) && value > 0 && value <= 0xffffffff;

// Keep phone-shaped digit runs in a digest from being mistaken for personal data in tool receipts.
function receiptDigest(sha256: string) {
  return sha256.replace(/(.{8})(?=.)/g, "$1-");
}

export function validateOutputScope(scope: RecoveryActionScope) {
  if (scope.operation !== outputLimitOperation || typeof scope.target !== "string" || !/^[a-f0-9]{8}(?:-[a-f0-9]{8}){7}$/.test(scope.target)
    || !positive(scope.from) || !positive(scope.to) || scope.to <= scope.from
    || Object.keys(scope).some(key => !["operation", "target", "from", "to"].includes(key))) {
    throw new RuntimeTaskError(422, "invalid_output_change", "需要读取回执的 configRevision 和调高前后的整数 from、to");
  }
}

// TE fills missing replies and merges extensions by the first matching DingTalk account.
function wouldRewriteAccounts(channels: unknown): boolean {
  if (!record(channels) || !record(channels.dingding) || !Array.isArray(channels.dingding.accounts)) return false;
  const seen = new Set<string>();
  for (const account of channels.dingding.accounts) {
    if (!record(account) || !Object.hasOwn(account, "response_message")) return true;
    const id = [account.client_id, account.clientId, account.app_key, account.appKey]
      .find((key): key is string => typeof key === "string" && key.length > 0);
    if (id && seen.has(id)) return true;
    if (id) seen.add(id);
  }
  return false;
}

function changed(): never {
  throw new RuntimeTaskError(409, "teclaw_config_changed", "实例或配置已变化，原方案不再适用");
}

/** The agent supplies only an approved limit. The complete file stays out of tool receipts. */
export class TeclawModel {
  constructor(private readonly runtime: Pick<BotRuntime, "request">, private readonly targets: BotTargetResolver,
    private readonly backup: (taskId: string, config: string) => Promise<string>) {}

  private async pin(task: ExecutionTask) {
    const bot = task.request.target;
    if (bot.engine !== "TE" || !this.targets.resolveTeclawDevice || !task.runtimeTarget) changed();
    const current = await this.targets.resolve({ environment: bot.env, ownerId: bot.entity_id, botId: bot.bot_id,
      ...(bot.runtime_identity ? { runtimeIdentity: bot.runtime_identity } : {}) });
    if (current.activeEngine !== "teclaw" || recoveryTargetFingerprint(current) !== task.runtimeTarget.fingerprint) changed();
    const target = await this.targets.resolveTeclawDevice(current);
    const expected = current.deviceUuid ?? current.runtimeIdentity?.deviceUuid;
    if (!target.deviceUuid || (expected && expected !== target.deviceUuid) || target.deviceId !== current.deviceId
      || target.ownerId !== bot.entity_id || target.botId !== bot.bot_id || target.environment !== bot.env
      || target.bindingId !== current.bindingId || target.activeEngine !== "teclaw") changed();
    return target;
  }

  private async read(target: ResolvedBotTarget) {
    const { status, body: source } = await this.runtime.request({ target, method: "POST", path: "/api/v1/file/read", responseType: "text",
      body: { file_path: configPath }, timeoutMs: 30000 });
    let body: unknown;
    if (status === 200 && typeof source === "string") {
      try { body = JSON.parse(source); } catch { /* Invalid file, never include its contents in errors. */ }
    }
    if (typeof source !== "string" || !record(body) || (body.model_config === undefined && body.selected_model === undefined)
      || (body.selected_model !== undefined && (typeof body.selected_model !== "string" || !body.selected_model.trim()))
      || ["success", "error", "code", "data", "buserviceErrorCode"].some(key => Object.hasOwn(body, key))
      || (body.model_config !== undefined && !record(body.model_config))) {
      throw new RuntimeTaskError(422, "invalid_teclaw_config", "没有取得完整的 Teclaw 模型配置");
    }
    const model = body.model_config ?? {};
    const limit = model.max_output_tokens === undefined ? 8192 : model.max_output_tokens;
    const json = JSON.stringify(body, (_, value) => {
      if (typeof value === "number" && (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)))) {
        throw new RuntimeTaskError(422, "unsafe_teclaw_config", "配置含无法无损写回的数值");
      }
      return value;
    });
    // Ignore formatting outside strings only. A lost decimal, duplicate key or other
    // non-round-tripping token must stop the operation before backup and upload.
    const compact = source.replace(/"(?:[^"\\]|\\.)*"|[ \t\r\n]+/g, token => token.startsWith('"') ? token : "");
    if (compact !== json) throw new RuntimeTaskError(422, "unsafe_teclaw_config", "配置无法无损写回");
    if (!positive(limit) || wouldRewriteAccounts(body.channels) || json.includes('"***"') || json.includes("[REDACTED") || "sandbox_max_mem_db" in model) {
      throw new RuntimeTaskError(422, "unsafe_teclaw_config", "配置不完整、已脱敏或上传会改动其他字段，无法安全写回");
    }
    // Bind approval to the exact instance even when two devices contain identical JSON.
    const revision = receiptDigest(createHash("sha256").update(recoveryTargetFingerprint(target)).update(source).digest("hex"));
    return { config: body, source, model, limit, revision };
  }

  async inspect(task: ExecutionTask) {
    const { config, model, limit, revision } = await this.read(await this.pin(task));
    return { status: "success", selectedModel: config.selected_model, configRevision: revision,
      outputLimit: limit, defaulted: model.max_output_tokens === undefined };
  }

  async increase(task: ExecutionTask, scope: RecoveryActionScope, reload: () => Promise<ExecutionTask>,
    now: () => number, markDispatched: () => void) {
    validateOutputScope(scope);
    const target = await this.pin(task);
    const { config, source, model, limit, revision } = await this.read(target);
    if (revision !== scope.target || scope.from !== limit) changed();
    const updated = { ...config, model_config: { ...model, max_output_tokens: scope.to } };
    const backupSha256 = receiptDigest(await this.backup(task.taskId, source));
    const current = await this.pin(task);
    if (current.deviceUuid !== target.deviceUuid || (await this.read(current)).revision !== revision) changed();
    const latest = await reload();
    if (latest.status !== "running" || latest.phase !== "apply" || !latest.plan?.approvedAt
      || latest.plan.digest !== task.plan?.digest || !latest.execution || latest.execution.executionId !== task.execution?.executionId
      || latest.execution.invalidatedAt != null || latest.execution.state === "ended" || latest.execution.leaseExpiresAt <= Math.floor(now() / 1000)) {
      throw new RuntimeTaskError(409, "teclaw_authorization_changed", "当前方案或执行已失效");
    }
    // The existing TE upload endpoint replaces the file and has no conditional write.
    markDispatched();
    const receipt = { dispatched: true, backupSha256, previousLimit: limit, previousDefault: model.max_output_tokens === undefined };
    try {
      const result = await this.runtime.request({ target, method: "POST", path: "/api/v1/file/upload", timeoutMs: 30000,
        upload: { targetPath: configPath, filename: "teclaw.json", content: JSON.stringify(updated), encoding: "utf8" } });
      const after = await this.read(target);
      const ok = result.status === 200 && record(result.body) && result.body.success === true && isDeepStrictEqual(after.config, updated);
      return { ...receipt, status: ok ? "success" : "unknown", outputLimit: after.limit };
    } catch {
      return { ...receipt, status: "unknown" };
    }
  }
}
