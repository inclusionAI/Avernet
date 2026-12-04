import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { productionRunSql } from "@avernet/clawweb-shared/server/services/run-purpose";
import type { AbnormalRunPage, AbnormalRunQuery, AbnormalRunReader } from "../contracts/abnormal-runs.js";

// Match the whitespace accepted by String.trim() at the scope boundary.
const WHITESPACE = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff";

type AbnormalRunRow = {
  flow_id: string;
  workflow_version: number | string | null;
  engine: string | null;
  match_count: number | string;
  node_id: string;
  node_title: string | null;
  attempt: number | string;
  node_started_at: number | string;
};

export class AbnormalRunRepository implements AbnormalRunReader {
  constructor(private readonly db: IDatabase) {}

  async list({ workflowId, scope, observedAt, thresholdSeconds, limit, cursor, query }: AbnormalRunQuery & {
    thresholdSeconds: number;
  }): Promise<AbnormalRunPage> {
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 50) {
      throw new RangeError("limit must be an integer between 1 and 50");
    }
    if (!Number.isSafeInteger(observedAt) || observedAt < 1 || !Number.isSafeInteger(thresholdSeconds) || thresholdSeconds < 0) {
      throw new RangeError("Invalid abnormal run observation time or threshold");
    }

    const mysql = this.db.dialect.driver === "mysql2";
    // Compare identifiers byte-for-byte, even under a case-insensitive or padded collation.
    const exact = (expr: string) => `CAST(${expr} AS ${mysql ? "BINARY" : "BLOB"})`;
    const search = (expr: string) => `INSTR(${exact(expr)}, ${exact("?")}) > 0`;
    const args: unknown[] = [];
    let grantsCte = "";
    let scopeFilter = "";
    const scopeArgs: unknown[] = [];
    if (scope !== "all") {
      const grants = scope.bots
        .filter(({ botId, ownerId }) => botId.trim() && ownerId.trim() && !botId.includes(":") && !ownerId.includes(":"))
        .map(({ botId, ownerId }) => ({
          origin: `${botId}:${ownerId === "*" ? "" : ownerId}`,
          wildcard: ownerId === "*" ? 1 : 0,
        }));
      if (grants.length === 0) return { items: [], nextCursor: null };

      // Use a relation rather than an OR chain: one binding even for large scopes.
      grantsCte = mysql
        ? `grants AS (
             SELECT origin, wildcard FROM JSON_TABLE(?, '$[*]' COLUMNS (
               origin TEXT CHARACTER SET utf8mb4 PATH '$.origin', wildcard INT PATH '$.wildcard'
             )) AS grant_rows
           ),`
        : `grants AS (
             SELECT json_extract(value, '$.origin') AS origin, json_extract(value, '$.wildcard') AS wildcard
             FROM json_each(?)
           ),`;
      args.push(JSON.stringify(grants));
      const origin = exact("r.origin_bot_id");
      const grantedOrigin = exact("g.origin");
      const ownerBytes = `SUBSTR(${origin}, LENGTH(${grantedOrigin}) + 1)`;
      const nonblank = mysql
        ? `REGEXP_LIKE(SUBSTR(r.origin_bot_id, CHAR_LENGTH(g.origin) + 1), ?)`
        : `TRIM(CAST(${ownerBytes} AS TEXT), ?) <> ''`;
      scopeFilter = `AND EXISTS (
        SELECT 1 FROM grants g
        WHERE (g.wildcard = 0 AND ${origin} = ${grantedOrigin})
           OR (g.wildcard = 1 AND INSTR(${origin}, ${grantedOrigin}) = 1
               AND INSTR(${ownerBytes}, ${exact("':'")}) = 0 AND ${nonblank})
      )`;
      scopeArgs.push(mysql ? `[^${WHITESPACE}]` : WHITESPACE);
    }
    args.push(workflowId, workflowId, observedAt, ...scopeArgs);

