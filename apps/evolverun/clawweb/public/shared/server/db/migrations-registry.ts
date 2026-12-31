import { migrations } from '../schema.js';
import { workflowSnapshotMigrations } from '../schema-workflow-snapshot.js';
import { ordinaryRunRequestMigrations } from '../schema-ordinary-run-request.js';
import { approvalConsumptionMigrations } from '../schema-approval-consumption.js';
import { distributedLockMigrations } from '../schema-distributed-lock.js';
import { aistudioTrainMigrations } from '../schema-aistudio-train.js';
import { approvalInputSnapshotMigrations } from '../schema-approval-input-snapshot.js';
import { runRecoveryBatchMigrations } from '../schema-run-recovery-batch.js';
import { retryAuditMigrations } from '../schema-retry-audit.js';
import { retryAuditProducerMigrations } from '../schema-retry-audit-producers.js';
import { auditedRetryNodeMigrations } from '../schema-audited-retry-node.js';

import { workflowBindingMigrations } from '../schema-workflow-binding.js';
import { guardianRsiMigrations } from '../schema-guardian-rsi.js';
import type { Migration } from '../schema-types.js';

/** Unified registrations, freshly collected per run to preserve upstream registry behavior. */
export function collectMigrations() {
  // v155/v156 are retired no-DDL tombstones, retained for ledger compatibility.
  // v170 notification-table DDL is retired; do not reuse it or alter existing tables/ledger entries.
  const registry: Migration[] = [
    ...migrations, ...workflowSnapshotMigrations, ...ordinaryRunRequestMigrations,
    ...aistudioTrainMigrations, ...distributedLockMigrations, ...approvalConsumptionMigrations,
    ...approvalInputSnapshotMigrations, ...runRecoveryBatchMigrations, ...workflowBindingMigrations, ...guardianRsiMigrations,
  ].sort((left, right) => left.version - right.version);
  for (const { version } of aistudioTrainMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting AIStudio migration version ${version}`);
    }
  }
  for (const { version } of distributedLockMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1)
      throw new Error('Conflicting distributed lock migration version ' + version);
  }
  for (const { version } of approvalConsumptionMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting approval consumption migration version ${version}`);
    }
  }
  for (const { version } of approvalInputSnapshotMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting approval input snapshot migration version ${version}`);
    }
  }
  for (const { version } of runRecoveryBatchMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting run recovery batch migration version ${version}`);
    }
  }
  for (const { version } of [...retryAuditMigrations, ...retryAuditProducerMigrations, ...auditedRetryNodeMigrations]) {
    if (registry.filter(migration => migration.version === version).length > 1) {
      throw new Error(`Conflicting retry audit migration version ${version}`);
    }
  }
  for (const { version } of workflowBindingMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting workflow binding migration version ${version}`);
    }
  }
  for (const { version } of guardianRsiMigrations) {
    if (registry.filter(migration => migration.version === version).length !== 1) {
      throw new Error(`Conflicting Guardian RSI migration version ${version}`);
    }
  }
  return registry;
}
export const allMigrations = collectMigrations();
