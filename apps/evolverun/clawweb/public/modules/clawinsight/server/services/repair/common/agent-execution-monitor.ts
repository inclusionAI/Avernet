import { createMaintenance } from "./maintenance.js";
import { submittedAisUser } from "@avernet/clawevolve/server/services/ais/ais-task-runner";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import { logRepairEvent, repairLogError } from "./logging.js";
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "./task-control-plane.js";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { AisExecutor } from "@avernet/clawevolve/server/contracts/ais-executor";
import type { AisStatusHandler } from "@avernet/clawevolve/server/services/ais/status-handler";
import { aisContractForStep } from "@avernet/clawevolve/server/services/ais/ais-artifact-contract";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";

/** Recover missing Base callbacks through the same injected business lifecycle handlers. */
export async function reconcileAgentExecutions(deps: {
  controlPlaneEnvironment: AgentControlPlaneEnvironment;
  db: IDatabase;
  repo: EvolveRepository;
  providers: Readonly<Record<string, Pick<AisExecutor, "getJobStatusDetail" | "stopExecution">>>;
  handlers: Readonly<Record<string, AisStatusHandler>>;
  nowSeconds?: () => number;
  assertHeld?: () => void;
}): Promise<void> {
  await Promise.all(
    Object.keys(deps.providers).map(async (type) => {
      let cursor = 0;
      for (;;) {
        deps.assertHeld?.();
        let rows: { id: number; step_id: string; task_id: string }[];
        try {
          rows = await deps.db.query<{ id: number; step_id: string; task_id: string }>(
            "SELECT s.id, s.step_id, s.task_id FROM ce_steps s JOIN ce_tasks t ON s.task_id = t.task_id WHERE t.task_type = ? AND s.step_type = 'agent_execution' AND s.status IN ('created','dispatching','dispatched','running') AND s.id > ? ORDER BY s.id ASC LIMIT 100",
            [type, cursor],
          );
        } catch (error) {
          // A transient list-query reset (e.g. read ECONNRESET) is not evidence of business failure,
          // matching the per-step treatment below: surface it for operators on the execution-monitor
          // channel and let the next monitor tick retry, instead of aborting the whole scan as
          // maintenance_failed which alarms the session-recovery CDO for a one-off transport blip.
          logRepairEvent("agent-execution-monitor", "agent_execution_monitor", "scan_list_failed", {
            environment: deps.controlPlaneEnvironment,
            ...repairLogError(error),
          });
          return;
        }
        if (!rows.length) return;
        for (const row of rows) {
          deps.assertHeld?.();
          cursor = row.id;
          try {
            const task = await deps.repo.findTask(row.task_id),
              step = await deps.repo.findStep(row.step_id);
            if (!task || !step) continue;
            const config = JSON.parse(task.config_json),
              contract = aisContractForStep(config, JSON.parse(step.ext_json ?? "{}"), step.step_id);
            if (resolveTaskControlPlaneEnvironment(config) !== deps.controlPlaneEnvironment) continue;
            const name = contract?.aisBase.statusHandler;
            if (
              name !== type ||
              task.task_type !== type ||
              !Object.hasOwn(deps.handlers, name) ||
              !Object.hasOwn(deps.providers, name)
            )
              continue;
            const execution = config.execution;
            const current = execution?.executionId === contract?.aisBase.executionId;
            const expired =
              current &&
              execution.state !== "ended" &&
              execution.leaseExpiresAt <= (deps.nowSeconds?.() ?? Math.floor(Date.now() / 1000));
            const provider = deps.providers[name];
            let reason = expired ? "AGENT_LEASE_EXPIRED" : "";
            let errorMessage = "已保存业务进度与操作审计",
              retryable = true;
            if (step.bot_run_id) {
              // A temporary query failure is not evidence of business failure.
              deps.assertHeld?.();
              const remote = await provider.getJobStatusDetail(step.bot_run_id);
              if (
                remote.status === "stopped" ||
                remote.status === "success" ||
                (remote.status === "failed" && remote.rawStatus !== "notfound")
              ) {
                reason = "AIS_RESULT_MISSING";
                retryable = remote.status !== "stopped" || expired;
              }
              if (remote.errorMessage) errorMessage = redactPersistableText(remote.errorMessage, 1500);
              deps.assertHeld?.();
              if (expired && remote.status === "running")
                await provider.stopExecution(step.bot_run_id, submittedAisUser(step.bot_response_json) ?? task.user_id);
            }
            if (!reason) continue;
            deps.assertHeld?.();
            await deps.handlers[name]({
              task,
              step,
              report: {
                status: "failed",
                summary: "本次 Agent 容器执行中断，未收到有效运行回报",
                errorCode: reason,
                errorMessage,
                retryable,
              },
            });
          } catch (error) {
            deps.assertHeld?.();
            logRepairEvent("agent-execution-monitor", "agent_execution_monitor", "reconciliation_failed", {
              environment: deps.controlPlaneEnvironment,
              taskId: row.task_id,
              stepId: row.step_id,
              ...repairLogError(error),
            });
          }
        }
      }
    }),
  );
}

const monitorInterval = 20000;
export function monitorExecutionType(deps: Parameters<typeof reconcileAgentExecutions>[0], type: string) {
  if (type !== "runtime_repair" && type !== "session_recovery") throw new Error("Unknown execution handler");
  return createMaintenance(
    deps.db,
    deps.controlPlaneEnvironment,
    type === "runtime_repair" ? "runtime-repair" : "session-recovery",
    monitorInterval,
    (assertHeld) => reconcileAgentExecutions({ ...deps, providers: { [type]: deps.providers[type] }, assertHeld }),
    "execution_monitor",
  )();
}
export function startAgentExecutionMonitor(
  deps: Omit<Parameters<typeof reconcileAgentExecutions>[0], "controlPlaneEnvironment"> & {
    controlPlaneEnvironment?: AgentControlPlaneEnvironment;
  },
): () => Promise<void> {
  const controlPlaneEnvironment = deps.controlPlaneEnvironment ?? (getCurrentEnv() === "prod" ? "prod" : "pre");
  const active = new Map<string, Promise<void>>();
  const timer = setInterval(() => {
    for (const type of Object.keys(deps.providers)) {
      if (active.has(type)) continue;
      const work = monitorExecutionType({ ...deps, controlPlaneEnvironment }, type)
        .catch((error) =>
          logRepairEvent("agent-execution-monitor", "agent_execution_monitor", "unavailable", {
            environment: controlPlaneEnvironment,
            operation: type,
            ...repairLogError(error),
          }),
        )
        .finally(() => {
          active.delete(type);
        });
      active.set(type, work);
    }
  }, monitorInterval);
  timer.unref();
  return async () => {
    clearInterval(timer);
    await Promise.all(active.values());
  };
}
