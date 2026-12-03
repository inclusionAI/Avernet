import { Router } from 'express';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import type { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { RetryCheckpointInvalid } from '../../repositories/flow-run-retry-checkpoint.js';
import { isRecoveryRetryAdmission, validRecoveryRunToken } from '../../repositories/run-recovery-retry-admission.js';

/** Do not add optional recovery fields to legacy /retry-resume: an older writer might ignore them. */
export function createInternalRecoveryRetryRouter(repository: Pick<FlowRunRepository, 'resumeRecoveryRetry'> | null): Router {
  const router = Router();
  router.put('/:flowId/recovery-retry-resume', asyncHandler(async (req, res) => {
    if (!repository) { res.status(503).json({ success: false }); return; }
    const flowId = req.params.flowId;
    const { flow_id: bodyFlowId, retry_epoch: epoch, state_json: checkpoint, recovery } = req.body ?? {};
    if (!validRecoveryRunToken(flowId) || bodyFlowId !== flowId || !Number.isSafeInteger(epoch) || epoch < 1
      || typeof checkpoint !== 'string' || !isRecoveryRetryAdmission(recovery)) {
      res.status(400).json({ success: false }); return;
    }
    try {
      const result = await repository.resumeRecoveryRetry(flowId, epoch, checkpoint, recovery);
      res.status(result === 'resumed' ? 200 : result === 'not_found' ? 404 : 409).json({ success: result === 'resumed' });
    } catch (error) {
      if (error instanceof RetryCheckpointInvalid) { res.status(400).json({ success: false }); return; }
      // Checkpoints can include sensitive data; never log them or parser errors here.
      console.warn('[internal-runs] recovery retry admission failed');
      res.status(500).json({ success: false });
    }
  }));
  return router;
}
