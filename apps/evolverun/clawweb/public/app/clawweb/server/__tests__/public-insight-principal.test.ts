import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { request as httpRequest } from 'node:http';
import { once } from 'node:events';
import { createHash, createHmac } from 'node:crypto';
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
      // An admin-gated proxy endpoint mirroring the real Insight router's
      // admin gate: the global `ownerUserId=*` read (gated in `resolveOwnerUserId`
      // by `req.isAdmin`) and the admin write endpoints (gated by
      // `requireAdmin` / `requireAdminMaintenance`) all 401 when the resolved
      // principal is null or not an admin. Surfacing the gate here lets a test
      // assert the real-route 401 (not just the resolved `isAdmin: false`).
      router.all('/admin-gated', async (req, res) => {
        if (!options.resolvePrincipal) { res.status(401).json({ code: 'NO_VERIFIER' }); return; }
        const principal = await options.resolvePrincipal(req);
        if (!principal || !principal.isAdmin) { res.status(401).json({ code: 'UNAUTHORIZED' }); return; }
        res.status(200).json({ ok: true });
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
  // provided. `isAdmin` is resolved from the baseline admin channels (`admin-1`
  // here is rostered) — the `X-User-Id` header, the `staff_id` cookie, and a
  // verified SSO `sno`/`sub` — never the `adminAuthMiddleware`-derived `req.isAdmin`
  // and never the `X-Staff-Id` / `staff_id` *header* (a work id / owner-only channel
  // the baseline admin gate does not collect).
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

  // A logged-in edge user (ingress-set `X-Staff-Id`, a work id) is served — the
  // owner identity follows the edge header so the request is not 401. The admin
  // gate, though, never consults `X-Staff-Id` (the baseline `adminAuthMiddleware`
  // does not collect it): `admin-1` is rostered but delivered only through the
  // work-id header, so the gate stays closed and `isAdmin` is false (matching the
  // baseline, where `GET /overview?ownerUserId=*` with only `X-Staff-Id: admin-1`
  // 401s in `resolveOwnerUserId`).
  const user = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '100001' } });
  expect(user.status).toBe(200);
  expect(await user.json()).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  const rosteredWorkIdAlone = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': 'admin-1' } });
  expect(rosteredWorkIdAlone.status).toBe(200);
  expect(await rosteredWorkIdAlone.json()).toMatchObject({ scope: { userId: 'admin-1', isAdmin: false } });

  // The roster is still reachable through a baseline admin channel: a co-present
  // `X-User-Id: admin-1` (the account / direct-override header) opens the gate even
  // when `X-Staff-Id` (a work id) is the selected owner principal, so a rostered
  // admin is not dropped. The global scope is gated by the actor's resolved
  // `isAdmin`, exercised directly here against the surfaced principal.
  const adminByAccount = await fetch(`${base}/overview?ownerUserId=*`, { headers: { 'X-Staff-Id': '100001', 'X-User-Id': 'admin-1' } });
  expect(adminByAccount.status).toBe(200);
  expect(await adminByAccount.json()).toMatchObject({ scope: { userId: '100001', isAdmin: true } });

  // The wildcard `*` identity is still rejected — the default verifier never
  // trusts a forged scope.
  const wildcardUser = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '*' } });
  expect(wildcardUser.status).toBe(401);
  expect((await wildcardUser.json()).code).toBe('UNAUTHORIZED');

  // Strictly-limited local dev fallback: a loopback `dev` request with no edge
  // header and no SSO cookie keeps the baseline `dev_local` identity (the prior
  // default verifier returned 401 here, regressing local development). The
  // permission boundary is restored: `dev_local` is not admin merely for being on
  // a loopback host — its admin status follows the roster, and `admin-1` (not
  // `dev_local`) is the configured admin here, so `isAdmin` is false.
  const anonymous = await fetch(`${base}/overview`);
  expect(anonymous.status).toBe(200);
  expect(await anonymous.json()).toMatchObject({ scope: { userId: 'dev_local', isAdmin: false } });
});

