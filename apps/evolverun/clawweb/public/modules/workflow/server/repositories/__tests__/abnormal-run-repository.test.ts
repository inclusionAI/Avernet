// @vitest-environment node
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db/sqlite-database";
import Database from "better-sqlite3";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AbnormalRunRepository } from "../abnormal-run-repository.js";

const OBSERVED_AT = 10_000;
const THRESHOLD_SECONDS = 1_800;
const CUTOFF = OBSERVED_AT - THRESHOLD_SECONDS;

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
  attempt: number;
  status: string;
  startedAt: number | null;
  completedAt: number | null;
};
type ListQuery = Parameters<AbnormalRunRepository["list"]>[0];

function fixture() {
  const raw = new Database(":memory:");
  // NOCASE models case-insensitive storage defaults. There are deliberately no
  // payload columns or node epoch; the summary must not depend on either.
  raw.exec(`
    CREATE TABLE flow_runs (
      flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL,
      workflow_version INTEGER, engine TEXT, status TEXT COLLATE NOCASE NOT NULL,
      origin_bot_id TEXT COLLATE NOCASE, started_at INTEGER, completed_at INTEGER
    );
    CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE NOT NULL, node_id TEXT COLLATE NOCASE NOT NULL,
      node_title TEXT COLLATE NOCASE, attempt INTEGER NOT NULL, status TEXT COLLATE NOCASE NOT NULL,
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
    expect((await f.list({ thresholdSeconds: 0 })).items[0].node).toMatchObject({ id: "right-now", elapsedSeconds: 0 });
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
    expect(first.items.map(item => [item.runId, item.matchCount])).toEqual([["exact", 1], ["wildcard-a", 1]]);
    expect(first.nextCursor).toEqual({ nodeStartedAt: 2_000, runId: "wildcard-a" });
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

    expect((await f.list({ query: "%_!" })).items.map(item => [item.runId, item.node.id, item.matchCount]))
      .toEqual([["plain-run", "older", 2], ["literal-%_!-id", "slow", 1]]);
    for (const query of ["parallel_2", "审核 %", "parallel_", "plain-run"]) {
      expect((await f.list({ query })).items.map(item => [item.runId, item.node.id, item.matchCount]))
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
    expect(await query.mock.results[0].value).toHaveLength(3);
    expect(first.items.map(item => [item.runId, item.node.id])).toEqual([["a-earlier", "a-node"], ["B-tie", "a-node"]]);
    expect(first.nextCursor).toEqual({ nodeStartedAt: 2_000, runId: "B-tie" });
    const second = await f.list({ limit: 2, cursor: first.nextCursor });
    expect(second.items.map(item => item.runId)).toEqual(["a-tie", "c-tie"]);
    expect(second.nextCursor).toEqual({ nodeStartedAt: 2_000, runId: "c-tie" });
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
    expect(page.items.map(item => [item.runId, item.matchCount])).toEqual([["visible", 1]]);
    expect(page.nextCursor).toBeNull();
    expect(query).toHaveBeenCalledTimes(1);
  });

  it("propagates database failures instead of returning an empty page", async () => {
    await f.db.close();
    await expect(f.list()).rejects.toThrow(/not open/);
  });
});
