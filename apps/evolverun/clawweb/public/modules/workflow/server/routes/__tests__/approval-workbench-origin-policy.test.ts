// @vitest-environment node
import Database from 'better-sqlite3'
import express from 'express'
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, it, vi } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { migrations } from '@avernet/clawweb-shared/server/schema'
import { approvalInputSnapshotDdl } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot'
import { approvalConsumptionColumnDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption'
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js'
import { createApprovalWorkbenchStore } from '../../repositories/approval-workbench-store.js'
import type { ApprovalWorkbenchDetail, ApprovalWorkbenchStore } from '../../services/approval-workbench.js'
import { createApprovalWorkbenchRouter } from '../approval-workbench.js'

type Options = NonNullable<Parameters<typeof createApprovalWorkbenchRouter>[2]>
const trustedOrigin = 'https://approvals.example'
const browserRoutes = [
  ['GET', '/search'],
  ['GET', '/workbench/1'],
  ['POST', '/workbench/1/resolve'],
  ['POST', '/1/resolve/session'],
] as const
const writeRoutes = browserRoutes.filter(([method]) => method === 'POST')
const card: ApprovalWorkbenchDetail = {
  id: 1, flow_id: 'f', node_id: 'n', workflow_id: 'wf', workflow_title: 'Review workflow',
  approval_type: 'review', message: 'Review', card_fields_json: null, approver_ids: '123,456',
  approver_names: 'Reviewer,Second', notification_ids: '789', notification_names: 'Observer',
  approval_policy: 'all', approved_by: '', rejected_by: '', status: 'pending',
  delivery_mode: 'card-web', created_at: 100, resolved_at: null, comment: null,
}
const servers: Server[] = [], connections: SqliteDatabase[] = []
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))))
  await Promise.all(connections.splice(0).map(db => db.close()))
})