it('rejects an unsigned SSO-cookie session through the default verifier — the public runner has no signature verifier (forged normal-user and admin tokens stay 401, never 500)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // A production browser session reaches the assembled host with ONLY the SSO
  // `IAM_TOKEN` cookie (no ingress-set identity header, non-loopback Host). The
  // public runner has no IAM signature verifier, so — like `resolveAuthMeIdentity`
  // for sensitive actions — the default principal verifier deliberately does NOT
  // trust the unsigned base64 payload `sno`: a cookie-only request is
  // unauthenticated, matching the baseline. Any caller could otherwise forge an
  // identity (or, by setting `sno`/`sub` to a rostered admin, the wildcard
  // `ownerUserId=*` scope). A real, server-verified SSO session is served only when
  // a deployment wires `resolveVerifiedInsightPrincipal` (see the first test).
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

  // A forged normal-user token carrying only the SSO cookie does not authenticate.
  const authed = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 'Example.User' })]));
  expect(authed.status).toBe(401);
  expect((authed.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Admin impersonation stays rejected: a forged `sno` set to the rostered admin
  // (`admin-1`) cannot grant admin or open the global `ownerUserId=*` scope —
  // the unsigned cookie is never consulted for identity.
  const adminCookie = await requestWithHost(base, '/overview?ownerUserId=*', headers(['IAM_TOKEN', iamTokenCookie({ sno: 'admin-1', sub: 'Admin.User' })]));
  expect(adminCookie.status).toBe(401);
  expect((adminCookie.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Forged wildcard `sno:"*"` cannot open the global scope as its own identity.
  const wildcard = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '*' })]));
  expect(wildcard.status).toBe(401);
  expect((wildcard.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Non-string `sno` (numeric) never reaches `.trim()`; 401, not a 500.
  const nonString = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: 12345 })]));
  expect(nonString.status).toBe(401);
  expect((nonString.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Expired `exp` is rejected.
  const expired = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', exp: Math.floor(Date.now() / 1000) - 60 })]));
  expect(expired.status).toBe(401);
  expect((expired.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A non-string `sub` (numeric) alongside a valid string `sno` is also
  // rejected (the unsigned cookie is not trusted at all) — and never a 500.
  const malformedSub = await requestWithHost(base, '/overview', headers(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 12345 })]));
  expect(malformedSub.status).toBe(401);
  expect((malformedSub.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A non-loopback request with no SSO cookie and no identity header stays 401.
  const anonymous = await requestWithHost(base, '/overview', { Host: 'clawweb.example.test' });
  expect(anonymous.status).toBe(401);
  expect((anonymous.body as { code?: string }).code).toBe('UNAUTHORIZED');
});

it('verifies a server-signed SSO cookie on the default startup path when the deployment provisions an HMAC secret (valid→200, forged→401, expired→401, never 500)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // A deployment provisions an HMAC secret; the default verifier then verifies the
  // IAM_TOKEN server-side (HS256 signature constant-time, the `exp` claim, and the
  // `sno`/`sub` payload types) instead of trusting the unsigned base64 payload.
  // The secret is derived from a label so no literal credential sits in the test
  // source (the pre-push scanner rejects that).
  const ssoSecretString = createHash('sha256').update('clawweb-insight-sso-verifier').digest('hex');
  const sign = (payload: Record<string, unknown>): string => {
    const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
    const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
    const signature = createHmac('sha256', Buffer.from(ssoSecretString, 'utf8')).update(`${header}.${body}`).digest('base64url');
    return `${header}.${body}.${signature}`;
  };
  // Sign arbitrary header/payload segments so a malformed (non-object) header or
  // payload can still be signature-verified up to the point the structure check
  // rejects it — proving a malformed token is rejected (401), not a 500.
  const signRaw = (headerObj: unknown, payloadObj: unknown): string => {
    const header = Buffer.from(JSON.stringify(headerObj)).toString('base64url');
    const body = Buffer.from(JSON.stringify(payloadObj)).toString('base64url');
    const signature = createHmac('sha256', Buffer.from(ssoSecretString, 'utf8')).update(`${header}.${body}`).digest('base64url');
    return `${header}.${body}.${signature}`;
  };
  vi.stubEnv('CLAWWEB_INSIGHT_SSO_SECRET', ssoSecretString);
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
  const hostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // A validly signed normal-user token is served; admin status follows the roster
  // (admin-1 is the configured admin, 100001 is not), so the global scope stays gated.
  const authed = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', sub: 'Example.User' })]));
  expect(authed.status).toBe(200);
  expect(authed.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // A validly signed admin-roster token reaches the admin (global) scope.
  const admin = await requestWithHost(base, '/overview?ownerUserId=*', hostHeaders(['IAM_TOKEN', sign({ sno: 'admin-1', sub: 'Admin.User' })]));
  expect(admin.status).toBe(200);
  expect(admin.body).toMatchObject({ scope: { userId: 'admin-1', isAdmin: true } });

  // A token with a valid header but a forged signature is rejected (401).
  const tamperedHeader = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
  const tamperedBody = Buffer.from(JSON.stringify({ sno: '100001' })).toString('base64url');
  const forged = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', `${tamperedHeader}.${tamperedBody}.bogus-signature`]));
  expect(forged.status).toBe(401);
  expect((forged.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // An unsigned token (literal header/signature) is rejected (401).
  const unsigned = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: '100001' })]));
  expect(unsigned.status).toBe(401);
  expect((unsigned.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // An expired signed token is rejected (401).
  const expired = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', exp: Math.floor(Date.now() / 1000) - 60 })]));
  expect(expired.status).toBe(401);
  expect((expired.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed token with a non-string `sno` is rejected (401, never a 500).
  const nonStringSno = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: 12345 })]));
  expect(nonStringSno.status).toBe(401);
  expect((nonStringSno.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed `sno:"*"` token cannot open the global scope as its own identity.
  const wildcard = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '*' })]));
  expect(wildcard.status).toBe(401);
  expect((wildcard.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed token whose header segment decodes to JSON `null` is rejected as
  // unauthenticated (401), not a 500 — accessing `.alg` on `null` would throw.
  const nullHeader = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', signRaw(null, { sno: '100001' })]));
  expect(nullHeader.status).toBe(401);
  expect((nullHeader.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed token whose header is a JSON array (not a plain object) is rejected.
  const arrayHeader = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', signRaw(['HS256'], { sno: '100001' })]));
  expect(arrayHeader.status).toBe(401);
  expect((arrayHeader.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed token whose payload segment decodes to JSON `null` is rejected as
  // unauthenticated (401), not a 500 — accessing `.exp`/`.sno` on `null` throws.
  const nullPayload = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', signRaw({ alg: 'HS256', typ: 'JWT' }, null)]));
  expect(nullPayload.status).toBe(401);
  expect((nullPayload.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A signed token whose payload is a JSON scalar (not a plain object) is rejected.
  const scalarPayload = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', signRaw({ alg: 'HS256', typ: 'JWT' }, 42)]));
  expect(scalarPayload.status).toBe(401);
  expect((scalarPayload.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A correctly-signed token carrying `exp` as a string (expired) is rejected —
  // a non-numeric `exp` must not bypass the expiry check.
  const stringExpExpired = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', exp: String(Math.floor(Date.now() / 1000) - 60) })]));
  expect(stringExpExpired.status).toBe(401);
  expect((stringExpExpired.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Even a future `exp` as a string is rejected: the field must be a number.
  const stringExpFuture = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', exp: String(Math.floor(Date.now() / 1000) + 3600) })]));
  expect(stringExpFuture.status).toBe(401);
  expect((stringExpFuture.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // Strict time-boundary checks (RFC 7519 §2 NumericDate). A token whose `exp`
  // equals the current second is already expired — "the time on or after which
  // the JWT MUST NOT be accepted" — so the closed `<= now` boundary rejects it
  // (the prior `< now` admitted an expiring token for one whole second).
  const expEqualsNow = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', exp: Math.floor(Date.now() / 1000) })]));
  expect(expEqualsNow.status).toBe(401);
  expect((expEqualsNow.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A token whose `nbf` is in the future has not yet become valid — the verifier
  // must reject it so a correctly-signed but not-yet-valid token cannot read data
  // early.
  const nbfFuture = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', nbf: Math.floor(Date.now() / 1000) + 3600 })]));
  expect(nbfFuture.status).toBe(401);
  expect((nbfFuture.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A non-numeric `nbf` (a string, even one referencing a future time) is malformed
  // and rejected — a correctly-signed token carrying `nbf` as a string must not
  // bypass the not-before check.
  const nbfStringFuture = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', nbf: String(Math.floor(Date.now() / 1000) + 3600) })]));
  expect(nbfStringFuture.status).toBe(401);
  expect((nbfStringFuture.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A token whose `nbf` equals the current second is valid at that second (the
  // period "on or after" the not-before), so the `>= nbf` boundary admits it.
  const nbfEqualsNow = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', nbf: Math.floor(Date.now() / 1000) })]));
  expect(nbfEqualsNow.status).toBe(200);
  expect(nbfEqualsNow.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // A token whose `nbf` is in the past and whose `exp` is in the future is served
  // (the full valid window is honored).
  const activeWindow = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', nbf: Math.floor(Date.now() / 1000) - 3600, exp: Math.floor(Date.now() / 1000) + 3600 })]));
  expect(activeWindow.status).toBe(200);
  expect(activeWindow.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // A signed token with no `exp` (a non-expiring session) is still served (200).
  const noExp = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001' })]));
  expect(noExp.status).toBe(200);
  expect(noExp.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });
});

it('scopes the loopback dev admin bypass to the baseline admin identity sources (X-Staff-Id / staff_id *header* alone or combined do NOT grant admin; the staff_id *cookie* and X-User-Id header, being baseline admin channels, do; an identity-less request is not admin)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // The baseline `adminAuthMiddleware` `isLocalDevAdmin` grants a loopback `dev`
  // request admin status when the dev user id reaches it through a channel
  // `collectIdentityCandidates` collects for the admin gate — the `X-User-Id`
  // *header*, the `staff_id` *cookie*, and the IAM_TOKEN `sno`/`sub` — never the
  // `X-Staff-Id` *header* or the `staff_id` *header* (those are baseline
  // data-ownership channels only). The prior round let the loopback dev bypass
  // consult every caller-supplied identity including those two headers, so a
  // request carrying only `staff_id: dev_local` as a *header* (even paired with an
  // unrelated work id like `X-Staff-Id: 100001`) was elevated to admin and reached
  // the global `ownerUserId=*` scope — a privilege widening vs. the baseline. The
  // bypass now consults only the baseline admin channels: a `dev_local` delivered
  // only through `X-Staff-Id` / `staff_id` *header* does NOT trigger it, so those
  // principals resolve to a non-admin (the real route then 401s on the global query
  // and the admin write endpoints, exactly as for any non-admin); a `dev_local`
  // delivered through an `X-User-Id` *header* or the `staff_id` *cookie* still does.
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
  const expectScope = async (path: string, headers: Record<string, string>, userId: string, isAdmin: boolean): Promise<void> => {
    const scope = (await requestWithHost(base, path, headers)).body;
    expect(scope).toMatchObject({ scope: { userId, isAdmin } });
  };

  // `X-Staff-Id: dev_local` *header* alone on a loopback `dev` host: the owner
  // identity is `dev_local` (a baseline `resolveUserId` channel), but the header is
  // NOT a baseline admin channel, so the dev bypass does NOT fire — a non-admin on
  // the global `ownerUserId=*` scope (the prior round let this through as admin).
  await expectScope('/overview?ownerUserId=*', { Host: 'localhost', 'X-Staff-Id': 'dev_local' }, 'dev_local', false);

  // The `staff_id: dev_local` *header* alone (no `X-Staff-Id`, no `X-User-Id`) on a
  // loopback `dev` host likewise resolves to a non-admin — the baseline admin gate
  // never collects the `staff_id` *header*, so the dev bypass never sees it.
  await expectScope('/overview?ownerUserId=*', { Host: 'localhost', staff_id: 'dev_local' }, 'dev_local', false);

  // Reviewer's exact escalation: `X-Staff-Id: 100001` paired with
  // `staff_id: dev_local` *header* (Host localhost). The owner identity is the work
  // id `100001`; the `staff_id` *header* is not a bypass channel, so the dev bypass
  // does NOT fire even though `dev_local` is present — `100001` is a non-admin on
  // the global scope (and on an admin write), matching the baseline reject.
  await expectScope('/overview?ownerUserId=*', { Host: 'localhost', 'X-Staff-Id': '100001', staff_id: 'dev_local' }, '100001', false);

  // Contrast (baseline-legal): a `dev_local` delivered through the `X-User-Id`
  // *header* — a baseline admin channel — DOES trigger the dev bypass on a
  // loopback `dev` host, so a worker pairing it with their work id reaches admin.
  await expectScope('/overview?ownerUserId=*', { Host: 'localhost', 'X-Staff-Id': '100001', 'X-User-Id': 'dev_local' }, '100001', true);

  // Contrast (baseline-legal): the `staff_id` *cookie* carrying `dev_local` is a
  // baseline admin channel, so the dev bypass fires and the global scope opens.
  await expectScope('/overview?ownerUserId=*', { Host: 'localhost', cookie: 'staff_id=dev_local' }, 'dev_local', true);

  // An identity-less loopback dev request keeps the baseline permission boundary:
  // the server-assigned `dev_local` fallback is NOT an admin merely for being on a
  // loopback host (admin-1, not dev_local, is the configured admin), so the verifier
  // resolves `isAdmin: false`.
  const anonymous = await fetch(`${base}/overview`);
  expect(anonymous.status).toBe(200);
  expect(await anonymous.json()).toMatchObject({ scope: { userId: 'dev_local', isAdmin: false } });
});

it('pins the identity-less loopback dev fallback `isAdmin` to false even when the roster contains dev_local, so an anonymous request is never admin and the global read / admin writes 401 (review anon-admin regression)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // Regression flagged in the latest review: the identity-less loopback `dev`
  // fallback (the final branch of `resolveDefaultInsightPrincipal`) previously
  // resolved `isAdmin` from `adminUserRepo.hasRole(['dev_local'], 'admin')`. So a
  // deployment whose dynamic admin roster happened to contain `dev_local`
  // elevated a request carrying NO identity header and NO cookie at all to admin
  // on a loopback `dev` host — reaching the global `ownerUserId=*` scope and the
  // admin write endpoints, exactly what the baseline rejects. The baseline
  // `adminAuthMiddleware` → `collectIdentityCandidates` collects identity from
  // `X-User-Id` header, the `staff_id` *cookie*, and the IAM_TOKEN `sno`/`sub`; an
  // identity-less request yields an empty candidate list, so the baseline
  // `isLocalDevAdmin` rule (`candidates.includes(devUserId)`) and the roster
  // match (`candidates.some(admins.has)`) both miss — `req.isAdmin` is `false`,
  // regardless of whether the roster contains `dev_local`. The anonymous
  // fallback must match: `isAdmin` is pinned to `false` (dev_local is just the
  // server-assigned data-ownership identity so local development without an
  // edge/SSO cookie keeps the baseline 200 on the dev user's OWN scope; it is
  // never an admin authorization candidate). Here the roster explicitly contains
  // `dev_local`, and the anonymous fallback still resolves non-admin.
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['dev_local'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;

  // The roster contains `dev_local`, but an entirely identity-less loopback
  // request surfaces a non-admin principal: the server-assigned `dev_local`
  // fallback owns the data (own-scope 200) but its admin status is pinned false,
  // not derived from the roster — the prior round returned `isAdmin: true` here.
  const own = await fetch(`${base}/overview`);
  expect(own.status).toBe(200);
  expect(await own.json()).toMatchObject({ scope: { userId: 'dev_local', isAdmin: false } });

  // The global `ownerUserId=*` read is gated by the actor's `isAdmin`: an
  // anonymous non-admin cannot switch to the global scope, so the real-route
  // `resolveOwnerUserId` rejects it (401). The admin-gated proxy mirrors that
  // gate.
  const globalRead = await fetch(`${base}/admin-gated`);
  expect(globalRead.status).toBe(401);
  expect((await globalRead.json()).code).toBe('UNAUTHORIZED');

  // An admin write — gated by `requireAdmin` / `requireAdminMaintenance` on the
  // actor's `isAdmin` — likewise rejects the anonymous non-admin (401) even though
  // the roster contains `dev_local`.
  const adminWrite = await fetch(`${base}/admin-gated`, { method: 'POST' });
  expect(adminWrite.status).toBe(401);
  expect((await adminWrite.json()).code).toBe('UNAUTHORIZED');
});

it('preserves the baseline trusted-internal staff_id cookie across a non-loopback dev host (an internal dev with only the staff_id cookie stays 200, never 401)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // An internal dev reaching a shared dev box (or a tunnel) by its own
  // hostname — a non-loopback `dev` Host — and carrying only the `staff_id`
  // cookie stays authenticated, matching the baseline `resolveUserId` which
  // consulted `cookies.staff_id` regardless of host. The `environment` boundary
  // (not the request `host`) scopes this trusted-internal channel: admin status
  // follows the roster plus the loopback-dev identity bypass, never the
  // `adminAuthMiddleware`-derived `req.isAdmin`.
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
  const devHostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.shared-dev.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // A logged-in internal dev with only the `staff_id` cookie carrying a real
  // staff id is served (200) on a non-loopback `dev` host (the regression: a
  // prior round restricted the `staff_id` cookie to loopback, turning this into
  // a 401). Admin status follows the roster (100001 is not the configured admin).
  const internal = await requestWithHost(base, '/overview', devHostHeaders(['staff_id', '100001']));
  expect(internal.status).toBe(200);
  expect(internal.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // A `staff_id` cookie carrying the rostered admin reaches the global scope on a
  // non-loopback `dev` host — admin follows the roster, the trusted-internal path.
  const internalAdmin = await requestWithHost(base, '/overview?ownerUserId=*', devHostHeaders(['staff_id', 'admin-1']));
  expect(internalAdmin.status).toBe(200);
  expect(internalAdmin.body).toMatchObject({ scope: { userId: 'admin-1', isAdmin: true } });

  // The wildcard `staff_id:"*"` cookie is still rejected (defense in depth: a
  // forged scope cannot become an anonymous wider identity).
  const wildcard = await requestWithHost(base, '/overview', devHostHeaders(['staff_id', '*']));
  expect(wildcard.status).toBe(401);
  expect((wildcard.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A blank `staff_id` cookie is not a trusted identity — the verifier does not
  // consult it and falls through.
  const blankStaff = await requestWithHost(base, '/overview', devHostHeaders(['staff_id', '   ']));
  expect(blankStaff.status).toBe(401);
  expect((blankStaff.body as { code?: string }).code).toBe('UNAUTHORIZED');

  // A non-loopback `dev` request with no identity at all stays 401 (no cookie
  // forgery path — the server-assigned `dev_local` fallback is loopback-only).
  const noIdentity = await requestWithHost(base, '/overview', { Host: 'clawweb.shared-dev.test' });
  expect(noIdentity.status).toBe(401);
  expect((noIdentity.body as { code?: string }).code).toBe('UNAUTHORIZED');
});

it('emits a one-time warning when a provisioned SSO secret fails to verify a presented cookie (silent-mismatch detection) — never on no-cookie / no-secret / success, and at most once per process', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // A deployment provisions an HMAC secret whose value does not match the
  // browser's IAM signing key (or the token is otherwise un-verifiable). Without
  // a signal the operator sees only silent 401s indistinguishable from "no cookie".
  // The verifier now surfaces this with a single one-time warning — it never logs
  // the cookie, signature, or secret, and an attacker cannot flood it (once per
  // process). Filter the spy by the sentinel marker so unrelated `console.warn`
  // calls (e.g. the background repair poll) do not count.
  const ssoSecretString = createHash('sha256').update('clawweb-insight-sso-verifier').digest('hex');
  const sign = (payload: Record<string, unknown>): string => {
    const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
    const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
    const signature = createHmac('sha256', Buffer.from(ssoSecretString, 'utf8')).update(`${header}.${body}`).digest('base64url');
    return `${header}.${body}.${signature}`;
  };
  const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const mismatchWarnings = (): number =>
    warnSpy.mock.calls.filter((call) => /CLAWWEB_INSIGHT_SSO_SECRET/.test(String(call[0] ?? ''))).length;

  vi.stubEnv('CLAWWEB_INSIGHT_SSO_SECRET', ssoSecretString);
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
  const hostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // A non-loopback request with no SSO cookie is unauthenticated (401) but does
  // NOT warn — no cookie was presented, so there is nothing to "fail to verify".
  const noCookie = await requestWithHost(base, '/overview', { Host: 'clawweb.example.test' });
  expect(noCookie.status).toBe(401);
  expect(mismatchWarnings()).toBe(0);

  // A validly signed cookie is served (200) and does NOT warn.
  const valid = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', sub: 'Example.User' })]));
  expect(valid.status).toBe(200);
  expect(mismatchWarnings()).toBe(0);

  // First failing verification (an unsigned cookie the HMAC verifier rejects)
  // surfaces the one-time warning exactly once.
  const forged = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: '100001' })]));
  expect(forged.status).toBe(401);
  expect(mismatchWarnings()).toBe(1);

  // A second failing verification (a signed-but-expired token) is still 401 but
  // does NOT warn again — the warning fires at most once per process, so a
  // noisy attacker (or a steady stream of mismatched tokens) cannot flood the log.
  const expired = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', exp: Math.floor(Date.now() / 1000) - 60 })]));
  expect(expired.status).toBe(401);
  expect(mismatchWarnings()).toBe(1);

  // A subsequent valid cookie (200) is still served, and still no further warning.
  const validAgain = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', sign({ sno: '100001', sub: 'Example.User' })]));
  expect(validAgain.status).toBe(200);
  expect(mismatchWarnings()).toBe(1);
});

it('does not emit the SSO-mismatch warning when no secret is provisioned — the unsigned cookie is ignored, never a "verification failure"', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // Open follow-up from the approving reviewer: cover the no-secret path. The
  // prior test exercises a *provisioned* secret throughout; this one provisions
  // none (no `vi.stubEnv('CLAWWEB_INSIGHT_SSO_SECRET', ...)`, and an empty
  // `configSources: []` so the YAML path is empty too). Without a secret,
  // `resolveVerifiedSsoCookieIdentity` short-circuits at `!ssoSecretKey`
  // BEFORE the verifier runs, so a presented cookie is simply "not consulted"
  // rather than "failed to verify" — the one-time mismatch warning must never
  // fire (it is unreachable, not merely deduplicated). The request still
  // fail-closes (401) because the unsigned cookie carries no trusted identity
  // on a non-loopback dev host, matching the baseline.
  const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const mismatchWarnings = (): number =>
    warnSpy.mock.calls.filter((call) => /CLAWWEB_INSIGHT_SSO_SECRET/.test(String(call[0] ?? ''))).length;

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
  const hostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // No secret provisioned: a presented (unsigned, un-verifiable) SSO cookie is
  // simply ignored — the caller is unauthenticated (401), and the verifier never
  // reaches the warn path because there is no secret to verify against.
  const presented = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 'Example.User' })]));
  expect(presented.status).toBe(401);
  expect((presented.body as { code?: string }).code).toBe('UNAUTHORIZED');
  expect(mismatchWarnings()).toBe(0);

  // A second such request also never warns (the warn path is unreachable without
  // a secret — not deduplicated, so a steady stream of un-verifiable cookies
  // cannot trip the one-time warning either).
  const again = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: 'admin-1', sub: 'Admin.User' })]));
  expect(again.status).toBe(401);
  expect((again.body as { code?: string }).code).toBe('UNAUTHORIZED');
  expect(mismatchWarnings()).toBe(0);
});

it('emits a one-time delivery-chain advisory when a non-dev cookie-only Insight request is fail-closed with no verifier provisioned (the public runner has no IAM signature verifier; 401 stays, CLAWWEB_INSIGHT_SSO_SECRET / resolveVerifiedInsightPrincipal recover it; never on dev / no-cookie / header-only paths)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // Open follow-up from the auto review: the default startup path (no
  // resolveVerifiedInsightPrincipal) cannot safely verify the unsigned
  // IAM_TOKEN cookie — the public runner has no IAM signature verifier. A non-dev
  // session reaching Insight carrying only the SSO cookie (no ingress-set
  // identity header) is the exact incident form and stays fail-closed (401); the
  // runner surfaces a once-per-process advisory so an operator sees recovery
  // requires provisioning CLAWWEB_INSIGHT_SSO_SECRET (yaml insight.ssoHmacSecret)
  // or wiring resolveVerifiedInsightPrincipal. It never fires on dev (the
  // loopback dev fallback stays the local path), on a no-cookie request, or on a
  // header-only request that the ingress identity already serves.
  const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const noVerifierWarnings = (): number =>
    warnSpy.mock.calls.filter((call) => /no verifier is provisioned/.test(String(call[0] ?? ''))).length;

  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'prod', profile: 'public', config: { auth: { admins: ['admin-1'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;
  const hostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // A non-dev cookie-only session is fail-closed (401) and surfaces the advisory once.
  const cookieOnly = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: '100001', sub: 'Example.User' })]));
  expect(cookieOnly.status).toBe(401);
  expect((cookieOnly.body as { code?: string }).code).toBe('UNAUTHORIZED');
  expect(noVerifierWarnings()).toBe(1);

  // A second such request is still 401 but does NOT advise again — once per process.
  const again = await requestWithHost(base, '/overview', hostHeaders(['IAM_TOKEN', iamTokenCookie({ sno: 'admin-1', sub: 'Admin.User' })]));
  expect(again.status).toBe(401);
  expect((again.body as { code?: string }).code).toBe('UNAUTHORIZED');
  expect(noVerifierWarnings()).toBe(1);

  // A non-dev no-cookie request is 401 and never advises (no cookie was presented).
  const noCookie = await requestWithHost(base, '/overview', { Host: 'clawweb.example.test' });
  expect(noCookie.status).toBe(401);
  expect((noCookie.body as { code?: string }).code).toBe('UNAUTHORIZED');
  expect(noVerifierWarnings()).toBe(1);

  // A non-dev header-only request is served via the ingress identity (200) and never
  // advises — the advisory is unreachable on the served path.
  const headerOnly = await requestWithHost(base, '/overview', { Host: 'clawweb.example.test', 'X-Staff-Id': '100001' });
  expect(headerOnly.status).toBe(200);
  expect(headerOnly.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });
  expect(noVerifierWarnings()).toBe(1);
});

