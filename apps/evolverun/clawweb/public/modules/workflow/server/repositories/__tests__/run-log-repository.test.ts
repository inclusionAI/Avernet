import { Buffer } from "node:buffer";
import Database from "better-sqlite3";
import { describe, expect, it, vi } from "vitest";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { sqliteDialect } from "@avernet/clawweb-shared/server/db/dialect";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db/sqlite-database";
import {
  RunLogRepository,
  type RunLogInsert,
} from "../run-log-repository.js";

const limit = 65_535;
const marker = "\n...[truncated]";
const budget = limit - Buffer.byteLength(marker, "utf8");

function entry(message: string, seq: number): RunLogInsert {
  return {
    flow_id: "flow-'中",
    node_id: seq % 2 === 0 ? null : "node-🙂",
    level: "info",
    source: seq % 2 === 0 ? null : "console",
    message,
    timestamp: 1_700_000_000 + seq,
    seq,
  };
}

function createMockDatabase(affectedRows: number) {
  const exec = vi.fn<IDatabase["exec"]>().mockResolvedValue({ affectedRows });
  const db: IDatabase = {
    dbType: "sqlite",
    dialect: sqliteDialect,
    query: async <T>() => [] as T[],
    exec,
    transaction: async (fn) => fn(db),
    close: async () => {},
  };
  return { db, exec };
}

describe("RunLogRepository message guard", () => {
  it("does not write an empty frozen batch", async () => {
    const { db, exec } = createMockDatabase(0);
    const entries: RunLogInsert[] = [];
    Object.freeze(entries);
    expect(await new RunLogRepository(db).insertBatch(entries)).toBe(0);
    expect(exec).not.toHaveBeenCalled();
  });

  it("bounds every SQL message parameter without changing frozen inputs or other fields", async () => {
    const short = "short 'quoted' 中文🙂\n\u0000";
    const entries = [
      entry(short, 1),
      entry("a".repeat(limit + 1), 2),
      entry("中".repeat(limit), 3),
      entry("🙂".repeat(limit), 4),
      entry("a".repeat(limit), 5),
      entry("", 6),
      entry("a".repeat(budget - 1) + "🙂" + "z".repeat(32), 7),
    ];
    const originals = entries.map((value) => ({ ...value }));
    for (const value of entries) Object.freeze(value);
    Object.freeze(entries);
    const expectedMessages = [
      short,
      "a".repeat(budget) + marker,
      "中".repeat(Math.floor(budget / 3)) + marker,
      "🙂".repeat(Math.floor(budget / 4)) + marker,
      "a".repeat(limit),
      "",
      "a".repeat(budget - 1) + marker,
    ];
    const { db, exec } = createMockDatabase(entries.length);
    expect(await new RunLogRepository(db).insertBatch(entries)).toBe(entries.length);
    expect(exec).toHaveBeenCalledTimes(1);
    const [sql, params] = exec.mock.calls[0];
    expect(sql).toBe(
      "INSERT INTO run_logs (flow_id, node_id, level, source, message, timestamp, seq) VALUES " +
      entries.map(() => "(?, ?, ?, ?, ?, ?, ?)").join(", "),
    );
    expect(params).toEqual(originals.flatMap((value, index) => [
      value.flow_id,
      value.node_id,
      value.level,
      value.source,
      expectedMessages[index],
      value.timestamp,
      value.seq,
    ]));
    for (let index = 0; index < entries.length; index += 1) {
      expect(Buffer.byteLength(params![index * 7 + 4] as string, "utf8")).toBeLessThanOrEqual(limit);
    }
    expect(entries).toEqual(originals);
  });

  it("roundtrips bounded messages through real SQLite with a byte constraint", async () => {
    const raw = new Database(":memory:");
    const db: IDatabase = new SqliteDatabase(raw);
    try {
      raw.exec(`
        CREATE TABLE run_logs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          flow_id TEXT NOT NULL,
          node_id TEXT,
          level TEXT NOT NULL,
          source TEXT,
          message TEXT NOT NULL CHECK (length(CAST(message AS BLOB)) <= 65535),
          timestamp INTEGER NOT NULL,
          seq INTEGER NOT NULL,
          gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
          gmt_modified INTEGER
        )
      `);
      const entries = [
        entry("a".repeat(limit + 1), 3),
        entry("中".repeat(limit), 1),
        entry("🙂".repeat(limit), 2),
        entry("short 'quoted' 中文🙂\n\u0000", 4),
        entry("a".repeat(limit), 5),
        entry("", 6),
        entry("a".repeat(budget - 1) + "🙂" + "z".repeat(32), 7),
      ];
      const originals = entries.map((value) => ({ ...value }));
      for (const value of entries) Object.freeze(value);
      Object.freeze(entries);
      const repository = new RunLogRepository(db);
      expect(await repository.insertBatch(entries)).toBe(entries.length);
      const rows = await repository.findByFlowId(entries[0].flow_id);
      expect(rows.map((row) => row.seq)).toEqual([1, 2, 3, 4, 5, 6, 7]);
      const expectedMessages = [
        "中".repeat(Math.floor(budget / 3)) + marker,
        "🙂".repeat(Math.floor(budget / 4)) + marker,
        "a".repeat(budget) + marker,
        entries[3].message,
        entries[4].message,
        "",
        "a".repeat(budget - 1) + marker,
      ];
      for (const [index, row] of rows.entries()) {
        const original = originals.find((value) => value.seq === row.seq)!;
        expect(row).toMatchObject({ ...original, message: expectedMessages[index] });
        expect(Buffer.byteLength(row.message, "utf8")).toBeLessThanOrEqual(limit);
        expect(Buffer.from(row.message, "utf8").toString("utf8")).toBe(row.message);
        expect(row.message).not.toContain("\uFFFD");
      }
      expect(await db.query<{ seq: number; bytes: number }>(
        "SELECT seq, length(CAST(message AS BLOB)) AS bytes FROM run_logs ORDER BY seq",
      )).toEqual(expectedMessages.map((message, index) => ({
        seq: index + 1,
        bytes: Buffer.byteLength(message, "utf8"),
      })));
      expect(entries).toEqual(originals);
    } finally {
      await db.close();
    }
  });
});

