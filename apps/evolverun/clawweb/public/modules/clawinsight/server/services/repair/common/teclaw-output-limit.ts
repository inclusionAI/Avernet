import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import type { BotRuntime, ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { RuntimeTaskError } from "./runtime-error.js";
import type { RecoveryActionScope } from "./action-scope.js";

export const outputOperation = "model.output_limit";
export const configPath = "/config/teclaw.json";
type Config = Record<string, unknown>;
const object = (value: unknown): value is Config => !!value && typeof value === "object" && !Array.isArray(value);
const positive = (n: unknown): n is number => typeof n === "number" && Number.isInteger(n) && n > 0 && n <= 0xffffffff;

export function validateOutputChange(scope: RecoveryActionScope) {
  if (scope.operation !== outputOperation || typeof scope.target !== "string" || !/^[a-f0-9]{64}$/.test(scope.target)
    || !positive(scope.from) || !positive(scope.to) || scope.to <= scope.from
    || Object.keys(scope).some(key => !["operation", "target", "from", "to"].includes(key))) {
    throw new RuntimeTaskError(422, "invalid_output_change", "填入读取回执的 configRevision 和明确调高的整数 from、to");
  }
}

// The file API returns raw JSON. Never send an Agent-supplied file or replay a masked read.
async function readConfig(runtime: BotRuntime, target: ResolvedBotTarget) {
  if (target.activeEngine !== "teclaw") throw new RuntimeTaskError(403, "unsupported_engine", "仅支持 Teclaw");
  const { status, body } = await runtime.request({ target, method: "POST", path: "/api/v1/file/read",
    body: { file_path: configPath }, timeoutMs: 30000 });
  if (status !== 200 || !object(body) || ["success", "error", "code", "data", "buserviceErrorCode"].some(key => Object.hasOwn(body, key))
    || (body.model_config !== undefined && !object(body.model_config))) {
    throw new RuntimeTaskError(422, "invalid_teclaw_config", "未取得完整的 Teclaw JSON 配置");
  }
  const model = body.model_config ?? {};
  const limit = model.max_output_tokens === undefined ? 8192 : model.max_output_tokens;
  const serialized = JSON.stringify(body);
  if (!positive(limit) || serialized.includes('"***"') || serialized.includes("[REDACTED")
    || "sandbox_max_mem_db" in model || Buffer.byteLength(serialized) > 2 * 1024 * 1024) {
    throw new RuntimeTaskError(422, "unsafe_teclaw_config", "无法安全保留现有 Teclaw 配置");
  }
  return { config: body, model, limit, revision: createHash("sha256").update(serialized).digest("hex") };
}

export async function inspectOutputLimit(runtime: BotRuntime, target: ResolvedBotTarget) {
  const { config, revision, limit, model } = await readConfig(runtime, target);
  return { status: "success", httpStatus: 200, configRevision: revision, outputLimit: limit, defaulted: model.max_output_tokens === undefined,
    selectedModel: typeof config.selected_model === "string" ? config.selected_model : null };
}

export async function increaseOutputLimit(runtime: BotRuntime, target: ResolvedBotTarget,
  scope: RecoveryActionScope, revalidate: () => Promise<void>, markDispatched: () => void) {
  validateOutputChange(scope);
  const { config, model, revision, limit } = await readConfig(runtime, target);
  if (revision !== scope.target || scope.from !== limit) {
    throw new RuntimeTaskError(409, "teclaw_config_changed", "配置已变化，原方案不再适用");
  }
  const updated = { ...config, model_config: { ...model, max_output_tokens: scope.to } };
  const content = JSON.stringify(updated);
  if (Buffer.byteLength(content) > 2 * 1024 * 1024) throw new RuntimeTaskError(422, "teclaw_config_too_large", "配置超过上传限制");
  await revalidate();
  // Teclaw only supports whole-file uploads. Catch edits during authorization/target checks.
  // There is no atomic precondition for an external edit between the final read and upload.
  const latest = await readConfig(runtime, target);
  if (latest.revision !== revision) {
    throw new RuntimeTaskError(409, "teclaw_config_changed", "写入前配置已变化，未上传");
  }
  markDispatched();
  const response = await runtime.request({ target, method: "POST", path: "/api/v1/file/upload", timeoutMs: 30000,
    upload: { targetPath: configPath, filename: "teclaw.json", content, encoding: "utf8" } });
  // A failed upload may already have written NAS before the engine reconciled its settings.
  if (response.status !== 200 || !object(response.body) || response.body.success !== true) {
    return { status: "unknown", dispatched: true, httpStatus: response.status };
  }
  const after = await readConfig(runtime, target);
  return { status: isDeepStrictEqual(after.config, updated) ? "success" : "unknown",
    dispatched: true, previousLimit: limit, previousDefault: model.max_output_tokens === undefined, outputLimit: after.limit };
}
