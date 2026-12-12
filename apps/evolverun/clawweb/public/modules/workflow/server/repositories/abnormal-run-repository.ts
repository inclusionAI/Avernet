import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { productionRunSql } from "@avernet/clawweb-shared/server/services/run-purpose";
import { FLOW_THRESHOLD_DEFAULT_SECONDS, isFlowThresholdSeconds } from "../../shared/abnormal-runs.js";
import type { AbnormalRunPage, AbnormalRunQuery, AbnormalRunReader } from "../contracts/abnormal-runs.js";

// Match the whitespace accepted by String.trim() at the scope boundary.
const WHITESPACE = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff";

// TaskGuard's NodeExecutionTracker persists these completions; cancellation is also
// exposed by the node projection. A result-save block is not a completion.
const FINISHED_NODE_STATUSES = ["succeeded", "failed", "rejected", "skipped", "cancelled"];
const NON_RUNNING_NODE_STATUSES = ["pending", "waiting", "blocked", ...FINISHED_NODE_STATUSES];

type DbNumber = number | string;
type RunRow = {
  flow_id: string;
  workflow_version: DbNumber | null;
  engine: string | null;
};
type SlowNodeRow = RunRow & {
  row_kind?: "node-long-running";
  match_count: DbNumber;
  node_id: string;
  node_title: string | null;
  attempt: DbNumber;
  node_started_at: DbNumber;
};
type IdleFlowRow = RunRow & {
  row_kind: "flow-no-running-node";
  sort_started_at: DbNumber;
  has_node_history: DbNumber;
  node_id: string | null;
  node_title: string | null;
  attempt: DbNumber | null;
  completed_at: DbNumber | null;
};

export class AbnormalRunRepository implements AbnormalRunReader {
  constructor(private readonly db: IDatabase) {}

  async list({
    workflowId, scope, observedAt, thresholdSeconds, limit, cursor, query, kind,
    flowThresholdSeconds = FLOW_THRESHOLD_DEFAULT_SECONDS,
  }: AbnormalRunQuery & {
    thresholdSeconds: number;
  }): Promise<AbnormalRunPage> {
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 50) {
      throw new RangeError("limit must be an integer between 1 and 50");
    }
    if (!Number.isSafeInteger(observedAt) || observedAt < 1 || !Number.isSafeInteger(thresholdSeconds) || thresholdSeconds < 0) {
      throw new RangeError("Invalid abnormal run observation time or threshold");
    }

