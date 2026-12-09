import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  config: {
    mode: "mysql" as "mysql" | "zdas" | "sqlite", sqlitePath: ":memory:",
    mysql: { host: "localhost", port: 3306, user: "test", password: "", database: "test", poolSize: 1, poolMin: 0 },
  },
  query: vi.fn(async (_sql: string, _params?: unknown[]): Promise<unknown[]> => { throw new Error("Unexpected query"); }),
  connection: vi.fn(async () => ({ release: vi.fn(), query: vi.fn(async (_sql: string) => {}) })),
  close: vi.fn(async () => {}),
  repair: vi.fn(async () => {}),
}));
vi.mock("mysql2/promise", () => ({ default: {
  createPool: () => ({ query: state.query, getConnection: state.connection, end: state.close }),
} }));
vi.mock("../db/config.js", async original => ({
  ...await original<typeof import("../db/config.js")>(),
  resolveDbConfig: () => state.config,
}));
vi.mock("../schema.js", async () => ({
  migrations: [
    { version: 1, description: "ordinary", sql: ["CREATE TABLE ordinary_probe (id INT)"] },
    { version: 2, description: "repair", selfHealing: true, migrate: state.repair, sql: [] },
    ...(await import("../schema-retry-audit.js")).retryAuditMigrations,
    ...(await import("../schema-retry-audit-producers.js")).retryAuditProducerMigrations,
    ...(await import("../schema-audited-retry-node.js")).auditedRetryNodeMigrations,
  ],
  sqliteTriggers: [],
}));
// Strategy tests register only the ordinary and repair probes and the real v162–v164.
// Unrelated additive schema registrations are mocked to keep the SQL fixture strict.
vi.mock("../schema-workflow-snapshot.js", () => ({ workflowSnapshotMigrations: [] }));
vi.mock("../schema-workflow-notifications.js", () => ({ workflowNotificationMigrations: [] }));
vi.mock("../schema-ordinary-run-request.js", async original => ({
  ...await original<typeof import("../schema-ordinary-run-request.js")>(),
  ordinaryRunRequestMigrations: [],
}));

vi.mock("../schema-distributed-lock.js", () => ({ distributedLockMigrations: [] }));
vi.mock("../schema-aistudio-train.js", () => ({ aistudioTrainMigrations: [] }));
vi.mock("../schema-approval-consumption.js", () => ({ approvalConsumptionMigrations: [] }));
vi.mock("../schema-approval-input-snapshot.js", () => ({ approvalInputSnapshotMigrations: [] }));
vi.mock("../schema-run-recovery-batch.js", async original => ({
  ...await original<typeof import("../schema-run-recovery-batch.js")>(),
  runRecoveryBatchMigrations: [],
}));

import { closeDatabase, initDatabase } from "../db.js";
import { retryAuditMysqlDdl } from "../schema-retry-audit.js";
import { retryAuditMysqlFixture } from "./retry-audit-mysql-fixture.js";
const ledgerInsert = "INSERT INTO schema_version (version, description) VALUES (?, ?)";

function schemaQuery(sql: string): unknown[] {
  if (sql.includes('information_schema.COLUMNS') && sql.includes("TABLE_NAME = 'flow_runs'")) return [[
    'parent_flow_id', 'root_flow_id',
  ].map(column_name => ({ column_name, data_type: 'varchar', max_length: 255,
    is_nullable: 'YES', column_default: null, extra: '', generation_expression: null })), []];
  if (sql === "SELECT MAX(version) as v FROM schema_version") return [[{ v: 0 }], []];
  if (/^CREATE TABLE IF NOT EXISTS schema_version\b/.test(sql) || sql === "CREATE TABLE ordinary_probe (id INT)"
    || sql === ledgerInsert) return [{ affectedRows: 1 }, []];
  throw new Error(`Unexpected SQL: ${sql}`);
}

beforeEach(() => {
  vi.clearAllMocks();
  state.config.mode = "mysql";
  state.connection.mockResolvedValue({ release: vi.fn(), query: vi.fn(async (_sql: string) => {}) });
  state.query.mockReset();
  state.query.mockImplementation(async sql => schemaQuery(sql));
});
afterEach(async () => { await closeDatabase(); });

