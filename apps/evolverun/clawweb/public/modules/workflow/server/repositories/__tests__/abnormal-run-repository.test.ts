// @vitest-environment node
import { MysqlDatabase } from "@avernet/clawweb-shared/server/db/mysql-database";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db/sqlite-database";
import Database from "better-sqlite3";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AbnormalRunItem } from "../../../shared/abnormal-runs.js";
import { AbnormalRunRepository } from "../abnormal-run-repository.js";

const OBSERVED_AT = 10_000;
const THRESHOLD_SECONDS = 1_800;
const CUTOFF = OBSERVED_AT - THRESHOLD_SECONDS;
const IDLE_QUERY = { kind: "flow-no-running-node", flowThresholdSeconds: 1_800 } as const;

function nodeItem(item: AbnormalRunItem) {
  if (item.kind === "flow-no-running-node") throw new Error(`Expected a node item, got ${item.runId}`);
  return item;
}

type RunColumns = {
  workflowId: string;
  workflowVersion: number | null;
  engine: string | null;
  origin: string | null;
  status: string;
  startedAt: number | null;
  completedAt: number | null;
};
type NodeColumns = {
  title: string | null;
  attempt: number | string | null;
  status: string | null;
  startedAt: number | null;
  completedAt: number | null;
};
type ListQuery = Parameters<AbnormalRunRepository["list"]>[0];

