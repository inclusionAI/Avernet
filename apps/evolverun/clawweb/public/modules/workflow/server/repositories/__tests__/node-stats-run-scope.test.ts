// @vitest-environment node
import { MysqlDatabase } from "@avernet/clawweb-shared/server/db/mysql-database";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db/sqlite-database";
import Database from "better-sqlite3";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NodeStatsRepository } from "../node-stats-repository.js";

const WORKFLOW = "Workflow-A";
const EXACT = { bots: [{ botId: "Bot", ownerId: "Owner" }] };
const START = Math.floor(Date.now() / 1000);
const DAY = new Date(START * 1000).toISOString().slice(0, 10);

type Run = { workflowId: string; origin: string | null; status: string };
type Node = {
  workflowId: string; nodeId: string; status: string; attempt: number;
  duration: number; tokens: number; error: string | null; completedAt: number;
};

function fixture() {
  const raw = new Database(":memory:");
  // Deliberately permit orphans and case-only mismatches on both sides of the join.
  raw.exec(`
    CREATE TABLE flow_runs (
      flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL,
      origin_bot_id TEXT COLLATE NOCASE, status TEXT NOT NULL, started_at INTEGER NOT NULL
    );
    CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE NOT NULL, workflow_id TEXT COLLATE NOCASE NOT NULL,
      node_id TEXT COLLATE NOCASE NOT NULL, node_title TEXT, executor_type TEXT, status TEXT,
      attempt INTEGER, started_at INTEGER, completed_at INTEGER, duration_ms INTEGER,
      token_usage_json TEXT, error_text TEXT
    );
    CREATE TABLE workflow_repair_release_records (record_id TEXT NOT NULL, record_kind TEXT NOT NULL);
  `);
  const db = new SqliteDatabase(raw);
  const addRun = raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, origin_bot_id, status, started_at)
    VALUES (@flowId, @workflowId, @origin, @status, @startedAt)`);
  const addNode = raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, status, attempt,
    started_at, completed_at, duration_ms, token_usage_json, error_text)
    VALUES (@flowId, @workflowId, @nodeId, @status, @attempt, @startedAt, @completedAt, @duration, @usage, @error)`);
  const addRelease = raw.prepare("INSERT INTO workflow_repair_release_records VALUES (?, ?)");
  return {
    db, repo: new NodeStatsRepository(db),
    run(flowId: string, overrides: Partial<Run> = {}) {
      addRun.run({ flowId, workflowId: WORKFLOW, origin: "Bot:Owner", status: "failed", startedAt: START, ...overrides });
    },
    node(flowId: string, overrides: Partial<Node> = {}) {
      const { tokens, ...columns } = {
        workflowId: WORKFLOW, nodeId: "review", status: "failed", attempt: 1, completedAt: START + 100,
        duration: 9_000, tokens: 7_000, error: `A hidden timeout: ${flowId}`, ...overrides,
      };
      addNode.run({ flowId, startedAt: START, usage: JSON.stringify({ total_tokens: tokens }), ...columns });
    },
    release(flowId: string, kind: string) { addRelease.run(flowId, kind); },
  };
}

// Every excluded execution shares the visible node and error category. If just
// the percentile, token, count, or LIMIT 3 sample query loses its filter, its
// result changes even when the main GROUP BY still returns the correct node.
function seedMixed(f: ReturnType<typeof fixture>) {
  f.run("ok", { status: "succeeded" });
  f.node("ok", { status: "succeeded", duration: 20, tokens: 10, error: null });
  f.run("failed");
  f.node("failed", { duration: 40, tokens: 20, error: "Visible timeout 1", completedAt: START + 1 });
  f.node("failed", { duration: 60, tokens: 30, error: "Visible timeout 2", completedAt: START + 2, attempt: 2 });
  f.run("no-nodes", { status: "succeeded" }); // Counts in run health/trend, not node statistics.
  f.run("still-running", { status: "running" });
  for (const [id, origin] of [["other-owner", "Bot:Other"], ["owner-case", "Bot:owner"], ["bot-case", "bot:Owner"]]) {
    f.run(id, { origin });
    f.node(id);
  }
  for (const workflowId of ["Other", WORKFLOW.toLowerCase()]) {
    const id = `foreign-parent-${workflowId}`;
    f.run(id, { workflowId });
    f.node(id); // Node claims the target workflow, but its parent belongs elsewhere.
    f.node("ok", { workflowId }); // Exact authorized flow ID, wrong node workflow.
  }
  f.node("OK"); // NOCASE joins this to the authorized run; byte-exact joins must not.
  f.node("absent");
  for (const kind of ["trial", "trial_run"]) {
    f.run(kind);
    f.node(kind);
    f.release(kind, kind);
  }
}

