import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { exactText } from "@avernet/clawweb-shared/server/db/exact-text";
import type { RunViewBot } from "@avernet/clawweb-shared/server/services/run-view-permissions";

// Match String.trim(), including Unicode whitespace. MySQL 5.7 REGEXP operates on
// bytes: match complete UTF-8 characters in HEX, not individual bytes in a class.
const WHITESPACE = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff";
const BLANK_OWNER_HEX = `^(${[...WHITESPACE].map(char => Buffer.from(char).toString("hex").toUpperCase()).join("|")})*$`;
// Leave room for workflow, time and node bindings even with SQLite's older 999-variable limit.
const MAX_GRANTS = 900;

/** Bound predicate for a flow_runs row aliased r. Only an owner can be a wildcard. */
export function runViewGrantsSql(db: IDatabase, bots: RunViewBot[]) {
  const exactOrigins = new Set<string>();
  const wildcardBots = new Set<string>();
  for (const { botId, ownerId } of bots) {
    if (!botId.trim() || botId === "*" || botId.includes(":") || !ownerId.trim() || ownerId.includes(":")) continue;
    if (ownerId === "*") wildcardBots.add(botId);
    else exactOrigins.add(`${botId}:${ownerId}`);
  }
  if (!exactOrigins.size && !wildcardBots.size) return null;
  if (exactOrigins.size + wildcardBots.size > MAX_GRANTS) throw new RangeError(`Run scope exceeds ${MAX_GRANTS} grants`);

  const exact = (expr: string) => exactText(db, expr);
  const origin = exact("r.origin_bot_id");
  const predicates: string[] = [];
  const params: string[] = [];
  const inList = (expr: string, values: Set<string>) => {
    params.push(...values);
    return `${expr} IN (${Array(values.size).fill(exact("?")).join(", ")})`;
  };
  if (exactOrigins.size) predicates.push(inList(origin, exactOrigins));
  if (wildcardBots.size) {
    // Split bytes, not collated text: even a colon after a NUL is a second separator.
    const colon = `INSTR(${origin}, ${exact("':'")})`;
    const bot = `SUBSTR(${origin}, 1, ${colon} - 1)`;
    const owner = `SUBSTR(${origin}, ${colon} + 1)`;
    const mysql = db.dialect.driver === "mysql2";
    const nonblank = mysql ? `HEX(${owner}) NOT REGEXP ?` : `TRIM(CAST(${owner} AS TEXT), ?) <> ''`;
    predicates.push(`(${colon} > 1 AND ${inList(bot, wildcardBots)} AND INSTR(${owner}, ${exact("':'")}) = 0
      AND ${owner} <> ${exact("'*'")} AND ${nonblank})`);
    params.push(mysql ? BLANK_OWNER_HEX : WHITESPACE);
  }
  return { predicate: `(${predicates.join(" OR ")})`, params };
}
