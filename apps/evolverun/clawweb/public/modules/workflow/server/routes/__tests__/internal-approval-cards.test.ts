// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import express from "express";
import { once } from "node:events";
import type { Server } from "node:http";
import { createInternalApprovalCardsRouter, invalidateResolvedCache } from "../internal/approval-cards";
import type { ReadyPollPolicy } from "../../config/approval-ready-polling";
import { ApprovalCardRepository } from "../../repositories/approval-card-repository";

const servers: Server[] = [];
const databases: SqliteDatabase[] = [];

afterEach(async () => {
  invalidateResolvedCache();
  vi.restoreAllMocks();
  await Promise.all(
    servers.splice(0).map(
      (s) => new Promise<void>((resolve, reject) => s.close((err) => (err ? reject(err) : resolve()))),
    ),
  );
  await Promise.all(databases.splice(0).map((db) => db.close()));
});

function resolvedCard(id: number, flowId: string) {
  return {
    id,
    flow_id: flowId,
    node_id: "review",
    workflow_id: "wf-1",
    workflow_title: null,
    approval_type: null,
    message: null,
    card_fields_json: null,
    approver_ids: "reviewer",
    approver_names: null,
    approval_policy: "any",
    approved_by: "reviewer",
    rejected_by: "",
    status: "approved",
    delivery_mode: "card-web",
    created_at: 100,
    resolved_at: 200,
    processed_at: null,
    comment: null,
  };
}

type InsertCall = {
  sql: string;
  params: unknown[];
};

function makeRepo(opts: {
  existingPending?: { id: number; flow_id: string; node_id: string };
  insertId?: number;
}) {
  const inserts: InsertCall[] = [];
  const queries: InsertCall[] = [];

  const db = {
    dbType: "sqlite",
    dialect: { driver: "sqlite" },
    transaction: async (fn: (db: unknown) => Promise<unknown>) => fn(db),
    query: async (sql: string, params: unknown[]) => {
      queries.push({ sql, params });
      if (
        opts.existingPending &&
        sql.includes("flow_id = ?") &&
        sql.includes("node_id = ?") &&
        sql.includes("status = 'pending'")
      ) {
        return [{
          id: opts.existingPending.id,
          flow_id: opts.existingPending.flow_id,
          node_id: opts.existingPending.node_id,
          workflow_id: "wf-1",
          workflow_title: null,
          approval_type: null,
          message: null,
          card_fields_json: null,
          approver_ids: "reviewer",
          approver_names: null,
          approval_policy: "any",
          approved_by: "",
          rejected_by: "",
          status: "pending",
          delivery_mode: "card-web",
          created_at: 100,
          resolved_at: null,
          processed_at: null,
          comment: null,
        }];
      }
      return [];
    },
    exec: async (sql: string, params: unknown[]) => {
      inserts.push({ sql, params });
      return { insertId: opts.insertId ?? 42, affectedRows: 1 };
    },
  };

  return {
    repo: new ApprovalCardRepository(db as any),
    inserts,
    queries,
  };
}

async function createServer(repo: ApprovalCardRepository | null,
  { strictJson = true, currentPolicy }: { strictJson?: boolean; currentPolicy?: () => ReadyPollPolicy } = {}) {
  const app = express();
  app.use(express.json({ strict: strictJson }));
  app.use("/approval-cards", createInternalApprovalCardsRouter(repo, currentPolicy));
  const server = app.listen(0, "127.0.0.1");
  servers.push(server);
  await new Promise<void>((resolve) => server.once("listening", resolve));
  const base = `http://127.0.0.1:${(server.address() as any).port}/approval-cards`;
  return { app, server, base };
}

const validPayload = {
  flow_id: "flow-1",
  node_id: "review",
  workflow_id: "wf-1",
  approver_ids: "reviewer",
};

