import { describe, expect, it } from "vitest";
import type { ExecResult, IDatabase } from "@avernet/clawweb-shared/server/db";
import { mysqlDialect } from "@avernet/clawweb-shared/server/db/dialect";
import { EvolveRepository } from "../evolve-repository.js";

class RecordingDb implements IDatabase {
  readonly dbType = "mysql" as const;
  readonly dialect = mysqlDialect;
  calls: Array<{ sql: string; params: unknown[] }> = [];

  constructor(private readonly handler: (
    sql: string,
    params: unknown[],
  ) => Record<string, unknown>[]) {}

  async query<T = Record<string, unknown>>(sql: string, params: unknown[] = []): Promise<T[]> {
    this.calls.push({ sql, params });
    return this.handler(sql, params) as T[];
  }

  async exec(sql: string, params: unknown[] = []): Promise<ExecResult> {
    this.calls.push({ sql, params });
    return { affectedRows: 1 };
  }
  async transaction<T>(fn: (db: IDatabase) => Promise<T>): Promise<T> { return fn(this); }
  async close(): Promise<void> { return undefined; }
}

describe("EvolveRepository collaborative Bot access", () => {
  it("checks Skill application against the exact Bot and environment without a task-admin bypass", async () => {
    const db = new RecordingDb(() => [{ can_apply: "1" }]);
    expect(await new EvolveRepository(db).canApplySkillToBot("actor", "source", "bot", "pre")).toBe(true);
    expect(db.calls[0].params).toEqual(["actor", "actor", "bot", "pre", "pre", "source", "source"]);
    expect(db.calls[0].sql).toContain("c.bot_pk = b.id AND c.env = b.env");
    expect(db.calls[0].sql).toContain("c.role IN ('admin', 'member')");
  });

  it.each([{ rows: [] }, { rows: [{ can_apply: 0 }] }, { rows: [{ can_apply: 1 }, { can_apply: 1 }] }])(
    "rejects missing, unauthorized or ambiguous application targets: %j", async ({ rows }) => {
      expect(await new EvolveRepository(new RecordingDb(() => rows)).canApplySkillToBot("actor", "source", "bot", ""))
        .toBe(false);
    });

  it("binds team Skill task visibility and filters identically for the MySQL count and page", async () => {
    const db = new RecordingDb(sql => sql.includes("COUNT(*) AS total") ? [{ total: 0 }] : []);
    await new EvolveRepository(db).listTasksPage({ createdBy: "member", skillTeamSpaceIds: ["235", "235"],
      page: 2, pageSize: 10, statuses: ["waiting_acceptance"] });
    const [count, page] = db.calls;
    expect(count.params).toEqual(["member", "235", "member", "waiting_acceptance"]);
    expect(page.params).toEqual([...count.params, 10, 10]);
    expect(count.sql.slice(count.sql.indexOf("WHERE"))).toBe(page.sql.slice(page.sql.indexOf("WHERE"), page.sql.indexOf(" ORDER BY")));
    expect(count.sql).toContain("JSON_TYPE(JSON_EXTRACT(");
    expect(count.sql).toContain("= 'STRING'");
    expect(count.sql).toContain("JSON_UNQUOTE(JSON_EXTRACT(");
  });

  it("writes task log BIGINT timestamps as unix seconds on MySQL/ZDAS", async () => {
    const row = {
      id: 1, archive_id: "LOG-1", task_id: "EV-1", active_key: "EV-1", status: "dispatching",
      requested_by: "owner-1", transport: null, bot_run_id: null, bot_session_id: null,
      platform_response_json: null, artifact_ref: null, artifact_size: null, artifact_sha256: null,
      artifact_content_type: null, metadata_json: null, error_code: null, error_message: null,
      started_at: null, completed_at: null, gmt_create: 1, gmt_modified: 1,
    };
    const db = new RecordingDb((sql) => sql.includes("FROM ce_task_log_archives") ? [row] : []);

    await new EvolveRepository(db).createTaskLogArchive({
      archiveId: "LOG-1", taskId: "EV-1", requestedBy: "owner-1",
    });

    const insert = db.calls.find((call) => call.sql.includes("INSERT INTO ce_task_log_archives"));
    expect(insert?.params.slice(-2).every((value) => typeof value === "number")).toBe(true);
  });

  it("merges owned and collaborated Bots and marks their access type", async () => {
    const db = new RecordingDb((sql) => {
      if (sql.includes("FROM ac_bot_collaborator")) return [{
        bot_id: "service-bot", bot_name: "协作服务 Bot", env: "prod",
        active_engine: "openclaw", bot_type: "service", owner_id: "owner-2",
      }];
      if (sql.includes("FROM ac_bots")) return [{
        id: 1, bot_id: "owned-bot", bot_name: "我的 Bot", env: "prod",
        active_engine: "openclaw", bot_type: "draft",
      }];
      return [];
    });

    const bots = await new EvolveRepository(db).listAccessibleEvolveBots("collaborator-1");

    expect(bots).toEqual([
      expect.objectContaining({ botId: "owned-bot", ownerId: "collaborator-1", accessType: "owner" }),
      expect.objectContaining({ botId: "service-bot", ownerId: "owner-2", accessType: "collaborator" }),
    ]);
  });

  it("keeps pre and prod runtime instances for the same owned Bot", async () => {
    const db = new RecordingDb((sql) => {
      if (sql.includes("FROM ac_bot_collaborator")) return [];
      if (sql.includes("FROM ac_bots")) return [
        { id: 1, bot_id: "same-bot", bot_name: "预发", env: "pre", active_engine: "openclaw", bot_type: "draft" },
        { id: 2, bot_id: "same-bot", bot_name: "生产", env: "prod", active_engine: "openclaw", bot_type: "draft" },
      ];
      return [];
    });

    const bots = await new EvolveRepository(db).listAccessibleEvolveBots("owner-1");

    expect(bots.map((bot) => `${bot.ownerId}/${bot.botId}/${bot.env}`)).toEqual([
      "owner-1/same-bot/pre",
      "owner-1/same-bot/prod",
    ]);
  });

  it("resolves a collaborated Bot using its real owner for the runtime lookup", async () => {
    const db = new RecordingDb((sql, params) => {
      if (sql.includes("SELECT b.active_engine") && params[1] === "collaborator-1") return [];
      if (sql.includes("SELECT c.owner_id")) return [{ owner_id: "owner-2" }];
      if (sql.includes("SELECT b.active_engine") && params[1] === "owner-2") return [{
        entity_id: "owner-2", entity_type: "staff", active_engine: "openclaw", bot_type: "service", bot_status: "active", binding_id: 7,
        device_provider: "BAAS", device_id: "device-1", binding_status: "active", env: "prod",
      }];
      if (sql.includes("COUNT(*) AS published_count")) return [{ published_count: 1 }];
      return [];
    });

    const resolved = await new EvolveRepository(db)
      .resolveAccessibleEvolveBotRuntime("collaborator-1", "service-bot");

    expect(resolved).toEqual(expect.objectContaining({
      ownerId: "owner-2", accessType: "collaborator",
      runtime: expect.objectContaining({ entityId: "owner-2", entityType: "staff", botType: "service", hasServiceBot: true }),
    }));
    expect(db.calls.some((call) => call.params[1] === "owner-2")).toBe(true);
  });

  it("exposes the actual owner on the generic runtime used by all Evolve tasks", async () => {
    const db = new RecordingDb((sql, params) => {
      if (sql.includes("SELECT b.active_engine") && params[1] === "collaborator-1") return [];
      if (sql.includes("SELECT c.owner_id")) return [{ owner_id: "owner-2" }];
      if (sql.includes("SELECT b.active_engine") && params[1] === "owner-2") return [{
        entity_id: "owner-2", entity_type: "staff", active_engine: "openclaw", bot_type: "service", bot_status: "active", binding_id: 7,
        device_provider: "BAAS", device_id: "device-1", binding_status: "active", env: "prod",
      }];
      if (sql.includes("COUNT(*) AS published_count")) return [{ published_count: 1 }];
      return [];
    });

    const runtime = await new EvolveRepository(db)
      .resolveEvolveBotRuntime("collaborator-1", "service-bot");

    expect(runtime).toEqual(expect.objectContaining({
      ownerId: "owner-2", accessType: "collaborator", entityId: "owner-2", entityType: "staff", botType: "service",
    }));
  });
});


