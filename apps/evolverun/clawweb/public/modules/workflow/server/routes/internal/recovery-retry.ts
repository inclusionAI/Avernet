import { Router, type Request } from 'express';
import { resolveSignatureConfig } from '@avernet/clawweb-shared/server/db';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import type { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { RetryCheckpointInvalid } from '../../repositories/flow-run-retry-checkpoint.js';
import { FENCED_RETRY_PROTOCOL } from '../../repositories/recovery-result-save-reservation.js';
import { isRecoveryRetryAdmission, RecoveryRetryDeviceUnauthorized, validRecoveryRunToken, type RecoveryRetryAuthorization,
  type RecoveryRetryDeviceEvidence, type RecoveryRetryReceiptSelector } from '../../repositories/run-recovery-retry-admission.js';

export type { RecoveryRetryAuthorization } from '../../repositories/run-recovery-retry-admission.js';
const PATH = '/:flowId/recovery-retry-resume/device-v1';

function queryParams(url: string): URLSearchParams {
  const start = url.indexOf('?');
  return new URLSearchParams(start === -1 ? '' : url.slice(start));
}

function parseSelector(params: URLSearchParams, preflight: boolean): RecoveryRetryReceiptSelector | null {
  const epochText = params.get('epoch');
  const admission = { requestId: params.get('requestId'), nodeId: params.get('nodeId') };
  if (params.size !== (preflight ? 4 : 3) || (preflight && params.get('authorize') !== '1')
    || epochText === null || !/^[1-9][0-9]*$/.test(epochText) || !isRecoveryRetryAdmission(admission)) return null;
  const epoch = Number(epochText);
  return Number.isSafeInteger(epoch) ? { epoch, ...admission } : null;
}

function deviceEvidence(req: Request, checkpoint?: string): RecoveryRetryDeviceEvidence | undefined {
  const time = req.get('X-ClawWeb-Recovery-Device-Timestamp');
  const signature = req.get('X-ClawWeb-Recovery-Device-Proof');
  if (!time || !/^[1-9][0-9]{0,15}$/.test(time) || !signature || !/^[A-Za-z0-9+/]{86}==$/.test(signature)) return;
  const timestamp = Number(time);
  if (!Number.isSafeInteger(timestamp)) return;
  return checkpoint === undefined ? { operation: 'GET', timestamp, signature } : { operation: 'PUT', timestamp, signature, checkpoint };
}

type RecoveryRetryRepository = Pick<FlowRunRepository, 'resumeRecoveryRetry'>
  & Partial<Pick<FlowRunRepository, 'hasRecoveryRetryReadback' | 'hasRecoveryRetryAuthorization'>>;

/** Do not add optional recovery fields to legacy /retry-resume: an older writer might ignore them. */
export function createInternalRecoveryRetryRouter(repository: RecoveryRetryRepository | null,
  authorize?: RecoveryRetryAuthorization): Router {
  const router = Router();
  // Require the engine signature even on read-only receipt lookups. Never inherit the host's unsigned dev fallback.
  const requireSignature = createRequiredInternalEngineSignature(resolveSignatureConfig().publicKeyB64);
  router.get(PATH, requireSignature, asyncHandler(async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const flowId = req.params.flowId;
    const params = queryParams(req.url);
    const preflight = params.has('authorize');
    const queryStart = req.url.indexOf('?');
    const selector = queryStart !== -1 && queryStart < req.url.length - 1 ? parseSelector(params, preflight) : undefined;
    if (!validRecoveryRunToken(flowId) || selector === null) { res.status(400).json({ success: false }); return; }
    try {
      let ok: boolean;
      if (preflight && selector) {
        if (!authorize || typeof repository?.hasRecoveryRetryAuthorization !== 'function') {
          res.status(503).json({ success: false }); return;
        }
        const evidence = deviceEvidence(req);
        ok = await repository.hasRecoveryRetryAuthorization(flowId, selector, (db, input) => authorize(db, input, evidence));
      } else {
        if (typeof repository?.hasRecoveryRetryReadback !== 'function') { res.status(503).json({ success: false }); return; }
        ok = await repository.hasRecoveryRetryReadback(flowId, selector);
      }
      if (ok !== true) { res.status(404).json({ success: false }); return; }
      res.json({ success: true, data: { flowId, protocol: FENCED_RETRY_PROTOCOL, ...selector, ...(preflight ? { authorize: 1 } : {}) } });
    } catch (error) {
      if (error instanceof RecoveryRetryDeviceUnauthorized) { res.status(403).json({ success: false }); return; }
      console.warn(preflight ? '[internal-runs] recovery retry authorization failed' : '[internal-runs] recovery retry readback failed');
      res.status(500).json({ success: false });
    }
  }));
  // Older clients cannot prove device identity. Keep this refusal explicit and never route them into legacy admission.
  router.put('/:flowId/recovery-retry-resume', requireSignature, (_req, res) => {
    res.set('Cache-Control', 'no-store').status(503).json({ success: false });
  });
  router.put(PATH, requireSignature, asyncHandler(async (req, res) => {
    res.set('Cache-Control', 'no-store');
    if (!repository || !authorize) { res.status(503).json({ success: false }); return; }
    const flowId = req.params.flowId;
    const { flow_id: bodyFlowId, retry_epoch: epoch, state_json: checkpoint, recovery } = req.body ?? {};
    if (!validRecoveryRunToken(flowId) || bodyFlowId !== flowId || !Number.isSafeInteger(epoch) || epoch < 1
      || typeof checkpoint !== 'string' || !isRecoveryRetryAdmission(recovery)) {
      res.status(400).json({ success: false }); return;
    }
    try {
      const evidence = deviceEvidence(req, checkpoint);
      const result = await repository.resumeRecoveryRetry(flowId, epoch, checkpoint, recovery,
        (db, input) => authorize(db, input, evidence));
      if (result === 'not_admitted') {
        res.status(409).json({ success: false, code: 'retry_not_admitted',
          data: { flowId, protocol: FENCED_RETRY_PROTOCOL, epoch, requestId: recovery.requestId, nodeId: recovery.nodeId } });
        return;
      }
      res.status(result === 'resumed' ? 200 : result === 'not_found' ? 404 : 409).json({ success: result === 'resumed' });
    } catch (error) {
      if (error instanceof RecoveryRetryDeviceUnauthorized) { res.status(403).json({ success: false }); return; }
      if (error instanceof RetryCheckpointInvalid) { res.status(400).json({ success: false }); return; }
      // Checkpoints can include sensitive data; never log them or parser errors here.
      console.warn('[internal-runs] recovery retry admission failed');
      res.status(500).json({ success: false });
    }
  }));
  return router;
}