describe("NodeStatsRepository run scope (SQLite NOCASE)", () => {
  let f: ReturnType<typeof fixture>;
  beforeEach(() => { f = fixture(); });
  afterEach(async () => { await f.db.close(); });

  it("scopes the aggregate, distinct run count, durations, tokens and categorized errors to the same executions", async () => {
    seedMixed(f);
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    const stats = await scoped.getNodeStats(WORKFLOW, 7);
    expect(stats).toMatchObject({ workflowId: WORKFLOW, totalRuns: 2, nodes: [{
      nodeId: "review", totalExecutions: 3, succeededCount: 1, failedCount: 2, failureRate: 2 / 3,
      minDurationMs: 20, avgDurationMs: 40, maxDurationMs: 60, p50DurationMs: 40, p95DurationMs: 60,
      avgTokens: 20, totalTokens: 60, lastErrorText: "Visible timeout 2", lastErrorAt: START + 2,
      errorCategories: [{ category: "Timeout", count: 2, sampleError: "Visible timeout 1" }],
    }] });
  });

  it("scopes both breakdown counts and the most recent error samples before LIMIT", async () => {
    seedMixed(f);
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    expect(await scoped.getErrorBreakdown(WORKFLOW, "review", 7)).toEqual({ nodeId: "review", categories: [
      { category: "Timeout", count: 2, samples: ["Visible timeout 2", "Visible timeout 1"] },
    ] });
  });

  it("uses visible terminal runs, including runs without nodes, for trend and health", async () => {
    seedMixed(f);
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    expect(await scoped.getSuccessTrend(WORKFLOW, 7)).toEqual([
      { date: DAY, totalRuns: 3, succeededRuns: 2, failedRuns: 1, successRate: 66.7 },
    ]);
    expect(await scoped.getWorkflowHealth(WORKFLOW, 7)).toMatchObject({
      successRate: 66.7, nodeFailureRate: 66.7, totalTokens: 60, p95DurationMs: 60,
      bottleneckNode: "review", fragileNode: "review",
    });
  });

  it.each([
    { statuses: ["succeeded", "failed", "cancelled", "running"], successRate: 33.3 },
    { statuses: ["running"], successRate: null },
  ])("reports run-only health for visible $statuses without node measurements", async ({ statuses, successRate }) => {
    statuses.forEach((status, i) => f.run(`visible-${i}`, { status }));
    f.run("other-owner", { origin: "Bot:Other" });
    f.run("trial");
    f.release("trial", "trial_run");
    f.run("expired");
    for (const id of ["other-owner", "trial", "expired"]) f.node(id);
    const expired = START - 8 * 86400;
    await f.db.exec("UPDATE flow_runs SET started_at = ? WHERE flow_id = 'expired'", [expired]);
    await f.db.exec("UPDATE node_executions SET started_at = ?, completed_at = ? WHERE flow_id = 'expired'", [expired, expired + 9]);

    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    expect(await scoped.getWorkflowHealth(WORKFLOW, 7)).toEqual({
      successRate, overallScore: null, nodeFailureRate: null, p95DurationMs: null, retryRate: null,
      totalTokens: null, bottleneckNode: null, fragileNode: null, recommendation: "暂无可见节点数据，暂无法计算健康度",
    });
  });

  it("preserves empty health for a scope with no visible runs and for unscoped runs without nodes", async () => {
    f.run("other-owner", { origin: "Bot:Other", status: "succeeded" });
    const empty = {
      overallScore: 0, successRate: 0, nodeFailureRate: 0, p95DurationMs: 0, retryRate: 0,
      totalTokens: null, bottleneckNode: null, fragileNode: null, recommendation: "暂无运行数据",
    };
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    expect(await scoped.getWorkflowHealth(WORKFLOW, 7)).toEqual(empty);
    expect(await f.repo.getWorkflowHealth(WORKFLOW, 7)).toEqual(empty);

    // A node can be recent even when its authorized run started before the requested window.
    f.run("older", { status: "succeeded" });
    await f.db.exec("UPDATE flow_runs SET started_at = ? WHERE flow_id = 'older'", [START - 8 * 86400]);
    f.node("older");
    expect(await scoped.getWorkflowHealth(WORKFLOW, 7)).toEqual(empty);
  });

  it.each(["Other", WORKFLOW.toLowerCase()])("does not retarget a scoped reader to %s", async workflowId => {
    for (const [id, wf] of [["bound", WORKFLOW], ["requested", workflowId]]) {
      f.run(id, { workflowId: wf });
      f.node(id, { workflowId: wf });
    }
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    expect(await scoped.getNodeStats(workflowId)).toEqual({ workflowId, totalRuns: 0, nodes: [] });
    expect(await scoped.getErrorBreakdown(workflowId, "review")).toEqual({ nodeId: "review", categories: [] });
    expect(await scoped.getSuccessTrend(workflowId)).toEqual([]);
    expect(await scoped.getWorkflowHealth(workflowId)).toMatchObject({
      overallScore: 0, totalTokens: null, fragileNode: null, bottleneckNode: null,
    });
  });

  it("treats wildcard bot IDs literally, rejects ambiguous identities, and never duplicates overlapping grants", async () => {
    const origins: Record<string, string | null> = {
      first: "组_%!:owner", second: "组_%!:其他", exact: "Bot:Owner", denied: "Bot:Other",
      lookalike: "组_ax!:owner", longer: "组_%!x:owner", missing: null, noColon: "组_%!", empty: "组_%!:",
      blank: "组_%!:\t\u3000\ufeff", extraColon: "组_%!:owner:other", embeddedNul: "组_%!:owner\0:other",
      wildcardOwner: "组_%!:*", trial: "组_%!:owner", trialRun: "组_%!:其他",
    };
    for (const [id, origin] of Object.entries(origins)) {
      f.run(id, { origin });
      f.node(id, { nodeId: id });
    }
    f.release("trial", "trial");
    f.release("trialRun", "trial_run");
    f.release("second", "publication");
    const scoped = f.repo.forRunScope(WORKFLOW, { bots: [
      ...EXACT.bots, { botId: "组_%!", ownerId: "*" }, { botId: "组_%!", ownerId: "owner" },
      { botId: "组_%!:owner", ownerId: "*" }, { botId: "组_%!", ownerId: "owner:other" },
    ] });
    const stats = await scoped.getNodeStats(WORKFLOW);
    expect(stats.totalRuns).toBe(3);
    expect(stats.nodes.map(n => [n.nodeId, n.totalExecutions]).sort()).toEqual([["exact", 1], ["first", 1], ["second", 1]]);
    expect(await scoped.getSuccessTrend(WORKFLOW)).toEqual([
      { date: DAY, totalRuns: 3, succeededRuns: 0, failedRuns: 3, successRate: 0 },
    ]);
  });

  it("keeps scopes independent and fails closed for empty or malformed grants", async () => {
    for (const [id, origin] of [
      ["visible", "Bot:Owner"], ["other", "Bot:Other"], ["blank", "Bot: "], ["colon", "Bot:a:b"],
      ["blank-bot", " :Owner"], ["all-bots", "*:Owner"],
    ]) {
      f.run(id, { origin });
      f.node(id, { nodeId: id });
    }
    const scoped = f.repo.forRunScope(WORKFLOW, EXACT);
    const other = f.repo.forRunScope(WORKFLOW, { bots: [{ botId: "Bot", ownerId: "Other" }] });
    const malformed = [
      { botId: "Bot", ownerId: " " }, { botId: "Bot:a", ownerId: "b" },
      { botId: " ", ownerId: "Owner" }, { botId: "*", ownerId: "Owner" },
    ];
    for (const bots of [[], malformed]) {
      const denied = f.repo.forRunScope(WORKFLOW, { bots });
      expect(await denied.getNodeStats(WORKFLOW)).toEqual({ workflowId: WORKFLOW, totalRuns: 0, nodes: [] });
      expect(await denied.getSuccessTrend(WORKFLOW)).toEqual([]);
    }
    expect(scoped).not.toBe(f.repo);
    expect((await scoped.getNodeStats(WORKFLOW)).nodes.map(n => n.nodeId)).toEqual(["visible"]);
    expect((await other.getNodeStats(WORKFLOW)).nodes.map(n => n.nodeId)).toEqual(["other"]);
    expect((await f.repo.getNodeStats(WORKFLOW)).totalRuns).toBe(6);
  });

  it("handles hundreds of distinct grants without a per-grant OR chain and rejects an oversized scope", async () => {
    const bots = Array.from({ length: 450 }, (_, i) => ({ botId: `bot-${i}`, ownerId: "*" }));
    bots.push(...Array.from({ length: 450 }, (_, i) => ({ botId: `peer-${i}`, ownerId: "Owner" })));
    f.run("visible-wild", { origin: "bot-449:一" });
    f.run("visible-exact", { origin: "peer-449:Owner" });
    f.run("denied", { origin: "peer-449:Other" });
    const scoped = f.repo.forRunScope(WORKFLOW, { bots });
    expect(await scoped.getSuccessTrend(WORKFLOW)).toEqual([
      { date: DAY, totalRuns: 2, succeededRuns: 0, failedRuns: 2, successRate: 0 },
    ]);
    expect(() => f.repo.forRunScope(WORKFLOW, { bots: [...bots, ...EXACT.bots] })).toThrow(RangeError);
  });

  it("preserves unscoped production analytics for ownerless history and nodes without a matching run", async () => {
    f.run("legacy", { origin: null, status: "succeeded" });
    f.node("legacy", { status: "succeeded", error: null, tokens: 10 });
    f.node("orphan", { error: "Legacy timeout", tokens: 30 });
    f.run("trial");
    f.node("trial");
    f.release("trial", "trial_run");
    expect(await f.repo.getNodeStats(WORKFLOW)).toMatchObject({ totalRuns: 2, nodes: [
      { nodeId: "review", totalExecutions: 2, succeededCount: 1, failedCount: 1, totalTokens: 40 },
    ] });
    expect(await f.repo.getErrorBreakdown(WORKFLOW, "review")).toEqual({ nodeId: "review", categories: [
      { category: "Timeout", count: 1, samples: ["Legacy timeout"] },
    ] });
    expect(await f.repo.getSuccessTrend(WORKFLOW)).toEqual([
      { date: DAY, totalRuns: 1, succeededRuns: 1, failedRuns: 0, successRate: 100 },
    ]);
    expect(await f.repo.getWorkflowHealth(WORKFLOW)).toMatchObject({ successRate: 100, nodeFailureRate: 50, totalTokens: 40 });
  });
});