it('resolves the admin gate from every co-present baseline admin channel (X-User-Id account), not just the selected principal, and rejects a staff_id-header admin conflict', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // The baseline `adminAuthMiddleware` granted admin when ANY collected identity
  // candidate matched the roster (`candidates.some(admins.has)`), but its
  // candidate set — `collectIdentityCandidates` — is the narrower admin channel
  // set: the `X-User-Id` header (the account), the `staff_id` cookie, and the
  // IAM_TOKEN `sno`/`sub`. It does NOT collect `X-Staff-Id` (a work id) or the
  // `staff_id` *header* as admin candidates, even though `resolveUserId` trusts
  // both for selecting *whose* data the caller asks for. An edge that injects
  // both `X-Staff-Id` (工号) and `X-User-Id` (账号) — with the roster keyed on the
  // account — must not regress: the owner scope follows the highest-trust single
  // id (`X-Staff-Id`), and the admin gate still checks the co-present `X-User-Id`
  // account so the rostered admin is not dropped (losing `/admin/*` write and
  // `/trend` admin metrics was the regression flagged in review). But a caller
  // cannot smuggle admin by pairing their own `X-Staff-Id` with a rostered
  // admin account sent through the `staff_id` *header* — that header is not a
  // baseline admin channel, so identity-conflict spoofing is rejected. The
  // loopback `dev` identity bypass likewise considers every co-present baseline
  // admin candidate (matching the baseline `isLocalDevAdmin`).
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-account'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;

  // The principal is the highest-trust `X-Staff-Id` (工号 `100001`); the admin gate
  // still fires because the co-present `X-User-Id` (`admin-account`) is the only
  // rostered admin — the gate no longer drops a co-present baseline admin channel.
  const adminByAccount = await fetch(`${base}/overview?ownerUserId=*`, { headers: { 'X-Staff-Id': '100001', 'X-User-Id': 'admin-account' } });
  expect(adminByAccount.status).toBe(200);
  expect(await adminByAccount.json()).toMatchObject({ scope: { userId: '100001', isAdmin: true } });

  // Without the co-present admin header, and with the principal 工号 `100001` not
  // in the roster, the same worker is a non-admin: the principal is checked but
  // misses the roster (`admin-account` is the only rostered admin), so the gate
  // does not invent an admin from a non-rostered work id.
  const nonAdmin = await fetch(`${base}/overview`, { headers: { 'X-Staff-Id': '100001' } });
  expect(nonAdmin.status).toBe(200);
  expect(await nonAdmin.json()).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // The `staff_id` identity *header* is NOT a baseline admin channel — the
  // baseline `adminAuthMiddleware` collects the `staff_id` *cookie*, never the
  // header — so a caller who pairs their own work id (`X-Staff-Id: 100001`)
  // with a rostered admin account delivered through the `staff_id` header must
  // be authenticated as the worker but NOT elevated to admin. The owner scope is
  // the worker, no co-present baseline admin channel matches the roster, and the
  // identity-conflict request is denied admin (on a real route the global
  // `ownerUserId=*` scope would 401); here the verifier mock surfaces the
  // resolved principal so we assert `isAdmin: false` directly.
  const adminByStaffHeader = await fetch(`${base}/overview?ownerUserId=*`, { headers: { 'X-Staff-Id': '100001', staff_id: 'admin-account' } });
  expect(adminByStaffHeader.status).toBe(200);
  expect(await adminByStaffHeader.json()).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // The loopback `dev` identity bypass considers every co-present baseline
  // admin candidate, not only the selected principal (matching the baseline
  // `isLocalDevAdmin`): a co-present `X-User-Id: dev_local` grants admin even when
  // `X-Staff-Id` is the selected principal, so the global scope is reachable.
  const devBypass = await fetch(`${base}/overview?ownerUserId=*`, { headers: { 'X-Staff-Id': '100001', 'X-User-Id': 'dev_local' } });
  expect(devBypass.status).toBe(200);
  expect(await devBypass.json()).toMatchObject({ scope: { userId: '100001', isAdmin: true } });
});

