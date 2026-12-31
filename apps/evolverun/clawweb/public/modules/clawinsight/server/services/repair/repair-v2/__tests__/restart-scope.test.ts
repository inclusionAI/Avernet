import { expect, it } from "vitest";
import { assertActionScope } from "../../common/action-scope.js";
import { recoveryTargetSnapshot } from "../../common/runtime-target.js";
import type { RepairTask } from "../contracts.js";
import { repairReport } from "../task-state.js";

const deviceUuid = "DEVICE-" + "a".repeat(32);
const restart = { method: "POST", path: "/api/engine/restart" } as const;
const action = {
  actionId: "restart", summary: "重启当前实例", risk: "短暂中断", verification: "检查引擎状态", rollback: "恢复原版本",
  operationScope: { operation: "engine.restart", target: deviceUuid },
};

function report(resolvedDevice: string | undefined, includeRequest: boolean) {
  const runtimeTarget = recoveryTargetSnapshot({
    environment: "prod", ownerId: "owner", botId: "bot", provider: "baas", bindingId: "binding",
    deviceId: "bot-device", activeEngine: "openclaw", deviceUuid: resolvedDevice,
  });
  const task = {
    taskId: "repair", version: 1, resultVersion: 1, status: "running", phase: "plan", runtimeTarget,
    request: { target: { engine: "OC", runtime_identity: { stage: "draft", deviceUuid } } }, timeline: [],
  } as RepairTask;
  const plan = {
    summary: "重启", scope: "当前实例", basis: "版本落后", verification: "检查版本", owner_cooperation: [],
    actions: [includeRequest ? { ...action, engineOperation: restart } : action],
  };
  return repairReport(task, { kind: "plan", phase: "plan", plan }, 1000);
}

it.each([true, false])("binds restart approval to the resolved device (reference request: %s)", includeRequest => {
  expect(report(deviceUuid, includeRequest).status).toBe("waiting_owner");
  for (const other of [undefined, "DEVICE-" + "b".repeat(32)]) {
    expect(() => report(other, includeRequest)).toThrowError(expect.objectContaining({ code: "recovery_action_scope_mismatch" }));
  }
});

it("checks restart against the actual device, never an agent-provided target", () => {
  expect(() => assertActionScope(action, restart, deviceUuid)).not.toThrow();
  for (const other of [undefined, "DEVICE-" + "b".repeat(32)]) {
    expect(() => assertActionScope(action, { ...restart, body: { target: deviceUuid } }, other))
      .toThrowError(expect.objectContaining({ code: "recovery_action_scope_mismatch" }));
  }
  expect(() => assertActionScope({ ...action, operationScope: { operation: "engine.restart" } }, restart, deviceUuid)).not.toThrow();
});
