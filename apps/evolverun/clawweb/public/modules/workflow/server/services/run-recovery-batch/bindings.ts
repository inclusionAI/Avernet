import type { KeyObject } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { RunRecoveryBatchRepository } from '../../repositories/run-recovery-batch-repository.js';
import { RunRecoveryBatchSource } from './source.js';

/** Select both v165 bindings together; do not infer a legacy schema from a SQL error. */
export function createRunRecoveryBatchBindings(db: IDatabase, { launchOrigin, launchEvidenceKey }: {
  launchOrigin: 'legacy-no-column'; launchEvidenceKey?: KeyObject;
}) {
  return {
    store: new RunRecoveryBatchRepository(db, { launchOrigin }),
    source: new RunRecoveryBatchSource(db, { launchOrigin, exactIds: true, launchEvidenceKey }),
  };
}