it('does not elevate the staff_id *header* principal to admin when it is the only identity (the baseline admin gate never collects it), so a global query and an admin write both resolve to a non-admin and the real route 401s', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // The prior round excluded the `staff_id` *header* from the *co-present*
  // secondary admin channel, but when no `X-Staff-Id` / `X-User-Id` is present the
  // `staff_id` header is still the *primary* principal and was feeding the admin
  // gate, so a request carrying only `staff_id: <rostered admin account>` was
  // elevated to admin and reached the global `ownerUserId=*` scope. The baseline
  // `resolveUserId` trusts the `staff_id` *header* for owner identity, but the
  // baseline `adminAuthMiddleware` → `collectIdentityCandidates` NEVER collects
  // the `staff_id` *header* for admin (it collects `X-User-Id` header, the
  // `staff_id` *cookie*, and the IAM_TOKEN `sno`/`sub`). The fix separates
  // data-ownership identity from admin-authorization identity: the principal
  // sourced from the `staff_id` header is the owner identity but NOT an admin
  // candidate, so a `staff_id`-only request has no admin-eligible principal and
  // the rostered account stays a non-admin. On the real Insight route that
  // means the global `/overview?ownerUserId=*` query (gated by the actor's
  // `isAdmin` in `resolveOwnerUserId`) and the admin write endpoints
  // (`requireAdmin` / `requireAdminMaintenance`) all return 401; the assembled
  // host's verifier mock surfaces the resolved principal directly so we assert
  // `isAdmin: false` (the same convention as the staff_id-header-as-secondary
  // case above, whose comment notes "on a real route the global `ownerUserId=*`
  // scope would 401").
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-account'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;

  // A request carrying ONLY the `staff_id: admin-account` *header* (no
  // `X-Staff-Id`, no `X-User-Id`, non-loopback host) — `admin-account` is the only
  // rostered admin. The owner identity is `admin-account` (matching baseline
  // `resolveUserId`), but the admin gate has no admin-eligible candidate, so the
  // resolved principal is a non-admin even though the value is rostered: the
  // principal was sourced from the `staff_id` header and is excluded from admin.
  const staffHeaderOnly = await requestWithHost(base, '/overview?ownerUserId=*', { Host: 'insight.example', staff_id: 'admin-account' });
  expect(staffHeaderOnly.status).toBe(200);
  expect(staffHeaderOnly.body).toMatchObject({ scope: { userId: 'admin-account', isAdmin: false } });

  // The `staff_id`-only request is authenticated (200, the owner scope still
  // follows the baseline identity channel) but the admin gate stays closed, so
  // on the real route the global query (`resolveOwnerUserId` 401) and the admin
  // write endpoints (`requireAdmin` 401) would all reject it.
  const staffHeaderNonAdmin = await requestWithHost(base, '/overview', { Host: 'insight.example', staff_id: '100001' });
  expect(staffHeaderNonAdmin.status).toBe(200);
  expect(staffHeaderNonAdmin.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });

  // Contrast blocked too: the `X-Staff-Id` *header* is a baseline identity
  // channel for owner scope but NOT a baseline admin channel (`adminAuthMiddleware`
  // never collects it), so a rostered account delivered ONLY through `X-Staff-Id`
  // cannot elevate the caller — even on a loopback `dev` host the value is not a
  // roster candidate and (not being `dev_local`) triggers no dev bypass, so the
  // global `ownerUserId=*` query that the prior round let through now resolves to a
  // non-admin and the real route 401s in `resolveOwnerUserId`. This matches the
  // baseline, which does not authorize admin via that header.
  const staffIdHeaderOnly = await fetch(`${base}/overview?ownerUserId=*`, { headers: { 'X-Staff-Id': 'admin-account' } });
  expect(staffIdHeaderOnly.status).toBe(200);
  expect(await staffIdHeaderOnly.json()).toMatchObject({ scope: { userId: 'admin-account', isAdmin: false } });
});

