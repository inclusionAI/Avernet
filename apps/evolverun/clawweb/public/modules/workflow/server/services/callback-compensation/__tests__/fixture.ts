import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrationsV37To74 } from '@avernet/clawweb-shared/server/schema-v37-74';
import { nodeFields, runFields } from '../../../repositories/callback-compensation-source.js';
import { CallbackCompensationService } from '../service.js';
import type { CompensationOptions, CompensationTransportRequest } from '../types.js';

export const NOW = Date.parse('2026-11-28T04:00:00.000Z');
export const range = { configId: 'callback-string-id', from: new Date(NOW - 86_400_000).toISOString(), to: new Date(NOW).toISOString() };
export function fixture(path = ':memory:') {
  const raw = new Database(path); const db = new SqliteDatabase(raw);
  const fields = (s: string) => s.split(',').map(s => s.trim());
  const numeric = new Set(['id','retry_epoch','attempt','started_at','completed_at','gmt_create','gmt_modified',
    'node_count','succeeded_count','failed_count','total_duration_ms','total_token_usage','duration_ms']);
  for (const [table, cols] of [['flow_runs', [...fields(runFields), 'env', 'retry_epoch', 'state_json', 'credentials_json']],
    ['node_executions', fields(nodeFields)]] as const) {
    raw.exec(`CREATE TABLE ${table} (${cols.map(c => `${c} ${c === 'id' ? 'INTEGER PRIMARY KEY AUTOINCREMENT' : numeric.has(c) ? 'INTEGER' : 'TEXT'}`).join(',')})`);
  }
  raw.exec('CREATE INDEX idx_flow_runs_workflow_id ON flow_runs (workflow_id)');
  raw.exec('CREATE TABLE workflow_repair_release_records (record_id TEXT, record_kind TEXT)');
  for (const version of [63, 69]) for (const sql of migrationsV37To74.find(m => m.version === version)!.sql) raw.exec(sql);
  raw.exec("ALTER TABLE http_callback_logs ADD COLUMN callback_source TEXT NOT NULL DEFAULT 'workflow-level'");
  let clock = NOW; let outcome = 204;
  const calls: CompensationTransportRequest[] = [];
  const defaults: CompensationOptions = { environment: 'pre',
    now: () => clock, transport: async request => { calls.push(request); return { status: outcome }; } };
  const services: CallbackCompensationService[] = []; let closed = false;
  function service(overrides: Partial<CompensationOptions> = {}) {
    const value = new CallbackCompensationService(db, { ...defaults, ...overrides }); services.push(value); return value;
  }
  function run(flowId = 'flow-1', changes: Record<string, unknown> = {}) {
    const data = { flow_id: flowId, workflow_id: 'wf', status: 'succeeded', env: 'pre', retry_epoch: 0,
      params_json: '{"secret_param":"SENSITIVE-PARAM"}', input_json: '{"body":"SENSITIVE-INPUT"}',
      result_json: '{"result":"SENSITIVE-RESULT"}', current_phase: null, credentials_json: '{"secret":"fake"}',
      node_count: 1, succeeded_count: 1, failed_count: 0, started_at: NOW / 1000 - 60, completed_at: NOW / 1000 - 10,
      gmt_create: NOW / 1000 - 60, gmt_modified: NOW / 1000 - 10, ...changes };
    raw.prepare(`INSERT INTO flow_runs (${Object.keys(data).join(',')}) VALUES (${Object.keys(data).map(() => '?').join(',')})`).run(...Object.values(data));
    raw.prepare(`INSERT INTO node_executions (flow_id,workflow_id,node_id,status,attempt,input_json,output_json,started_at,completed_at)
      VALUES (?,?,'node-1','succeeded',1,'{"input":"SENSITIVE-NODE-INPUT"}','{"output":"SENSITIVE-OUTPUT"}',?,?)`)
      .run(flowId, data.workflow_id, NOW / 1000 - 50, NOW / 1000 - 20);
  }
  function config(configId = 'callback-string-id', changes: Record<string, unknown> = {}) {
    const data = { config_id: configId, workflow_id: 'wf', name: 'Cortex', url: 'https://cortex.example.test/exact',
      secret: 'TEST-TOKEN', enabled: 1, notify_on: '["workflow_succeeded"]',
      timeout_ms: 1000, include_node_output: 0, ...changes };
    raw.prepare(`INSERT INTO http_callback_configs (${Object.keys(data).join(',')}) VALUES (${Object.keys(data).map(() => '?').join(',')})`).run(...Object.values(data));
  }
  async function selected(s = service(), flowIds = ['flow-1'], actor = 'admin') {
    const preview = await s.preview('wf', actor, { configId: 'callback-string-id', flowIds });
    const input = { configId: 'callback-string-id', flowId: flowIds[0], itemId: preview.items[0].itemId,
      reason: 'Reviewed notification recovery', resend: true };
    return { preview, input, service: s };
  }
  async function selectedRange(s = service()) {
    const preview = await s.preview('wf', 'admin', range);
    const item = preview.items[0];
    return { preview, service: s, input: { configId: range.configId, flowId: item.flowId, itemId: item.itemId } };
  }
  function log(changes: Record<string, unknown> = {}) {
    const row = { flow_id: 'flow-1', workflow_id: 'wf', config_id: 'old-config-version',
      callback_url: 'https://cortex-old.example.test/legacy', notify_event: 'workflow_succeeded', status: 'delivered', ...changes };
    raw.prepare(`INSERT INTO http_callback_logs (${Object.keys(row).join(',')}) VALUES (${Object.keys(row).map(() => '?').join(',')})`).run(...Object.values(row));
  }
  return { raw, db, calls, run, config, service, selected, selectedRange, log,
    advance: (ms: number) => { clock += ms; }, outcome: (status: number) => { outcome = status; },
    async close() { if (closed) return; closed = true; for (const s of services) await s.close(); await db.close(); } };
}
export type Fixture = ReturnType<typeof fixture>;
