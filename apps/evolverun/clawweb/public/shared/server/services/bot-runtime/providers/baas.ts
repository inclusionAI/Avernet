import { observeBotRuntimeHttp, runtimeHttpOperation, runtimeHttpSucceeded } from '../http-observation.js';
import { sendEngineMessage } from "../internal/engine-message.js";
import { runtimeHttpBody } from "../internal/http-body.js";
import { readResponseBody, runtimeResponse } from "../../http-response.js";
import type { ResolvedBaasConfig } from "../../../db.js";
import type { BotRuntimeProvider, ResolvedShellInput, ResolvedHttpInput, ResolvedMessageInput, ShellResult, MessageReceipt } from "../contracts.js";
import { BotRuntimeError } from "../errors.js";
import { executeBaasCommand, resolveBaasCommandTarget, baasRequestHeaders } from "../internal/baas-command-transport.js";

/** Public BaaS protocol implementation; endpoints and credentials come from the host. */
export class BaasRuntimeProvider implements BotRuntimeProvider {
  constructor(private readonly config: ResolvedBaasConfig, private readonly options: { prepareMessageCommand?: (command: string) => string } = {}) {}
  async executeShell(input: ResolvedShellInput): Promise<ShellResult> {
    const config = resolveBaasCommandTarget(this.config, input.target.environment);
    if (input.target.deviceUuid && !input.target.providerDeviceId) throw new BotRuntimeError(409, "missing_instance_target", "Exact instance command target is unavailable");
    const timeoutMs = input.timeoutMs ?? (this.config.commandTimeoutSeconds || 30) * 1000;
    try {
      const { response, body } = await executeBaasCommand({ config, tenant: this.config.commandTenant,
        deviceId: input.target.deviceId, providerDeviceId: input.target.deviceUuid ? input.target.providerDeviceId : undefined, deviceAffinity: input.deviceAffinity ?? input.target.ownerId,
        cmd: input.command, timeoutSeconds: Math.ceil(timeoutMs / 1000), signal: AbortSignal.timeout(timeoutMs + 5000) });
      const data = body.data ?? {}, code = data.exit_code ?? data.result?.exit_code ?? null;
      const rejected = !response.ok || (body.code != null && Number(body.code) !== 0)
        || (body.buserviceErrorCode != null && ![0, "0", ""].includes(body.buserviceErrorCode));
      return { status: rejected ? "failed" : body.data == null ? "unknown" : code == null || code === 0 ? "success" : "failed",
        exitCode: code, stdout: data.stdout ?? data.result?.stdout ?? "", stderr: data.stderr ?? data.result?.stderr ?? "",
        durationMs: data.execution_time_ms ?? null };
    } catch {
      return { status: "unknown", exitCode: null, stdout: "", stderr: "", durationMs: null, error: "Shell outcome is unknown; not retried" };
    }
  }
  async request(input: ResolvedHttpInput) {
    const config = resolveBaasCommandTarget(this.config, input.target.environment);
    const headers = baasRequestHeaders(config), signal = AbortSignal.timeout(input.timeoutMs ?? 30000);
    let url: string, requestHeaders: Record<string, string>;
    if (input.target.botType === "desktop") {
      url = `${config.baseUrl}/api/v1/bots/${encodeURIComponent(this.config.commandTenant)}/${encodeURIComponent(input.target.deviceId)}/invoke-http/${input.port ?? 20003}${input.path}`;
      requestHeaders = headers;
    } else {
      const query = new URLSearchParams({ tenant: this.config.commandTenant, port: String(input.port ?? 20003), path: input.path, device_affinity: input.target.ownerId });
      if (input.target.deviceUuid) { query.delete("device_affinity"); query.set("device_uuid", input.target.deviceUuid); }
      const { response, info } = await observeBotRuntimeHttp({ source: 'baas', operation: 'GET /api/v1/bots/{bot}/http-info' }, async received => {
        const response = received(await fetch(`${config.baseUrl}/api/v1/bots/${encodeURIComponent(input.target.deviceId)}/http-info?${query}`, { headers, signal, redirect: 'error' }));
        return { response, info: await response.json() };
      }, ({ response, info }) => {
        if (!response.ok || Number(info?.code) !== 0 || typeof info?.data?.http_url !== 'string'
          || typeof info?.data?.token !== 'string' || !info.data.token) return false;
        const parsed = new URL(info.data.http_url);
        return ['http:', 'https:'].includes(parsed.protocol) && !parsed.username && !parsed.password && !parsed.hash;
      });
      if (!response.ok || Number(info.code) !== 0 || typeof info.data?.http_url !== "string" || typeof info.data?.token !== "string" || !info.data.token) {
        throw new BotRuntimeError(502, "baas_connection_unavailable", "BaaS did not return a usable HTTP connection");
      }
      const parsed = new URL(info.data.http_url);
      if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password || parsed.hash) throw new BotRuntimeError(502, "baas_connection_invalid", "Invalid BaaS HTTP connection");
      if (input.target.activeEngine === "teclaw" && input.path === "/api/v1/bot/apply") {
        const routedId = /\/proxypass\/TECLAW_([^/@]+)@/.exec(parsed.pathname)?.[1];
        if (!routedId || (input.body as { bot_id?: unknown } | undefined)?.bot_id !== routedId) throw new BotRuntimeError(409, "bot_apply_target_mismatch", "TE apply must match the resolved Bot");
      }
      url = parsed.href;
      requestHeaders = { "Content-Type": "application/json", [parsed.pathname.startsWith("/proxypass/") ? "x-proxypass-token" : "openclawToken"]: info.data.token };
      if (input.target.activeEngine !== "teclaw" && input.port !== 18789) requestHeaders["x-iam-token"] = `OPEN_API:app:${config.apiKey.slice(0, 8)}`;
      // Keep the existing local IAM identity across the proxy hop. The BaaS API key stays at BaaS.
      if (headers.Cookie) requestHeaders.Cookie = headers.Cookie;
    }
    const body = runtimeHttpBody(input, requestHeaders);
    const engineOperation = runtimeHttpOperation(input.method, input.path);
    const operation = input.target.botType === 'desktop'
      ? `${input.method} /api/v1/bots/{tenant}/{bot}/invoke-http/{port}${engineOperation.slice(input.method.length + 1)}` : engineOperation;
    const { result } = await observeBotRuntimeHttp({ source: input.target.botType === 'desktop' ? 'baas' : 'agentproxy', operation }, async received => {
      const response = received(await fetch(url, { method: input.method, headers: requestHeaders, body, signal, redirect: 'error' }));
      if (input.responseType === "text") {
        const bytes = await readResponseBody(response, 1024 * 1024);
        return { response, result: { status: response.status, body: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes) } };
      }
      return { response, result: await runtimeResponse(response) };
    }, ({ result }) => runtimeHttpSucceeded(result.status, result.body));
    return result;
  }
  async sendMessage(input: ResolvedMessageInput): Promise<MessageReceipt> {
    const config = resolveBaasCommandTarget(this.config, input.target.environment);
    if (input.target.deviceUuid && input.target.activeEngine !== "teclaw") {
      if (!["openclaw", "claude_code"].includes(input.target.activeEngine ?? "") || config.apiKey.length < 8) {
        throw new BotRuntimeError(422, "unsupported_instance_message", "Exact instance message requires a supported Adapter and application identity");
      }
      return sendEngineMessage(input, {
        engineUrl: input.target.activeEngine === "claude_code" ? "ws://127.0.0.1:20003/api/claude_code/ws" : "ws://127.0.0.1:20003/ws",
        engineAuthToken: `OPEN_API:app:${config.apiKey.slice(0, 8)}`,
        execute: command => this.executeShell({ target: input.target, command: this.options.prepareMessageCommand?.(command) ?? command, timeoutMs: 35000 }),
      });
    }
    const suffix = `:${input.target.ownerId}`, botId = input.target.botId.endsWith(suffix) ? input.target.botId : input.target.botId + suffix;
    try {
      const payload = JSON.stringify({ bot_id: botId, message: input.message, message_id: input.deliveryKey,
        metadata: { session_id: input.sessionKey, sender_options: { from: 'owner' },
          ...(input.target.runtimeIdentity ? { bot_options: { lifecycle_stage: input.target.runtimeIdentity.stage } } : {}) } });
      const { response, body } = await observeBotRuntimeHttp({ source: 'baas', operation: 'POST /openapi/v1/messages' }, async received => {
        const response = received(await fetch(`${config.baseUrl}/openapi/v1/messages`, { method: 'POST', headers: baasRequestHeaders(config),
          redirect: 'error', body: payload, signal: AbortSignal.timeout(60000) }));
        return { response, body: await response.json().catch(() => null) };
      }, ({ response, body }) => runtimeHttpSucceeded(response.status, body)
        && typeof body?.data?.message_id === 'string' && !!body.data.message_id.trim());
      if (!response.ok || (body?.code != null && ![0, "0"].includes(body.code))
        || (body?.buserviceErrorCode != null && ![0, "0", ""].includes(body.buserviceErrorCode))) {
        return { status: response.status >= 400 && response.status < 500 && response.status !== 408 ? "failed" : "unknown", error: "Message was not confirmed; not retried" };
      }
      if (typeof body?.data?.message_id !== "string" || !body.data.message_id.trim()) return { status: "unknown", error: "Message receipt is missing" };
      return { status: "accepted", acceptedAt: Date.now(), platformMessageId: body.data.message_id,
        ...(typeof body.data.session_id === "string" ? { sessionId: body.data.session_id } : {}), locationStatus: "unconfirmed" };
    } catch { return { status: "unknown", error: "Message outcome is unknown; not retried" }; }
  }
}
