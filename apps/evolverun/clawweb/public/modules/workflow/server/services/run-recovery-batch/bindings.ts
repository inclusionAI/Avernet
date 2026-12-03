import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { RunRecoveryBatchRepository } from '../../repositories/run-recovery-batch-repository.js';
import { RunRecoveryBatchSource, type ReadRecoveryLaunchEvidence } from './source.js';

/** Select both v165 bindings together; do not infer a legacy schema from a SQL error. */
export function createRunRecoveryBatchBindings(db: IDatabase, { launchOrigin, readLaunchEvidence }: {
  launchOrigin: 'legacy-no-column'; readLaunchEvidence?: ReadRecoveryLaunchEvidence;
}) {
  return {
    store: new RunRecoveryBatchRepository(db, { launchOrigin }),
    source: new RunRecoveryBatchSource(db, { launchOrigin, exactIds: true, readLaunchEvidence }),
  };
}
