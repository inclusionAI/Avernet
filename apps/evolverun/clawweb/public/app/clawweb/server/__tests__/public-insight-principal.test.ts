import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import type { ClawWebLifecycle } from '../bootstrap.js';

// Captures the `resolvePrincipal` the public host wires into `createInsightRouter`,
// and serves a real `/overview` route through it so a round-trip in the assembled
// host exercises the wiring (not just a unit call).
const state = vi.hoisted(() => ({
  db: null as IDatabase | null,
  verifierCalls: 0,
  resolvePrincipal: null as ((req: express.Request) => Promise<{ userId: string; isAdmin: boolean } | null>) | null,
}));

vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
}));
// No engines, providers or external schedulers: only the composition root and the
// in-memory DB remain real. ClawInsight stays real except `createInsightRouter`,
// which is replaced with a stub that records the wired `resolvePrincipal`.
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return {
    createInsightRuntime: () => ({ service: {} }),
    createInsightManagementRuntime: () => ({ router: Router() }),
    createSessionRecoveryRouter: () => Router(),
    createInsightRouter: (
      _service: unknown,
      options: { resolvePrincipal?: (req: express.Request) => Promise<{ userId: string; isAdmin: boolean } | null> } = {},
    ) => {
      state.resolvePrincipal = options.resolvePrincipal ?? null;
      const router = Router();
      router.get('/overview', async (req, res) => {
        if (!options.resolvePrincipal) { res.status(401).json({ code: 'NO_VERIFIER' }); return; }
        const principal = await options.resolvePrincipal(req);
        if (!principal) { res.status(401).json({ code: 'UNAUTHORIZED' }); return; }
        res.status(200).json({ scope: { userId: principal.userId, isAdmin: principal.isAdmin } });
      });
      return router;
    },
  };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';

let lifecycle: ClawWebLifecycle | void;
afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  if (state.db) await state.db.close(); state.db = null;
  state.verifierCalls = 0; state.resolvePrincipal = null;
  vi.restoreAllMocks(); vi.unstubAllEnvs();
});

it('wires a host-supplied resolveVerifiedInsightPrincipal through to the Insight router in the public host', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // A deployment-supplied SSO verifier: an edge-terminated `X-Staff-Id` header
  // is the trusted identity the Insight route now consults. The unsigned
  // `IAM_TOKEN` cookie and the adminAuthMiddleware-derived `req.isAdmin` are
  // not consulted here — resolving the original `/overview` 401 regression.
  const resolveVerifiedInsightPrincipal = async (req: express.Request) => {
    state.verifierCalls += 1;
    const userId = req.header('X-Staff-Id')?.trim();
    if (!userId || userId === '*') return null;
    return { userId, isAdmin: userId === 'admin-1' };
  };
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap({ resolveVerifiedInsightPrincipal }).start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-1'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;

  // The bootstrap passed `resolvePrincipal` to createInsightRouter (the prior
  // gap: it created the router with no options, so the verifier was dead code).
  expect(state.resolvePrincipal).toBeTruthy();
  expect(state.resolvePrincipal).toBe(resolveVerifiedInsightPrincipal);

  const authed = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '100001' } });
  expect(authed.status).toBe(200);
  expect(await authed.json()).toMatchObject({ scope: { userId: '100001', isAdmin: false } });
  expect(state.verifierCalls).toBe(1);

  const anonymous = await fetch(`${base}/overview`);
  expect(anonymous.status).toBe(401);
  expect((await anonymous.json()).code).toBe('UNAUTHORIZED');

  const wildcard = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '*' } });
  expect(wildcard.status).toBe(401);
  expect((await wildcard.json()).code).toBe('UNAUTHORIZED');
});
