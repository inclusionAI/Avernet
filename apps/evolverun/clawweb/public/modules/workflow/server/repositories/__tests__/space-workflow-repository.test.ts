// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import Database from "better-sqlite3";
import { SqliteDatabase, type IDatabase } from "@avernet/clawweb-shared/server/db";
import { SpaceWorkflowRepository } from "../space-workflow-repository.js";

const close: Array<() => void> = [];
afterEach(() => { for (const fn of close.splice(0)) fn(); });

function fixture(nocase = false, uppercase = false) {
  const raw = new Database(":memory:");
  close.push(() => raw.close());
  const collation = nocase ? " COLLATE NOCASE" : "";
  // Deliberately no spec_json, flow_runs, deployment, enterprise, or payload tables.
  raw.exec(`CREATE TABLE workflow_specs (
    workflow_id TEXT${collation} PRIMARY KEY, title TEXT, pack_id TEXT, owner_id TEXT, gmt_modified
  ); CREATE TABLE bot_workflow_permissions (
    workflow_id TEXT${collation}, bot_id TEXT${collation}, bot_owner_id TEXT${collation},
    can_view INTEGER, can_edit INTEGER, can_execute INTEGER, env TEXT
  )`);
  const db = new SqliteDatabase(raw);
  const query = db.query.bind(db);
  const queries = vi.spyOn(db, "query");
  if (uppercase) queries.mockImplementation(async (sql, params) => {
    const rows = await query<Record<string, unknown>>(sql, params);
    return rows.map(row => Object.fromEntries(Object.entries(row).map(([key, value]) => [key.toUpperCase(), value])));
  });
  const spec = (id: string, title: string | null = id, modified: unknown = 1, pack: string | null = null, owner: string | null = null) => {
    raw.prepare("INSERT INTO workflow_specs VALUES (?,?,?,?,?)").run(id, title, pack, owner, modified);
  };
  const grant = (id: string, bot: string | null, owner = "Owner", view = 1, edit = 0, execute = 0, env = "dev") => {
    raw.prepare("INSERT INTO bot_workflow_permissions VALUES (?,?,?,?,?,?,?)").run(id, bot, owner, view, edit, execute, env);
  };
  return { raw, db, queries, spec, grant, repo: new SpaceWorkflowRepository(db),
    readOnly: () => raw.pragma("query_only = ON") };
}
const candidate = { ownerId: "Owner", botId: "Bot" };
const ids = (rows: Array<{ workflowId: string }>) => rows.map(row => row.workflowId).sort();

