import { describe, expect, it, vi } from "vitest";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { ContextCompressionBenchRepository } from "../context-compression-bench-repository.js";

function database(rows: unknown[]): IDatabase {
  return {
    dbType: "sqlite",
    dialect: {} as IDatabase["dialect"],
    query: vi.fn(async () => rows),
    exec: vi.fn(),
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
}

describe("ContextCompressionBenchRepository", () => {
  it("reads dedicated compression benchmark runs without touching cm_bench_runs", async () => {
    const db = database([{
      bench_run_id: "cc-run-1",
      experiment_name: "compression ablation",
      status: "completed",
      case_count: 4,
      metric_count: 12,
      algorithm_count: 3,
      token_reduction: 0.42,
      task_success: 0.9,
      recovery_success: 0.8,
    }]);

    const result = await new ContextCompressionBenchRepository(db).listRuns({ workflowId: "wf-1", limit: 20 });

    expect(result.runs[0]).toMatchObject({ bench_run_id: "cc-run-1", case_count: 4 });
    expect(vi.mocked(db.query).mock.calls[0]?.[0]).toContain("cm_context_compression_bench_runs");
    expect(vi.mocked(db.query).mock.calls[0]?.[0]).not.toContain("cm_bench_runs");
  });

  it("returns run detail with cases and metrics from the three dedicated tables", async () => {
    const run = { bench_run_id: "cc-run-1", experiment_name: "compression", status: "completed" };
    const caseRow = { case_id: "case-1", bench_run_id: "cc-run-1", case_index: 1, algorithm_id: "summary-v1" };
    const metricRow = { metric_id: "metric-1", bench_run_id: "cc-run-1", metric_name: "token_reduction", metric_value: 0.4 };
    const db = {
      ...database([]),
      query: vi.fn(async (sql: string) => sql.includes("cm_context_compression_bench_runs") ? [run] : sql.includes("cm_context_compression_cases") ? [caseRow] : [metricRow]),
    } as unknown as IDatabase;

    const detail = await new ContextCompressionBenchRepository(db).getDetail("cc-run-1");

    expect(detail?.run.bench_run_id).toBe("cc-run-1");
    expect(detail?.cases).toEqual([caseRow]);
    expect(detail?.metrics).toEqual([metricRow]);
  });
});