describe("POST /approval-cards", () => {
  it("creates a new card when no pending card exists", async () => {
    const { repo, inserts, queries } = makeRepo({ insertId: 123 });
    const { base } = await createServer(repo);

    const res = await fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(validPayload),
    });

    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({ success: true, data: { id: 123, snapshot_capability: "approval-input-snapshot-v45" } });
    const businessQueries = queries.filter(q => /FROM approval_cards|SELECT params_json, input_json FROM flow_runs/.test(q.sql));
    expect(businessQueries).toHaveLength(3);
    expect(businessQueries[0].sql).toContain("FROM approval_cards WHERE flow_id = ? AND node_id = ? AND status = 'pending'");
    expect(businessQueries[0].params).toEqual(["flow-1", "review"]);
    expect(businessQueries[1].sql).toContain("SELECT id, notification_ids, notification_names");
    expect(businessQueries[1].sql).toContain("WHERE flow_id = ? AND node_id = ? AND status = 'pending'");
    expect(businessQueries[2]).toEqual({
      sql: "SELECT params_json, input_json FROM flow_runs WHERE flow_id = ? LIMIT 1",
      params: ["flow-1"],
    });
    expect(inserts.length).toBe(1);
  });

  it.each([
    ["001,002,003", "Alex,,Chris", "001,002,003", "Alex,002,Chris"],
    ["001,002,003", ", Chris ,", "001,002,003", "001,Chris,003"],
    ["001,,003", "Alex,Ignored,Chris", "001,003", "Alex,Chris"],
    ["001,002", undefined, "001,002", "001,002"],
  ])("keeps names aligned with IDs (%s, %s)", async (ids, names, savedIds, savedNames) => {
    const { repo, inserts } = makeRepo({});
    const { base } = await createServer(repo);
    const res = await fetch(base, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...validPayload, approver_ids: ids, approver_names: names }),
    });
    expect(res.status).toBe(201);
    expect(inserts[0].params[7]).toBe(savedIds);
    expect(inserts[0].params[8]).toBe(savedNames);
  });

  it("reuses an existing pending card instead of inserting a duplicate", async () => {
    const { repo, inserts, queries } = makeRepo({
      existingPending: { id: 777, flow_id: "flow-1", node_id: "review" },
    });
    const { base } = await createServer(repo);

    const res = await fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(validPayload),
    });

    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ success: true, data: { id: 777, snapshot_capability: "approval-input-snapshot-v45" } });
    expect(queries.filter(q => q.sql.includes("FROM approval_cards"))).toHaveLength(1);
    expect(inserts.length).toBe(0);
  });

  it("returns 400 when required fields are missing", async () => {
    const { repo } = makeRepo({});
    const { base } = await createServer(repo);

    const res = await fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ flow_id: "flow-1", node_id: "review" }),
    });

    expect(res.status).toBe(400);
    const body = await res.json();
    expect(body.success).toBe(false);
    expect(body.error).toBe("Bad Request");
  });

  it("returns 503 when repository is not configured", async () => {
    const { base } = await createServer(null);

    const res = await fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(validPayload),
    });

    expect(res.status).toBe(503);
    expect(await res.json()).toMatchObject({ success: false, error: "Service Unavailable" });
  });
});

