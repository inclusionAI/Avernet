import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { WorkflowEvolutionAnalysisRow, WorkflowRunEvidenceRow } from './workflow-evolution-repository.js';

/** Browser single-run reads deliberately do not inherit multi-run scope membership. */
export class ExactRunAnalysisReadRepository {
  constructor(private readonly db: IDatabase) {}
  private equals(column: string) {
    return this.db.dialect.driver === 'mysql2' ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
  }
  async find(flowId: string, workflowId: string, analysisId?: string): Promise<WorkflowEvolutionAnalysisRow | null> {
    const rows = await this.db.query<WorkflowEvolutionAnalysisRow>(
      `SELECT * FROM workflow_evolution_analysis_runs WHERE ${this.equals('flow_id')} AND ${this.equals('workflow_id')}
       ${analysisId === undefined ? '' : `AND ${this.equals('analysis_id')}`} ORDER BY id DESC LIMIT 1`,
      [flowId, workflowId, ...(analysisId === undefined ? [] : [analysisId])]);
    const row = rows[0];
    if (!row || row.flow_id !== flowId || row.workflow_id !== workflowId || row.scope_type !== 'single_run'
      || analysisId !== undefined && row.analysis_id !== analysisId) return null;
    try {
      const scope = JSON.parse(row.scope_json) as { flowIds?: unknown };
      if (!Array.isArray(scope.flowIds) || scope.flowIds.length !== 1 || scope.flowIds[0] !== flowId) return null;
    } catch { return null; }
    return row;
  }
  async evidence(eventIds: string[], flowId: string, workflowId: string): Promise<WorkflowRunEvidenceRow[]> {
    const ids = [...new Set(eventIds)];
    if (!ids.length) return [];
    if (ids.length > 1000) throw new Error('ANALYSIS_EVIDENCE_LIMIT');
    const rows = await this.db.query<WorkflowRunEvidenceRow>(
      `SELECT * FROM workflow_run_evidence_events WHERE event_id IN (${ids.map(() => '?').join(',')})`, ids);
    // Reject the entire result, rather than label foreign evidence missing while exposing its reasoning.
    if (rows.some(row => !ids.includes(row.event_id) || row.flow_id !== flowId || row.workflow_id !== workflowId)) {
      throw new Error('ANALYSIS_EVIDENCE_SCOPE_MISMATCH');
    }
    return rows;
  }
}
