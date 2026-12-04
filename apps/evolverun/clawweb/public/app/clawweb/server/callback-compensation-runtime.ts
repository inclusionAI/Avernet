/** Host composition for notification-only recovery. No identity is inferred
 * from legacy admin flags, arbitrary headers, or callback config CRUD. */
import type { Express } from 'express';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { CallbackCompensationService } from '@avernet/workflow/server/services/callback-compensation/service';
import { fetchTransport } from '@avernet/workflow/server/services/callback-compensation/transport';
import type { CompensationOptions } from '@avernet/workflow/server/services/callback-compensation/types';
import { callbackCompensationSecurity, createCallbackCompensationsRouter,
  type CallbackCompensationPrincipalResolver } from '@avernet/workflow/server/routes/callback-compensations';

export type CallbackCompensationHost = {
  principal: CallbackCompensationPrincipalResolver;
  trustedOrigins: readonly string[];
};
export function createCallbackCompensationRuntime(db: IDatabase, environment: string, host?: CallbackCompensationHost) {
  const serviceOptions: CompensationOptions = { environment, transport: fetchTransport };
  const service = new CallbackCompensationService(db, serviceOptions);
  const security = callbackCompensationSecurity(host?.trustedOrigins ?? []);
  const router = createCallbackCompensationsRouter({ service, principal: host?.principal ?? (async () => null) });
  return {
    /** Must precede generic CORS/body logging; authentication runs in the router. */
    mountSecurity(app: Express) { app.use('/api/workflows', security); },
    mountRoutes(app: Express) { app.use('/api/workflows', router); },
    // Delivery runs only inside an explicitly authenticated execute request.
    // Keep the host lifecycle shape; startup never resumes or sends callbacks.
    start() {},
    async stop() { await service.close(); },
  };
}