describe("GET /approval-cards/resolved", () => {
  async function mountReaders(mode: ReadyPollPolicy["mode"]) {
    const { repo } = makeRepo({});
    const baseline = vi.spyOn(repo, "findResolvedCardWeb").mockResolvedValue([]);
    const indexed = vi.fn<ReturnType<typeof repo.createReadyPoller>>().mockResolvedValue([]);
    const createPoller = vi.spyOn(repo, "createReadyPoller").mockReturnValue(indexed);
    const policy = { mode };
    const currentPolicy = vi.fn<() => ReadyPollPolicy>(() => policy);
    const { base } = await createServer(repo, { currentPolicy });
    return { base, baseline, indexed, createPoller, currentPolicy };
  }

  it.each(["off", "ready"] as const)("passes numeric limits to the %s reader", async (mode) => {
    const { base, baseline, indexed } = await mountReaders(mode);
    for (const suffix of ["", "&limit=0001", "&limit=200"]) {
      await pollIds(base, `?botId=bot-a${suffix}`);
    }
    const [reader, unused] = mode === "off" ? [baseline, indexed] : [indexed, baseline];
    expect(reader.mock.calls).toEqual([[50, "bot-a"], [1, "bot-a"], [200, "bot-a"]]);
    expect(unused).not.toHaveBeenCalled();
  });

  it.each([
    ["limit=", 50], ["limit=0", 50], ["limit=nope", 50], ["limit%5B%5D=1", 50],
    ["limit=201", 201], ["limit=12junk", 12], ["limit=14&limit=1", 14], ["limit=-1", -1],
  ] as const)("preserves the OFF parseInt contract for %s", async (query, limit) => {
    const { base, baseline, createPoller } = await mountReaders("off");
    await pollIds(base, `?botId=bot-a&${query}`);
    expect(baseline).toHaveBeenCalledExactlyOnceWith(limit, "bot-a");
    expect(createPoller).not.toHaveBeenCalled();
  });

  it("rejects invalid limits in ready mode before starting a reader", async () => {
    const { base, baseline, indexed, createPoller } = await mountReaders("ready");
    const invalid = ["", "0", "-1", "%2B1", "1.0", "1e2", "0x1", "1junk", "%201", "1%20", "1%0A",
      "201", "9007199254740992", "1&limit=1"].map(value => `limit=${value}`);
    for (const query of [...invalid, "limit%5B%5D=1", "limit%5Bn%5D=1", "limit=1&limit%5B%5D=1"]) {
      const res = await fetch(`${base}/resolved?botId=bot-a&${query}`);
      expect(res.status, query).toBe(400);
      expect(await res.json()).toMatchObject({ success: false, error: "Bad Request" });
    }
    expect(baseline).not.toHaveBeenCalled();
    expect(indexed).not.toHaveBeenCalled();
    expect(createPoller).not.toHaveBeenCalled();
  });

  it("validates ready limits even without a database; OFF preserves the missing-DB response", async () => {
    const ready = await createServer(null, { currentPolicy: () => ({ mode: "ready" }) });
    expect((await fetch(`${ready.base}/resolved?limit=201`)).status).toBe(400);
    expect((await fetch(`${ready.base}/resolved?limit=200`)).status).toBe(503);
    const off = await createServer(null);
    expect((await fetch(`${off.base}/resolved?limit=201`)).status).toBe(503);
  });

  it("rejects unknown policy before limit parsing, reader selection, or a legacy cache hit", async () => {
    const { base, baseline, createPoller, currentPolicy } = await mountReaders("off");
    const warm = "?botId=bot-a&limit=1";
    await pollIds(base, warm);
    expect(baseline).toHaveBeenCalledTimes(1);
    baseline.mockClear();
    currentPolicy.mockReturnValue({ mode: "unknown" });
    for (const query of [warm, "?limit=201"]) {
      const response = await fetch(`${base}/resolved${query}`);
      expect(response.status).toBe(503);
      expect(response.headers.get("Retry-After")).toBe("2");
      expect(await response.json()).toMatchObject({ success: false });
    }
    expect(baseline).not.toHaveBeenCalled();
    expect(createPoller).not.toHaveBeenCalled();
  });

  it("uses the same ready reader with or without a Bot ID", async () => {
    const { base, baseline, indexed, createPoller } = await mountReaders("ready");
    expect(await pollIds(base, "?botId=bot-b")).toEqual([]);
    expect(await pollIds(base, "")).toEqual([]);
    expect(indexed.mock.calls).toEqual([[50, "bot-b"], [50, undefined]]);
    expect(createPoller).toHaveBeenCalledExactlyOnceWith("ready");
    expect(baseline).not.toHaveBeenCalled();
  });

  it.each([
    ["?botId=bot-a&limit=3", [4, 3, 1]],
    ["?limit=3", [4, 3, 2]],
  ] as const)("applies the requested limit after flow and Bot filtering (%s)", async (query, expectedIds) => {
    const { repo, add } = sqliteFixture();
    add(1, { owner: "bot-a:instance" });
    add(2, { owner: "bot-b" });
    add(3, { owner: null });
    add(4, { missingRun: true });
    const { base } = await createServer(repo);

    expect(await pollIds(base, query)).toEqual(expectedIds);
  });

  it("does not reuse one bot's cached response for another bot", async () => {
    const calls: string[] = [];
    const repo = {
      findResolvedCardWeb: async (_limit: number, botId?: string) => {
        calls.push(botId ?? "legacy");
        return [resolvedCard(botId === "bot-a" ? 1 : 2, `flow-${botId}`)];
      },
    } as unknown as ApprovalCardRepository;
    const { base } = await createServer(repo);

    const first = await fetch(`${base}/resolved?botId=bot-a`);
    const second = await fetch(`${base}/resolved?botId=bot-b`);

    expect((await first.json()).data[0].flow_id).toBe("flow-bot-a");
    expect((await second.json()).data[0].flow_id).toBe("flow-bot-b");
    expect(calls).toEqual(["bot-a", "bot-b"]);
  });
});

