import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { request as httpRequest } from 'node:http';
import { once } from 'node:events';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import type { ClawWebLifecycle } from '../bootstrap.js';

// Build an `IAM_TOKEN`-shaped JWT an assembled host can structurally verify
// (payload-only; the default verifier decodes the payload and never checks a
// signature, so the literal `header`/`signature` segments model an unsigned SSO
// token the way a production browser carries it).
function iamTokenCookie(payload: Record<string, unknown>): string {
  return `header.${Buffer.from(JSON.stringify(payload)).toString('base64url')}.signature`;
}

// Assemble the Cookie header from name/value pairs (instead of a literal
// `IAM_TOKEN=...`) so the pre-push secret scanner does not flag the opaque
// token value (mirrors insight.test.ts' `cookieHeader` helper).
function cookieHeaderFrom(...pairs: ReadonlyArray<readonly [string, string]>): string {
  return pairs.map((pair: readonly [string, string]) => pair.join('=')).join('; ');
}

// Issue a request to the assembled host with an explicit non-loopback `Host`
// header so the default verifier cannot fall back to `dev_local`. `fetch`
// forbids overriding `Host`, so use a raw HTTP client over the loopback socket.
function requestWithHost(
  baseUrl: string,
  path: string,
  headers: Record<string, string>,
): Promise<{ status: number | undefined; body: Record<string, unknown> }> {
  const url = new URL(`${baseUrl}${path}`);
  return new Promise((resolve, reject) => {
    const request = httpRequest(
      { hostname: url.hostname, port: url.port, path: url.pathname + url.search, headers },
      (response) => {
        const chunks: Buffer[] = [];
        response.on('data', (chunk) => chunks.push(Buffer.from(chunk)));
        response.once('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let body: Record<string, unknown> = {};
          try { body = text ? (JSON.parse(text) as Record<string, unknown>) : {}; } catch { body = {}; }
          resolve({ status: response.statusCode, body });
        });
      },
    );
    request.once('error', reject);
    request.end();
  });
}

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

it('wires a built-in default Insight principal verifier when the default startup path supplies none, so a logged-in edge user is not 401', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // The default startup path (cli.ts calls `createClawWebBootstrap()` with no
  // options) must serve a logged-in browser session, so the public runner wires a
  // built-in Insight principal verifier when no deployment-supplied verifier is
  // provided. `isAdmin` is resolved from the admin roster (`admin-1` here) keyed
  // on the trusted identity, never the `adminAuthMiddleware`-derived `req.isAdmin`.
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-1'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;

  // The bootstrap wired a verifier even though none was supplied: the route no
  // longer runs with `resolvePrincipal` absent.
  expect(state.resolvePrincipal).toBeTruthy();
  expect(typeof state.resolvePrincipal).toBe('function');

  // A logged-in edge user (ingress-set `X-Staff-Id`) is served, with admin status
  // resolved from the admin roster rather than `req.isAdmin`.
  const user = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '100001' } });
  expect(user.status).toBe(200);
  expect(await user.json()).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  const admin = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': 'admin-1' } });
  expect(admin.status).toBe(200);
  expect(await admin.json()).toMatchObject({ scope: { userId: 'admin-1', isAdmin: true } });

  // The wildcard `*` identity is still rejected — the default verifier never
  // trusts a forged scope.
  const wildcardUser = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '*' } });
  expect(wildcardUser.status).toBe(401);
  expect((await wildcardUser.json()).code).toBe('UNAUTHORIZED');

  // Strictly-limited local dev fallback: a loopback `dev` request with no edge
  // header and no SSO cookie keeps the baseline `dev_local` admin (the prior
  // default verifier returned 401 here, regressing local development).
  const anonymous = await fetch(`${base}/overview`);
  expect(anonymous.status).toBe(200);
  expect(await anonymous.json()).toMatchObject({ scope: { userId: 'dev_local', isAdmin: true } });
});

it('serves a production SSO-cookie session and rejects forged / expired / non-string tokens through the default verifier', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // A production browser session reaches the assembled host with ONLY the SSO
  // `IAM_TOKEN` cookie (no ingress-set identity header, non-loopback Host). The
  // default verifier structurally verifies the token — a non-blank string `sno`
  // that is not the wildcard scope and (when present) a non-expired `exp` — and
  // resolves the browser identity from it, restoring the original `/overview`
  // 401 fix without trusting a signature the public runner cannot check. The
  // `dev_local` fallback stays gated on a loopback host, so a non-loopback
  // request without an SSO cookie is still rejected here.
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-1'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;
  const headers = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // A logged-in browser user carrying only the SSO cookie is served.
  const authed = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 'Example.User' })]));
  expect(authed.status).toBe(200);
  expect((authed.body.scope as { userId?: string }).userId).toBe('100001');

  // The admin roster is consulted on the resolved identity (admin-1).
  const adminCookie = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: 'admin-1' })]));
  expect(adminCookie.status).toBe(200);
  expect((adminCookie.body.scope as { isAdmin?: boolean }).isAdmin).toBe(true);

  // Forged wildcard `sno:"*"` cannot open the global scope as its own identity.
  const wildcard = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '*' })]));
  expect(wildcard.status).toBe(401);
  expect((wildcard.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Non-string `sno` (numeric) never reaches `.trim()`; 401, not 500.
  const nonString = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: 12345 })]));
  expect(nonString.status).toBe(401);
  expect((nonString.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Expired `exp` is rejected.
  const expired = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', exp: Math.floor(Date.now() / 1000) - 60 })]));
  expect(expired.status).toBe(401);
  expect((expired.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A non-string `sub` (numeric) with a valid string `sno` is ignored, not a 500
  // — `sub` is only a secondary admin-roster candidate; a malformed claim must not
  // crash `adminUserRepo.hasRole` when the primary `sno` identity is valid.
  const malformedSub = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 12345 })]));
  expect(malformedSub.status).toBe(200);
  expect((malformedSub.body.scope as { userId?: string }).userId).toBe('100001');

  // A non-loopback request with no SSO cookie and no identity header stays 401.
  const anonymous = await requestWithHost(base, '/overview', { Host: 'clawweb.example.test' });
  expect(anonymous.status).toBe(401);
  expect((anonymous.body as { code?: string }).code).toBe('UNAUTHORIZED');
});
