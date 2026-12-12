import { createHash } from 'node:crypto';
import type { FlowRunRow } from '../../repositories/flow-run-repository.js';
import { readBotRecoveryProvenance, RunRecoveryError } from '../run-recovery-provenance.js';
import type { RecoveryMode } from './types.js';

export type FreshMessageRun = Parameters<typeof readBotRecoveryProvenance>[0] & Pick<FlowRunRow,
  'id' | 'status' | 'retry_epoch' | 'completed_at' | 'result_json' | 'input_json' | 'triggered_by' | 'env' | 'tag'
  | 'plugin_version' | 'workflow_version' | 'workflow_deploy_number'>;

/** The direct host re-reads this digest at send time; raw credentials and launch inputs never enter a ticket. */
export function freshMessageFingerprint(run: Readonly<FreshMessageRun>, mode: RecoveryMode): string {
  if (typeof run.id === 'number' && !Number.isSafeInteger(run.id)) throw new RunRecoveryError('invalid_source');
  const { snapshots } = readBotRecoveryProvenance(run);
  if (run.status !== 'failed' || run.parent_flow_id != null || !run.origin_bot_id) throw new RunRecoveryError('not_eligible');
  // Neither an old session route nor its absence is a fresh-message destination. Still
  // validate any existing trusted launch evidence above. Freeze other checkpoint data,
  // including conflicting target, fanout and runtime-node metadata, across confirmation.
  const checkpoints = snapshots.map(({ originSessionId: _id, originSessionKey: _key, ...rest }) => rest);
  let launch: unknown;
  if (mode === 'rerun') {
    // The strict command resolver uses these exact recorded values. Its legacy embedded
    // checkpoint is not a launch argument (but its presence matters for an empty launch).
    const params = run.params_json == null ? null : JSON.parse(run.params_json) as Record<string, unknown>;
    if (params && Object.hasOwn(params, '_clawmind_state')) params._clawmind_state = true;
    launch = [run.input_json, params, run.triggered_by, run.env, run.tag, run.plugin_version,
      run.workflow_version, run.workflow_deploy_number];
  }
  return createHash('sha256').update('clawweb:direct-fresh-message:v1\0').update(JSON.stringify([
    mode, String(run.id), run.workflow_id, run.flow_id, run.origin_bot_id, run.engine,
    run.credentials_json, run.retry_epoch, run.completed_at, run.result_json,
    run.recovery_launch_origin_digest, run.launch_origin_json, checkpoints, launch,
  ])).digest('hex');
}