function sqliteFixture() {
  const raw = new Database(":memory:");
  const db = new SqliteDatabase(raw);
  databases.push(db);
  raw.exec(`
    CREATE TABLE approval_cards (
      id INTEGER PRIMARY KEY, flow_id TEXT NOT NULL, node_id TEXT DEFAULT 'review',
      workflow_id TEXT DEFAULT 'wf-1', workflow_title TEXT, approval_type TEXT,
      message TEXT, card_fields_json TEXT, approver_ids TEXT DEFAULT 'reviewer',
      approver_names TEXT, approval_policy TEXT DEFAULT 'any',
      approved_by TEXT DEFAULT '', rejected_by TEXT DEFAULT '',
      status TEXT NOT NULL, delivery_mode TEXT DEFAULT 'card-web',
      created_at INTEGER DEFAULT 100, resolved_at INTEGER,
      processed_at INTEGER, comment TEXT DEFAULT 'preserve review', gmt_create INTEGER, gmt_modified INTEGER DEFAULT 100
    );
    CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, origin_bot_id TEXT, status TEXT, completed_at INTEGER);
  `);
  const add = (id: number, opts: {
    status?: string; flowStatus?: string | null; completedAt?: number; owner?: string | null;
    deliveryMode?: string; processedAt?: number; missingRun?: boolean;
  } = {}) => {
    raw.prepare(`INSERT INTO approval_cards (id, flow_id, status, delivery_mode, resolved_at, processed_at)
      VALUES (?, ?, ?, ?, ?, ?)`).run(id, `flow-${id}`, opts.status ?? "approved",
      opts.deliveryMode ?? "card-web", id * 10, opts.processedAt ?? null);
    if (!opts.missingRun) {
      raw.prepare("INSERT INTO flow_runs (flow_id, origin_bot_id, status, completed_at) VALUES (?, ?, ?, ?)")
        .run(`flow-${id}`, opts.owner === undefined ? "bot-a:owner" : opts.owner,
          opts.flowStatus === undefined ? "waiting" : opts.flowStatus, opts.completedAt ?? null);
    }
  };
  return { raw, db, repo: new ApprovalCardRepository(db), add };
}

async function pollIds(base: string, query = "") {
  const response = await fetch(`${base}/resolved${query}`);
  expect(response.status).toBe(200);
  const body = await response.json();
  expect(body.success).toBe(true);
  return body.data.map((row: { id: number }) => row.id);
}

function signal() {
  let resolve!: () => void;
  const promise = new Promise<void>(done => { resolve = done; });
  return { promise, resolve };
}