describe("RunLogRepository ordinary cleanup", () => {
  const flowId = "target";
  async function withLogs(test: (db: IDatabase) => Promise<void>) {
    const raw = new Database(":memory:");
    const db = new SqliteDatabase(raw);
    try {
      raw.exec(`CREATE TABLE run_logs (flow_id TEXT NOT NULL, message TEXT NOT NULL);
        INSERT INTO run_logs VALUES ('target', 'plain 1'), ('target', 'plain 2'), ('other', 'plain 3');`);
      await test(db);
    } finally { await db.close(); }
  }

  it("deletes legacy ordinary rows in a database that has not added retry_id", async () => {
    await withLogs(async db => {
      expect(await new RunLogRepository(db).deleteByFlowId(flowId)).toBe(2);
      expect(await db.query("SELECT * FROM run_logs")).toEqual([{ flow_id: "other", message: "plain 3" }]);
    });
  });

  it("preserves structured audit rows including malformed non-NULL retry markers", async () => {
    await withLogs(async db => {
      await db.exec(`ALTER TABLE run_logs ADD COLUMN retry_id CHAR(36) DEFAULT NULL;
        INSERT INTO run_logs VALUES ('target', 'retry', 'retry-id'), ('target', 'invalid audit', '');`);
      expect(await new RunLogRepository(db).deleteByFlowId(flowId)).toBe(2);
      expect(await db.query("SELECT message FROM run_logs ORDER BY rowid")).toEqual([
        { message: "plain 3" }, { message: "retry" }, { message: "invalid audit" },
      ]);
    });
  });

  it("does not delete audit rows if the missing column is added just before fallback", async () => {
    await withLogs(async db => {
      const original = db.exec.bind(db);
      vi.spyOn(db, "exec").mockImplementation(async (sql, params) => {
        try { return await original(sql, params); }
        catch (error) {
          await original(`ALTER TABLE run_logs ADD COLUMN retry_id CHAR(36) DEFAULT NULL;
            INSERT INTO run_logs VALUES ('target', 'retry', 'retry-id');`);
          throw error;
        }
      });
      expect(await new RunLogRepository(db).deleteByFlowId(flowId)).toBe(0);
      expect(await db.query("SELECT message FROM run_logs WHERE flow_id = ? ORDER BY rowid", [flowId])).toEqual([
        { message: "plain 1" }, { message: "plain 2" }, { message: "retry" },
      ]);
    });
  });

  it.each([
    Object.assign(new Error("database is locked"), { code: "SQLITE_BUSY" }),
    Object.assign(new Error("no such column: trigger_flag"), { code: "SQLITE_ERROR" }),
    Object.assign(new Error("Unknown column 'other' in 'where clause'"), { code: "ER_BAD_FIELD_ERROR", errno: 1054 }),
    Object.assign(new Error("DELETE command denied"), { code: "ER_TABLEACCESS_DENIED_ERROR", errno: 1142 }),
  ])("propagates unrelated database errors without retrying an unfiltered delete", async error => {
    const { db, exec } = createMockDatabase(0);
    exec.mockRejectedValueOnce(error);
    await expect(new RunLogRepository(db).deleteByFlowId(flowId)).rejects.toBe(error);
    expect(exec).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("AND retry_id IS NULL"), [flowId]);
  });

  it.each(["mysql", "zdas"] as const)("only falls back for a confirmed missing retry_id on %s", async dbType => {
    const { db, exec } = createMockDatabase(2);
    exec.mockRejectedValueOnce(Object.assign(new Error("Unknown column 'retry_id' in 'where clause'"), { errno: 1054 }));
    expect(await new RunLogRepository({ ...db, dbType }).deleteByFlowId(flowId)).toBe(2);
    expect(exec).toHaveBeenNthCalledWith(2, expect.stringMatching(/NOT EXISTS \(SELECT 1 FROM information_schema\.COLUMNS/), [flowId]);
  });
});