async function fixture(options: Options = {}, actualStore?: ApprovalWorkbenchStore) {
  const store = {
    scan: vi.fn<ApprovalWorkbenchStore['scan']>(async before => before ? [] : [card]),
    findWorkbenchById: vi.fn(async () => card),
    findRunStatus: vi.fn(async () => 'running'),
    findLatestCardId: vi.fn(async () => 1),
    resolveActive: vi.fn<NonNullable<ApprovalWorkbenchStore['resolveActive']>>(async (_id, actor) => actor === '123'
      ? { ok: true, status: 'pending', approvedBy: ['123'], rejectedBy: [] }
      : { ok: false, status: 'pending', approvedBy: [], rejectedBy: [], error: '您不是此审批的授权审批人' }),
  }
  const resolvePrincipal = vi.fn(async (req: express.Request) => {
    if (req.get('cookie') === 'session=reviewer') return { userId: '123', isAdmin: false }
    if (req.get('cookie') === 'session=admin') return { userId: '999', isAdmin: true }
    if (req.get('cookie') === 'session=observer') return { userId: '789', isAdmin: false }
    if (req.get('cookie') === 'session=outsider') return { userId: '888', isAdmin: false }
    return null
  })
  const app = express()
  app.use(express.json())
  // A permissive host CORS response is not authorization for ambient cookies.
  app.use((_req, res, next) => {
    res.setHeader('Access-Control-Allow-Origin', trustedOrigin)
    res.setHeader('Access-Control-Allow-Credentials', 'true')
    next()
  })
  app.use('/api/approval', createApprovalWorkbenchRouter(actualStore ?? store, resolvePrincipal, {
    trustedOrigins: [trustedOrigin], ...options,
  }))
  const legacyReached = vi.fn()
  app.use('/api/approval', (_req, res) => { legacyReached(); res.sendStatus(418) })
  const server = app.listen(0, '127.0.0.1')
  servers.push(server)
  await new Promise<void>(resolve => server.once('listening', resolve))
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval`
  const request = (method: 'GET' | 'POST', path: string, headers: Record<string, string> = {}, body: unknown = { action: 'approve' }) => fetch(`${base}${path}`, {
    method, headers: { cookie: 'session=reviewer', 'content-type': 'application/json', ...headers },
    ...(method === 'POST' ? { body: JSON.stringify(body) } : {}),
  })
  return { request, store, resolvePrincipal, legacyReached, app }
}

function expectNoStoreCalls(store: Awaited<ReturnType<typeof fixture>>['store']) {
  for (const method of Object.values(store)) expect(method).not.toHaveBeenCalled()
}

it.each(['same-site', 'cross-site'])('defaults to denying %s even with an exact trusted origin, cookie session and CORS', async fetchSite => {
  const { request, store, resolvePrincipal, legacyReached } = await fixture()
  for (const [method, path] of browserRoutes) {
    const response = await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': fetchSite })
    expect(response.status, `${method} ${path}`).toBe(403)
    expect(response.headers.get('access-control-allow-origin')).toBe(trustedOrigin)
  }
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
  expect(legacyReached).not.toHaveBeenCalled()
})

it.each(['same-site', 'cross-site'])('requires both the exact trusted origin and synchronous true hook for %s on every browser endpoint', async fetchSite => {
  const allowTrustedCrossOrigin = vi.fn((_req: express.Request) => true)
  const { request, store, resolvePrincipal, legacyReached, app } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes) {
    const response = await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': fetchSite })
    expect(response.status, `${method} ${path}`).toBe(200)
    expect(response.headers.get('cache-control')).toBe('no-store')
    if (path === '/search') expect(await response.json()).toMatchObject({ items: [{ cardId: 1 }] })
    if (path === '/workbench/1') expect(await response.json()).toMatchObject({ id: 1, canAct: true, notificationIds: ['789'] })
  }
  expect(allowTrustedCrossOrigin).toHaveBeenCalledTimes(4)
  expect(resolvePrincipal).toHaveBeenCalledTimes(4)
  for (const [index, [req]] of allowTrustedCrossOrigin.mock.calls.entries()) {
    expect(req.app).toBe(app)
    expect(req.get('origin')).toBe(trustedOrigin)
    expect(req.get('sec-fetch-site')).toBe(fetchSite)
    // Identity receives the same Express Request, without metadata rewriting.
    expect(resolvePrincipal.mock.calls[index][0]).toBe(req)
  }
  expect(store.findWorkbenchById).toHaveBeenCalledWith(1)
  expect(store.resolveActive).toHaveBeenCalledTimes(2)
  expect(store.resolveActive).toHaveBeenCalledWith(1, '123', 'approve', undefined)
  expect(legacyReached).not.toHaveBeenCalled()
})

it.each([
  { name: 'false', callback: () => false },
  { name: 'throw', callback: () => { throw new Error('verification unavailable') } },
  { name: 'truthy string', callback: () => 'true' },
  { name: 'truthy number', callback: () => 1 },
  { name: 'boxed boolean', callback: () => new Boolean(true) },
  { name: 'async true', callback: () => Promise.resolve(true) },
])('fails closed when the host hook returns $name, before identity or storage', async ({ callback }) => {
  const allowTrustedCrossOrigin = vi.fn(callback as (req: express.Request) => boolean)
  const { request, store, resolvePrincipal, legacyReached } = await fixture({ allowTrustedCrossOrigin })
  for (const fetchSite of ['same-site', 'cross-site']) for (const [method, path] of browserRoutes) {
    expect((await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': fetchSite })).status, `${fetchSite} ${path}`).toBe(403)
  }
  expect(allowTrustedCrossOrigin).toHaveBeenCalledTimes(8)
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
  expect(legacyReached).not.toHaveBeenCalled()
})

it.each(['Promise', 'thenable'] as const)('denies a rejected %s without an unhandledRejection or reaching identity/storage', async kind => {
  const rejected = vi.fn(), unhandledRejection = vi.fn(), hookCalled = vi.fn()
  // Do not wrap the returned Promise in vi.fn: spies may observe rejections themselves.
  const allowTrustedCrossOrigin = ((_req: express.Request) => {
    hookCalled()
    const error = new Error('async host verification is unsupported')
    if (kind === 'Promise') {
      rejected()
      return Promise.reject(error)
    }
    return {
      then(_resolve: unknown, reject: (reason: Error) => void) {
        queueMicrotask(() => { rejected(); reject(error) })
      },
    }
  }) as unknown as NonNullable<Options['allowTrustedCrossOrigin']>
  const { request, store, resolvePrincipal, legacyReached } = await fixture({ allowTrustedCrossOrigin })
  process.on('unhandledRejection', unhandledRejection)
  try {
    for (const fetchSite of ['same-site', 'cross-site']) for (const [method, path] of browserRoutes) {
      expect((await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': fetchSite })).status, `${fetchSite} ${path}`).toBe(403)
    }
    // Let rejection events surface before removing the listener or ending the test.
    await new Promise<void>(resolve => setImmediate(resolve))
    expect(rejected).toHaveBeenCalledTimes(8)
    expect(unhandledRejection).not.toHaveBeenCalled()
    expect(hookCalled).toHaveBeenCalledTimes(8)
    expect(resolvePrincipal).not.toHaveBeenCalled()
    expectNoStoreCalls(store)
    expect(legacyReached).not.toHaveBeenCalled()
  } finally {
    process.off('unhandledRejection', unhandledRejection)
  }
})

it.each([
  'https://untrusted.example', 'null', '', 'not-an-origin', `${trustedOrigin}/`,
  `${trustedOrigin}:443`, 'https://APPROVALS.example', `${trustedOrigin}.untrusted.example`,
])('rejects non-exact or untrusted Origin %s before invoking hook, identity or storage', async origin => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store, resolvePrincipal } = await fixture({ allowTrustedCrossOrigin })
  for (const fetchSite of ['same-origin', 'same-site', 'cross-site']) for (const [method, path] of browserRoutes) {
    expect((await request(method, path, { origin, 'sec-fetch-site': fetchSite })).status, `${fetchSite} ${path}`).toBe(403)
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
})

it.each([undefined, 'same-origin', 'none', 'same-site', 'cross-site'])('never authorizes a session write without Origin, Fetch-Site=%s', async fetchSite => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store, resolvePrincipal } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of writeRoutes) {
    expect((await request(method, path, fetchSite === undefined ? {} : { 'sec-fetch-site': fetchSite })).status).toBe(403)
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
})

it.each(['same-site', 'cross-site'])('never authorizes a read without Origin using the hook, Fetch-Site=%s', async fetchSite => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store, resolvePrincipal } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes.filter(([method]) => method === 'GET')) {
    expect((await request(method, path, { 'sec-fetch-site': fetchSite })).status).toBe(403)
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
})

it.each(['', 'unknown', 'SAME-SITE', 'same-site, cross-site'])('rejects unknown Fetch-Site %s without calling the hook', async fetchSite => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store, resolvePrincipal } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes) {
    expect((await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': fetchSite })).status).toBe(403)
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
})

it('keeps same-origin, navigation reads and metadata-free local behavior independent of the hook', async () => {
  const allowTrustedCrossOrigin = vi.fn(() => { throw new Error('not applicable') })
  const { request } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes) {
    for (const headers of [{ origin: trustedOrigin }, { origin: trustedOrigin, 'sec-fetch-site': 'same-origin' }]) {
      expect((await request(method, path, headers)).status, `${method} ${path}`).toBe(200)
    }
    for (const headers of [{}, { 'sec-fetch-site': 'same-origin' }, { 'sec-fetch-site': 'none' }, { origin: trustedOrigin, 'sec-fetch-site': 'none' }]) {
      expect((await request(method, path, headers)).status, `${method} ${path}`).toBe(method === 'GET' ? 200 : 403)
    }
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
})

it('does not let a true hook trust an origin excluded by an explicit empty list', async () => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store, resolvePrincipal } = await fixture({ publicBaseUrl: trustedOrigin, trustedOrigins: [], allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes) {
    expect((await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': 'cross-site' })).status).toBe(403)
  }
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
  expect(resolvePrincipal).not.toHaveBeenCalled()
  expectNoStoreCalls(store)
})

it('retains host-authenticated opt-in POST search without applying the browser exception', async () => {
  const allowTrustedCrossOrigin = vi.fn(() => { throw new Error('not applicable') })
  const { request } = await fixture({ allowGet: false, allowPost: true, trustedOrigins: [], allowTrustedCrossOrigin })
  expect((await request('POST', '/search', {}, {})).status).toBe(200)
  expect((await request('POST', '/search', { cookie: '' }, {})).status).toBe(401)
  expect(allowTrustedCrossOrigin).not.toHaveBeenCalled()
})

it('still returns 401 for every browser endpoint when trusted cross-origin transport has no verified identity', async () => {
  const allowTrustedCrossOrigin = vi.fn(() => true)
  const { request, store } = await fixture({ allowTrustedCrossOrigin })
  for (const [method, path] of browserRoutes) {
    const response = await request(method, path, { origin: trustedOrigin, 'sec-fetch-site': 'cross-site', cookie: '', 'x-user-id': '123', 'x-admin': 'true' })
    expect(response.status, `${method} ${path}`).toBe(401)
  }
  expectNoStoreCalls(store)
})

it('keeps server-verified scope, detail visibility and real-approver checks after the cross-origin hook', async () => {
  const { request, store } = await fixture({ allowTrustedCrossOrigin: () => true })
  const headers = { origin: trustedOrigin, 'sec-fetch-site': 'same-site', 'x-admin': 'true' }
  expect((await request('GET', '/search?scope=all', headers)).status).toBe(403)
  expect((await request('GET', '/search?empId=456', headers)).status).toBe(403)
  expect(store.scan).not.toHaveBeenCalled()
  expect((await request('GET', '/workbench/1', { ...headers, cookie: 'session=outsider' })).status).toBe(403)
  const admin = await request('GET', '/workbench/1', { ...headers, cookie: 'session=admin' })
  expect(admin.status).toBe(200)
  expect(await admin.json()).toMatchObject({ canAct: false })
  expect((await request('GET', '/search?scope=all', { ...headers, cookie: 'session=admin' })).status).toBe(200)
  for (const [method, path] of writeRoutes) for (const cookie of ['session=admin', 'session=observer']) {
    expect((await request(method, path, { ...headers, cookie }, { action: 'approve', empId: '123' })).status).toBe(403)
  }
  expect(store.resolveActive).not.toHaveBeenCalledWith(1, '123', 'approve', undefined)
})

it.each(writeRoutes)('preserves transactional/current-card conflicts on %s %s with the real store', async (method, path) => {
  const raw = new Database(':memory:'), db = new SqliteDatabase(raw)
  connections.push(db)
  for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl))
  raw.exec(db.dialect.renderDdl(approvalConsumptionColumnDdl))
  for (const ddl of approvalInputSnapshotDdl) raw.exec(db.dialect.renderDdl(ddl))
  raw.exec("CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT, status TEXT); INSERT INTO flow_runs VALUES ('f',NULL,NULL,'running')")
  const repo = new ApprovalCardRepository(db)
  const id = await repo.create({ flowId: 'f', nodeId: 'n', workflowId: 'wf', approverIds: ['123', '456'], approvalPolicy: 'all', notificationIds: ['789'], notificationNames: ['Observer'] })
  expect(id).toBe(1)
  const transaction = vi.spyOn(db, 'transaction')
  const { request, legacyReached } = await fixture({ allowTrustedCrossOrigin: () => true }, createApprovalWorkbenchStore(db))
  const headers = { origin: trustedOrigin, 'sec-fetch-site': 'cross-site' }
  const read = () => raw.prepare('SELECT * FROM approval_cards WHERE id=?').get(id)
  const before = read()
  expect(before).toMatchObject({ notification_ids: '789', notification_names: 'Observer' })
  for (const cookie of ['session=admin', 'session=observer']) {
    expect((await request(method, path, { ...headers, cookie }, { action: 'approve', empId: '123' })).status).toBe(403)
    expect(read()).toEqual(before)
  }
  raw.exec("UPDATE flow_runs SET status='cancelled'")
  expect((await request(method, path, headers)).status).toBe(409)
  expect(read()).toEqual(before)
  raw.exec("UPDATE flow_runs SET status='running'")
  expect((await request(method, path, headers, { action: 'approve', comment: 'checked' })).status).toBe(200)
  const voted = read()
  expect(voted).toMatchObject({ approved_by: '123', status: 'pending', comment: 'checked', notification_ids: '789', notification_names: 'Observer' })
  expect((await request(method, path, headers, { action: 'reject' })).status).toBe(409)
  expect(read()).toEqual(voted)
  await repo.create({ flowId: 'f', nodeId: 'n', workflowId: 'wf', approverIds: ['123'] })
  expect((await request(method, path, headers)).status).toBe(409)
  expect(read()).toEqual(voted)
  expect(transaction).toHaveBeenCalledTimes(6)
  expect(legacyReached).not.toHaveBeenCalled()
})
