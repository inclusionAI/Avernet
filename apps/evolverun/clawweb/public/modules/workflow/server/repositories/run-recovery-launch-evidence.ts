import { createHash, createHmac, timingSafeEqual, type KeyObject } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { RunRecoveryError } from '../services/run-recovery-provenance.js';
import { exactRecoveryColumn } from './run-recovery-retry-admission.js';

export const RECOVERY_LAUNCH_EVENT = 'run_recovery_launch_registered';
const PREFIX = 'cortex-launch-origin:v1:';

type RunIncarnation = { id: number; flow_id: string; workflow_id: string };

export function isReservedRecoveryLaunchEvent(id: string, type: string): boolean {
  return type.toLowerCase() === RECOVERY_LAUNCH_EVENT || id.toLowerCase().startsWith(PREFIX);
}

function eventId(run: RunIncarnation, key?: KeyObject): string {
  // A stale event must not authorize a different incarnation of the same flow ID.
  const identity = JSON.stringify([String(run.id), run.flow_id, run.workflow_id]);
  if (!key) return PREFIX + createHash('sha256').update(identity).digest('hex');
  // Keep the existing reserved/read-filtered namespace, but never read a v1 row
  // as authenticated evidence. The private locator also avoids predictable ID collisions.
  return `${PREFIX}auth:${createHmac('sha256', key).update('locator\0').update(identity).digest('hex')}`;
}

function evidenceMac(key: KeyObject, id: string, digest: string): Buffer {
  return createHmac('sha256', key).update('evidence\0').update(id).update('\0').update(digest).digest();
}

/** Called only in the transaction inserting a trusted engine's root run. */
export async function insertRunRecoveryLaunchEvidence(tx: IDatabase, run: RunIncarnation, digest: string, key?: KeyObject): Promise<void> {
  const id = eventId(run, key);
  const body = key ? { digest, mac: evidenceMac(key, id, digest).toString('hex') } : { digest };
  const now = tx.dialect.now();
  const result = await tx.exec(`INSERT INTO flow_events
    (event_id, flow_id, workflow_id, event_type, time, data_json, gmt_create, gmt_modified)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)`, [id, run.flow_id, run.workflow_id,
    RECOVERY_LAUNCH_EVENT, Math.floor(Date.now() / 1000), JSON.stringify(body), now, now]);
  if (result.affectedRows !== 1) throw new Error('Run recovery launch evidence was not journaled');
}

export async function readRunRecoveryLaunchEvidence(db: IDatabase, run: RunIncarnation, key?: KeyObject,
  { rejectInvalid = false } = {}): Promise<string | null> {
  const id = eventId(run, key);
  const exact = (column: string) => exactRecoveryColumn(db, column);
  // Looking only for today's keyed locator would turn a key rotation into a historical
  // "no journal" result. A fresh send must distinguish a missing row from a different
  // signed record, duplicate, or damaged scope. Digest-only legacy rows are not signed.
  const predicate = rejectInvalid
    ? `(${exact('event_id')} OR (${exact('event_type')} AND event_id LIKE ?))`
    : `${exact('workflow_id')} AND ${exact('event_id')} AND ${exact('event_type')} AND node_id IS NULL`;
  const filters = rejectInvalid ? [id, RECOVERY_LAUNCH_EVENT, `${PREFIX}auth:%`] : [run.workflow_id, id, RECOVERY_LAUNCH_EVENT];
  const rows = await db.query<{ workflow_id: string; event_id: string; event_type: string; node_id: unknown; data_json: unknown }>(
    `SELECT workflow_id, event_id, event_type, node_id, data_json FROM flow_events
     WHERE flow_id = ? AND ${exact('flow_id')} AND ${predicate} LIMIT 2`, [run.flow_id, run.flow_id, ...filters]);
  if (!rows.length) return null;
  const row = rows[0];
  const data = rows.length === 1 && row.workflow_id === run.workflow_id && row.event_id === id
    && row.event_type === RECOVERY_LAUNCH_EVENT && row.node_id === null ? row.data_json : null;
  try {
    const body: unknown = typeof data === 'string' ? JSON.parse(data) : data;
    if (body && typeof body === 'object' && Object.keys(body).length === (key ? 2 : 1) && Object.hasOwn(body, 'digest')) {
      const { digest, mac } = body as { digest: unknown; mac?: unknown };
      if (typeof digest === 'string' && /^[0-9a-f]{64}$/.test(digest) && (!key || (Object.hasOwn(body, 'mac') && typeof mac === 'string' && /^[0-9a-f]{64}$/.test(mac)
        && timingSafeEqual(evidenceMac(key, id, digest), Buffer.from(mac, 'hex'))))) return digest;
    }
  } catch { /* Never disclose malformed storage contents. */ }
  if (rejectInvalid) throw new RunRecoveryError('invalid_source');
  return null;
}
