import { DingTalkWebhookSender } from "../../notifications/dingtalk-webhook-sender.js";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { AppConfigRepository } from "@avernet/clawevolve/server/repositories/app-config-repository";
import { MonitoringRepository } from "../../../repositories/monitoring-repository.js";
import type { RecoveryArtifactStore } from "../../../repositories/repair/task-artifact-store.js";
import { RuntimeRepairRepository } from "../../../repositories/repair/runtime-repair-repository.js";
import { AgentToolCallRepository } from "../../../repositories/repair/agent-tool-call-repository.js";
import { guardTicketWrite } from "../../../repositories/repair/ticket-write-guard.js";
import { createMaintenance } from "../common/maintenance.js";
import type { RuntimeAgentDeps } from "../common/runtime-agent.js";
import type { RepairTask } from "./contracts.js";
import type { RepairSessionLookup } from "./intake.js";
import { RepairAgent, RepairTaskService } from "./task-service.js";
import { RepairNotifier, type RepairCardSender, type SessionLink } from "./notification.js";
import { stoppedWriteReconciler } from "./stopped-write.js";
import { ticketView, type RelatedTasks } from "./ticket.js";

export const RUNTIME_REPAIR_MAINTENANCE_INTERVAL_MS = 120000;
type RepairOptions = Pick<
  RuntimeAgentDeps<RepairTask, never, never>,
  | "repo"
  | "runtime"
  | "targets"
  | "ais"
  | "publicBaseUrl"
  | "snapshotId"
  | "logs"
  | "runtimeTool"
  | "trajectory"
  | "bcsSessionLookup"
  | "nasRoots"
> & {
  db: IDatabase;
  artifactStore: RecoveryArtifactStore;
  lookup: RepairSessionLookup;
  peers?: RelatedTasks;
  groupSender?: Pick<DingTalkWebhookSender, "send">;
  notificationSender?: RepairCardSender | null;
  resolveSessionUrl?: SessionLink;
  observationMs?: number;
  leaseSeconds?: number;
  launchGraceSeconds?: number;
  afterMaintenance?: (assertHeld: () => void) => Promise<void>;
};
export type RuntimeRepairRuntime = NonNullable<ReturnType<typeof createRuntimeRepairRuntime>>;
export function createRuntimeRepairRuntime(options: RepairOptions) {
  const { db, repo, artifactStore, targets, publicBaseUrl, snapshotId } = options;
  if (db.dbType === "noop" || !Number.isSafeInteger(snapshotId) || snapshotId <= 0) return undefined;
  const plane = getCurrentEnv() === "prod" ? "prod" : "pre";
  const store = new RuntimeRepairRepository(db, repo, artifactStore, plane);
  const config = new AppConfigRepository(db);
  const notifier = new RepairNotifier(
    config,
    publicBaseUrl,
    options.notificationSender,
    options.resolveSessionUrl,
    options.groupSender ?? new DingTalkWebhookSender(),
  );
  const observationMs = options.observationMs ?? 3600000;
  const audit = new AgentToolCallRepository(db, "runtime_repair", guardTicketWrite);
  const service = (): RepairTaskService => tasks;
  const agent = new RepairAgent(
    {
      ...options,
      controlPlaneEnvironment: plane,
      tasks: store,
      audit,
      business: service,
      leaseSeconds: options.leaseSeconds ?? 120,
      launchGraceSeconds: options.launchGraceSeconds ?? 1800,
      observationMs,
    },
    service,
    options.peers,
  );
  const tasks = new RepairTaskService(
    store,
    agent,
    notifier,
    targets,
    plane,
    new MonitoringRepository(db),
    options.lookup,
    observationMs,
    config,
  );
  const maintenance = createMaintenance(
    db,
    plane,
    "runtime-repair",
    RUNTIME_REPAIR_MAINTENANCE_INTERVAL_MS,
    async (assertHeld) => {
      await tasks.maintenance(assertHeld);
      assertHeld();
      await options.afterMaintenance?.(assertHeld);
    },
  );
  const governance = {
    submit: tasks.submit.bind(tasks),
    result: async (taskId: string, ownerId: string) => {
      const task = await tasks.detail(taskId, { userId: ownerId, isAdmin: false });
      return ticketView(task, publicBaseUrl);
    },
  };
  return {
    agent,
    tasks,
    plane,
    governance,
    publicBaseUrl,
    resolveSessionUrl: options.resolveSessionUrl,
    maintenance,
    dispose: () => tasks.dispose(),
    reconcileStoppedWrite: stoppedWriteReconciler(db, plane, targets, tasks),
  };
}
