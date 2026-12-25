import { describe, expect, it, vi } from "vitest";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { projectCompressionObservations } from "../context-compression-observation-projector.js";

function database() {
  const exec = vi.fn();
  const db = {
    dbType: "sqlite",
    dialect: { now: () => 1234 },
    query: vi.fn(async () => []),
    exec,
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
  return { db, exec };
}

describe("context compression observation projector", () => {
  it("projects only bounded compression metrics and derives a stable algorithm id", async () => {
    const { db, exec } = database();
    await projectCompressionObservations(db, {
      eventId: "EVT-1",
      payloadDigest: "d".repeat(64),
      flowId: "flow-1",
      workflowId: "wf-1",
      nodeId: "agent",
      eventType: "node.completed",
      producer: "controller",
      eventSeq: 4,
      occurredAtMs: 1_700_000_000_000,
      payload: {
        evidence: {
          compression: {
            schemaVersion: 1,
            structuredContext: { stats: { inputTokens: 1000, outputTokens: 600, stepsApplied: ["dedup", "truncate"], wasCompressed: true } },
            session: { phases: [{ phase: "pre-run", status: "skipped", skipReason: "under-budget", inputTokens: 500 }] },
            prompt: "must not be persisted",
          },
        },
      },
    });

    expect(exec).toHaveBeenCalledTimes(2);
    const firstParams = exec.mock.calls[0]?.[1] as unknown[];
    expect(firstParams).toContain("pipeline:dedup+truncate");
    expect(firstParams).toContain("context-compression/v1");
    expect(JSON.stringify(firstParams)).not.toContain("must not be persisted");
  });
});
