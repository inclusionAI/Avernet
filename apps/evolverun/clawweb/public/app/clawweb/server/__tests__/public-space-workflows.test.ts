import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import { once } from 'node:events';
import type { Server } from 'node:http';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import type { ClawWebLifecycle } from '../bootstrap.js';

const state = vi.hoisted(() => ({ db: null as IDatabase | null }));
vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
}));
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return {
    createInsightRuntime: () => ({ service: {} }),
    createInsightManagementRuntime: () => ({ router: Router() }),
    createInsightRouter: () => Router(),
    createSessionRecoveryRouter: () => Router(),
  };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';

let lifecycle: ClawWebLifecycle | void;
afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  if (state.db) await state.db.close(); state.db = null;
  vi.restoreAllMocks(); vi.unstubAllEnvs();
});

it('refuses the scoped workflow endpoint before legacy dynamic routes even for claimed users/admins', async () => {
  const db = new SqliteDatabase(new Database(':memory:')); state.db = db;
  await runMigrations(db, 'sqlite');
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const url = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/workflows/space-accessible?spaceId=97`;
  for (const headers of [
    new Headers(),
    new Headers({ cookie: 'staff_id=admin', 'X-User-Id': 'admin' }),
    new Headers({ 'X-ClawWeb-Dev-Mode': '1', 'X-Staff-Id': 'owner' }),
  ]) {
    const response = await fetch(url, { headers });
    expect(response.status).toBe(401);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.json()).toEqual({ error: 'Authentication required' });
  }
});