    const includeNodes = kind !== "flow-no-running-node";
    const includeFlows = kind === "all" || kind === "flow-no-running-node";
    if (includeFlows && !isFlowThresholdSeconds(flowThresholdSeconds)) {
      throw new RangeError("Invalid abnormal flow threshold");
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

    const cursorArgs = cursor ? [cursor.sortStartedAt, cursor.sortStartedAt, cursor.runId] : [];
    const afterCursor = (started: string, id: string) => cursor
      ? `AND (${started} > ? OR (${started} = ? AND ${exact(id)} > ${exact("?")}))` : "";
    const integer = (column: string) => mysql ? "" : `AND typeof(${column}) = 'integer'`;
    const joinsFlow = (node: string, run: string) =>
      `${node}.flow_id = ${run}.flow_id AND ${exact(`${node}.flow_id`)} = ${exact(`${run}.flow_id`)}`;
    const activeRuns = `
      ${grantsCte}active_runs AS (
        SELECT r.flow_id, r.workflow_version, r.engine, r.started_at AS run_started_at
        FROM flow_runs r
        WHERE r.workflow_id = ? AND ${exact("r.workflow_id")} = ${exact("?")}
          AND r.status = 'running' AND ${exact("r.status")} = ${exact("'running'")} AND r.completed_at IS NULL
          AND r.started_at > 0 AND r.started_at <= ?
          ${integer("r.started_at")}
          AND ${productionRunSql("r.flow_id")}
          ${scopeFilter}
      )`;

    let nodeCtes = "";
    let nodeSelect = "";
    if (includeNodes) {
      // Search over every qualifying node without changing the count or representative.
      const searchColumn = query ? `, MAX(CASE WHEN ${search("flow_id")} OR ${search("node_id")} OR ${search("node_title")}
          THEN 1 ELSE 0 END) OVER (PARTITION BY ${exact("flow_id")}) AS search_hit` : "";
      if (query) args.push(query, query, query);
      args.push(observedAt - thresholdSeconds);

      // retry_epoch does not identify a node row's generation. Rank by persisted
      // attempt before filtering status/times, and never infer a winner from ties.
      nodeCtes = `, candidate_attempts AS (
        SELECT r.flow_id, r.workflow_version, r.engine, r.run_started_at,
               n.node_id, n.node_title, n.attempt, n.status, n.started_at AS node_started_at, n.completed_at,
               MAX(n.attempt) OVER (PARTITION BY ${exact("r.flow_id")}, ${exact("n.node_id")}) AS latest_attempt,
               COUNT(*) OVER (PARTITION BY ${exact("r.flow_id")}, ${exact("n.node_id")}, n.attempt) AS attempt_rows
        FROM active_runs r
        JOIN node_executions n ON ${joinsFlow("n", "r")}
      ), matched_nodes AS (
        SELECT flow_id, workflow_version, engine, node_id, node_title, attempt, node_started_at,
               COUNT(*) OVER (PARTITION BY ${exact("flow_id")}) AS match_count,
               ROW_NUMBER() OVER (PARTITION BY ${exact("flow_id")} ORDER BY node_started_at, ${exact("node_id")}) AS node_rank
               ${searchColumn}
        FROM candidate_attempts
        WHERE attempt = latest_attempt AND attempt_rows = 1
          AND ${exact("status")} = ${exact("'running'")} AND completed_at IS NULL
          AND node_started_at >= run_started_at AND node_started_at <= ?
          ${integer("node_started_at")}
      )`;
      nodeSelect = `SELECT flow_id, workflow_version, engine, match_count, node_id, node_title, attempt, node_started_at
        ${includeFlows ? ", 'node-long-running' AS row_kind, node_started_at AS sort_started_at, NULL AS has_node_history, NULL AS completed_at" : ""}
        FROM matched_nodes
        WHERE node_rank = 1 ${query ? "AND search_hit = 1" : ""} ${afterCursor("node_started_at", "flow_id")}`;
    }

    let flowCtes = "";
    let flowSelect = "";
    if (includeFlows) {
      const statusList = (statuses: string[]) => statuses.map(status => exact(`'${status}'`)).join(", ");
      const byRuntimeNode = `PARTITION BY ${exact("r.flow_id")}, ${exact("n.node_id")}`;
      // TaskGuard's DONE path can persist a zero-attempt skip for an unexecuted node.
      const validAttempt = (attempt: string, status: string) => `(
        ${attempt} IS NOT NULL ${integer(attempt)}
        AND (${attempt} BETWEEN 1 AND ${Number.MAX_SAFE_INTEGER}
          OR (${attempt} = 0 AND ${status} IS NOT NULL AND ${exact(status)} = ${exact("'skipped'")}))
      )`;
      args.push(observedAt - flowThresholdSeconds, ...cursorArgs, observedAt, observedAt);

      // A malformed attempt cannot be ordered reliably. A tied latest attempt, active
      // status (including postActionsRunning), or unrecognized status cannot prove
      // idleness. Do not use timestamps to dismiss active status on the latest attempt.
      // TaskGuard can reuse a lower attempt on manual retry. Discard a lower
      // row that might be active only if valid starts prove it is strictly older.
      // Equal or unusable clocks cannot resolve the conflict with attempt order.
      // Rank completions only for admitted idle flows, including prior attempts and
      // rows older than a legacy-reset flow start. They are history, not the age clock.
      flowCtes = `, idle_candidates AS (
        SELECT flow_id, workflow_version, engine, run_started_at
        FROM active_runs
        WHERE run_started_at <= ? ${afterCursor("run_started_at", "flow_id")}
      ), idle_attempts AS (
        SELECT r.flow_id, n.attempt, n.status, n.started_at,
               MAX(n.attempt) OVER (${byRuntimeNode}) AS latest_attempt,
               COUNT(*) OVER (${byRuntimeNode}, n.attempt) AS attempt_rows,
               FIRST_VALUE(n.started_at) OVER (${byRuntimeNode} ORDER BY n.attempt DESC) AS latest_started_at
        FROM idle_candidates r
        JOIN node_executions n ON ${joinsFlow("n", "r")}
      ), idle_attempt_summary AS (
        SELECT ${exact("flow_id")} AS flow_key,
               MAX(CASE WHEN NOT ${validAttempt("attempt", "status")}
                          OR (attempt = latest_attempt AND attempt_rows <> 1)
                          OR ((status IS NULL OR ${exact("status")} NOT IN (${statusList(NON_RUNNING_NODE_STATUSES)}))
                              AND (attempt = latest_attempt OR NOT (
                                started_at IS NOT NULL AND latest_started_at IS NOT NULL
                                AND started_at > 0 AND started_at < latest_started_at AND latest_started_at <= ?
                                ${integer("started_at")} ${integer("latest_started_at")})))
                    THEN 1 ELSE 0 END) AS blocks_idle
        FROM idle_attempts
        GROUP BY ${exact("flow_id")}
      ), idle_runs AS (
        SELECT r.*, CASE WHEN a.flow_key IS NULL THEN 0 ELSE 1 END AS has_node_history
        FROM idle_candidates r
        LEFT JOIN idle_attempt_summary a ON a.flow_key = ${exact("r.flow_id")}
        WHERE a.blocks_idle IS NULL OR a.blocks_idle = 0
      ), finished_nodes AS (
        SELECT r.flow_id, n.node_id, n.node_title, n.attempt, n.completed_at,
               ROW_NUMBER() OVER (PARTITION BY ${exact("r.flow_id")}
                 ORDER BY n.completed_at DESC, ${exact("n.node_id")} ASC, n.attempt DESC, n.id DESC) AS finished_rank
        FROM idle_runs r
        JOIN node_executions n ON ${joinsFlow("n", "r")}
        WHERE ${exact("n.status")} IN (${statusList(FINISHED_NODE_STATUSES)}) AND ${validAttempt("n.attempt", "n.status")}
          AND n.started_at > 0 AND n.completed_at >= n.started_at AND n.completed_at <= ?
          ${integer("n.started_at")} ${integer("n.completed_at")}
      )`;
      flowSelect = `SELECT r.flow_id, r.workflow_version, r.engine, NULL AS match_count,
          n.node_id, n.node_title, n.attempt, NULL AS node_started_at, 'flow-no-running-node' AS row_kind,
          r.run_started_at AS sort_started_at, r.has_node_history, n.completed_at
        FROM idle_runs r
        LEFT JOIN finished_nodes n ON ${joinsFlow("n", "r")} AND n.finished_rank = 1
        ${query ? `WHERE ${search("r.flow_id")} OR ${search("n.node_id")} OR ${search("n.node_title")}` : ""}`;
    }

    if (includeNodes) args.push(...cursorArgs);
    if (includeFlows && query) args.push(query, query, query);
    args.push(limit + 1);
    const sortColumn = includeFlows ? "sort_started_at" : "node_started_at";
    // Wrap a mixed UNION so ordering by a byte cast is legal on both dialects.
    const select = kind === "all" ? `SELECT * FROM (${nodeSelect} UNION ALL ${flowSelect}) AS mixed_runs`
      : includeNodes ? nodeSelect : flowSelect;
    const sortId = kind === "flow-no-running-node" ? "r.flow_id" : "flow_id";
    const rows = await this.db.query<SlowNodeRow | IdleFlowRow>(`
      WITH ${activeRuns}${nodeCtes}${flowCtes}
      ${select}
      ORDER BY ${sortColumn} ASC, ${exact(sortId)} ASC
      LIMIT ?`, args);

    const items = rows.slice(0, limit).map<AbnormalRunPage["items"][number]>(row => {
      const identity = {
        runId: row.flow_id,
        workflowVersion: row.workflow_version === null ? null : Number(row.workflow_version),
        engine: row.engine,
      };
      if (row.row_kind === "flow-no-running-node") {
        const startedAt = Number(row.sort_started_at);
        return {
          ...identity,
          kind: row.row_kind,
          flow: {
            startedAt,
            elapsedSeconds: observedAt - startedAt,
            runningNodeCount: 0,
            hasNodeHistory: Number(row.has_node_history) === 1,
            lastFinishedNode: row.completed_at === null || row.node_id === null || row.attempt === null ? null : {
              id: row.node_id,
              title: row.node_title,
              attempt: Number(row.attempt),
              completedAt: Number(row.completed_at),
            },
          },
        };
      }
      const startedAt = Number(row.node_started_at);
      return {
        ...identity,
        ...(kind ? { kind: "node-long-running" as const } : {}),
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
    return {
      items,
      nextCursor: last && rows.length > limit ? {
        sortStartedAt: last.kind === "flow-no-running-node" ? last.flow.startedAt : last.node.startedAt,
        runId: last.runId,
      } : null,
    };
  }
}
