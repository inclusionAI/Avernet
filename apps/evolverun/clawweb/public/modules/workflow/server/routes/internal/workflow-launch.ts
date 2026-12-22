import { Router, type Request } from 'express';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import { WorkflowLaunchError, type LaunchInput, type WorkflowLaunchHost } from '../../contracts/workflow-launch.js';
import type { WorkflowLaunchService } from '../../services/workflow-launch.js';

/** Engine signature authenticates transport, not the Bot or serving process. */
export type ResolveWorkflowLaunchHost = (request: Request) => Promise<WorkflowLaunchHost | null>;
type Operation = 'resolve' | 'prepare' | 'admit' | 'bind';
const fields = {
  resolve: [], prepare: [], admit: ['candidateHash', 'packDigest', 'workflowDigest'], bind: ['admissionId', 'flowId'],
};
const identifier = /^[a-zA-Z0-9_.:-]{1,128}$/;
const hash = /^[a-f0-9]{64}$/;
const digest = /^sha256:[a-f0-9]{64}$/;
export function validateLaunchInput(body: unknown, operation: Operation): LaunchInput & Record<string, string> {
  const keys = ['workflowId', 'launchKey', 'requestHash', ...fields[operation]];
  const invalid = () => new WorkflowLaunchError(400, 'INVALID_LAUNCH_INPUT');
  if (!body || typeof body !== 'object' || Array.isArray(body) || Object.keys(body).length !== keys.length) throw invalid();
  const values = body as Record<string, unknown>;
  for (const key of keys) {
    const value = values[key];
    const format = key === 'workflowId' || key === 'launchKey' || key === 'flowId' ? identifier
      : key.endsWith('Digest') ? digest : hash;
    if (!Object.hasOwn(values, key) || typeof value !== 'string' || value !== value.trim() || !format.test(value)) throw invalid();
  }
  return { ...values } as LaunchInput & Record<string, string>;
}

export function createInternalWorkflowLaunchRouter(
  service: Pick<WorkflowLaunchService, Operation>,
  resolveHost?: ResolveWorkflowLaunchHost,
): Router {
  const router = Router();
  for (const operation of ['resolve', 'prepare', 'admit', 'bind'] as const) {
    router.post(`/${operation}`, asyncHandler(async (req, res) => {
      res.set('Cache-Control', 'private, no-store');
      try {
        if (!resolveHost) throw new WorkflowLaunchError(503, 'LAUNCH_HOST_UNAVAILABLE');
        const input = validateLaunchInput(req.body, operation);
        const host = await resolveHost(req);
        if (!host) throw new WorkflowLaunchError(403, 'LAUNCH_NOT_AUTHORIZED');
        switch (operation) {
          case 'resolve': res.json(await service.resolve(host, input)); break;
          case 'prepare': res.json(await service.prepare(host, input)); break;
          case 'admit': res.json(await service.admit(host, { ...input, candidateHash: input.candidateHash,
            packDigest: input.packDigest, workflowDigest: input.workflowDigest })); break;
          case 'bind': res.json(await service.bind(host, { ...input, admissionId: input.admissionId, flowId: input.flowId })); break;
        }
      } catch (error) {
        // Neither the selected snapshot nor diagnostic data from the host belongs in an error response.
        const failure = error instanceof WorkflowLaunchError ? error : new WorkflowLaunchError(503, 'LAUNCH_UNAVAILABLE');
        res.status(failure.status).json({ error: failure.code });
      }
    }));
  }
  return router;
}
