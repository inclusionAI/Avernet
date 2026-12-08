import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { EvolveRepository } from './evolve-repository.js';

/** Browser/host analysis uses exact IDs and exact generated commands, never LIKE.
 * Kept separate from the large legacy repository to bound this security change. */
export class ExactRunAnalysisRepository extends EvolveRepository {
  constructor(private readonly analysisDb: IDatabase, botDb: Pick<IDatabase, 'query'> = analysisDb) { super(analysisDb, botDb); }
  private equals(column: 'flow_id' | 'command') {
    return this.analysisDb.dialect.driver === 'mysql2' ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
  }
  override async getWorkflowIdByFlowId(flowId: string) {
    const [row] = await this.analysisDb.query<{ workflow_id: string }>(
      `SELECT workflow_id FROM flow_runs WHERE ${this.equals('flow_id')} LIMIT 1`, [flowId]);
    return row?.workflow_id ?? null;
  }
  override async getFlowRun(flowId: string) {
    const [row] = await this.analysisDb.query<{ workflow_id: string; origin_bot_id: string | null; plugin_version: string | null; engine: string | null }>(
      `SELECT workflow_id, origin_bot_id, plugin_version, engine FROM flow_runs WHERE ${this.equals('flow_id')} LIMIT 1`, [flowId]);
    return row ?? null;
  }
  override async findRunningRunAnalysisTask(flowId: string) {
    const [row] = await this.analysisDb.query<{ task_id: string; step_id: string; status: string; gmt_create: number | string }>(
      `SELECT task_id, step_id, status, gmt_create FROM ce_steps WHERE step_type = 'run_analysis'
       AND ${this.equals('command')} AND status NOT IN ('completed', 'failed', 'canceled') ORDER BY gmt_create DESC LIMIT 1`,
      [`[run-analysis] ${flowId}`]);
    return row ?? null;
  }
  override async countDiagnosesByFlow(flowId: string) {
    const [row] = await this.analysisDb.query<{ total: number }>(
      `SELECT COUNT(*) AS total FROM workflow_healing_diagnoses WHERE ${this.equals('flow_id')}`, [flowId]);
    return Number(row?.total ?? 0);
  }
  override async getFlowAnalysisStatus(flowId: string) {
    const [row] = await this.analysisDb.query<{ evolution_analysis_status: string | null }>(
      `SELECT evolution_analysis_status FROM flow_runs WHERE ${this.equals('flow_id')}`, [flowId]);
    return row?.evolution_analysis_status ?? null;
  }
  override async startFlowAnalysis(flowId: string) {
    return (await this.analysisDb.exec(`UPDATE flow_runs SET evolution_analysis_status = 'analyzing', evolution_analyzed_at = ?
      WHERE ${this.equals('flow_id')} AND (evolution_analysis_status IS NULL OR evolution_analysis_status IN ('failed', 'completed'))`,
    [this.analysisDb.dialect.now(), flowId])).affectedRows === 1;
  }
  override async failFlowAnalysis(flowId: string) {
    await this.analysisDb.exec(`UPDATE flow_runs SET evolution_analysis_status = 'failed' WHERE ${this.equals('flow_id')}`, [flowId]);
  }
  override async resetFlowAnalysis(flowId: string) {
    const rows = await this.analysisDb.query<{ step_id: string }>(`SELECT step_id FROM ce_steps WHERE step_type = 'run_analysis'
      AND ${this.equals('command')} AND status IN ('created', 'dispatching', 'dispatched', 'running', 'analyzing')`, [`[run-analysis] ${flowId}`]);
    for (const row of rows) await this.updateStepStatus(row.step_id, {
      status: 'canceled', errorCode: 'RUN_ANALYSIS_RESET', errorMessage: '用户手动重置分析状态',
    });
    await this.analysisDb.exec(`UPDATE flow_runs SET evolution_analysis_status = 'failed', evolution_analyzed_at = ?
      WHERE ${this.equals('flow_id')}`, [this.analysisDb.dialect.now(), flowId]);
    return rows.length;
  }
}