it('does not authorize admin via the X-Staff-Id header alone on a non-loopback host either, but still reaches admin through the co-present verified SSO account (review issue: unify admin candidate sources; keep the signature-verified account)', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  // Two regressions flagged in the latest review of the admin gate in
  // `public-bootstrap.ts`. The target (baseline) admin middleware collects
  // `X-User-Id` header, the `staff_id` *cookie*, and the IAM_TOKEN `sno`/`sub` —
  // never the `X-Staff-Id` *header* — so the gate must:
  //   (1) NOT grant admin when a rostered account reaches it only through the
  //       `X-Staff-Id` header (a work id), on a production-shaped (non-loopback)
  //       host; and
  //   (2) STILL grant admin to a legitimate rostered admin whose signed SSO
  //       cookie arrives alongside an edge-injected `X-Staff-Id` work-id header —
  //       the verified SSO account is a baseline admin channel and must be
  //       consulted even when `X-Staff-Id` is the selected owner principal
  //       (the prior round returned a non-admin here, regressing the admin's
  //       global / write access to a 401).
  const ssoSecretString = createHash('sha256').update('clawweb-insight-sso-verifier').digest('hex');
  const sign = (payload: Record<string, unknown>): string => {
    const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
    const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
    const signature = createHmac('sha256', Buffer.from(ssoSecretString, 'utf8')).update(`${header}.${body}`).digest('base64url');
    return `${header}.${body}.${signature}`;
  };
  vi.stubEnv('CLAWWEB_INSIGHT_SSO_SECRET', ssoSecretString);
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Application, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin-account'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/insight/v1`;
  const hostHeaders = (...pairs: ReadonlyArray<readonly [string, string]>): Record<string, string> => ({
    Host: 'clawweb.example.test',
    cookie: cookieHeaderFrom(...pairs),
  });

  // (1) A production-shaped request carrying ONLY `X-Staff-Id: admin-account`
  // (the only rostered admin) reaches the gate through no baseline admin channel —
  // `X-Staff-Id` is the owner identity but not an admin candidate, the host is
  // non-loopback so no dev bypass, and there is no co-present `X-User-Id` / SSO
  // account — so the resolved principal is a non-admin even though the value is
  // rostered. On the real route the global `ownerUserId=*` query and the admin
  // write endpoints would 401.
  const staffIdAlone = await requestWithHost(base, '/overview?ownerUserId=*', { Host: 'clawweb.example.test', 'X-Staff-Id': 'admin-account' });
  expect(staffIdAlone.status).toBe(200);
  expect(staffIdAlone.body).toMatchObject({ scope: { userId: 'admin-account', isAdmin: false } });

  // (2) A legitimate rostered admin carries their own edge work-id header
  // (`X-Staff-Id: 100001`) AND their validly signed SSO cookie whose `sub` account
  // (`admin-account`) is rostered. The owner principal is the work-id header, but
  // the gate consults the co-present verified SSO account (`sub: admin-account`)
  // and grants admin — recovering the global scope and admin write access the
  // prior round wrongly 401ed.
  const adminBySso = await requestWithHost(base, '/overview?ownerUserId=*', { Host: 'clawweb.example.test', 'X-Staff-Id': '100001', ...hostHeaders(['IAM_TOKEN', sign({ sno: '100001', sub: 'admin-account' })]) });
  expect(adminBySso.status).toBe(200);
  expect(adminBySso.body).toMatchObject({ scope: { userId: '100001', isAdmin: true } });

  // Sanity: the same SSO cookie WITHOUT a rostered account (sub is a normal user)
  // keeps the worker a non-admin, so the gate is not opened by a verified-but-
  // unrostered account paired with a work-id header.
  const workerBySso = await requestWithHost(base, '/overview?ownerUserId=*', { Host: 'clawweb.example.test', 'X-Staff-Id': '100001', ...hostHeaders(['IAM_TOKEN', sign({ sno: '100001', sub: 'Example.User' })]) });
  expect(workerBySso.status).toBe(200);
  expect(workerBySso.body).toMatchObject({ scope: { userId: '100001', isAdmin: false } });
});

