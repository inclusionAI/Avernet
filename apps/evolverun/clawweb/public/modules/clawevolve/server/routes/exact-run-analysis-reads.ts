import { Router } from 'express';
import type { ExactRunAnalysisReadRepository } from '../repositories/exact-run-analysis-read-repository.js';
import type { EvolveRepository } from '../repositories/evolve-repository.js';
import { validateWorkflowEvolutionAnalysisResult } from '../services/evolution/contracts.js';
import { presentEvidence } from '../services/evolution/evidence-presentation.js';

/** Mount after the verified run-action guard, before the legacy Evolve router.
 * Internal/plugin multi-run analysis contracts are intentionally unchanged. */
export function createExactRunAnalysisReads(options: {
  repository: Pick<ExactRunAnalysisReadRepository, 'find' | 'evidence'>;
  evolve: Pick<EvolveRepository, 'findTask' | 'findStep'> | null;
}): Router {
  const router = Router();
  router.get(['/api/evolve/runs/:flowId/analysis-result', '/api/evolve/runs/:flowId/analysis-progress'], async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const actor = res.locals.runActionPrincipal as { actorId?: string; isAdmin?: boolean } | undefined;
    const run = res.locals.runActionRun as { flow_id?: string; workflow_id?: string } | undefined;
    if (res.locals.runActionSecured !== true || !actor?.actorId || run?.flow_id !== req.params.flowId || !run.workflow_id || !options.evolve) {
      res.status(503).json({ code: 'RUN_ACTION_GUARD_UNAVAILABLE' }); return;
    }
    const progress = /\/analysis-progress\/?$/i.test(req.path);
    const requested = req.query.analysisId;
    if (requested !== undefined && (typeof requested !== 'string' || !requested || requested !== requested.trim())) {
      res.status(400).json({ code: 'INVALID_ANALYSIS_ID' }); return;
    }
    try {
      const row = await options.repository.find(run.flow_id, run.workflow_id, progress ? undefined : requested as string | undefined);
      if (!row) {
        if (!progress && requested !== undefined) { res.status(404).json({ code: 'ANALYSIS_NOT_FOUND' }); return; }
        res.json(progress ? { analysisId: null, status: null, progress: null } : { analysis: null }); return;
      }
      if (progress) {
        if (!row.task_id || !row.step_id) { res.json({ analysisId: row.analysis_id, status: row.status, progress: null }); return; }
        const [task, step] = await Promise.all([options.evolve.findTask(row.task_id), options.evolve.findStep(row.step_id)]);
        if (!task || task.task_id !== row.task_id || !step || step.step_id !== row.step_id
          || step.task_id !== task.task_id || step.step_type !== 'run_analysis') {
          res.status(409).json({ code: 'ANALYSIS_TASK_BINDING_INVALID' }); return;
        }
        // Preserve task owner/creator restrictions; shared task metadata is not run authority.
        if (actor.isAdmin !== true && task.user_id !== actor.actorId && task.created_by !== actor.actorId) {
          res.status(403).json({ code: 'ANALYSIS_TASK_FORBIDDEN' }); return;
        }
        const config = JSON.parse(task.config_json) as Record<string, unknown>;
        if (config.analysisId !== row.analysis_id || config.flowId !== run.flow_id || config.workflowId !== run.workflow_id) {
          res.status(409).json({ code: 'ANALYSIS_TASK_BINDING_INVALID' }); return;
        }
        const output = JSON.parse(step.output_json ?? 'null') as { analysisProgress?: unknown } | null;
        const value = output?.analysisProgress;
        res.json({ analysisId: row.analysis_id, status: row.status, taskId: row.task_id, stepId: row.step_id,
          progress: value && typeof value === 'object' && !Array.isArray(value) ? value : null }); return;
      }
      const base = { analysisId: row.analysis_id, flowId: run.flow_id, workflowId: run.workflow_id,
        status: row.status, evidenceStatus: row.evidence_status, requestedAtMs: row.requested_at_ms,
        completedAtMs: row.completed_at_ms, errorCode: row.error_code, facts: [] as string[],
        inferences: [] as string[], unknowns: [] as string[], diagnoses: [] as unknown[] };
      if (row.status !== 'completed' || !row.result_json) { res.json({ analysis: base }); return; }
      const result = validateWorkflowEvolutionAnalysisResult(JSON.parse(row.result_json));
      if (result.analysisId !== row.analysis_id || result.diagnoses.some(item => item.flowIds.length !== 1
        || item.flowIds[0] !== run.flow_id || item.proposal && item.proposal.workflowId !== run.workflow_id)) {
        throw new Error('ANALYSIS_RESULT_SCOPE_MISMATCH');
      }
      const evidence = await options.repository.evidence(result.diagnoses.flatMap(item => item.evidenceEventIds), run.flow_id, run.workflow_id);
      const byId = new Map(evidence.map(item => [item.event_id, item]));
      res.json({ analysis: { ...base, facts: result.facts, inferences: result.inferences, unknowns: result.unknowns,
        diagnoses: result.diagnoses.map(item => ({ ...item, sourceEvidence: presentEvidence(item.evidenceEventIds, byId) })) } });
    } catch { res.status(503).json({ code: 'ANALYSIS_READ_UNAVAILABLE' }); }
  });
  return router;
}
