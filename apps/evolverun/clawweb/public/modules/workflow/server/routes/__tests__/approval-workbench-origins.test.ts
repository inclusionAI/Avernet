import express from 'express'
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, it, vi } from 'vitest'
import type { ApprovalWorkbenchDetail, ApprovalWorkbenchStore } from '../../services/approval-workbench.js'
import { createApprovalWorkbenchRouter } from '../approval-workbench.js'

type Options = NonNullable<Parameters<typeof createApprovalWorkbenchRouter>[2]>
type BrowserCase = { name: string; headers: Record<string, string>; read: number; write: number }

const canonical = 'https://workbench.example'
const publicBaseUrl = `${canonical}/clawweb/`
const alternate = 'https://approvals.example'
const local = 'http://localhost:5173'
const routes = [
  ['GET', '/search'],
  ['GET', '/workbench/1'],
  ['POST', '/workbench/1/resolve'],
  ['POST', '/1/resolve/session'],
] as const
const card: ApprovalWorkbenchDetail = {
  id: 1, flow_id: 'f', node_id: 'n', workflow_id: 'wf', workflow_title: 'Review workflow',
  approval_type: 'review', message: 'Review', card_fields_json: null, approver_ids: '123',
  approver_names: null, approval_policy: 'any', approved_by: '', rejected_by: '',
  status: 'pending', delivery_mode: 'card-web', created_at: 100, resolved_at: null, comment: null,
}
const servers: Server[] = []
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))))
})

