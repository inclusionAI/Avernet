import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { CompressionRepository } from "../compression-repository.js";

export const digestA = "ab".repeat(32);
export const digestB = "cd".repeat(32);
export const matchDigests = { structured: digestA, prompt: digestA, finalRequest: digestA };
export const baseMs = 1_700_000_000_000;

const projectionTable = `CREATE TABLE workflow_compression_observations (
  id INTEGER PRIMARY KEY, observation_id TEXT NOT NULL UNIQUE, event_id TEXT, event_seq INTEGER,
  flow_id TEXT NOT NULL, workflow_id TEXT NOT NULL, node_id TEXT, origin_bot_id TEXT,
  producer TEXT NOT NULL DEFAULT 'clawmind', phase TEXT, algorithm_id TEXT NOT NULL, algorithm_version TEXT,
  schema_version TEXT, status TEXT NOT NULL DEFAULT 'observed', input_tokens INTEGER, output_tokens INTEGER,
  saved_tokens INTEGER, compression_ratio REAL, duration_ms REAL, input_messages INTEGER, output_messages INTEGER,
  effective_in_prompt INTEGER, was_compressed INTEGER, fallback INTEGER, fallback_reason TEXT, skip_reason TEXT,
  steps_applied_json TEXT, source_payload_digest TEXT, metadata_json TEXT, occurred_at_ms INTEGER NOT NULL,
  gmt_create INTEGER, gmt_modified INTEGER
)`;

export function sqliteFixture() {
  // NOCASE mirrors a common deployed non-binary collation. The repository
  // must still match workflow IDs and Bot/Owner grants byte-for-byte.
  const raw = new Database(":memory:");
  raw.exec(`CREATE TABLE flow_runs (
    flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL,
    status TEXT NOT NULL DEFAULT 'succeeded', started_at INTEGER NOT NULL DEFAULT 1700000000,
    origin_bot_id TEXT COLLATE NOCASE
  );
  CREATE TABLE workflow_run_evidence_events (
    id INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, event_seq INTEGER NOT NULL,
    flow_id TEXT COLLATE NOCASE NOT NULL, workflow_id TEXT COLLATE NOCASE NOT NULL,
    node_id TEXT NOT NULL DEFAULT 'agent', event_type TEXT NOT NULL DEFAULT 'node.completed',
    producer TEXT NOT NULL DEFAULT 'controller', occurred_at_ms INTEGER NOT NULL, payload_json TEXT
  );
  ${projectionTable};`);
  const db = new SqliteDatabase(raw);
  return {
    raw, db, repo: new CompressionRepository(db),
    run(flowId: string, workflowId: string, origin: string | null) {
      raw.prepare("INSERT INTO flow_runs (flow_id, workflow_id, origin_bot_id) VALUES (?, ?, ?)").run(flowId, workflowId, origin);
    },
    evidence(flowId: string, workflowId: string, eventId: string, seq: number, at: number, compression?: unknown) {
      raw.prepare(`INSERT INTO workflow_run_evidence_events (flow_id, workflow_id, event_id, event_seq, occurred_at_ms, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)`).run(flowId, workflowId, eventId, seq, at, JSON.stringify({ evidence: { compression } }));
    },
    observation(flowId: string, workflowId: string, eventId: string | null, seq: number, at: number, options: {
      id?: string; origin?: string; phase?: string; algorithm?: string; input?: number; output?: number;
      fallback?: boolean; metadata?: Record<string, unknown> | string;
    } = {}) {
      const { id = `obs-${eventId}`, origin = null, phase = "compression", algorithm = "projected", input = 100, output = 50,
        fallback = null, metadata = { source: "event" } } = options;
      raw.prepare(`INSERT INTO workflow_compression_observations (observation_id, event_id, event_seq, flow_id,
        workflow_id, node_id, origin_bot_id, phase, algorithm_id, input_tokens, output_tokens, fallback, metadata_json, occurred_at_ms)
        VALUES (?, ?, ?, ?, ?, 'agent', ?, ?, ?, ?, ?, ?, ?, ?)`)
        .run(id, eventId, seq, flowId, workflowId, origin, phase, algorithm, input, output,
          fallback == null ? null : Number(fallback), typeof metadata === "string" ? metadata : JSON.stringify(metadata), at);
    },
  };
}

export const simpleLegacy = { inputTokens: 40, outputTokens: 25, algorithmId: "legacy" };