function acknowledge(base: string, id: string | number, body?: unknown) {
  return fetch(`${base}/${id}/processed`, {
    method: "POST",
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
}

describe("approval poller consumption over HTTP with SQLite", () => {
  it.each(["", "?botId=bot-a"])("preserves OFF orphan and nonterminal completion delivery without changing history (%s)", async (query) => {
    const { raw, repo, add } = sqliteFixture();
    let id = 0;
    for (const flowStatus of ["succeeded", "failed", "cancelled", "canceled", "completed"]) {
      for (const status of ["approved", "rejected"]) add(++id, { status, flowStatus });
    }
    add(++id, { status: "rejected", flowStatus: "completed", owner: null });
    const expected: number[] = [];
    for (const flowStatus of [null, "unknown", "waiting", "running", "blocked"]) {
      for (const status of ["approved", "rejected"]) {
        add(++id, { status, flowStatus });
        expected.push(id);
      }
    }
    add(++id, { missingRun: true }); expected.push(id);
    add(++id, { flowStatus: "waiting", completedAt: 0 }); expected.push(id);
    add(++id, { flowStatus: null, completedAt: 200, owner: null }); expected.push(id);
    add(++id, { flowStatus: " SUCCEEDED " }); expected.push(id); // HEAD does not normalize status.
    add(++id, { owner: null }); expected.push(id);
    add(++id, { status: "rejected", owner: "" }); expected.push(id);
    add(++id, { status: "pending" });
    add(++id, { status: "expired" });
    add(++id, { deliveryMode: "card-dingtalk" });
    add(++id, { processedAt: 100 });
    const history = raw.prepare("SELECT * FROM approval_cards ORDER BY id").all();
    const { base } = await createServer(repo);

    expect(await pollIds(base, query)).toEqual(expected.reverse());
    expect(raw.prepare("SELECT * FROM approval_cards ORDER BY id").all()).toEqual(history);
  });

  it.each(["approved", "rejected"])("acks %s durably, clears every bot/legacy key, and preserves old success JSON", async (status) => {
    const { raw, db, repo, add } = sqliteFixture();
    add(1, { status, owner: null });
    add(2);
    add(3, { owner: "bot-b:owner" });
    const history = raw.prepare("SELECT * FROM approval_cards WHERE id = 1").get();
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    const queries = ["", "?botId=bot-a", "?botId=bot-b", "?botId=bot-a&limit=1"];
    const before = [[3, 2, 1], [2, 1], [3, 1], [2]];
    for (const [index, query] of queries.entries()) expect(await pollIds(base, query)).toEqual(before[index]);
    expect(find).toHaveBeenCalledTimes(4);

    const response = await acknowledge(base, 1, { consumed: true });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true });
    const after = raw.prepare("SELECT * FROM approval_cards WHERE id = 1").get() as Record<string, unknown>;
    expect(after).toEqual({ ...history as object, processed_at: expect.any(Number) });
    expect(after.processed_at).toBe(Math.floor(after.processed_at as number));
    const expected = [[3, 2], [2], [3], [2]];
    for (const [index, query] of queries.entries()) expect(await pollIds(base, query)).toEqual(expected[index]);
    expect(find).toHaveBeenCalledTimes(8);

    const repeated = await acknowledge(base, 1, { consumed: true });
    expect(repeated.status).toBe(200);
    expect(await repeated.json()).toEqual({ success: true });
    expect(raw.prepare("SELECT * FROM approval_cards WHERE id = 1").get()).toEqual(after);
    invalidateResolvedCache();
    const freshRepo = new ApprovalCardRepository(db);
    const fresh = await createServer(freshRepo);
    expect(await pollIds(fresh.base)).toEqual([3, 2]);
    expect(await pollIds(fresh.base, "?botId=bot-a")).toEqual([2]);
    expect(await freshRepo.findByFlowId("flow-1")).toEqual([after]);
  });

  it("keeps bot-owned results isolated while preserving unknown-owner attribution", async () => {
    const { repo, add } = sqliteFixture();
    add(1, { owner: null });
    add(2, { owner: "bot-a" });
    add(3, { owner: "bot-b:owner" });
    add(4, { owner: "bot_100%!:owner" });
    add(5, { owner: "botX100anything!:owner" });
    add(6, { owner: "bot-ab:owner" });
    add(7, { owner: "bot-a-other" });
    const { base } = await createServer(repo);
    expect(await pollIds(base, "?botId=bot-a")).toEqual([2, 1]);
    expect(await pollIds(base, "?botId=bot-b")).toEqual([3, 1]);
    expect(await pollIds(base, "?botId=bot_100%25!")).toEqual([4, 1]);
    expect(await pollIds(base)).toEqual([7, 6, 5, 4, 3, 2, 1]);
  });

  it.each([false, true])("keeps literal-star Bot caches separate from legacy polling (legacy first: %s)", async (legacyFirst) => {
    const { repo, add } = sqliteFixture();
    add(1, { owner: null });
    add(2, { owner: "*:owner" });
    add(3, { owner: "bot-b:owner" });
    const { base } = await createServer(repo);
    const cases: [string, number[]][] = [["", [3, 2, 1]], ["?botId=*", [2, 1]]];
    if (!legacyFirst) cases.reverse();
    for (const [query, expected] of cases) expect(await pollIds(base, query)).toEqual(expected);
    for (const [query, expected] of cases) expect(await pollIds(base, query)).toEqual(expected);
  });

  it.each(["1junk", "1.2", "1.0", "1e2", "0x1", "+1", "-1", "0", "9007199254740992", "1%20", "%201", "1%0A", "1%0D", "wrong"])(
    "rejects the complete invalid ID %s rather than acknowledging a numeric prefix", async (id) => {
      const { raw, repo, add } = sqliteFixture();
      add(1);
      const history = raw.prepare("SELECT * FROM approval_cards").all();
      const mark = vi.spyOn(repo, "markProcessed");
      const { base } = await createServer(repo);
      for (const body of [undefined, {}, { consumed: true }]) {
        const response = await acknowledge(base, id, body);
        expect(response.status).toBe(400);
        expect(await response.json()).toMatchObject({ success: false, error: "Bad Request" });
      }
      expect(mark).not.toHaveBeenCalled();
      expect(raw.prepare("SELECT * FROM approval_cards").all()).toEqual(history);
    },
  );

  it.each(["0001", "9007199254740991"])("accepts complete safe decimal IDs (%s)", async (id) => {
    const { repo, add } = sqliteFixture();
    add(Number(id));
    const { base } = await createServer(repo);
    const response = await acknowledge(base, id, { consumed: true });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true });
    expect((await repo.findById(Number(id)))?.processed_at).toEqual(expect.any(Number));
  });

  it("redelivers reopened unconsumed cards after the unchanged 30-second cache TTL", async () => {
    const { raw, repo, add } = sqliteFixture();
    add(1, { flowStatus: "completed" });
    add(2, { status: "rejected", flowStatus: "failed" });
    await repo.markProcessed(2, true);
    const history = raw.prepare("SELECT * FROM approval_cards ORDER BY id").all();
    const clock = vi.spyOn(Date, "now").mockReturnValue(1_800_000_000_000);
    const { base } = await createServer(repo);
    for (const query of ["", "?botId=bot-a"]) expect(await pollIds(base, query)).toEqual([]);
    raw.exec("UPDATE flow_runs SET status = 'running'");
    for (const query of ["", "?botId=bot-a"]) expect(await pollIds(base, query)).toEqual([]);
    clock.mockReturnValue(1_800_000_030_001);
    for (const query of ["", "?botId=bot-a"]) expect(await pollIds(base, query)).toEqual([1]);
    expect(raw.prepare("SELECT * FROM approval_cards ORDER BY id").all()).toEqual(history);
  });

  it.each(["pending", "expired", "other-mode", "missing"])("does not falsely acknowledge %s or invalidate cached polls", async (kind) => {
    const { raw, repo, add } = sqliteFixture();
    add(1);
    if (kind !== "missing") add(2, {
      status: kind === "other-mode" ? "approved" : kind,
      deliveryMode: kind === "other-mode" ? "card-dingtalk" : "card-web",
    });
    const history = raw.prepare("SELECT * FROM approval_cards ORDER BY id").all();
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    const response = await acknowledge(base, 2, { consumed: true });
    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ success: false, error: "Conflict", message: expect.stringMatching(/not found|resolved card-web/i) });
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
    expect(raw.prepare("SELECT * FROM approval_cards ORDER BY id").all()).toEqual(history);
  });

  it("returns HTTP failure on an actual SQLite write failure, retains cache, and allows retry", async () => {
    const { raw, repo, add } = sqliteFixture();
    add(1);
    const history = await repo.findById(1);
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    raw.exec(`CREATE TRIGGER fail_ack BEFORE UPDATE ON approval_cards
      BEGIN SELECT RAISE(ABORT, 'ack persistence failed'); END;`);
    const response = await acknowledge(base, 1, { consumed: true });
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ success: false, message: "Approval card operation failed" });
    expect(await repo.findById(1)).toEqual(history);
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
    raw.exec("DROP TRIGGER fail_ack");
    expect((await acknowledge(base, 1, { consumed: true })).status).toBe(200);
    expect(await pollIds(base)).toEqual([]);
  });

  it("does not return success or drop cache when a zero-row write has not persisted", async () => {
    const { db, repo, add } = sqliteFixture();
    add(1);
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    vi.spyOn(db, "exec").mockResolvedValue({ affectedRows: 0 });
    const response = await acknowledge(base, 1, { consumed: true });
    expect(response.status).toBe(409);
    expect((await response.json()).success).toBe(false);
    expect((await repo.findById(1))?.processed_at).toBeNull();
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
  });

  it("propagates acknowledgment-verification read failures without clearing cache", async () => {
    const { db, repo, add } = sqliteFixture();
    add(1);
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    vi.spyOn(db, "exec").mockResolvedValue({ affectedRows: 0 });
    vi.spyOn(db, "query").mockRejectedValue(new Error("ack verification failed"));
    const response = await acknowledge(base, 1, { consumed: true });
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ success: false, message: "Approval card operation failed" });
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
  });

  it("does not cache failed resolved reads", async () => {
    const { db, repo, add } = sqliteFixture();
    add(1);
    const { base } = await createServer(repo);
    vi.spyOn(db, "query").mockRejectedValueOnce(new Error("poll read failed"));
    const response = await fetch(`${base}/resolved`);
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ success: false, message: "Approval card operation failed" });
    expect(await pollIds(base)).toEqual([1]);
  });

  it("shares overlapping baseline reads only within the same mounted router", async () => {
    const a = sqliteFixture(), b = sqliteFixture();
    a.add(1); b.add(2);
    const first = await createServer(a.repo), second = await createServer(b.repo);
    const readA = a.repo.findResolvedCardWeb.bind(a.repo);
    const entered = signal(), release = signal();
    const findA = vi.spyOn(a.repo, "findResolvedCardWeb").mockImplementation(async (...args) => {
      entered.resolve();
      await release.promise;
      return readA(...args);
    });
    const findB = vi.spyOn(b.repo, "findResolvedCardWeb");
    const query = "?botId=bot-a";
    const original = pollIds(first.base, query);
    await entered.promise;
    // Wait until both followers reach their HTTP servers, not for a timer or a cache hit.
    const arrivals = Promise.all([once(first.server, "request"), once(second.server, "request")]);
    const follower = pollIds(first.base, query), independent = pollIds(second.base, query);
    try { await arrivals; } finally { release.resolve(); }
    expect(await Promise.all([original, follower, independent])).toEqual([[1], [1], [2]]);
    expect(await pollIds(first.base, query)).toEqual([1]);
    expect(await pollIds(second.base, query)).toEqual([2]);
    expect(findA).toHaveBeenCalledTimes(1);
    expect(findB).toHaveBeenCalledTimes(1);
  });

  it("never joins or restores an old in-flight legacy read after a policy rollback", async () => {
    const { repo, raw, add } = sqliteFixture();
    raw.exec("CREATE TABLE schema_version (id INTEGER PRIMARY KEY, version INTEGER, description TEXT)");
    add(1);
    let policy: ReadyPollPolicy = { mode: "off" };
    const { base } = await createServer(repo, { currentPolicy: () => policy });
    const captured = signal(), release = signal();
    const read = repo.findResolvedCardWeb.bind(repo);
    const spy = vi.spyOn(repo, "findResolvedCardWeb").mockImplementationOnce(async (...args) => {
      const rows = await read(...args);
      captured.resolve(); await release.promise;
      return rows;
    });
    const original = pollIds(base);
    await captured.promise;
    try {
      policy = { mode: "ready" };
      raw.exec("UPDATE approval_cards SET processed_at=1 WHERE id=1");
      const unavailable = await fetch(`${base}/resolved`);
      expect(unavailable.status).toBe(503);
      expect(unavailable.headers.get("Retry-After")).toBe("2");
      expect(await unavailable.json()).toMatchObject({ success: false });
      expect(spy).toHaveBeenCalledTimes(1); // Only the legacy request admitted before the transition.
      policy = { mode: "off" };
      expect(await pollIds(base)).toEqual([]);
    } finally { release.resolve(); }
    expect(await original).toEqual([1]); // admitted before the transition
    expect(await pollIds(base)).toEqual([]);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("does not let a pre-ack in-flight poll repopulate invalidated cache", async () => {
    const { repo, add } = sqliteFixture();
    add(1);
    const find = repo.findResolvedCardWeb.bind(repo);
    const captured = signal(), release = signal();
    const spy = vi.spyOn(repo, "findResolvedCardWeb").mockImplementationOnce(async (limit, botId) => {
      const rows = await find(limit, botId);
      captured.resolve();
      await release.promise;
      return rows;
    });
    const { base } = await createServer(repo);
    const inFlight = fetch(`${base}/resolved?botId=bot-a`);
    await captured.promise;
    const ack = await acknowledge(base, 1, { consumed: true });
    release.resolve();
    expect(ack.status).toBe(200);
    expect((await (await inFlight).json()).data.map((row: { id: number }) => row.id)).toEqual([1]);
    expect(await pollIds(base, "?botId=bot-a")).toEqual([]);
    expect(spy).toHaveBeenCalledTimes(2);
  });
});