describe("database initialization strategy", () => {
  it("keeps ordinary migrations, repairs and ledger writes as the default", async () => {
    const { db } = await initDatabase();
    expect(db.dbType).toBe("mysql");
    const sql = state.query.mock.calls.map(([sql]) => sql);
    expect(sql).toContain("CREATE TABLE ordinary_probe (id INT)");
    expect(sql).toContain("SELECT MAX(version) as v FROM schema_version");
    expect(state.query.mock.calls.filter(([query]) => query === ledgerInsert).map(([, params]) => params)).toEqual([
      [1, "ordinary"], [2, "repair"],
    ]);
    expect(sql.some(query => /clawweb_pack_operations/i.test(query))).toBe(false);
    expect(state.repair).toHaveBeenCalledOnce();
  });

  it.each([
    ["mysql", "missing"], ["mysql", "incompatible"], ["mysql", "manual"],
    ["zdas", "missing"], ["zdas", "incompatible"], ["zdas", "manual"],
  ] as const)("starts %s with %s v162 schema without any v162–v164 SQL or ledger access", async (dbType, provisioned) => {
    state.config.mode = dbType;
    const fixture = retryAuditMysqlFixture();
    if (provisioned !== "missing") retryAuditMysqlDdl.forEach(ddl => fixture.execute(ddl));
    if (provisioned === "incompatible") fixture.indexes.find(row => row.column_name === 'event_id')!.sub_part = 8;
    const auditLedgerAccess = (sql: string, params?: unknown[]) => sql.includes('schema_version')
      && ([162, 163, 164].includes(Number(params?.[0])) || /WHERE version/i.test(sql));
    state.query.mockImplementation(async (sql, params) => {
      if (auditLedgerAccess(sql, params)) throw new Error('v162–v164 ledger access denied');
      const rows = fixture.read(sql, params);
      return rows ? [rows, []] : schemaQuery(sql);
    });
    const { db } = await initDatabase(); // Same default call as mode === undefined in the internal bootstrap.
    expect(db.dbType).toBe(dbType);
    expect(state.query.mock.calls.filter(([sql, params]) => fixture.read(sql, params) !== undefined)).toEqual([]);
    expect(state.query.mock.calls.filter(([sql]) => /^(?:ALTER|CREATE (?:UNIQUE )?INDEX)/i.test(sql))).toEqual([]);
    expect(state.query.mock.calls.filter(([sql, params]) => auditLedgerAccess(sql, params))).toEqual([]);
    const auditTables = /retry_audit_producer|audited_retry_(execution_owners|node_executions)/;
    expect(state.query.mock.calls.some(([sql, params]) => auditTables.test(sql)
      || params?.some(param => typeof param === 'string' && auditTables.test(param)))).toBe(false);
    expect(state.repair).toHaveBeenCalledOnce();
  });

  it("keeps retired v149 untouched while still running self-healing repairs", async () => {
    state.query.mockImplementation(async sql => sql === "SELECT MAX(version) as v FROM schema_version"
      ? [[{ v: 149 }], []] : schemaQuery(sql));
    expect((await initDatabase()).db.dbType).toBe("mysql");
    expect(state.query.mock.calls.filter(([sql]) => sql === ledgerInsert).map(([, params]) => params)).toEqual([
      [2, "repair"],
    ]);
    expect(state.query.mock.calls.some(([sql]) => /clawweb_pack_operations/i.test(sql))).toBe(false);
    expect(state.repair).toHaveBeenCalledOnce();
  });

  it("only connects and validates externally provisioned lineage, without any migration SQL or repair", async () => {
    const first = await initDatabase(undefined, { schema: "external" });
    expect(first.db.dbType).toBe("mysql");
    expect(await initDatabase(undefined, { schema: "external" })).toBe(first);
    expect(state.connection).toHaveBeenCalledOnce();
    expect(state.query).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("TABLE_NAME = 'flow_runs'"), undefined);
    expect(state.repair).not.toHaveBeenCalled();
  });

  it("closes an incompatible external schema without DDL/ledger writes and permits retry after provisioning", async () => {
    state.query.mockResolvedValueOnce([[], []]);
    await expect(initDatabase(undefined, { schema: "external" })).rejects.toThrow("flow_runs.parent_flow_id is not compatibly provisioned");
    expect(state.close).toHaveBeenCalledOnce();
    expect(state.query).toHaveBeenCalledOnce();
    expect(state.repair).not.toHaveBeenCalled();
    expect((await initDatabase(undefined, { schema: "external" })).db.dbType).toBe("mysql");
  });

  it("propagates external lineage metadata failures unchanged", async () => {
    const failure = new Error("metadata storage unavailable");
    state.query.mockRejectedValueOnce(failure);
    await expect(initDatabase(undefined, { schema: "external" })).rejects.toBe(failure);
    expect(state.close).toHaveBeenCalledOnce();
    expect(state.repair).not.toHaveBeenCalled();
  });

  it("keeps the default NoOp fallback on connection failure", async () => {
    state.connection.mockRejectedValueOnce(new Error("database unavailable"));
    expect((await initDatabase()).db.dbType).toBe("noop");
  });

  it("propagates external connection failure and permits a subsequent retry", async () => {
    state.connection.mockRejectedValueOnce(new Error("database unavailable"));
    await expect(initDatabase(undefined, { schema: "external" })).rejects.toThrow("database unavailable");
    expect((await initDatabase(undefined, { schema: "external" })).db.dbType).toBe("mysql");
  });

  it("keeps default migration failures on the existing NoOp path", async () => {
    state.query.mockRejectedValueOnce(new Error("migration failure"));
    expect((await initDatabase()).db.dbType).toBe("noop");
  });

  it.each(["migrate", "external"] as const)("does not silently reuse a cached %s strategy for the other mode", async schema => {
    await initDatabase(undefined, { schema });
    const other = schema === "migrate" ? "external" : "migrate";
    await expect(initDatabase(undefined, { schema: other })).rejects.toThrow("different schema strategy");
    await closeDatabase();
    expect((await initDatabase(undefined, { schema: other })).db.dbType).toBe("mysql");
  });

  it("rejects an unknown strategy before connecting", async () => {
    await expect(initDatabase(undefined, { schema: "invalid" as "external" })).rejects.toThrow("Unsupported");
    expect(state.connection).not.toHaveBeenCalled();
  });
});
