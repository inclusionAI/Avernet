import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { ExactRunAnalysisRepository } from '../exact-run-analysis-repository.js';
let db: SqliteDatabase;
afterEach(async () => { if (db) await db.close(); });
it('does not reuse, cancel, or update another run with a prefix, wildcard or collation alias', async () => {
  const raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  raw.exec(`CREATE TABLE flow_runs(flow_id TEXT COLLATE NOCASE,workflow_id TEXT,origin_bot_id TEXT,plugin_version TEXT,engine TEXT,evolution_analysis_status TEXT,evolution_analyzed_at INT);
    CREATE TABLE ce_steps(task_id TEXT,step_id TEXT,step_type TEXT,command TEXT COLLATE NOCASE,status TEXT,gmt_create INT);
    INSERT INTO flow_runs VALUES ('run_1','wf','bot:owner',NULL,NULL,NULL,NULL),('run_1-extra','wf','bot:owner',NULL,NULL,NULL,NULL),('RUN_1','other','bot:other',NULL,NULL,NULL,NULL);
    INSERT INTO ce_steps VALUES ('wrong-prefix','wrong-prefix','run_analysis','[run-analysis] run_1-extra','running',999),
    ('wrong-wildcard','wrong-wildcard','run_analysis','[run-analysis] runA1','running',999),
    ('wrong-case','wrong-case','run_analysis','[run-analysis] RUN_1','running',999),
    ('selected','selected','run_analysis','[run-analysis] run_1','running',1);`);
  const repo = new ExactRunAnalysisRepository(db);
  expect(await repo.findRunningRunAnalysisTask('run_1')).toMatchObject({ task_id: 'selected' });
  expect(await repo.getWorkflowIdByFlowId('RUN_1')).toBe('other');
  expect(await repo.getWorkflowIdByFlowId('Run_1')).toBeNull();
  await repo.startFlowAnalysis('run_1');
  expect(raw.prepare('SELECT flow_id,evolution_analysis_status FROM flow_runs').all()).toEqual([
    { flow_id: 'run_1', evolution_analysis_status: 'analyzing' }, { flow_id: 'run_1-extra', evolution_analysis_status: null }, { flow_id: 'RUN_1', evolution_analysis_status: null },
  ]);
  const update = vi.spyOn(repo, 'updateStepStatus').mockResolvedValue({} as never);
  expect(await repo.resetFlowAnalysis('run_1')).toBe(1); expect(update).toHaveBeenCalledWith('selected', expect.objectContaining({ status: 'canceled' }));
});
