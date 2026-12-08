import { afterEach, describe, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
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
let raw: Database.Database | undefined;

afterEach(async () => {
  await lifecycle?.stop?.();
  lifecycle = undefined;
  await raw?.close();
  raw = undefined;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe('public Host executable workflows', () => {
  it('mounts the literal route before the generic detail route and fails closed', async () => {
    raw = new Database(':memory:');
    state.db = new SqliteDatabase(raw);
    await runMigrations(state.db, 'sqlite');

    vi.stubEnv('PORT', '0');
    let server: Server | undefined;
    const listen = express.application.listen;
    vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
      server = listen.apply(this, args);
      return server;
    });
    lifecycle = await createClawWebBootstrap().start({
      environment: 'dev',
      profile: 'public',
      config: { auth: { admins: ['admin'] } },
      configSources: [],
    });
    if (!server!.listening) await once(server!, 'listening');
    const port = (server!.address() as { port: number }).port;

    const response = await fetch(`http://127.0.0.1:${port}/api/workflows/executable?botRef=bot%3Aowner`);
    expect(response.status).toBe(503);
    expect(response.headers.get('cache-control')).toBe('private, no-store');
    expect(await response.json()).toEqual({
      error: 'Service Unavailable',
      code: 'EXECUTABLE_WORKFLOWS_UNAVAILABLE',
      message: 'Executable workflows are unavailable',
    });
  });
});