describe("legacy and explicit consumption protocol over HTTP", () => {
  it.each([undefined, {}, { legacy: true }])("legacy body %j reads without writes or cache invalidation", async (body) => {
    const { raw, db, repo, add } = sqliteFixture();
    add(1, { status: "approved", owner: null });
    add(2, { status: "rejected", owner: null });
    const history = raw.prepare("SELECT * FROM approval_cards ORDER BY id").all();
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const mark = vi.spyOn(repo, "markProcessed");
    const exec = vi.spyOn(db, "exec");
    const { base } = await createServer(repo);
    const queries = ["", "?botId=bot-a", "?botId=bot-b", "?botId=bot-a&limit=1"];
    const expected = [[2, 1], [2, 1], [2, 1], [2]];
    for (const [index, query] of queries.entries()) expect(await pollIds(base, query)).toEqual(expected[index]);
    const query = vi.spyOn(db, "query");

    for (const id of [1, 2]) {
      const response = await acknowledge(base, id, body);
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ success: true });
      expect(mark).toHaveBeenLastCalledWith(id, false);
    }
    expect(query).toHaveBeenCalledTimes(2);
    expect(exec).not.toHaveBeenCalled();
    expect(raw.prepare("SELECT * FROM approval_cards ORDER BY id").all()).toEqual(history);
    for (const [index, key] of queries.entries()) expect(await pollIds(base, key)).toEqual(expected[index]);
    expect(find).toHaveBeenCalledTimes(4);
    expect(query).toHaveBeenCalledTimes(2);
  });

  it.each(["approved", "rejected"])("legacy ACKs accept a terminal %s card and preserve a prior durable timestamp", async (status) => {
    const { raw, db, repo, add } = sqliteFixture();
    add(1, { status, flowStatus: "completed" });
    const { base } = await createServer(repo);
    const history = await repo.findById(1);
    const exec = vi.spyOn(db, "exec");
    expect((await acknowledge(base, 1, {})).status).toBe(200);
    expect(exec).not.toHaveBeenCalled();
    expect(await repo.findById(1)).toEqual(history);
    const durable = await acknowledge(base, 1, { consumed: true });
    expect(durable.status).toBe(200);
    expect(await durable.json()).toEqual({ success: true });
    const consumed = await repo.findById(1);
    expect(consumed?.processed_at).toEqual(expect.any(Number));
    exec.mockClear();
    for (const body of [undefined, {}, { legacy: true }]) {
      const response = await acknowledge(base, 1, body);
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ success: true });
    }
    expect(exec).not.toHaveBeenCalled();
    expect(raw.prepare("SELECT * FROM approval_cards").get()).toEqual(consumed);
  });

  it.each(["pending", "expired", "other-mode", "missing"])("legacy ACK returns 409 for %s without writes or cache invalidation", async (kind) => {
    const { raw, db, repo, add } = sqliteFixture();
    add(1);
    if (kind !== "missing") add(2, {
      status: kind === "other-mode" ? "approved" : kind,
      deliveryMode: kind === "other-mode" ? "card-dingtalk" : "card-web",
    });
    const history = raw.prepare("SELECT * FROM approval_cards ORDER BY id").all();
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const exec = vi.spyOn(db, "exec");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    const response = await acknowledge(base, 2, {});
    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ success: false, error: "Conflict" });
    expect(exec).not.toHaveBeenCalled();
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
    expect(raw.prepare("SELECT * FROM approval_cards ORDER BY id").all()).toEqual(history);
  });

  it.each([
    null, [], [true], "legacy", 1, true, false,
    { consumed: false }, { consumed: null }, { consumed: 0 }, { consumed: 1 },
    { consumed: "true" }, { consumed: "false" }, { consumed: "" }, { consumed: [] }, { consumed: {} },
  ])("rejects invalid body %j before repository/database calls or cache mutation", async (body) => {
    const { raw, db, repo, add } = sqliteFixture();
    add(1);
    const history = raw.prepare("SELECT * FROM approval_cards").all();
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const mark = vi.spyOn(repo, "markProcessed");
    // A permissive JSON parser ensures the route, not only Express's default
    // strict parser, enforces the plain-object transport contract.
    const { base } = await createServer(repo, { strictJson: false });
    expect(await pollIds(base)).toEqual([1]);
    const exec = vi.spyOn(db, "exec");
    const query = vi.spyOn(db, "query");
    const response = await acknowledge(base, 1, body);
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ success: false, error: "Bad Request" });
    expect(mark).not.toHaveBeenCalled();
    expect(exec).not.toHaveBeenCalled();
    expect(query).not.toHaveBeenCalled();
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
    expect(raw.prepare("SELECT * FROM approval_cards").all()).toEqual(history);
  });

  it("rejects malformed JSON without reaching the repository or invalidating cache", async () => {
    const { db, repo, add } = sqliteFixture();
    add(1);
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const mark = vi.spyOn(repo, "markProcessed");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    const exec = vi.spyOn(db, "exec");
    const query = vi.spyOn(db, "query");
    const response = await fetch(`${base}/1/processed`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: '{"consumed":',
    });
    expect(response.status).toBe(400);
    expect(mark).not.toHaveBeenCalled();
    expect(exec).not.toHaveBeenCalled();
    expect(query).not.toHaveBeenCalled();
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
  });

  it("returns legacy read failures without writing or clearing cached polls", async () => {
    const { db, repo, add } = sqliteFixture();
    add(1);
    const find = vi.spyOn(repo, "findResolvedCardWeb");
    const { base } = await createServer(repo);
    expect(await pollIds(base)).toEqual([1]);
    const exec = vi.spyOn(db, "exec");
    vi.spyOn(db, "query").mockRejectedValue(new Error("legacy eligibility failed"));
    const response = await acknowledge(base, 1, {});
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ success: false, message: "Approval card operation failed" });
    expect(exec).not.toHaveBeenCalled();
    expect(await pollIds(base)).toEqual([1]);
    expect(find).toHaveBeenCalledTimes(1);
  });
});
