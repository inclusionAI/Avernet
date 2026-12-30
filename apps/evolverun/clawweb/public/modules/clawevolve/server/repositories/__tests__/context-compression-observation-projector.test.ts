import Database from "better-sqlite3";
import { describe, expect, it, vi } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { digestCanonicalJson } from "../../services/evolution/contracts.js";
import { projectCompressionObservations } from "../context-compression-observation-projector.js";
import { WorkflowEvolutionRepository } from "../workflow-evolution-repository.js";

const payload = {
  evidence: {
    compression: {
      schemaVersion: 1,
      structuredContext: { stats: {
        inputTokens: 1000,
        outputTokens: 600,
        stepsApplied: ["dedup", "truncate"],
        steps: [
          { stepId: "s-1", technique: "dedup", inputTokens: 1000, outputTokens: 800, durationMs: 12, triggeredRules: ["duplicate-tool", "oldest-first"] },
          { stepId: "x".repeat(129), technique: "\u0000private", inputTokens: -1, triggeredRules: Array.from({ length: 25 }, () => "rule") },
        ],
        wasCompressed: true,
      } },
      session: {
        summary: { phaseCount: 1, inputTokens: 500, outputTokens: 400, algorithmId: "session-compaction" },
        phases: [{ phase: "pre-run", status: "compressed", inputTokens: 500, outputTokens: 400 }],
      },
      prompt: "must not be persisted in projection",
    },
  },
};
const event = {
  eventId: "EVT-1", payloadDigest: digestCanonicalJson(payload), flowId: "flow-1",
  workflowId: "wf-1", nodeId: "agent", eventType: "node.completed", producer: "controller",
  eventSeq: 4, occurredAtMs: 1_700_000_000_000, payload,
};

async function setup(withObservations: boolean) {
  const db = new SqliteDatabase(new Database(":memory:"));
  await db.exec(`CREATE TABLE workflow_run_evidence_events (
    event_id TEXT PRIMARY KEY, payload_digest TEXT, flow_id TEXT, workflow_id TEXT, node_id TEXT,
    event_type TEXT, producer TEXT, event_seq INTEGER, occurred_at_ms INTEGER, payload_json TEXT,
    gmt_create INTEGER, gmt_modified INTEGER)`);
  if (withObservations) await db.exec(`CREATE TABLE workflow_compression_observations (
    id INTEGER PRIMARY KEY, observation_id TEXT UNIQUE, event_id TEXT, event_seq INTEGER, flow_id TEXT,
    workflow_id TEXT, node_id TEXT, producer TEXT, phase TEXT, algorithm_id TEXT, algorithm_version TEXT,
    schema_version TEXT, status TEXT, input_tokens INTEGER, output_tokens INTEGER, saved_tokens INTEGER,
    compression_ratio REAL, duration_ms REAL, input_messages INTEGER, output_messages INTEGER,
    effective_in_prompt INTEGER, was_compressed INTEGER, fallback INTEGER, fallback_reason TEXT,
    skip_reason TEXT, steps_applied_json TEXT, source_payload_digest TEXT, metadata_json TEXT,
    occurred_at_ms INTEGER, gmt_create INTEGER, gmt_modified INTEGER)`);
  return db;
}

describe("context compression observation ingestion", () => {
  it("writes bounded metrics through the evidence repository and suppresses duplicate projections", async () => {
    const db = await setup(true);
    try {
      const repo = new WorkflowEvolutionRepository(db);
      expect(await repo.appendEvidenceBatch([event])).toEqual([{ eventId: "EVT-1", status: "inserted" }]);
      expect(await repo.appendEvidenceBatch([event])).toEqual([{ eventId: "EVT-1", status: "duplicate" }]);
      await projectCompressionObservations(db, event);
      const rows = await db.query("SELECT * FROM workflow_compression_observations ORDER BY id");
      expect(rows).toHaveLength(3);
      expect(rows[0]).toMatchObject({
        algorithm_id: "pipeline:dedup+truncate", schema_version: "context-compression/v1",
        status: "compressed", saved_tokens: 400, compression_ratio: 0.6,
      });
      expect(JSON.parse(String(rows[0].metadata_json))).toEqual({
        source: "structuredContext.stats",
        steps: [{
          stepId: "s-1",
          technique: "dedup",
          inputTokens: 1000,
          outputTokens: 800,
          durationMs: 12,
          triggeredRules: ["duplicate-tool", "oldest-first"],
        }, {
          triggeredRules: Array.from({ length: 20 }, () => "rule"),
        }],
      });
      expect(rows[1]).toMatchObject({ phase: "session-summary", metadata_json: '{"source":"session.summary"}' });
      expect(rows[2]).toMatchObject({ phase: "pre-run", status: "compressed" });
      expect(JSON.stringify(rows)).not.toContain("must not be persisted in projection");
    } finally {
      await db.close();
    }
  });

  it("does not infer token savings from a mixed session summary", async () => {
    const db = await setup(true);
    const mixedEvent = {
      ...event,
      eventId: "EVT-MIXED",
      payload: {
        evidence: {
          compression: {
            session: {
              summary: {
                phaseCount: 2,
                compressedCount: 1,
                skippedCount: 1,
                errorCount: 0,
                inputTokens: 1400,
                outputTokens: 600,
                algorithmId: "session-compaction",
              },
            },
          },
        },
      },
    };
    mixedEvent.payload = { evidence: mixedEvent.payload.evidence };
    mixedEvent.payloadDigest = digestCanonicalJson(mixedEvent.payload);
    try {
      await projectCompressionObservations(db, mixedEvent);
      const rows = await db.query("SELECT phase, status, input_tokens, output_tokens, saved_tokens, compression_ratio FROM workflow_compression_observations WHERE event_id = ?", [mixedEvent.eventId]);
      expect(rows).toEqual([{
        phase: "session-summary",
        status: "observed",
        input_tokens: 1400,
        output_tokens: 600,
        saved_tokens: null,
        compression_ratio: null,
      }]);
    } finally {
      await db.close();
    }
  });

  it("retains the original evidence when the managed projection table is not present", async () => {
    const db = await setup(false);
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const repo = new WorkflowEvolutionRepository(db);
      const second = { ...event, eventId: "EVT-2" };
      expect(await repo.appendEvidenceBatch([event, second])).toEqual([
        { eventId: "EVT-1", status: "inserted" }, { eventId: "EVT-2", status: "inserted" },
      ]);
      expect(await db.query("SELECT event_id FROM workflow_run_evidence_events ORDER BY event_id"))
        .toEqual([{ event_id: "EVT-1" }, { event_id: "EVT-2" }]);
      expect(warn).toHaveBeenCalledTimes(1);
    } finally {
      warn.mockRestore();
      await db.close();
    }
  });
});
