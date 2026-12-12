import { createPublicKey, verify } from 'node:crypto';
import { Router, type Request } from 'express';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasAuditedRetryNodeSchema } from '@avernet/clawweb-shared/server/schema-audited-retry-node';
import { isAuditedRetryFlowId, type AuditedRetryDagProfile } from '../../contracts/audited-retry.js';
import { SqlAuditedRetryLedger } from '../../repositories/audited-retry-ledger.js';
import { SqlRetryAuditIngestion } from '../../repositories/retry-audit-ingestion.js';
import { SqlAuditedRetryNodeExecution } from '../../repositories/audited-retry-node-execution.js';
import { SqlAuditedRetryCloseout } from '../../repositories/audited-retry-closeout.js';

/** Operator-owned, explicit assignments to one owner installation. Never derive
 * this ACL from request fields or from a bot label in a mutable run snapshot. */
export interface AuditedRetryCanary {
  writerFencesReady: true;
  engineId: string;
  publicKeyB64: string;
  flowIds: readonly string[];
  /** Optional trusted composition. No DAG capability without an independent pinned resolver. */
  dagProfile?: AuditedRetryDagProfile;
}

function fromBase64(value: string): Buffer {
  const bytes = Buffer.from(value, 'base64');
  if (!value || bytes.toString('base64') !== value) throw new Error('Invalid audited retry key or proof');
  return bytes;
}

function publicKey(value: string) {
  const key = createPublicKey({ key: fromBase64(value), format: 'der', type: 'spki' });
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Not an Ed25519 key');
  return key;
}

export function createAuditedRetryAuthorizer(config: AuditedRetryCanary, ordinaryPublicKeyB64: string, now = Date.now) {
  const { writerFencesReady, engineId, publicKeyB64, flowIds } = config;
  if (writerFencesReady !== true || !/^[A-Za-z0-9_.:/-]{1,190}$/.test(engineId)
    || !Array.isArray(flowIds) || !flowIds.length || flowIds.some(id => !isAuditedRetryFlowId(id))) {
    throw new Error('Invalid audited retry canary scope');
  }
  const key = publicKey(publicKeyB64);
  if (ordinaryPublicKeyB64 && key.equals(publicKey(ordinaryPublicKeyB64))) throw new Error('Audited retry requires an independent key');
  const permitted = new Set(flowIds);
  return async (req: Request, flowId: string): Promise<{ engineId: string } | null> => {
    if (!permitted.has(flowId)) return null;
    const timestamp = req.headers['x-timestamp'];
    const proof = req.headers['x-audited-retry-proof'];
    if (typeof timestamp !== 'string' || !/^[1-9]\d{0,15}$/.test(timestamp) || typeof proof !== 'string') return null;
    const time = Number(timestamp);
    if (!Number.isSafeInteger(time) || Math.abs(now() - time) > 5 * 60 * 1000) return null;
    try {
      const bytes = fromBase64(proof);
      const payload = req.body === undefined ? '' : JSON.stringify(req.body);
      const message = JSON.stringify(['clawweb-audited-retry-v2', timestamp, req.method, req.originalUrl, payload]);
      return bytes.length === 64 && verify(null, Buffer.from(message), key, bytes) ? { engineId } : null;
    } catch { return null; }
  };
}

/** Optional explicit composition; omitted or invalid means no v2 mutations.
 * Operators must keep all v1 writers behind the fence before declaring ready. */
export async function createAuditedRetryCanary(db: IDatabase, config: AuditedRetryCanary | undefined, ordinaryPublicKeyB64: string) {
  if (!config) return undefined;
  try {
    const authorize = createAuditedRetryAuthorizer(config, ordinaryPublicKeyB64);
    if (!await hasAuditedRetryNodeSchema(db)) throw new Error('Audited retry schema not ready');
    const dagProfile = config.dagProfile;
    const dagAllowed = (flowId: string, engineId: string) => dagProfile?.forFlow(flowId)?.engineId === engineId;
    const ledger = new SqlAuditedRetryLedger(db, dagProfile);
    const auditStore = await SqlRetryAuditIngestion.create(db);
    const nodeStore = new SqlAuditedRetryNodeExecution(db, dagProfile);
    const closeoutStore = new SqlAuditedRetryCloseout(db);
    const sameRun = (req: Request, scope: { flowId: string }) => authorize(req, scope.flowId);
    const capabilities = Router();
    capabilities.get('/:flowId/retry-capabilities/v2', async (req, res) => {
      res.set('Cache-Control', 'private, no-store');
      const principal = await authorize(req, req.params.flowId);
      if (!principal) {
        res.status(404).json({ success: false, code: 'run_not_found' }); return;
      }
      res.json({ success: true, data: { flowId: req.params.flowId, protocol: 'audited-retry.v2', scope: dagAllowed(req.params.flowId, principal.engineId) ? 'owner-local-dag-v1' : 'owner-local-sync-v1' } });
    });
    return { capabilities, delivery: { ledger, authorize, ...(dagProfile && { dag: { ledger, enabled: dagAllowed } }) }, audit: { store: auditStore, authorize: sameRun },
      nodes: { store: nodeStore, authorize: sameRun }, closeout: { store: closeoutStore, authorize: sameRun } };
  } catch {
    console.warn('[clawweb] audited retry canary not available; v2 routes are disabled');
    return undefined;
  }
}
