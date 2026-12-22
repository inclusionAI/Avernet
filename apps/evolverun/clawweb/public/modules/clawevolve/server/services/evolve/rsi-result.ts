import type { EvolveStepRow } from "../../repositories/evolve-repository.js";

type Evidence = Pick<EvolveStepRow, "task_id" | "step_id" | "step_type" | "round_no" | "status" | "output_json">;

/** Only a settled native task can confirm the effect of the single delegated round. */
export function nativeResult(task: { task_id: string; status: string }, steps: readonly Evidence[]) {
  const completed = steps.filter(step => step.task_id === task.task_id && step.step_type === "optimize"
    && step.round_no === 1 && step.status === "succeeded");
  if (task.status !== "completed" || completed.length !== 1) throw new Error("incomplete_optimize");
  const step = completed[0];
  let report;
  try {
    report = JSON.parse(step.output_json ?? "null");
  } catch {
    throw new Error("unconfirmed_bench");
  }
  const evidence = { step_id: step.step_id, bench_decision: report?.benchDecision };
  if (report?.benchDecision === "passed" && report.accepted === true && report.promotionStatus === "succeeded") {
    return { ...evidence, effect: "retained" };
  }
  if (report?.benchDecision === "not_improved" && report.accepted === false) {
    return { ...evidence, effect: "baseline" };
  }
  if (report?.benchDecision === "bench_failed" && report.accepted === false && report.promotionStatus === "not_started") {
    return { ...evidence, effect: "incomplete" };
  }
  throw new Error("unconfirmed_bench");
}
