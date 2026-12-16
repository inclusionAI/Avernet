import type { IDatabase, TransactionOptions } from "@avernet/clawweb-shared/server/db";
export type QuotaRow = { enabled: number; config_json: string };
type Usage = { botUsed: number; poolUsed: number };
type Limits = { bot: number; total: number };
type Admission<T> =
  | { result: T }
  | {
      commit: () => Promise<T>;
      quota?: {
        limits: Limits;
        usage: () => Promise<Usage>;
        deny: (reason: "bot_full" | "pool_full") => T | Promise<T>;
      };
    };

export function capacityExceeded(usage: Usage, limits: Limits) {
  return usage.botUsed >= limits.bot ? "bot_full" : usage.poolUsed >= limits.total ? "pool_full" : undefined;
}

/** Serialize only admissions in the same business. Lock before the first consistent read.
 * SQLite holds the writer lock from BEGIN IMMEDIATE. Never retry the commit callback. */
export async function reserveTaskCapacity<T>(
  db: IDatabase,
  key: string,
  prepare: (tx: IDatabase, row?: QuotaRow) => Promise<Admission<T>>,
  options?: TransactionOptions,
): Promise<T> {
  let entered = false;
  const run = () =>
    db.transaction(async (tx) => {
      entered = true;
      const [row] = await tx.query<QuotaRow>(
        "SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?" + (tx.dbType === "sqlite" ? "" : " FOR UPDATE"),
        [key],
      );
      const plan = await prepare(tx, row);
      if ("result" in plan) return plan.result;
      if (plan.quota) {
        const reason = capacityExceeded(await plan.quota.usage(), plan.quota.limits);
        if (reason) return plan.quota.deny(reason);
      }
      return plan.commit();
    }, options);
  try {
    return await run();
  } catch (error) {
    if (entered || db.dbType !== "sqlite" || (error as { code?: string }).code !== "SQLITE_BUSY") throw error;
    await new Promise<void>((resolve) => setImmediate(resolve));
    return run();
  }
}
