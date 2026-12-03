import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { exactRecoveryColumn } from './run-recovery-retry-admission.js';

export const RECOVERY_LAUNCH_EVENT = 'run_recovery_launch_registered';
const PREFIX = 'cortex-launch-origin:v1:';
export const RECOVERY_RETRY_GRANT_EVENT = 'run_recovery_retry_granted';
export const RECOVERY_RETRY_GRANT_PREFIX = 'cortex-retry-granted:v1:';

export function isReservedRecoveryRetryGrant(id: string, type: string): boolean {
  return type.toLowerCase() === RECOVERY_RETRY_GRANT_EVENT || id.toLowerCase().startsWith(RECOVERY_RETRY_GRANT_PREFIX);
}

type RunIncarnation = { id: number; flow_id: string; workflow_id: string };

export function isReservedRecoveryLaunchEvent(id: string, type: string): boolean {
  return type.toLowerCase() === RECOVERY_LAUNCH_EVENT || id.toLowerCase().startsWith(PREFIX);
}

function eventId(run: RunIncarnation): string {
  // A stale event must not authorize a different incarnation of the same flow ID.
  return PREFIX + createHash('sha256').update(JSON.stringify([String(run.id), run.flow_id, run.workflow_id])).digest('hex');
}

/** Called only in the transaction inserting a trusted engine's root run. */
export async function insertRunRecoveryLaunchEvidence(tx: IDatabase, run: RunIncarnation, digest: string): Promise<void> {
  const now = tx.dialect.now();
  const result = await tx.exec(`INSERT INTO flow_events
    (event_id, flow_id, workflow_id, event_type, time, data_json, gmt_create, gmt_modified)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)`, [eventId(run), run.flow_id, run.workflow_id,
    RECOVERY_LAUNCH_EVENT, Math.floor(Date.now() / 1000), JSON.stringify({ digest }), now, now]);
  if (result.affectedRows !== 1) throw new Error('Run recovery launch evidence was not journaled');
}

export async function readRunRecoveryLaunchEvidence(db: IDatabase, run: RunIncarnation): Promise<string | null> {
  const exact = (column: string) => exactRecoveryColumn(db, column);
  const rows = await db.query<{ data_json: unknown }>(`SELECT data_json FROM flow_events
    WHERE flow_id = ? AND ${exact('flow_id')} AND ${exact('workflow_id')}
      AND ${exact('event_id')} AND ${exact('event_type')} AND node_id IS NULL LIMIT 2`,
  [run.flow_id, run.flow_id, run.workflow_id, eventId(run), RECOVERY_LAUNCH_EVENT]);
  // Refuse duplicates, malformed data and pre-deploy/no-evidence runs.
  const data = rows.length === 1 ? rows[0].data_json : null;
  try {
    const body: unknown = typeof data === 'string' ? JSON.parse(data) : data;
    if (body && typeof body === 'object' && Object.keys(body).length === 1 && Object.hasOwn(body, 'digest')) {
      const { digest } = body as { digest: unknown };
      if (typeof digest === 'string' && /^[0-9a-f]{64}$/.test(digest)) return digest;
    }
  } catch { /* Never disclose malformed storage contents. */ }
  return null;
}