it("binds the workflow, grants, time window and node ID in the MySQL-driver query", async () => {
  const query = vi.fn<(sql: string, params: unknown[]) => Promise<unknown>>().mockResolvedValue([[], []]);
  const db = new MysqlDatabase({ query } as unknown as ConstructorParameters<typeof MysqlDatabase>[0], "zdas");
  const workflowId = "workflow's name";
  const botId = "组_%!'";
  const nodeId = "node's name";
  const scoped = new NodeStatsRepository(db).forRunScope(workflowId, { bots: [...EXACT.bots, { botId, ownerId: "*" }] });
  await scoped.getErrorBreakdown(workflowId, nodeId, 1);
  const [sql, params] = query.mock.calls[0];
  expect(sql).not.toMatch(/\b(?:WITH|JSON_TABLE|REGEXP_LIKE)\b/i);
  expect(sql).toContain("NOT REGEXP ?");
  expect(sql.match(/\bIN \(CAST\(\? AS BINARY\)/g)).toHaveLength(2);
  expect(sql).toContain("CAST(r.flow_id AS BINARY) = CAST(n.flow_id AS BINARY)");
  expect(sql).toContain("CAST(r.workflow_id AS BINARY) = CAST(n.workflow_id AS BINARY)");
  for (const value of [workflowId, botId, nodeId]) expect(sql).not.toContain(value);
  expect(sql.match(/\?/g)).toHaveLength(params.length);
  expect(params).toEqual([workflowId, workflowId, "Bot:Owner", botId,
    expect.any(String), workflowId, expect.any(Number), nodeId]);
});
