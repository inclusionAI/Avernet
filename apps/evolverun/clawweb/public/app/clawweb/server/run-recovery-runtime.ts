import type { Express } from 'express';
import { sendIntervention } from '@avernet/clawevolve/server/services/baas-intervention';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { NodeExecutionRepository } from '@avernet/workflow/server/repositories/node-execution-repository';
import { FacadeBindingRepository } from '@avernet/workflow/server/repositories/facade-binding-repository';
import { RunRecoveryBatchRepository } from '@avernet/workflow/server/repositories/run-recovery-batch-repository';
import { createRunRecoveryActions, type RunRecoveryDependencies } from '@avernet/workflow/server/services/run-recovery-action';
import { RunRecoveryBatchService } from '@avernet/workflow/server/services/run-recovery-batch/service';
import { RunRecoveryBatchSource } from '@avernet/workflow/server/services/run-recovery-batch/source';
import { runRecoverySecurity } from '@avernet/workflow/server/routes/run-recovery-security';
import { createRunRecoveryBatchesRouter, type RecoveryPrincipalResolver } from '@avernet/workflow/server/routes/run-recovery-batches';

export type RunRecoveryHost = { principal: RecoveryPrincipalResolver; trustedOrigins: readonly string[];
  /** @deprecated The default public writer cannot authorize ClawWeb fenced retry. */
  supportsFencedRetry?: RunRecoveryDependencies['supportsFencedRetry']; };

export function createRunRecoveryRuntime(db: IDatabase, environment: string, host?: RunRecoveryHost) {
  const principal: RecoveryPrincipalResolver = host?.principal ?? (async () => null);
  const actions = createRunRecoveryActions({ flowRunRepo: new FlowRunRepository(db), nodeExecRepo: new NodeExecutionRepository(db),
    // A feature flag is no substitute for a paired, authorized admission writer.
    facadeRepo: new FacadeBindingRepository(db), sendIntervention });
  const store = new RunRecoveryBatchRepository(db);
  const service = new RunRecoveryBatchService({ environment, store, source: new RunRecoveryBatchSource(db), actions, enabled: Boolean(host?.trustedOrigins.length) });
  const security = runRecoverySecurity(host?.trustedOrigins ?? []);
  const batches = createRunRecoveryBatchesRouter({ service, principal });
  let timer: ReturnType<typeof setInterval> | undefined;
  let current: Promise<void> | undefined;
  let ready = false;
  let nextPreviewCleanup = 0;
  return {
    options: { actions, principal },
    mountSecurity(app: Express) { app.use(['/api/runs', '/api/workflows'], security); },
    mountRoutes(app: Express) { app.use('/api/workflows', batches); },
    start() {
      if (!host?.trustedOrigins.length || timer) return;
      timer = setInterval(() => {
        if (current) return;
        current = (async () => {
          if (!ready) ready = await store.ensureAvailable();
          if (!ready) return;
          await service.tick();
          const now = Date.now();
          if (now >= nextPreviewCleanup) {
            nextPreviewCleanup = now + 60_000;
            await store.purgeExpiredPreviews(now);
          }
        })().catch(() => {
          ready = false;
          console.warn('[workflow-recovery] background queue unavailable');
        }).finally(() => { current = undefined; });
      }, 5_000);
      timer.unref();
    },
    async stop() {
      if (timer) clearInterval(timer);
      timer = undefined;
      await current;
    },
  };
}
