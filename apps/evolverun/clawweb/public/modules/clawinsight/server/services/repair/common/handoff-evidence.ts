import type { ExecutionTask } from "./execution-contracts.js";
import { RuntimeTaskError } from "./runtime-error.js";
import { validateRecoveryEvidenceReferences } from "./report-validation.js";
export function validateOwnerHandoffEvidence(task: ExecutionTask, ids: string[]): void {
  validateRecoveryEvidenceReferences(task, ids);
  const reads = new Set(
    task.timeline
      .filter(
        (event) =>
          event.kind === "operation" &&
          event.payload.status === "succeeded" &&
          ["session_read", "trajectory_read", "runtime_inspect"].includes(String(event.payload.tool_name)),
      )
      .map((event) => event.payload.raw_tool_call_id ?? event.payload.tool_call_id),
  );
  if (
    !task.evidence.some(
      (item) =>
        ids.includes(item.evidence_id) &&
        ["session_read", "trajectory_read", "runtime_inspect"].includes(item.source) &&
        reads.has(item.tool_call_id),
    )
  ) {
    throw new RuntimeTaskError(
      422,
      "recovery_owner_request_conflict",
      "Owner 处理事项需要成功的受控现场读取证据；结合实际回执按手册核实处理条件，读取失败本身不证明需要 Owner 处理",
    );
  }
}
