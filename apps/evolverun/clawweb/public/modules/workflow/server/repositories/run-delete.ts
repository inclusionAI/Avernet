import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { syncReadyForFlow } from './approval-ready-write.js';
import { isMissingLegacyTable, legacyFlowScope, withLegacyFlowWrite } from './legacy-retry-write-fence.js';

export type RunDeleteOptions = { flowControl: boolean; metrics: boolean; alerts: boolean };
type RunDeleteDetails = { nodes: number; events: number; metrics: number; alerts: number };
export type RunDeleteOutcome = { status: 'not_found' } | { status: 'conflict' }
  | { status: 'deleted'; details: RunDeleteDetails };

type RelatedTable = 'flow_control_slots' | 'flow_control_queue' | 'node_executions' | 'flow_events' | 'flow_metrics' | 'triggered_alerts';

/** Keep the admin delete and all of its cleanup under the same parent lock.
 * A rejected delete must not release slots or partially erase run evidence. */
export function deleteRunWithRelatedData(db: IDatabase, flowId: string, options: RunDeleteOptions): Promise<RunDeleteOutcome> {
  return withLegacyFlowWrite<RunDeleteOutcome>(db, flowId, { status: 'conflict' }, async (tx, parentFlowId) => {
    if (parentFlowId === undefined) return { status: 'not_found' };
    const scope = legacyFlowScope(tx, flowId, parentFlowId);
    const remove = async (table: RelatedTable, optional = false) => {
      try { return (await tx.exec(`DELETE FROM ${table} WHERE ${scope.sql}`, scope.params)).affectedRows; }
      catch (error) { if (optional && isMissingLegacyTable(tx, error, table)) return 0; throw error; }
    };
    if (options.flowControl) {
      await remove('flow_control_slots', true);
      await remove('flow_control_queue', true);
    }
    const details = {
      nodes: await remove('node_executions'),
      events: await remove('flow_events'),
      metrics: options.metrics ? await remove('flow_metrics', true) : 0,
      alerts: options.alerts ? await remove('triggered_alerts', true) : 0,
    };
    const result = await tx.exec('DELETE FROM flow_runs WHERE flow_id = ?', [parentFlowId]);
    if (result.affectedRows !== 1) throw new Error('Expected to delete exactly one locked flow run');
    await syncReadyForFlow(tx, parentFlowId);
    return { status: 'deleted', details };
  });
}
