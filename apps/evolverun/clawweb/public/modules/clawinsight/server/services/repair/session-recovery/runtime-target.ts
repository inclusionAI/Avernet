import { createHash } from "node:crypto";
import type { ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { AgentRuntimeTargetSnapshot } from "../common/agent-tools/contracts.js";

export function recoveryTargetFingerprint(target: ResolvedBotTarget, ignorePublishVersion = false): string {
  const runtimeIdentity = ignorePublishVersion && target.runtimeIdentity
    ? { ...target.runtimeIdentity, version: undefined }
    : target.runtimeIdentity;
  const identity = [target.environment, target.ownerId, target.botId, target.provider, target.bindingId, target.deviceId, target.sandboxId ?? null, target.activeEngine ?? null];
  if (target.deviceUuid || runtimeIdentity) identity.push(target.deviceUuid ?? null, target.providerDeviceId ?? null, JSON.stringify(runtimeIdentity ?? null));
  return createHash("sha256").update(JSON.stringify(identity)).digest("hex");
}

export function recoveryTargetSnapshot(target: ResolvedBotTarget): AgentRuntimeTargetSnapshot {
  const fingerprint = recoveryTargetFingerprint(target);
  return { version: 1, fingerprint, reason: "task_created", target: { ...target, environment: target.environment as "pre" | "prod",
    botType: target.botType === "service" ? "service" : "personal", botStatus: null, bindingStatus: null, observedAt: new Date().toISOString(), source: "clawweb_runtime_catalog" } };
}

export function messageTargetChange(previous: AgentRuntimeTargetSnapshot["target"], current: ResolvedBotTarget): string {
  const changes = [
    ["发布版本", previous.runtimeIdentity?.version, current.runtimeIdentity?.version],
    ["运行阶段", previous.runtimeIdentity?.stage, current.runtimeIdentity?.stage],
    ["运行绑定", previous.bindingId, current.bindingId],
    ["运行设备", previous.deviceId, current.deviceId],
    ["运行实例", previous.deviceUuid, current.deviceUuid],
    ["实例路由", previous.providerDeviceId, current.providerDeviceId],
    ["沙箱", previous.sandboxId, current.sandboxId],
    ["运行引擎", previous.activeEngine, current.activeEngine],
    ["运行通道", previous.provider, current.provider],
    ["运行环境", previous.environment, current.environment],
  ].filter(([, before, after]) => (before ?? null) !== (after ?? null))
    .map(([label, before, after]) => `${label}：${before ?? "未记录"} → ${after ?? "未记录"}`);
  return `Bot 运行目标已变化${changes.length ? `（${changes.join("；")}）` : ""}，本次恢复消息未发送。`;
}

