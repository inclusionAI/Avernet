import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { ExactRunAnalysisReadRepository } from '../../repositories/exact-run-analysis-read-repository.js';
import { createExactRunAnalysisReads } from '../exact-run-analysis-reads.js';
let db: SqliteDatabase; let raw: Database.Database; let server: Server;
afterEach(async () => {
  if (server) await new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); });
  if (db) await db.close();
});
async function fixture() {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  raw.exec(`CREATE TABLE workflow_evolution_analysis_runs(id INTEGER PRIMARY KEY,analysis_id TEXT COLLATE NOCASE,
    flow_id TEXT COLLATE NOCASE,workflow_id TEXT COLLATE NOCASE,scope_type TEXT,scope_json TEXT,status TEXT,
    evidence_status TEXT,requested_at_ms INT,completed_at_ms INT,error_code TEXT,result_json TEXT,task_id TEXT,step_id TEXT);
    CREATE TABLE workflow_run_evidence_events(event_id TEXT COLLATE NOCASE,flow_id TEXT,workflow_id TEXT,payload_json TEXT);
    INSERT INTO workflow_evolution_analysis_runs VALUES(1,'AN-selected','selected','workflow','single_run','{"flowIds":["selected"]}',
      'analyzing','partial',1,NULL,NULL,NULL,'task','step');`);
  const findTask = vi.fn(async () => ({ task_id: 'task', user_id: 'owner', created_by: 'owner',
    config_json: '{"analysisId":"AN-selected","flowId":"selected","workflowId":"workflow"}' }));
  const findStep = vi.fn(async () => ({ step_id: 'step', task_id: 'task', step_type: 'run_analysis', output_json: '{"analysisProgress":{"message":"selected only"}}' }));
  const app = express();
  app.use((_req, res, next) => {
    res.locals.runActionSecured = true; res.locals.runActionPrincipal = { actorId: 'owner' };
    res.locals.runActionRun = { flow_id: 'selected', workflow_id: 'workflow' }; next();
  });
  app.use(createExactRunAnalysisReads({ repository: new ExactRunAnalysisReadRepository(db), evolve: { findTask, findStep } as never }));
  server = app.listen(0, '127.0.0.1'); await once(server, 'listening');
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/evolve/runs/selected/`;
  return { findTask, findStep, get: (path = 'analysis-result') => fetch(base + path) };
}
it('returns exact row IDs and real progress without falling through to legacy handlers', async () => {
  const f = await fixture();
  expect(await (await f.get()).json()).toMatchObject({ analysis: { analysisId: 'AN-selected', flowId: 'selected', workflowId: 'workflow' } });
  expect(await (await f.get('analysis-progress')).json()).toEqual({ analysisId: 'AN-selected', status: 'analyzing', taskId: 'task', stepId: 'step', progress: { message: 'selected only' } });
  expect((await f.get('analysis-result?analysisId=AN-selected')).status).toBe(200);
  expect((await f.get('analysis-result?analysisId=an-SELECTED')).status).toBe(404);
});
it.each([
  "flow_id='SELECTED'", "workflow_id='WORKFLOW'", "flow_id='selected-other'",
  "scope_type='run_set'", "scope_json='{\"flowIds\":[\"selected\",\"private\"]}'",
  "flow_id=NULL,scope_type='run_set',scope_json='{\"flowIds\":[\"selected\",\"private\"]}'",
])('never presents alias or multi-run row/evidence as selected: %s', async update => {
  const f = await fixture(); raw.exec(`UPDATE workflow_evolution_analysis_runs SET ${update}`);
  expect(await (await f.get()).json()).toEqual({ analysis: null });
  expect(await (await f.get('analysis-progress')).json()).toEqual({ analysisId: null, status: null, progress: null });
  expect((await f.get('analysis-result?analysisId=AN-selected')).status).toBe(404);
  expect(f.findTask).not.toHaveBeenCalled(); expect(f.findStep).not.toHaveBeenCalled();
});
it('rejects task retargeting instead of exposing another run progress', async () => {
  const f = await fixture(); f.findTask.mockResolvedValue({ task_id: 'task', user_id: 'owner', created_by: 'owner', config_json: '{"analysisId":"AN-selected","flowId":"private","workflowId":"workflow"}' });
  expect((await f.get('analysis-progress')).status).toBe(409);
});
it.each(['private', 'SELECTED'])('rejects foreign/collation-folded evidence before returning any reasoning: %s', async flowId => {
  const f = await fixture();
  const result = { schemaVersion: 'workflow-evolution-analysis/v1', analysisId: 'AN-selected', facts: ['private fact'], inferences: [], unknowns: [], diagnoses: [{
    diagnosisId: 'diagnosis', flowIds: ['selected'], nodeId: null, failureSignature: 'sig', failureMode: 'mode', severity: 'high', reasoning: 'private reasoning', evidenceEventIds: ['event'],
  }] };
  raw.prepare("UPDATE workflow_evolution_analysis_runs SET status='completed',result_json=?").run(JSON.stringify(result));
  raw.prepare('INSERT INTO workflow_run_evidence_events VALUES(?,?,?,?)').run('event', flowId, 'workflow', '{"message":"private evidence"}');
  const response = await f.get(); expect(response.status).toBe(503);
  expect(await response.text()).not.toMatch(/private|reasoning|evidence/);
});

it('returns a real completed single-run shape only with exact bound evidence', async () => {
  const f = await fixture();
  const result = { schemaVersion: 'workflow-evolution-analysis/v1', analysisId: 'AN-selected', facts: ['selected fact'], inferences: [], unknowns: [], diagnoses: [{
    diagnosisId: 'diagnosis', flowIds: ['selected'], nodeId: null, failureSignature: 'sig', failureMode: 'mode', severity: 'high', reasoning: 'selected reasoning', evidenceEventIds: ['event'],
  }] };
  raw.prepare("UPDATE workflow_evolution_analysis_runs SET status='completed',result_json=?").run(JSON.stringify(result));
  raw.prepare('INSERT INTO workflow_run_evidence_events VALUES(?,?,?,?)').run('event', 'selected', 'workflow', '{"message":"selected evidence"}');
  const response = await f.get(); expect(response.status).toBe(200);
  expect(await response.json()).toMatchObject({ analysis: { flowId: 'selected', workflowId: 'workflow', status: 'completed',
    facts: ['selected fact'], diagnoses: [{ sourceEvidence: [{ eventId: 'event', flowId: 'selected', summary: 'message: selected evidence' }] }] } });
});