describe("space workflow repository real SQLite", () => {
  it("unions exact-Bot read/edit grants across environments and excludes all non-space discovery paths", async () => {
    const f = fixture();
    for (const id of ["view", "edit", "cross-env", "execute-only", "zero", "other-owner", "other-bot", "owner-only", "empty", "global", "wildcard", "saved-no-runs", "deleted"]) f.spec(id);
    f.grant("view", "Bot"); f.grant("view", "Bot");
    f.grant("edit", "Bot", "Owner", 0, 1);
    f.grant("cross-env", "Bot", "Owner", 0, 0, 0, "prod");
    f.grant("cross-env", "Bot", "Owner", 1, 0, 0, "legacy");
    f.grant("execute-only", "Bot", "Owner", 0, 0, 1);
    f.grant("zero", "Bot", "Owner", 0, 0);
    f.grant("other-owner", "Bot", "Other"); f.grant("other-bot", "Other");
    f.grant("owner-only", null); f.grant("empty", ""); f.grant("global", "*", "*");
    f.grant("wildcard", "Bot", "*"); f.grant("saved-no-runs", "Bot");
    f.grant("missing", "Bot"); f.grant("deleted", "Bot");
    f.raw.prepare("DELETE FROM workflow_specs WHERE workflow_id = ?").run("deleted");
    f.readOnly();
    expect(ids(await f.repo.listForBots([candidate, { ...candidate }])))
      .toEqual(["cross-env", "edit", "saved-no-runs", "view", "wildcard"]);
    expect(f.queries).toHaveBeenCalledTimes(1);
    const sql = f.queries.mock.calls[0][0];
    expect(sql).toMatch(/JOIN\s+bot_workflow_permissions/i);
    expect(sql).not.toMatch(/spec_json|flow_runs|deploy|ac_space|ac_bot|SELECT\s+\*/i);
  });

  it("keeps same-Bot different owners and literal quoted/metacharacter identities separate without splitting", async () => {
    const f = fixture();
    const exact = { ownerId: "Owner:'_%:A", botId: "Bot:'_%:B" };
    for (const id of ["literal", "injection", "normalized", "other-owner", "owner-a", "owner-b", "any-owner"]) f.spec(id);
    f.grant("literal", exact.botId, exact.ownerId);
    f.grant("injection", "x' OR 1=1 --", exact.ownerId);
    f.grant("normalized", exact.botId.toLowerCase(), exact.ownerId);
    f.grant("other-owner", exact.botId, "Other");
    f.grant("owner-a", "same", "a"); f.grant("owner-b", "same", "b");
    f.grant("any-owner", "same", "*");
    f.readOnly();
    expect(ids(await f.repo.listForBots([exact]))).toEqual(["literal"]);
    expect(f.queries.mock.calls[0][0]).not.toContain(exact.botId);
    expect(f.queries.mock.calls[0][1]).toEqual(expect.arrayContaining([exact.ownerId, exact.botId]));
    expect(ids(await f.repo.listForBots([{ ownerId: "a", botId: "same" }]))).toEqual(["any-owner", "owner-a"]);
    expect(ids(await f.repo.listForBots([{ ownerId: "b", botId: "same" }]))).toEqual(["any-owner", "owner-b"]);
  });

  it("postfilters case aliases for Bot, owner, and workflow even when SQL equality uses NOCASE", async () => {
    const f = fixture(true);
    for (const id of ["exact", "bot-alias", "owner-alias", "CaseWorkflow", "valid-wildcard"]) f.spec(id);
    f.grant("exact", "Bot"); f.grant("bot-alias", "bot"); f.grant("owner-alias", "Bot", "owner");
    f.grant("caseworkflow", "Bot"); f.grant("valid-wildcard", "Bot", "*");
    f.readOnly();
    expect(ids(await f.repo.listForBots([candidate]))).toEqual(["exact", "valid-wildcard"]);
  });

  it("supports uppercase ZDAS summary and grant labels while preserving exact mixed-case values under NOCASE", async () => {
    const f = fixture(true, true);
    const exact = { ownerId: "MiXeD:Owner", botId: "MiXeD:Bot" };
    f.spec("MiXeD:Concrete", "MiXeD Title", "2026-12-07 00:00:00", "MiXeD:Pack", "MiXeD:MetadataOwner");
    f.spec("MiXeD:Wildcard", null, null);
    for (const id of ["OwnerAlias", "BotAlias", "WorkflowAlias", "WildcardBotAlias"]) f.spec(id);
    f.grant("MiXeD:Concrete", exact.botId, exact.ownerId);
    f.grant("MiXeD:Wildcard", exact.botId, "*", 0, 1);
    f.grant("OwnerAlias", exact.botId, exact.ownerId.toLowerCase());
    f.grant("BotAlias", exact.botId.toLowerCase(), exact.ownerId);
    f.grant("workflowalias", exact.botId, exact.ownerId);
    f.grant("WildcardBotAlias", exact.botId.toLowerCase(), "*");
    f.readOnly();
    expect(await f.repo.listForBots([exact])).toEqual([
      { workflowId: "MiXeD:Concrete", title: "MiXeD Title", packId: "MiXeD:Pack", updatedAt: 1796601600000, ownerId: "MiXeD:MetadataOwner" },
      { workflowId: "MiXeD:Wildcard", title: "MiXeD:Wildcard", packId: null, updatedAt: 0, ownerId: null },
    ]);
    expect(f.queries).toHaveBeenCalledTimes(1);
    const returned = await f.queries.mock.results[0].value;
    expect(Object.keys(returned[0])).toEqual(["WORKFLOW_ID", "TITLE", "PACK_ID", "OWNER_ID", "GMT_MODIFIED",
      "GRANT_WORKFLOW_ID", "GRANT_BOT_ID", "GRANT_OWNER_ID", "GRANT_CAN_VIEW", "GRANT_CAN_EDIT"]);
  });

  it("prefers own lowercase labels including null/zero, never conflicting uppercase labels", async () => {
    const f = fixture();
    const row = { workflow_id: "Exact", title: null, pack_id: null, owner_id: null, gmt_modified: null,
      grant_workflow_id: "Exact", grant_bot_id: "Bot", grant_owner_id: "Owner", grant_can_view: 0, grant_can_edit: 1,
      WORKFLOW_ID: "Alias", TITLE: "Wrong", PACK_ID: "Wrong", OWNER_ID: "Wrong", GMT_MODIFIED: 1796601600000,
      GRANT_WORKFLOW_ID: "Alias", GRANT_BOT_ID: "Wrong", GRANT_OWNER_ID: "Wrong", GRANT_CAN_VIEW: 1, GRANT_CAN_EDIT: 0 };
    f.queries.mockResolvedValueOnce([row]);
    expect(await f.repo.listForBots([candidate])).toEqual([
      { workflowId: "Exact", title: "Exact", packId: null, updatedAt: 0, ownerId: null },
    ]);
    f.queries.mockResolvedValueOnce([{ ...row, grant_can_edit: 0 }]);
    expect(await f.repo.listForBots([candidate])).toEqual([]);
    f.queries.mockResolvedValueOnce([{ ...row, grant_bot_id: "bot", GRANT_BOT_ID: "Bot" }]);
    expect(await f.repo.listForBots([candidate])).toEqual([]);
  });

  it("falls back to uppercase labels instead of inherited lowercase labels", async () => {
    const f = fixture();
    const row = Object.assign(Object.create({ workflow_id: "wrong", grant_bot_id: "wrong", title: "wrong" }), {
      WORKFLOW_ID: "Exact", TITLE: "Title", PACK_ID: null, OWNER_ID: null, GMT_MODIFIED: 1,
      GRANT_WORKFLOW_ID: "Exact", GRANT_BOT_ID: "Bot", GRANT_OWNER_ID: "Owner", GRANT_CAN_VIEW: 1, GRANT_CAN_EDIT: 0,
    });
    f.queries.mockResolvedValueOnce([row]);
    expect(await f.repo.listForBots([candidate])).toEqual([
      { workflowId: "Exact", title: "Title", packId: null, updatedAt: 1000, ownerId: null },
    ]);
  });

  it("uses chunks of 100 for more than 200 Bots and deduplicates workflows across chunks", async () => {
    const f = fixture();
    const candidates = Array.from({ length: 205 }, (_, i) => ({ ownerId: `Owner:${i}`, botId: `Bot:${i}` }));
    f.spec("shared");
    for (let i = 0; i < candidates.length; i++) {
      const bot = candidates[i];
      f.spec(`wf-${i}`); f.grant(`wf-${i}`, bot.botId, bot.ownerId); f.grant("shared", bot.botId, bot.ownerId);
    }
    f.readOnly();
    const rows = await f.repo.listForBots([...candidates, candidates[0]]);
    expect(rows).toHaveLength(206);
    expect(new Set(ids(rows)).size).toBe(206);
    expect(f.queries).toHaveBeenCalledTimes(3);
    const lengths = f.queries.mock.calls.map(([, params]) => params!.length);
    expect(lengths).toEqual([200, 200, 10]);
    expect(rows.some(row => row.workflowId === "wf-204")).toBe(true);
  });

  it("returns nullable summary metadata and normalizes epoch seconds/milliseconds and database date strings", async () => {
    const f = fixture();
    f.spec("seconds", "Invoice", 1796601600, "pack", "metadata-owner");
    f.spec("millis", "", 1796601600000); f.spec("sql-date", null, "2026-12-07 00:00:00");
    f.spec("iso-date", "ISO", "2026-12-07T01:00:00+01:00"); f.spec("invalid", null, "not-a-date");
    f.spec("missing-time", null, null); f.spec("numeric-string", null, "1796601600");
    for (const id of ["seconds", "millis", "sql-date", "iso-date", "invalid", "missing-time", "numeric-string"]) f.grant(id, "Bot");
    f.readOnly();
    const rows = new Map((await f.repo.listForBots([candidate])).map(row => [row.workflowId, row]));
    expect(rows.get("seconds")).toEqual({ workflowId: "seconds", title: "Invoice", packId: "pack", ownerId: "metadata-owner", updatedAt: 1796601600000 });
    for (const id of ["millis", "sql-date", "numeric-string"]) expect(rows.get(id)).toEqual({ workflowId: id, title: id, packId: null, ownerId: null, updatedAt: 1796601600000 });
    expect(rows.get("iso-date")!.updatedAt).toBe(1796601600000);
    expect(rows.get("invalid")!.updatedAt).toBe(0);
    expect(rows.get("missing-time")!.updatedAt).toBe(0);
  });

  it("handles driver Date values and invalid Date/non-finite timestamps without NaN metadata", async () => {
    const f = fixture();
    const base = { workflow_id: "date", title: null, pack_id: null, owner_id: null,
      grant_workflow_id: "date", grant_bot_id: "Bot", grant_owner_id: "Owner", grant_can_view: 1, grant_can_edit: 0 };
    for (const [value, expected] of [[new Date("2026-12-07T00:00:00Z"), 1796601600000], [new Date("invalid"), 0], [NaN, 0], [Infinity, 0]] as const) {
      f.queries.mockResolvedValueOnce([{ ...base, gmt_modified: value }]);
      expect((await f.repo.listForBots([candidate]))[0].updatedAt).toBe(expected);
    }
  });

  it("has no unrestricted fallback for empty candidates or invalid global Bot identities", async () => {
    const f = fixture(); f.spec("private"); f.grant("private", "*", "*"); f.readOnly();
    expect(await f.repo.listForBots([])).toEqual([]);
    expect(await f.repo.listForBots([{ ownerId: "Owner", botId: "*" }, { ownerId: "Owner", botId: "" }])).toEqual([]);
    expect(f.queries).not.toHaveBeenCalled();
  });

  it("returns a genuinely empty result for an empty grant table even when workflow metadata names the Bot owner", async () => {
    const f = fixture();
    f.spec("owned-but-ungranted", "Owned", 1, null, candidate.ownerId);
    f.readOnly();
    expect(await f.repo.listForBots([candidate])).toEqual([]);
    expect(f.queries).toHaveBeenCalledTimes(1);
  });

  it("does not collide compound identities or normalize exact workflow case variants", async () => {
    const f = fixture();
    const candidates = [{ ownerId: "a:b", botId: "c" }, { ownerId: "a", botId: "b:c" }];
    f.spec("Workflow"); f.spec("workflow"); f.spec("not-ours");
    f.grant("Workflow", "c", "a:b"); f.grant("workflow", "b:c", "a"); f.grant("not-ours", "c", "a");
    f.readOnly();
    expect(ids(await f.repo.listForBots(candidates))).toEqual(["Workflow", "workflow"]);
  });

  it("rejects a noop database even with empty candidates and propagates actual SQL failures", async () => {
    const f = fixture();
    const noop = Object.create(f.db) as IDatabase;
    Object.defineProperty(noop, "dbType", { value: "noop" });
    await expect(new SpaceWorkflowRepository(noop).listForBots([])).rejects.toThrow();
    const failure = new Error("database offline");
    f.queries.mockRejectedValueOnce(failure);
    await expect(f.repo.listForBots([candidate])).rejects.toBe(failure);
    f.raw.exec("DROP TABLE bot_workflow_permissions"); f.readOnly();
    await expect(f.repo.listForBots([candidate])).rejects.toThrow(/bot_workflow_permissions/);
  });
});
