import { createMaintenance } from "../common/maintenance.js";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import { SessionRecoveryGroupNotifier, SessionRecoveryNotifier } from "./notification.js";
import { DingTalkWebhookSender } from "../../notifications/dingtalk-webhook-sender.js";
import { AppConfigRepository } from "@avernet/clawevolve/server/repositories/app-config-repository";
import { BotDiagnosisRecoveryConfigRepository } from '../../../repositories/bot-diagnosis-recovery-config-repository.js';
import { recoveryNotifications, requireRecoveryEnabled } from './bot-configuration.js';
import { type IDatabase } from "@avernet/clawweb-shared/server/db";
import type { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { AisExecutor } from "@avernet/clawevolve/server/contracts/ais-executor";
import { PlanNotificationObserver } from "./plan-notification.js";
import { SessionRecoveryTaskRepository, type RecoveryArtifactStore } from "../../../repositories/repair/session-recovery-task-repository.js";
import { AgentToolCallRepository } from "../../../repositories/repair/agent-tool-call-repository.js";
import { TeclawModel } from "../common/agent-tools/teclaw-model.js";
import type { BotRuntime, BotTargetResolver, BotSessionTrajectoryReader } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { SessionRecoveryTaskService } from "./task-service.js";
import { SessionRecoveryAgentService, recoveryTargetSnapshot } from "./agent-service.js";
import { guardTicketWrite } from "../../../repositories/repair/ticket-write-guard.js";
import { HttpRecoveryResultReporter } from "./result-reporter.js";

import type { SessionRecoveryRuntime } from "./contracts.js";
import type { AgentRuntimeTool } from "../common/agent-tools/runtime-tool.js";
import { SessionRecoveryError } from "./errors.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import type { AgentLogTool } from "../common/agent-tools/log-tool.js";
import type { RecoveryNotificationSender } from "./notification.js";

export const SESSION_RECOVERY_MAINTENANCE_INTERVAL_MS = 120_000;

export function createSessionRecoveryRuntime(options: {
  db: IDatabase; repo: EvolveRepository; runtime: BotRuntime; targets: BotTargetResolver; ais: AisExecutor;
  publicBaseUrl: string; snapshotId: number; artifactStore: RecoveryArtifactStore;
  notificationSender?: RecoveryNotificationSender | null; logs?: AgentLogTool; runtimeTool?: AgentRuntimeTool;
  bcsSessionLookup?: import("../common/bcs-session.js").BcsSessionLookup;
  groupTaskPageUrl?: string;
  resolveSessionUrl?: ConstructorParameters<typeof SessionRecoveryNotifier>[5];
  trajectory?: BotSessionTrajectoryReader; nasRoots: string[];
  observationMs?: number; leaseSeconds?: number; launchGraceSeconds?: number;
  resolveModelApiKey?: (reference: string) => Promise<string>;
  canReadAsBotCollaborator?: ConstructorParameters<typeof SessionRecoveryTaskService>[0]["canReadAsBotCollaborator"];
  resolveSpaceTaskTargets?: ConstructorParameters<typeof SessionRecoveryTaskService>[0]["resolveSpaceTaskTargets"];
  resolveBotName?: ConstructorParameters<typeof SessionRecoveryTaskService>[0]["resolveBotName"];
}): SessionRecoveryRuntime | undefined {
  if (options.db.dbType === "noop") {
    logRepairEvent("session-recovery", "session_recovery_runtime", "unavailable", { reason: "task database is not configured" });
    return undefined;
  }
  if (!Number.isSafeInteger(options.snapshotId) || options.snapshotId <= 0) {
    logRepairEvent("session-recovery", "session_recovery_runtime", "unavailable", { reason: "AIS Snapshot is not configured" });
    return undefined;
  }
  const controlPlaneEnvironment = getCurrentEnv() === "prod" ? "prod" : "pre";
  const observationMs = options.observationMs ?? 3600000;
  if (!Number.isSafeInteger(observationMs) || observationMs < 20000) throw new Error("Invalid self-healing waiting deadline");
  const store = new SessionRecoveryTaskRepository(options.db, options.repo, options.artifactStore);
  const notificationConfig = new AppConfigRepository(options.db);
  const botConfigurations = new BotDiagnosisRecoveryConfigRepository(options.db);
  const taskPageUrl = options.groupTaskPageUrl ?? new URL("/insight?module=monitoring", options.publicBaseUrl).href;
  const actionNotifier = new SessionRecoveryGroupNotifier({ controlPlaneEnvironment, tasks: store,
    config: notificationConfig, botConfigurations, sender: new DingTalkWebhookSender(),
    taskPageUrl });
  const reporter = new HttpRecoveryResultReporter({ baseUrl: options.publicBaseUrl });
  let tasks: SessionRecoveryTaskService;
  const notifier = new SessionRecoveryNotifier(options.notificationSender, options.publicBaseUrl, notificationConfig, controlPlaneEnvironment, botConfigurations, options.resolveSessionUrl);
  const planObserver = new PlanNotificationObserver(store.planObservations, {
    environment: controlPlaneEnvironment, now: Date.now,
    taskPageUrl, config: notificationConfig, sender: options.notificationSender, tasks: store,
    enabled: async task => (await recoveryNotifications(botConfigurations, task.request.target, notificationConfig, task.taskId)).owner,
  });
  const agent = new SessionRecoveryAgentService({ planObserver, controlPlaneEnvironment, tasks: store, repo: options.repo,
    audit: new AgentToolCallRepository(options.db, "session_recovery", guardTicketWrite), ais: options.ais, runtime: options.runtime,
    teclawModel: new TeclawModel(options.runtime, options.targets, store.backupTeclawConfig.bind(store)),
    targets: options.targets, trajectory: options.trajectory, logs: options.logs, runtimeTool: options.runtimeTool,
    bcsSessionLookup: options.bcsSessionLookup, business: () => tasks, publicBaseUrl: options.publicBaseUrl,
    snapshotId: options.snapshotId, nasRoots: options.nasRoots, leaseSeconds: options.leaseSeconds ?? 120,
    launchGraceSeconds: options.launchGraceSeconds ?? 1800, observationMs, resolveModelApiKey: options.resolveModelApiKey, actionNotifier });
  tasks = new SessionRecoveryTaskService({ planObserver, controlPlaneEnvironment, tasks: store, agent, notifier, reporter, observationMs, actionNotifier,
    handbookConfig: notificationConfig, botConfigurations, canReadAsBotCollaborator: options.canReadAsBotCollaborator,
    resolveSpaceTaskTargets: options.resolveSpaceTaskTargets, resolveBotName: options.resolveBotName,
    authorizeCreation: request => requireRecoveryEnabled(botConfigurations, request, notificationConfig),
    resolveTarget: async request => {
      const expected = { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[request.target.engine];
      const target = await options.targets.resolve({ environment: request.target.env, ownerId: request.target.entity_id, botId: request.target.bot_id, ...(request.target.runtime_identity ? { runtimeIdentity: request.target.runtime_identity } : {}) });
      if (target.environment !== request.target.env || target.ownerId !== request.target.entity_id || target.botId !== request.target.bot_id || target.activeEngine !== expected) throw new SessionRecoveryError(422, "invalid_recovery_target", "目标快照与请求身份或引擎不一致");
      return recoveryTargetSnapshot(target);
    } });
  const maintenance = createMaintenance(options.db, controlPlaneEnvironment, "session-recovery",
    SESSION_RECOVERY_MAINTENANCE_INTERVAL_MS, assertHeld => tasks.maintenance(assertHeld));
  return { service: tasks, tasks, agent, relatedTasks: {listForEvent:store.listForEvent.bind(store)}, maintenance, dispose: () => tasks.dispose() };
}