describe("task list target filter SQL", () => {
  it("keeps a direct status index predicate and limits recovery JSON compatibility to terminal filters", async () => {
    const db = new RecordingDb(sql => sql.includes("COUNT(*)") ? [{ total: 0 }] : []);
    const repo = new EvolveRepository(db);
    await repo.listTasksPage({ page: 1, pageSize: 20, statuses: ["completed", "succeeded"] });
    expect(db.calls[0].sql).toContain("status IN (?,?,?)");
    expect(db.calls[0].sql).toContain("status <> 'settling' OR (task_type IN ('session_recovery', 'runtime_repair')");
    expect(db.calls[0].params).toEqual(["completed", "succeeded", "settling", "completed"]);
    db.calls.length = 0;
    await repo.listTasksPage({ page: 1, pageSize: 20, statuses: ["running"] });
    expect(db.calls[0].sql).toContain("status IN (?)");
    expect(db.calls[0].sql).not.toContain("JSON_EXTRACT");
  });

  it("uses guarded MySQL JSON extraction in the shared COUNT and SELECT predicate", async () => {
    const db = new RecordingDb((sql) => sql.includes("COUNT(*)") ? [{ total: 0 }] : []);
    await new EvolveRepository(db).listTasksPage({ createdBy: "creator", ownerUserId: "owner",
      page: 2, pageSize: 20, taskTypes: ["diagnose", "full"], targetType: "bot", statuses: ["running"], query: "keyword" });
    expect(db.calls).toHaveLength(2);
    const [count, rows] = db.calls;
    expect(count.sql.split("WHERE ")[1]).toBe(rows.sql.split("WHERE ")[1].split(" ORDER BY")[0]);
    expect(count.sql).toContain("CASE WHEN JSON_VALID(config_json) THEN config_json ELSE '{}' END");
    expect(count.sql).toContain("JSON_UNQUOTE");
    expect(count.sql).toContain("JSON_TYPE");
    expect(count.params).toEqual(["creator", "owner", "diagnose", "full", "running", ...Array(5).fill("%keyword%")]);
    expect(rows.params).toEqual([...count.params, 20, 20]);
  });
  it("returns an empty type intersection without accidentally dropping the filter", async () => {
    const db = new RecordingDb(() => []);
    expect(await new EvolveRepository(db).listTasksPage({ createdBy: "creator", page: 1, pageSize: 20, taskTypes: [] }))
      .toEqual({ rows: [], total: 0 });
    expect(db.calls).toHaveLength(0);
  });
});