function fixture() {
  const raw = new Database(":memory:");
  // NOCASE models case-insensitive storage defaults. There are deliberately no
  // payload columns or node epoch; the summary must not depend on either.
  // Loosen node attempt/status nullability to exercise fail-closed behavior.
  raw.exec(`
    CREATE TABLE flow_runs (
      flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL,
      workflow_version INTEGER, engine TEXT, status TEXT COLLATE NOCASE NOT NULL,
      origin_bot_id TEXT COLLATE NOCASE, started_at INTEGER, completed_at INTEGER
    );
    CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE NOT NULL, node_id TEXT COLLATE NOCASE NOT NULL,
      node_title TEXT COLLATE NOCASE, attempt INTEGER, status TEXT COLLATE NOCASE,
      started_at INTEGER, completed_at INTEGER
    );
    CREATE INDEX idx_node_exec_flow_id ON node_executions (flow_id);
    CREATE TABLE workflow_repair_release_records (record_id TEXT NOT NULL, record_kind TEXT NOT NULL);
  `);
  const db = new SqliteDatabase(raw);
  const repo = new AbnormalRunRepository(db);
  const insertRun = raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, workflow_version,
    engine, status, origin_bot_id, started_at, completed_at)
    VALUES (@flowId, @workflowId, @workflowVersion, @engine, @status, @origin, @startedAt, @completedAt)`);
  const insertNode = raw.prepare(`INSERT INTO node_executions (flow_id, node_id, node_title,
    attempt, status, started_at, completed_at)
    VALUES (@flowId, @nodeId, @title, @attempt, @status, @startedAt, @completedAt)`);
  const insertRelease = raw.prepare("INSERT INTO workflow_repair_release_records VALUES (?, ?)");
  return {
    raw,
    db,
    run: (flowId: string, columns: Partial<RunColumns> = {}) => insertRun.run({
      flowId, workflowId: "wf", workflowVersion: 7, engine: "openclaw", status: "running",
      origin: "bot:owner", startedAt: 1_000, completedAt: null, ...columns,
    }),
    node: (flowId: string, nodeId: string, columns: Partial<NodeColumns> = {}) => insertNode.run({
      flowId, nodeId, title: null, status: "running", attempt: 1, startedAt: 2_000, completedAt: null, ...columns,
    }),
    release: (flowId: string, kind: string) => insertRelease.run(flowId, kind),
    list: (input: Partial<ListQuery> = {}) => repo.list({
      workflowId: "wf", scope: "all", observedAt: OBSERVED_AT, thresholdSeconds: THRESHOLD_SECONDS,
      limit: 20, cursor: null, query: "", ...input,
    }),
  };
}

describe("AbnormalRunRepository (SQLite)", () => {
  let f: ReturnType<typeof fixture>;
  beforeEach(() => { f = fixture(); });
  afterEach(async () => { if (f.raw.open) await f.db.close(); });

  it("uses inclusive node elapsed time, not Run age, and projects only summary metadata", async () => {
    f.run("older", { workflowVersion: null, engine: null, startedAt: 1 });
    f.node("older", "slow", { startedAt: CUTOFF - 1 });
    f.run("boundary", { startedAt: CUTOFF });
    f.node("boundary", "review", { title: "Review", attempt: 2, startedAt: CUTOFF });
    f.run("young-node", { startedAt: 1 });
    f.node("young-node", "fresh", { startedAt: CUTOFF + 1 });
    f.run("no-nodes");

    expect(await f.list()).toEqual({
      items: [
        { runId: "older", workflowVersion: null, engine: null, matchCount: 1,
          node: { id: "slow", title: null, attempt: 1, startedAt: CUTOFF - 1, elapsedSeconds: 1801 } },
        { runId: "boundary", workflowVersion: 7, engine: "openclaw", matchCount: 1,
          node: { id: "review", title: "Review", attempt: 2, startedAt: CUTOFF, elapsedSeconds: 1800 } },
      ],
      nextCursor: null,
    });
  });

  it("rejects non-running or completed Runs and nodes, foreign workflows and invalid starts", async () => {
    const invalidRuns: [string, Partial<RunColumns>][] = [
      ["waiting", { status: "waiting" }], ["blocked", { status: "blocked" }],
      ["terminal", { status: "failed" }], ["uppercase-status", { status: "RUNNING" }],
      ["completed", { completedAt: 3_000 }], ["foreign", { workflowId: "other" }],
      ["case-alias", { workflowId: "WF" }], ["null", { startedAt: null }],
      ["zero", { startedAt: 0 }], ["future", { startedAt: OBSERVED_AT + 1 }],
      ["fractional", { startedAt: 100.5 }],
    ];
    for (const [id, columns] of invalidRuns) {
      f.run(id, columns);
      f.node(id, "slow");
    }
    f.run("valid-run");
    const invalidNodes: [string, Partial<NodeColumns>][] = [
      ["waiting", { status: "waiting" }], ["blocked", { status: "blocked" }],
      ["terminal", { status: "succeeded" }], ["uppercase-status", { status: "RUNNING" }],
      ["completed", { completedAt: 3_000 }], ["null", { startedAt: null }], ["zero", { startedAt: 0 }],
      ["negative", { startedAt: -1 }], ["future", { startedAt: OBSERVED_AT + 1 }],
      ["fractional", { startedAt: 2_000.5 }], ["pre-run", { startedAt: 999 }],
      ["milliseconds", { startedAt: OBSERVED_AT * 1000 }],
    ];
    for (const [id, columns] of invalidNodes) f.node("valid-run", id, columns);
    f.node("VALID-RUN", "case-alias", { startedAt: 3_000 });
    f.node("orphan", "missing-run");
    expect(await f.list({ thresholdSeconds: 0 })).toEqual({ items: [], nextCursor: null });

    f.node("valid-run", "right-now", { startedAt: OBSERVED_AT });
    expect(nodeItem((await f.list({ thresholdSeconds: 0 })).items[0]).node).toMatchObject({ id: "right-now", elapsedSeconds: 0 });
  });

  it("takes the greatest persisted attempt before filtering and suppresses duplicate newest attempts", async () => {
    f.run("retry");
    const newer: [string, Partial<NodeColumns>][] = [
      ["terminal", { status: "failed" }], ["pending", { status: "pending" }],
      ["newly-running", { startedAt: CUTOFF + 1 }], ["no-start", { startedAt: null }],
      ["ghost", { startedAt: 999 }], ["completed", { completedAt: 3_000 }],
    ];
    for (const [id, columns] of newer) {
      // Insert the lower attempt last so ID/insertion order cannot imply currentness.
      f.node("retry", id, { attempt: 2, ...columns });
      f.node("retry", id, { title: "stale evidence" });
    }
    for (const [id, conflict] of [
      ["terminal-last", { status: "succeeded" }], ["waiting-last", { status: "waiting" }],
      ["completed-last", { completedAt: 3_000 }], ["duplicate-running", { startedAt: 2_100 }],
    ] as const) {
      f.node("retry", id, { attempt: 2 });
      f.node("retry", id, { attempt: 2, ...conflict });
      f.node("retry", id);
    }
    f.node("retry", "running-last", { attempt: 2, status: "cancelled" });
    f.node("retry", "running-last", { attempt: 2 });

    f.node("retry", "runtime[1]", { attempt: 3, startedAt: 4_000 });
    f.node("retry", "runtime[1]", { title: "stale evidence" });
    f.node("retry", "runtime[1]", { title: "duplicate older attempt" });
    f.node("retry", "runtime[2]", { attempt: 1, startedAt: 5_000 });
    f.node("retry", "Runtime[2]", { attempt: 1, startedAt: 6_000 });
    expect((await f.list()).items).toEqual([
      { runId: "retry", workflowVersion: 7, engine: "openclaw", matchCount: 3,
        node: { id: "runtime[1]", title: null, attempt: 3, startedAt: 4_000, elapsedSeconds: 6_000 } },
    ]);
    expect((await f.list({ query: "stale evidence" })).items).toEqual([]);
  });

  it("excludes both ledger trial kinds without guessing purpose from version", async () => {
    for (const id of ["trial", "trial-run", "unlisted", "legacy"]) {
      f.run(id, { workflowVersion: id === "legacy" ? null : -1 });
      f.node(id, "slow");
    }
    f.release("trial", "trial");
    f.release("trial-run", "trial_run");
    f.release("unlisted", "publication");
    expect((await f.list()).items.map(item => item.runId)).toEqual(["legacy", "unlisted"]);
  });

  it("matches exact and wildcard origin grants before searching or paging", async () => {
    const origins = {
      "exact": "bot:owner", "different-owner": "bot:other", "owner-case": "bot:Owner", "owner-padded": "bot:owner ",
      "wildcard-a": "bot_%!:user", "wildcard-b": "bot_%!:其他", "bot-case": "Bot_%!:user", "bot-metacharacters": "bot_AX!:user",
      "longer-bot": "bot_%!-suffix:user", "no-separator": "bot_%!", "empty-owner": "bot_%!:",
      "blank-owner": "bot_%!:\t \r\n\u3000\ufeff", "extra-colon": "bot_%!:user:other",
      "nul-before-colon": "bot_%!:user\0:other", "originless": null, "blank-origin": "",
    };
    for (const [id, origin] of Object.entries(origins)) {
      f.run(id, { origin });
      f.node(id, "slow", { title: "searchable", startedAt: id === "originless" ? 1_000 : 2_000 });
    }
    const scope = { bots: [{ botId: "bot", ownerId: "owner" }, { botId: "bot_%!", ownerId: "*" }] };
    const first = await f.list({ scope, query: "searchable", limit: 2 });
    expect(first.items.map(item => [item.runId, nodeItem(item).matchCount])).toEqual([["exact", 1], ["wildcard-a", 1]]);
    expect(first.nextCursor).toEqual({ sortStartedAt: 2_000, runId: "wildcard-a" });
    const second = await f.list({ scope, query: "searchable", limit: 2, cursor: first.nextCursor });
    expect(second.items.map(item => item.runId)).toEqual(["wildcard-b"]);
    expect(second.nextCursor).toBeNull();
    expect(await f.list({ scope, query: "originless", limit: 1 })).toEqual({ items: [], nextCursor: null });
    expect((await f.list({ query: "originless" })).items.map(item => item.runId)).toEqual(["originless"]);
    expect(await f.list({ scope: { bots: [] } })).toEqual({ items: [], nextCursor: null });
    expect(await f.list({ scope: { bots: [{ botId: "bot_%!", ownerId: " " }] } })).toEqual({ items: [], nextCursor: null });
  });

  it("does not authorize ambiguous legacy origins through malformed grants", async () => {
    f.run("ambiguous", { origin: "组:bot:owner" });
    f.node("ambiguous", "slow");
    f.run("unambiguous", { origin: "组:other" });
    f.node("unambiguous", "slow");
    const bots = [
      { botId: "组:bot", ownerId: "owner" }, { botId: "组", ownerId: "bot:owner" },
      { botId: "组:bot", ownerId: "*" }, { botId: "组", ownerId: "*" },
    ];
    expect(await f.list({ scope: { bots: bots.slice(0, 3) } })).toEqual({ items: [], nextCursor: null });
    expect((await f.list({ scope: { bots } })).items.map(item => item.runId)).toEqual(["unambiguous"]);
    expect((await f.list()).items.map(item => item.runId)).toEqual(["ambiguous", "unambiguous"]);
  });

  it("treats search characters literally and keeps the oldest node when a later node matches", async () => {
    f.run("plain-run");
    f.node("plain-run", "older", { title: "representative" });
    f.node("plain-run", "parallel_2", { title: "审核 %_!", startedAt: 5_000 });
    f.node("plain-run", "unmatched", { title: "too fresh", startedAt: CUTOFF + 1 });
    f.run("literal-%_!-id");
    f.node("literal-%_!-id", "slow", { startedAt: 3_000 });
    f.run("similar-AX!-id");
    f.node("similar-AX!-id", "slow", { title: "审核 AX!" });

    expect((await f.list({ query: "%_!" })).items.map(item => [item.runId, nodeItem(item).node.id, nodeItem(item).matchCount]))
      .toEqual([["plain-run", "older", 2], ["literal-%_!-id", "slow", 1]]);
    for (const query of ["parallel_2", "审核 %", "parallel_", "plain-run"]) {
      expect((await f.list({ query })).items.map(item => [item.runId, nodeItem(item).node.id, nodeItem(item).matchCount]))
        .toEqual([["plain-run", "older", 2]]);
    }
    expect((await f.list({ query: "too fresh" })).items).toEqual([]);
  });

  it("uses one read-only lookahead query per page with stable Run and representative ties", async () => {
    for (const [id, startedAt] of [["c-tie", 2_000], ["later", 3_000], ["B-tie", 2_000], ["a-earlier", 1_500], ["a-tie", 2_000]] as const) {
      f.run(id);
      f.node(id, "z-node", { startedAt });
      f.node(id, "a-node", { startedAt });
    }
    f.raw.pragma("query_only = ON");
    const query = vi.spyOn(f.db, "query");
    const first = await f.list({ limit: 2 });
    expect(query).toHaveBeenCalledTimes(1);
    expect(query.mock.calls[0][0]).not.toContain("idle_candidates");
    const rows = await query.mock.results[0].value;
    expect(rows).toHaveLength(3);
    expect(rows[0]).not.toHaveProperty("sort_started_at");
    expect(rows[0]).not.toHaveProperty("row_kind");
    expect(first.items.map(item => [item.runId, nodeItem(item).node.id])).toEqual([["a-earlier", "a-node"], ["B-tie", "a-node"]]);
    expect(first.nextCursor).toEqual({ sortStartedAt: 2_000, runId: "B-tie" });
    const second = await f.list({ limit: 2, cursor: first.nextCursor });
    expect(second.items.map(item => item.runId)).toEqual(["a-tie", "c-tie"]);
    expect(second.nextCursor).toEqual({ sortStartedAt: 2_000, runId: "c-tie" });
    const third = await f.list({ limit: 2, cursor: second.nextCursor });
    expect(third.items.map(item => item.runId)).toEqual(["later"]);
    expect(third.nextCursor).toBeNull();
    expect(query).toHaveBeenCalledTimes(3);
    await expect(f.list({ limit: -1 })).rejects.toThrow(/limit/);
    await expect(f.list({ limit: 51 })).rejects.toThrow(/limit/);
    expect(query).toHaveBeenCalledTimes(3);
  });

  it("handles overlapping grants and a large permission scope in a single set query", async () => {
    f.run("visible");
    f.node("visible", "slow");
    const bots = Array.from({ length: 1_200 }, (_, i) => ({ botId: `other-${i}`, ownerId: "owner" }));
    bots.push({ botId: "bot", ownerId: "owner" }, { botId: "bot", ownerId: "*" });
    const query = vi.spyOn(f.db, "query");
    const page = await f.list({ scope: { bots }, limit: 1 });
    expect(page.items.map(item => [item.runId, nodeItem(item).matchCount])).toEqual([["visible", 1]]);
    expect(page.nextCursor).toBeNull();
    expect(query).toHaveBeenCalledTimes(1);
  });

  it("defaults to six hours, uses inclusive flow age, and keeps omitted kind node-only", async () => {
    const observedAt = 700_000;
    const cutoff = observedAt - 21_600;
    f.run("default-edge", { startedAt: cutoff, workflowVersion: null, engine: null });
    f.run("default-young", { startedAt: cutoff + 1 });
    f.run("maximum-edge", { startedAt: observedAt - 604_800 });
    f.run("maximum-young", { startedAt: observedAt - 604_799 });
    f.run("minimum-edge", { startedAt: observedAt - 1_800 });
    f.run("minimum-young", { startedAt: observedAt - 1_799 });
    expect(await f.list({ observedAt, flowThresholdSeconds: 1_800 })).toEqual({ items: [], nextCursor: null });
    expect((await f.list({ observedAt, kind: "flow-no-running-node" })).items).toEqual([
      { runId: "maximum-edge", kind: "flow-no-running-node", workflowVersion: 7, engine: "openclaw",
        flow: { startedAt: observedAt - 604_800, elapsedSeconds: 604_800, runningNodeCount: 0,
          hasNodeHistory: false, lastFinishedNode: null } },
      { runId: "maximum-young", kind: "flow-no-running-node", workflowVersion: 7, engine: "openclaw",
        flow: { startedAt: observedAt - 604_799, elapsedSeconds: 604_799, runningNodeCount: 0,
          hasNodeHistory: false, lastFinishedNode: null } },
      { runId: "default-edge", kind: "flow-no-running-node", workflowVersion: null, engine: null,
        flow: { startedAt: cutoff, elapsedSeconds: 21_600, runningNodeCount: 0,
          hasNodeHistory: false, lastFinishedNode: null } },
    ]);
    expect((await f.list({ ...IDLE_QUERY, observedAt })).items.map(item => item.runId))
      .toEqual(["maximum-edge", "maximum-young", "default-edge", "default-young", "minimum-edge"]);
    expect((await f.list({ ...IDLE_QUERY, observedAt, flowThresholdSeconds: 604_800 })).items.map(item => item.runId))
      .toEqual(["maximum-edge"]);
    for (const flowThresholdSeconds of [NaN, 1_799, 1_801, 606_600]) {
      await expect(f.list({ ...IDLE_QUERY, observedAt, flowThresholdSeconds })).rejects.toThrow(/flow threshold/);
    }
  });

  it("treats fresh latest attempts and post-actions as active without needing usable timestamps", async () => {
    const active: [string, Partial<NodeColumns>][] = [
      ["short", { startedAt: CUTOFF + 1 }],
      ["null-start", { startedAt: null }],
      ["future-start", { startedAt: OBSERVED_AT + 1 }],
      ["invalid-start", { startedAt: 3_000.5 }],
      ["zero-completion", { startedAt: CUTOFF + 1, completedAt: 0 }],
      ["completed-running", { completedAt: 5_000 }],
      ["post-actions", { status: "postActionsRunning", completedAt: 3_000 }],
    ];
    for (const [id, columns] of active) {
      f.run(id);
      f.node(id, "retried", { attempt: 2, ...columns });
      f.node(id, "retried", { status: "succeeded", completedAt: 4_000 });
    }
    f.run("distinct-runtime-id");
    f.node("distinct-runtime-id", "Runtime[1]", { startedAt: OBSERVED_AT });
    f.node("distinct-runtime-id", "runtime[1]", { status: "succeeded", attempt: 3, completedAt: 4_000 });
    f.run("idle");
    f.node("IDLE", "foreign-case-alias", { startedAt: OBSERVED_AT });
    expect((await f.list(IDLE_QUERY)).items.map(item => item.runId)).toEqual(["idle"]);
    expect((await f.list({ ...IDLE_QUERY, kind: "all" })).items.map(item => item.runId)).toEqual(["idle"]);
  });

  it("requires strictly older, usable starts before disregarding a lower active or unknown attempt", async () => {
    for (const [id, status, startedAt, highestStart, completedAt] of [
      ["reset", "running", CUTOFF + 1, 3_000, 0], ["reset-post-actions", "postActionsRunning", CUTOFF + 1, 3_000, 0],
      ["reset-long", "running", 5_000, 3_000, null], ["same-second", "running", 3_000, 3_000, 0],
      ["unknown-lower", "unrecognized", 5_000, 3_000, null], ["null-status-lower", null, 3_000, 3_000, null],
      ["missing-lower", "running", null, 3_000, 0], ["zero-lower", "running", 0, 3_000, 0],
      ["fractional-lower", "running", 2_000.5, 3_000, 0], ["missing-highest", "running", 2_000, null, 0],
      ["zero-highest", "running", 2_000, 0, 0], ["future-highest", "running", 2_000, OBSERVED_AT + 1, 0],
      ["fractional-highest", "running", 2_000, 3_000.5, 0], ["stale", "running", 2_000, 3_000, 0],
    ] as const) {
      f.run(id);
      f.node(id, "runtime[1]", { attempt: 1, status: "failed", completedAt: 2_500 });
      f.node(id, "runtime[1]", { attempt: 2, status: "succeeded", startedAt: highestStart, completedAt: 4_000 });
      // Model TaskGuard's update in place: row ID stays older than the prior attempt.
      f.raw.prepare("UPDATE node_executions SET status = ?, started_at = ?, completed_at = ? WHERE flow_id = ? AND attempt = 1")
        .run(status, startedAt, completedAt, id);
    }
    expect((await f.list(IDLE_QUERY)).items.map(item => item.runId)).toEqual(["stale"]);
    expect((await f.list({ ...IDLE_QUERY, kind: "all" })).items.map(item => item.runId)).toEqual(["stale"]);
    const emptyPage = { items: [], nextCursor: null };
    expect(await f.list()).toEqual(emptyPage);
    expect(await f.list({ kind: "node-long-running" })).toEqual(emptyPage);
  });

  it("suppresses ambiguous latest attempts and does not interpret unknown metadata as idle", async () => {
    for (const [i, columns] of [
      { status: "RUNNING" }, { status: "succeeded " }, { status: "unrecognized" }, { status: null },
    ].entries()) {
      const id = `bad-status-${i}`;
      f.run(id);
      f.node(id, "node", { attempt: 2, completedAt: 6_000, ...columns });
      f.node(id, "node", { status: "failed", completedAt: 4_000 });
    }
    for (const [i, attempt] of [0, -1, null, 2.25, "broken", Number.MAX_SAFE_INTEGER + 1].entries()) {
      const id = `bad-attempt-${i}`;
      f.run(id);
      f.node(id, "node", { attempt: 2, status: "failed", completedAt: 4_000 });
      f.node(id, "node", { attempt, status: "failed", completedAt: 3_000 });
    }
    for (const [i, status] of ["running", "postActionsRunning", "waiting", "failed"].entries()) {
      const id = `tied-${i}`;
      f.run(id);
      f.node(id, "node", { attempt: 2, status, completedAt: 5_000 });
      f.node(id, "node", { attempt: 2, status: "failed", completedAt: 6_000 });
    }
    f.run("superseded");
    f.node("superseded", "node", { attempt: 2, status: "pending" });
    f.node("superseded", "node", { status: "running", startedAt: 1_500 });
    f.node("superseded", "node", { status: "unrecognized", startedAt: 1_800 });
    expect((await f.list(IDLE_QUERY)).items).toEqual([
      { runId: "superseded", kind: "flow-no-running-node", workflowVersion: 7, engine: "openclaw",
        flow: { startedAt: 1_000, elapsedSeconds: 9_000, runningNodeCount: 0,
          hasNodeHistory: true, lastFinishedNode: null } },
    ]);
  });

  it("displays the latest valid completion from history with deterministic ties", async () => {
    f.run("idle-retried", { startedAt: 5_000 });
    // The current attempt is pending; historical completions still describe the run.
    f.node("idle-retried", "B-review", { attempt: 3, status: "pending" });
    f.node("idle-retried", "B-review", { status: "succeeded", completedAt: 4_000, title: "old attempt" });
    f.node("idle-retried", "B-review", { attempt: 2, status: "failed", completedAt: 4_000, title: "first row" });
    f.node("idle-retried", "B-review", { attempt: 2, status: "rejected", completedAt: 4_000, title: "审核 %_!" });
    f.node("idle-retried", "a-review", { status: "skipped", completedAt: 4_000, title: "loses ID tie" });
    f.node("idle-retried", "pre-run-completion", { status: "succeeded", completedAt: 3_900 });
    f.node("idle-retried", "waiting", { status: "waiting", completedAt: 9_000 });
    f.node("idle-retried", "blocked", { status: "blocked", completedAt: 9_000 });
    f.node("idle-retried", "future", { status: "succeeded", completedAt: OBSERVED_AT + 1 });
    f.node("idle-retried", "fractional-completion", { status: "failed", completedAt: 5_600.5 });
    f.node("idle-retried", "fractional-start", { status: "failed", startedAt: 2_000.5, completedAt: 6_000 });
    f.node("idle-retried", "reverse-times", { status: "failed", startedAt: 6_500, completedAt: 6_000 });
    f.node("idle-retried", "not-completed", { status: "succeeded" });
    f.node("idle-retried", "zero-completion", { status: "cancelled", completedAt: 0 });
    expect((await f.list(IDLE_QUERY)).items[0]).toEqual({
      runId: "idle-retried", kind: "flow-no-running-node", workflowVersion: 7, engine: "openclaw",
      flow: { startedAt: 5_000, elapsedSeconds: 5_000, runningNodeCount: 0, hasNodeHistory: true,
        lastFinishedNode: { id: "B-review", title: "审核 %_!", attempt: 2, completedAt: 4_000 } },
    });
    for (const query of ["%_!", "B-review", "idle-retried"]) {
      expect((await f.list({ ...IDLE_QUERY, query })).items.map(item => item.runId)).toEqual(["idle-retried"]);
    }
    for (const query of ["old attempt", "first row", "a-review", "b-review", "fractional-completion", "waiting"]) {
      expect((await f.list({ ...IDLE_QUERY, query })).items).toEqual([]);
    }
  });

  it("recognizes TaskGuard's zero-attempt skip and an inclusive observation-time completion", async () => {
    f.run("idle-skipped");
    f.node("idle-skipped", "skip", { attempt: 0, status: "skipped", startedAt: OBSERVED_AT, completedAt: OBSERVED_AT });
    expect((await f.list(IDLE_QUERY)).items[0]).toMatchObject({
      runId: "idle-skipped", flow: { hasNodeHistory: true,
        lastFinishedNode: { id: "skip", title: null, attempt: 0, completedAt: OBSERVED_AT } },
    });
  });

  it("excludes non-production, unauthorized, inactive and invalid idle Runs before search and paging", async () => {
    const rows: [string, Partial<RunColumns>][] = [
      ["exact", { workflowVersion: -1 }], ["wildcard", { origin: "组_%!:其他", workflowVersion: null }],
      ["trial", { origin: "组_%!:其他" }], ["trial-run", {}], ["owner-case", { origin: "bot:Owner" }],
      ["originless", { origin: null }], ["blank-wildcard", { origin: "组_%!:\u3000" }],
      ["workflow-case", { workflowId: "WF" }], ["waiting-run", { status: "waiting" }],
      ["terminal-run", { status: "failed" }], ["status-case", { status: "RUNNING" }],
      ["completed-run", { completedAt: 3_000 }], ["null-start", { startedAt: null }],
      ["zero-start", { startedAt: 0 }], ["fractional-start", { startedAt: 300.5 }],
      ["future-start", { startedAt: OBSERVED_AT + 1 }],
    ];
    for (const [id, columns] of rows) {
      f.run(id, columns);
      f.node(id, "finished", { title: "evidence", status: "succeeded", completedAt: 3_000 });
    }
    f.release("trial", "trial");
    f.release("trial-run", "trial_run");
    f.release("exact", "publication");
    const scope = { bots: [{ botId: "bot", ownerId: "owner" }, { botId: "组_%!", ownerId: "*" }] };
    const input = { ...IDLE_QUERY, scope, query: "evidence", limit: 1 };
    const first = await f.list(input);
    expect(first.items.map(item => item.runId)).toEqual(["exact"]);
    expect(first.nextCursor).toEqual({ sortStartedAt: 1_000, runId: "exact" });
    const second = await f.list({ ...input, cursor: first.nextCursor });
    expect(second.items.map(item => item.runId)).toEqual(["wildcard"]);
    expect(second.nextCursor).toBeNull();
  });

  it("merges both kinds into one bounded keyset, preserving each kind's search and projection", async () => {
    f.run("earliest-%_!", { startedAt: 1_999 });
    f.run("B-idle", { startedAt: 2_000 });
    f.node("B-idle", "finished", { title: "匹配 %_!", status: "succeeded", completedAt: 6_000 });
    f.run("a-node", { startedAt: 500 });
    f.node("a-node", "slowest", { startedAt: 2_000 });
    f.node("a-node", "another", { title: "%_!", startedAt: 3_000 });
    f.run("c-idle", { startedAt: 2_000 });
    f.node("c-idle", "finished", { title: "%_!", status: "skipped", completedAt: 6_000 });
    f.run("not-matched", { startedAt: 1 });
    f.node("not-matched", "finished", { title: "ABC", status: "failed", completedAt: 6_000 });
    f.raw.pragma("query_only = ON");
    const query = vi.spyOn(f.db, "query");
    const all = { ...IDLE_QUERY, kind: "all" as const, query: "%_!", limit: 1,
      scope: { bots: [{ botId: "bot", ownerId: "owner" }] } };
    const idKindPairs = [
      ["earliest-%_!", "flow-no-running-node", 1_999], ["B-idle", "flow-no-running-node", 2_000],
      ["a-node", "node-long-running", 2_000], ["c-idle", "flow-no-running-node", 2_000],
    ] as const;
    let cursor: ListQuery["cursor"] = null;
    for (const [i, [runId, kind, sortStartedAt]] of idKindPairs.entries()) {
      const page = await f.list({ ...all, cursor });
      expect(page.items.map(item => [item.runId, item.kind])).toEqual([[runId, kind]]);
      expect(await query.mock.results[i].value).toHaveLength(i === 3 ? 1 : 2);
      cursor = page.nextCursor;
      expect(cursor).toEqual(i === 3 ? null : { sortStartedAt, runId });
      if (kind === "node-long-running") expect(page.items[0]).toMatchObject({ matchCount: 2, node: { id: "slowest" } });
    }
    expect(query).toHaveBeenCalledTimes(4);
    const legacy = await f.list({ query: "%_!" });
    const explicit = await f.list({ kind: "node-long-running", query: "%_!" });
    expect(legacy.items).toHaveLength(1);
    expect(legacy.items[0]).not.toHaveProperty("kind");
    expect(explicit.items).toEqual([{ ...legacy.items[0], kind: "node-long-running" }]);
  });

  it("propagates database failures instead of returning an empty page", async () => {
    await f.db.close();
    await expect(f.list()).rejects.toThrow(/not open/);
  });
});

it("binds the MySQL-driver mixed scan once and reads numeric strings in its projection", async () => {
  const query = vi.fn<(sql: string, args: unknown[]) => Promise<unknown>>().mockResolvedValue([[
    { flow_id: "idle", workflow_version: "7", engine: "openclaw", row_kind: "flow-no-running-node",
      sort_started_at: "2000", has_node_history: "1", node_id: "finished", node_title: null,
      attempt: "2", completed_at: "3000" },
    { flow_id: "slow", row_kind: "node-long-running", node_started_at: "2000" },
  ], []]);
  const db = new MysqlDatabase({ query } as unknown as ConstructorParameters<typeof MysqlDatabase>[0], "zdas");
  const page = await new AbnormalRunRepository(db).list({
    workflowId: "wf", scope: { bots: [{ botId: "bot", ownerId: "*" }] }, observedAt: OBSERVED_AT,
    thresholdSeconds: THRESHOLD_SECONDS, kind: "all", flowThresholdSeconds: 3_600,
    limit: 1, cursor: { sortStartedAt: 2_000, runId: "before" }, query: "%_!",
  });
  expect(query).toHaveBeenCalledOnce();
  const [sql, args] = query.mock.calls[0];
  expect(sql).toContain("JSON_TABLE");
  expect(sql).toContain("ORDER BY sort_started_at ASC, CAST(flow_id AS BINARY) ASC");
  expect(sql).not.toContain("typeof(");
  expect(sql.match(/\?/g)).toHaveLength(args.length);
  expect(args).toEqual([
    '[{"origin":"bot:","wildcard":1}]', "wf", "wf", OBSERVED_AT, expect.stringMatching(/^\[\^/),
    "%_!", "%_!", "%_!", CUTOFF, 6_400, 2_000, 2_000, "before", OBSERVED_AT, OBSERVED_AT,
    2_000, 2_000, "before", "%_!", "%_!", "%_!", 2,
  ]);
  expect(page).toEqual({
    items: [{ runId: "idle", kind: "flow-no-running-node", workflowVersion: 7, engine: "openclaw",
      flow: { startedAt: 2_000, elapsedSeconds: 8_000, runningNodeCount: 0, hasNodeHistory: true,
        lastFinishedNode: { id: "finished", title: null, attempt: 2, completedAt: 3_000 } } }],
    nextCursor: { sortStartedAt: 2_000, runId: "idle" },
  });
});
