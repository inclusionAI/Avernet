import type { IDatabase } from '@avernet/clawweb-shared/server/db';

export function recoveryBatchFingerprintColumns(legacy: boolean): string {
  return `r.flow_id, r.parent_flow_id,${legacy ? ' r.root_flow_id,' : ''}
      r.origin_bot_id, r.origin_session_key, r.origin_session_id, r.env, r.tag, r.engine, r.plugin_version,
      r.input_json, r.params_json, r.credentials_json, r.state_json,${legacy ? '' : ' r.launch_origin_json,'} r.triggered_by, r.workflow_version, r.workflow_deploy_number`;
}

/** Probe the schema used by candidate reads and both receipt observers without writing or reading row data. */
export async function probeLegacyRunRecoveryBatchSource(db: IDatabase): Promise<void> {
  await db.query(`SELECT ${recoveryBatchFingerprintColumns(true)}, r.id, r.workflow_id, r.status,
      r.started_at, r.completed_at, r.retry_epoch FROM flow_runs r LIMIT 0`);
  await db.query(`SELECT id, flow_id, workflow_id, node_id, status, started_at, completed_at, system_context_json
    FROM node_executions LIMIT 0`);
  await db.query('SELECT record_kind, record_id FROM workflow_repair_release_records LIMIT 0');
  await db.query('SELECT flow_id, workflow_id, node_id, event_type, event_id, data_json FROM flow_events LIMIT 0');
}