async function fixture(options: Options) {
  const resolvePrincipal = vi.fn(async (req: express.Request) => req.get('cookie') === 'session=reviewer'
    ? { userId: '123', isAdmin: false } : null)
  const resolveActive = vi.fn<NonNullable<ApprovalWorkbenchStore['resolveActive']>>(async () => ({
    ok: true, status: 'approved', approvedBy: ['123'], rejectedBy: [],
  }))
  const store: ApprovalWorkbenchStore = {
    scan: async before => before ? [] : [card],
    findWorkbenchById: async id => id === card.id ? card : null,
    resolveActive,
  }
  const app = express()
  app.use(express.json())
  app.use('/api/approval', createApprovalWorkbenchRouter(store, resolvePrincipal, options))
  const server = app.listen(0, '127.0.0.1')
  servers.push(server)
  await new Promise<void>(resolve => server.once('listening', resolve))
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval`
  const request = (method: 'GET' | 'POST', path: string, headers: Record<string, string> = {}, body: unknown = { action: 'approve' }) => fetch(`${base}${path}`, {
    method,
    headers: { cookie: 'session=reviewer', 'content-type': 'application/json', ...headers },
    ...(method === 'POST' ? { body: JSON.stringify(body) } : {}),
  })
  return { request, resolvePrincipal, resolveActive }
}

const browserCases: BrowserCase[] = [
  { name: 'allowlisted alternate with same-origin metadata', headers: { origin: alternate, 'sec-fetch-site': 'same-origin' }, read: 200, write: 200 },
  { name: 'allowlisted HTTP origin and non-default port without metadata', headers: { origin: local }, read: 200, write: 200 },
  { name: 'allowlisted origin with navigation metadata', headers: { origin: alternate, 'sec-fetch-site': 'none' }, read: 200, write: 403 },
  { name: 'allowlisted origin with same-site metadata', headers: { origin: alternate, 'sec-fetch-site': 'same-site' }, read: 403, write: 403 },
  { name: 'allowlisted origin with cross-site metadata', headers: { origin: alternate, 'sec-fetch-site': 'cross-site' }, read: 403, write: 403 },
  { name: 'missing origin and metadata', headers: {}, read: 200, write: 403 },
  { name: 'missing origin with same-origin metadata', headers: { 'sec-fetch-site': 'same-origin' }, read: 200, write: 403 },
  { name: 'missing origin with navigation metadata', headers: { 'sec-fetch-site': 'none' }, read: 200, write: 403 },
  { name: 'missing origin with cross-site metadata', headers: { 'sec-fetch-site': 'cross-site' }, read: 403, write: 403 },
  { name: 'null origin', headers: { origin: 'null' }, read: 403, write: 403 },
  { name: 'empty origin', headers: { origin: '' }, read: 403, write: 403 },
  { name: 'malformed origin', headers: { origin: 'not-an-origin' }, read: 403, write: 403 },
  { name: 'origin with a path', headers: { origin: `${alternate}/` }, read: 403, write: 403 },
  { name: 'unrelated origin with same-origin metadata', headers: { origin: 'https://unrelated.example', 'sec-fetch-site': 'same-origin' }, read: 403, write: 403 },
  { name: 'canonical origin omitted from explicit list', headers: { origin: canonical, 'sec-fetch-site': 'same-origin' }, read: 403, write: 403 },
]

it.each(browserCases)('guards reads and both session actions: $name', async ({ headers, read, write }) => {
  const { request, resolvePrincipal, resolveActive } = await fixture({ publicBaseUrl, trustedOrigins: [alternate, local] as const })
  for (const [method, path] of routes) {
    expect((await request(method, path, headers)).status, `${method} ${path}`).toBe(method === 'GET' ? read : write)
  }
  expect(resolvePrincipal).toHaveBeenCalledTimes((read === 200 ? 2 : 0) + (write === 200 ? 2 : 0))
  expect(resolveActive).toHaveBeenCalledTimes(write === 200 ? 2 : 0)
  if (write === 200) expect(resolveActive).toHaveBeenCalledWith(1, '123', 'approve', undefined)
})

it('defaults to the exact canonical origin when trustedOrigins is absent', async () => {
  const { request } = await fixture({ publicBaseUrl })
  for (const [method, path] of routes) {
    expect((await request(method, path, { origin: canonical })).status, `${method} ${path}`).toBe(200)
    expect((await request(method, path, { origin: alternate })).status, `${method} ${path}`).toBe(403)
  }
})

it('treats an empty explicit list as authoritative', async () => {
  const { request } = await fixture({ publicBaseUrl, trustedOrigins: [] })
  for (const [method, path] of routes) {
    expect((await request(method, path, { origin: canonical })).status, `${method} ${path}`).toBe(403)
    expect((await request(method, path)).status, `${method} ${path}`).toBe(method === 'GET' ? 200 : 403)
  }
})

it('keeps the canonical approval link when the explicit list uses another origin', async () => {
  const { request } = await fixture({ publicBaseUrl, trustedOrigins: [alternate] })
  const response = await request('GET', '/search', { origin: alternate })
  expect(response.status).toBe(200)
  expect(await response.json()).toMatchObject({ items: [{ approvalUrl: `${canonical}/clawweb/approval/1` }] })
})

it('leaves opt-in POST search under host authentication, not browser origin checks', async () => {
  const { request, resolveActive } = await fixture({ allowGet: false, allowPost: true, trustedOrigins: [] })
  expect((await request('POST', '/search', {}, {})).status).toBe(200)
  expect((await request('POST', '/search', { cookie: '' }, {})).status).toBe(401)
  expect(resolveActive).not.toHaveBeenCalled()
})

it.each([
  { name: 'string rather than array', value: alternate, location: 'trustedOrigins:' },
  { name: 'object rather than array', value: { origin: alternate }, location: 'trustedOrigins:' },
  { name: 'null rather than array', value: null, location: 'trustedOrigins:' },
  { name: 'non-string entry', value: [alternate, 42], location: 'trustedOrigins[1]:' },
  { name: 'wildcard', value: ['*'], location: 'trustedOrigins[0]:' },
  { name: 'wildcard hostname', value: ['https://*.example'], location: 'trustedOrigins[0]:' },
  { name: 'malformed URL', value: ['not-an-origin'], location: 'trustedOrigins[0]:' },
  { name: 'opaque origin', value: ['null'], location: 'trustedOrigins[0]:' },
  { name: 'non-HTTP scheme', value: ['ftp://approvals.example'], location: 'trustedOrigins[0]:' },
  { name: 'non-canonical hostname', value: ['https://APPROVALS.example'], location: 'trustedOrigins[0]:' },
  { name: 'explicit default port', value: [`${alternate}:443`], location: 'trustedOrigins[0]:' },
  { name: 'trailing slash', value: [`${alternate}/`], location: 'trustedOrigins[0]:' },
  { name: 'path', value: [`${alternate}/approval`], location: 'trustedOrigins[0]:' },
  { name: 'query', value: [`${alternate}?x=1`], location: 'trustedOrigins[0]:' },
  { name: 'fragment', value: [`${alternate}#top`], location: 'trustedOrigins[0]:' },
  { name: 'credentials', value: ['https://user@approvals.example'], location: 'trustedOrigins[0]:' },
])('rejects invalid explicit configuration at router creation: $name', ({ value, location }) => {
  expect(() => createApprovalWorkbenchRouter({ scan: async () => [] }, async () => null, {
    publicBaseUrl, trustedOrigins: value as Options['trustedOrigins'],
  })).toThrow(`Invalid approval workbench ${location} expected an`)
})
