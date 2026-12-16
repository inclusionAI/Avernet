import Database from "better-sqlite3";
import { beforeEach, describe, expect, it } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { runViewScopeCanRead, type RunViewBot } from "@avernet/clawweb-shared/server/services/run-view-permissions";
import { knowledgeRunViewScopeCanRead, readableRunFlowIds, runViewGrantSql } from "../run-view-scope-guard.js";

let db: SqliteDatabase;

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
});

/** The ClawEvolve knowledge guards must agree on exactly one readable row set:
 * the SQL grant fragment (runViewGrantSql and the flow_id IN fragment built on
 * it), its JS twin (knowledgeRunViewScopeCanRead) and readableRunFlowIds all
 * keep the run list's parity — unattributed NULL/empty-origin rows stay
 * readable when any Bot is allowed — while malformed "botId:" rows with an
 * empty owner are rejected by both sides, and the stricter fail-closed shared
 * predicate (used by the raw execution-record ACL) still excludes
 * unattributed rows. */
async function seed(rows: Array<[string, string | null]>) {
  for (const [flowId, origin] of rows) {
    await db.exec(
      "INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id) VALUES (?, 'wf', 'completed', 1, ?)",
      [flowId, origin],
    );
  }
}

const ROWS: Array<[string, string | null]> = [
  ["exact-own", "bot-1:owner-a"],
  ["exact-own-second-owner", "bot-1:owner-z"],
  ["exact-other-bot", "bot-2:owner-a"],
  ["wildcard-owner", "bot-1:anyone"],
  ["empty-owner-malformed", "bot-1:"],
  ["unattributed-null", null],
  ["unattributed-empty", ""],
];

describe("run view scope guard keeps SQL and JS predicates identical", () => {
  it.each([
    { label: "exact grant", bots: [{ botId: "bot-1", ownerId: "owner-a" }] },
    { label: "wildcard owner grant", bots: [{ botId: "bot-1", ownerId: "*" }] },
    { label: "multi grant", bots: [{ botId: "bot-1", ownerId: "owner-a" }, { botId: "bot-2", ownerId: "owner-b" }] },
  ] as Array<{ label: string; bots: RunViewBot[] }>)("$label", async ({ bots }) => {
    await seed(ROWS);
    const scope = { bots };
    const jsSelected = ROWS.filter(([, origin]) => knowledgeRunViewScopeCanRead(scope, origin)).map(([flowId]) => flowId).sort();
    const grants = runViewGrantSql(bots);
    const sqlRows = await db.query<{ flow_id: string }>(
      `SELECT flow_id FROM flow_runs WHERE ${grants.sql} ORDER BY flow_id`,
      grants.args,
    );
    expect(sqlRows.map(row => row.flow_id)).toEqual(jsSelected);
    const readable = await readableRunFlowIds(db, "wf", scope);
    expect([...readable].sort()).toEqual(jsSelected);
  });

  it("keeps unattributed runs readable while any Bot is allowed, unlike the raw-record predicate", () => {
    const scope = { bots: [{ botId: "bot-1", ownerId: "owner-a" }] };
    expect(knowledgeRunViewScopeCanRead(scope, null)).toBe(true);
    expect(knowledgeRunViewScopeCanRead(scope, "")).toBe(true);
    // The stricter fail-closed shared predicate guards raw execution records.
    expect(runViewScopeCanRead(scope, null)).toBe(false);
    expect(runViewScopeCanRead(scope, "bot-1:owner-a")).toBe(true);
  });

  it("keeps the all-or-nothing shape of an empty scope", async () => {
    await seed(ROWS);
    const grants = runViewGrantSql([]);
    const sqlRows = await db.query<{ flow_id: string }>(
      `SELECT flow_id FROM flow_runs WHERE ${grants.sql} ORDER BY flow_id`,
      grants.args,
    );
    expect(sqlRows).toEqual([]);
    expect(knowledgeRunViewScopeCanRead({ bots: [] }, null)).toBe(false);
    expect(knowledgeRunViewScopeCanRead({ bots: [] }, "bot-1:owner-a")).toBe(false);
  });
});
