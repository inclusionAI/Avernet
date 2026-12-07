import { Router, json, type Request, type RequestHandler, type Response } from 'express';
import type { RunActionPolicyPorts, RunActionPrincipal } from '../contracts/run-actions.js';
import { createRunActionPolicy, RunActionError } from '../services/run-action-policy.js';

export interface RunActionGuardOptions extends RunActionPolicyPorts {
  /** Verified cookie/gateway user only, never a display header or decoded unsigned token. */
  principal(req: Request, res: Response): Promise<RunActionPrincipal | null>;
  diagnosisScope?(diagnosisId: string): { flowId: string; actorId: string } | null;
}
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);

/** Mount after host principal verification, before existing legacy routers. */
export function createRunActionGuard(options: RunActionGuardOptions): Router {
  const router = Router();
  const policy = createRunActionPolicy(options);
  const parse = json({ limit: '64kb' });
  const protect = (action: 'read' | 'analyze' | 'reset' | 'diagnose' | 'poll' | 'delete' | 'run' | 'capabilities' | 'bots'): RequestHandler =>
    async (req, res, next) => {
      res.set('Cache-Control', 'no-store');
      try {
        if (res.locals.runActionSecured !== true) throw new RunActionError(503, 'RUN_ACTION_GUARD_UNAVAILABLE');
        const principal = await options.principal(req, res);
        if (!principal || typeof principal.actorId !== 'string' || !principal.actorId.trim()) throw new RunActionError(401, 'UNAUTHENTICATED');
        if (principal.actorId !== principal.actorId.trim()) throw new RunActionError(401, 'UNAUTHENTICATED');
        if (['POST', 'DELETE'].includes(req.method)) {
          await new Promise<void>((resolve, reject) => parse(req, res, error => error ? reject(error) : resolve()));
          if ((req.method === 'DELETE' || action === 'reset') && req.body === undefined) req.body = {};
          if (!object(req.body)) throw new RunActionError(400, 'INVALID_REQUEST');
        }
        const verifiedIdentity = () => {
          for (const name of ['x-user-id', 'x-staff-id', 'staff_id', 'x-user-name']) req.headers[name] = principal.actorId;
          req.cookies = { ...req.cookies, staff_id: principal.actorId };
          req.isAdmin = principal.isAdmin === true;
        };
        if (action === 'bots') {
          const workflowId = req.query.workflowId;
          if (typeof workflowId !== 'string' || !workflowId || workflowId !== workflowId.trim()) throw new RunActionError(400, 'INVALID_WORKFLOW_ID');
          if (principal.isAdmin !== true && await options.permissions.resolveRunViewScope(workflowId, principal.actorId) === 'deny') {
            throw new RunActionError(404, 'WORKFLOW_NOT_FOUND');
          }
          verifiedIdentity(); next(); return;
        }
        let flowId = String(req.params.flowId ?? '');
        if (action === 'diagnose') {
          if (!object(req.body) || Object.keys(req.body).some(k => !['flowId', 'customPrompt', 'useBaas'].includes(k))
            || typeof req.body.flowId !== 'string' || req.body.useBaas !== undefined && req.body.useBaas !== true
            || req.body.customPrompt !== undefined && (typeof req.body.customPrompt !== 'string' || req.body.customPrompt.length > 2000)) {
            throw new RunActionError(400, 'INVALID_REQUEST');
          }
          flowId = req.body.flowId;
        } else if (action === 'run') {
          if (typeof req.body?.sourceFlowId !== 'string') throw new RunActionError(400, 'INVALID_REQUEST');
          flowId = req.body.sourceFlowId;
        } else if (action === 'poll') {
          const scope = options.diagnosisScope?.(String(req.params.diagnosisId));
          if (!scope || scope.actorId !== principal.actorId) throw new RunActionError(404, 'DIAGNOSIS_NOT_FOUND');
          flowId = scope.flowId;
        }
        const run = await policy.authorize(flowId, principal);
        if (action === 'delete' && principal.isAdmin !== true) throw new RunActionError(403, 'ADMIN_REQUIRED');
        if (action === 'diagnose' || action === 'poll') {
          if (!await policy.canHeal(run, principal)) throw new RunActionError(403, 'WORKFLOW_EDIT_REQUIRED');
        }
        if (action === 'diagnose' && !['failed', 'blocked', 'waiting'].includes(run.status)) throw new RunActionError(409, 'RUN_NOT_DIAGNOSABLE');
        if (action === 'run' && (req.body.workflowId !== run.workflow_id || !await policy.canExecute(run, principal))) {
          throw new RunActionError(403, 'SOURCE_EXECUTE_REQUIRED');
        }
        if (action === 'analyze' || action === 'reset') {
          const body = req.body as Record<string, unknown>;
          if (Object.keys(body).some(k => !['botId', 'botEnv', 'force'].includes(k))
            || ['botId', 'botEnv'].some(k => body[k] !== undefined && (typeof body[k] !== 'string' || !(body[k] as string).trim()))
            || body.force !== undefined && typeof body.force !== 'boolean') throw new RunActionError(400, 'INVALID_REQUEST');
          if (!await policy.canAnalyze(run, principal, body as { botId?: string; botEnv?: string })) {
            throw new RunActionError(403, 'NO_ELIGIBLE_ANALYSIS_BOT');
          }
        }
        if (action === 'capabilities') { res.json(await policy.capabilities(run, principal)); return; }
        // Legacy handlers must consume exactly the verified actor, including on cookie paths.
        verifiedIdentity();
        res.locals.runActionPrincipal = principal;
        res.locals.runActionRun = run;
        next();
      } catch (error) {
        const status = error instanceof RunActionError ? error.status : (error as { status?: number })?.status;
        const code = error instanceof RunActionError ? error.code : status === 413 ? 'BODY_TOO_LARGE' : status === 400 ? 'INVALID_REQUEST' : 'RUN_ACTION_UNAVAILABLE';
        res.status(status === 400 || status === 401 || status === 403 || status === 404 || status === 409 || status === 413 ? status : 503).json({ code });
      }
    };
  router.get('/api/evolve/runs/eligible-bots', protect('bots'));
  router.get('/api/runs/:flowId/action-capabilities', protect('capabilities'));
  router.get(['/api/evolve/runs/:flowId/analysis-result', '/api/evolve/runs/:flowId/analysis-progress'], protect('read'));
  router.post('/api/evolve/runs/:flowId/analyze', protect('analyze'));
  router.post('/api/evolve/runs/:flowId/reset-analysis', protect('reset'));
  router.post('/api/auto-heal/diagnose', protect('diagnose'));
  router.get('/api/auto-heal/diagnoses/:diagnosisId', protect('poll'));
  router.post('/api/auto-heal/run', protect('run'));
  router.delete('/api/runs/:flowId', protect('delete'));
  return router;
}
