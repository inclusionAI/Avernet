import { describe, expect, it } from "vitest";
import { nativeResult } from "../rsi-result.js";

const task = { task_id: "one", status: "completed" };
const step = { step_id: "s", task_id: "one", step_type: "optimize", round_no: 1, status: "succeeded", output_json: "" };

describe("RSI native evidence", () => {
  it.each([
    ["passed", true, "succeeded", "retained"],
    ["not_improved", false, "not_started", "baseline"],
    ["bench_failed", false, "not_started", "incomplete"],
  ])("maps %s", (benchDecision, accepted, promotionStatus, effect) => {
    const output_json = JSON.stringify({ benchDecision, accepted, promotionStatus });
    expect(nativeResult(task, [{ ...step, output_json }])).toEqual({ step_id: "s", bench_decision: benchDecision, effect });
  });
  it("requires exactly one matching completed optimize", () => {
    for (const rows of [[], [step, step], [{ ...step, task_id: "other" }], [{ ...step, round_no: 2 }],
      [{ ...step, status: "failed" }], [{ ...step, step_type: "plan" }]]) {
      expect(() => nativeResult(task, rows)).toThrow("incomplete_optimize");
    }
    expect(() => nativeResult({ ...task, status: "running" }, [step])).toThrow("incomplete_optimize");
  });
  it("never infers promotion or rollback", () => {
    for (const output_json of [null, "{", "{}", '{"benchDecision":"passed","accepted":true}',
      '{"benchDecision":"bench_failed","accepted":false,"promotionStatus":"succeeded"}']) {
      expect(() => nativeResult(task, [{ ...step, output_json }])).toThrow("unconfirmed_bench");
    }
  });
});