    // Search over every qualifying node without changing the match count or representative.
    const searchColumn = query ? `, MAX(CASE WHEN ${search("flow_id")} OR ${search("node_id")} OR ${search("node_title")}
        THEN 1 ELSE 0 END) OVER (PARTITION BY ${exact("flow_id")}) AS search_hit` : "";
    if (query) args.push(query, query, query);
    args.push(observedAt - thresholdSeconds);

    const afterCursor = cursor
      ? `AND (node_started_at > ? OR (node_started_at = ? AND ${exact("flow_id")} > ${exact("?")}))` : "";
    if (cursor) args.push(cursor.nodeStartedAt, cursor.nodeStartedAt, cursor.runId);
    args.push(limit + 1);

    // A Run's retry_epoch does not identify a node row's generation. Rank the persisted
    // attempts by number, without filtering old/incomplete rows first, and suppress ties
    // at the newest attempt rather than inferring a winner from timestamps or row IDs.
    const rows = await this.db.query<AbnormalRunRow>(`
      WITH ${grantsCte} active_runs AS (
        SELECT r.flow_id, r.workflow_version, r.engine, r.started_at AS run_started_at
        FROM flow_runs r
        WHERE r.workflow_id = ? AND ${exact("r.workflow_id")} = ${exact("?")}
          AND r.status = 'running' AND ${exact("r.status")} = ${exact("'running'")} AND r.completed_at IS NULL
          AND r.started_at > 0 AND r.started_at <= ?
          ${mysql ? "" : "AND typeof(r.started_at) = 'integer'"}
          AND ${productionRunSql("r.flow_id")}
          ${scopeFilter}
      ), candidate_attempts AS (
        SELECT r.flow_id, r.workflow_version, r.engine, r.run_started_at,
               n.node_id, n.node_title, n.attempt, n.status, n.started_at AS node_started_at, n.completed_at,
               MAX(n.attempt) OVER (PARTITION BY ${exact("r.flow_id")}, ${exact("n.node_id")}) AS latest_attempt,
               COUNT(*) OVER (PARTITION BY ${exact("r.flow_id")}, ${exact("n.node_id")}, n.attempt) AS attempt_rows
        FROM active_runs r
        JOIN node_executions n ON n.flow_id = r.flow_id AND ${exact("n.flow_id")} = ${exact("r.flow_id")}
      ), matched_nodes AS (
        SELECT flow_id, workflow_version, engine, node_id, node_title, attempt, node_started_at,
               COUNT(*) OVER (PARTITION BY ${exact("flow_id")}) AS match_count,
               ROW_NUMBER() OVER (PARTITION BY ${exact("flow_id")} ORDER BY node_started_at, ${exact("node_id")}) AS node_rank
               ${searchColumn}
        FROM candidate_attempts
        WHERE attempt = latest_attempt AND attempt_rows = 1
          AND ${exact("status")} = ${exact("'running'")} AND completed_at IS NULL
          AND node_started_at >= run_started_at AND node_started_at <= ?
          ${mysql ? "" : "AND typeof(node_started_at) = 'integer'"}
      )
      SELECT flow_id, workflow_version, engine, match_count, node_id, node_title, attempt, node_started_at
      FROM matched_nodes
      WHERE node_rank = 1 ${query ? "AND search_hit = 1" : ""} ${afterCursor}
      ORDER BY node_started_at ASC, ${exact("flow_id")} ASC
      LIMIT ?`, args);

    const items = rows.slice(0, limit).map(row => {
      const startedAt = Number(row.node_started_at);
      return {
        runId: row.flow_id,
        workflowVersion: row.workflow_version === null ? null : Number(row.workflow_version),
        engine: row.engine,
        matchCount: Number(row.match_count),
        node: {
          id: row.node_id,
          title: row.node_title,
          attempt: Number(row.attempt),
          startedAt,
          elapsedSeconds: observedAt - startedAt,
        },
      };
    });
    const last = items.at(-1);
    return { items, nextCursor: last && rows.length > limit ? { nodeStartedAt: last.node.startedAt, runId: last.runId } : null };
  }
}
