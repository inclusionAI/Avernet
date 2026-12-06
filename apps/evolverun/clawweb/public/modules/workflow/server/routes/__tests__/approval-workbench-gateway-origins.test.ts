// @vitest-environment node
import express, { type Request } from 'express'
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ApprovalWorkbenchDetail, ApprovalWorkbenchStore } from '../../services/approval-workbench.js'
import { createApprovalWorkbenchRouter } from '../approval-workbench.js'
import { isTrustedApprovalGatewayOrigin } from '../approval-workbench-gateway-origin.js'

type Options = NonNullable<Parameters<typeof createApprovalWorkbenchRouter>[2]>
const origin = 'https://workbench.example'
const trustedOrigins = new Set([origin])
const routes = [
  ['GET', '/principal'], ['GET', '/search'], ['GET', '/workbench/1'],
  ['POST', '/workbench/1/resolve'], ['POST', '/1/resolve/session'],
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

async function fixture(options: Options = {}, authenticated = true) {
  const resolvePrincipal = vi.fn(async () => authenticated ? { userId: '123', isAdmin: false } : null)
  const resolveActive = vi.fn<NonNullable<ApprovalWorkbenchStore['resolveActive']>>(async () => ({
    ok: true, status: 'approved', approvedBy: ['123'], rejectedBy: [],
  }))
  const store: ApprovalWorkbenchStore = {
    scan: async before => before ? [] : [card],
    findWorkbenchById: async () => card,
    findRunStatus: async () => 'waiting',
    findLatestCardId: async () => card.id,
    resolveActive,
  }
  const app = express()
  app.use(express.json())
  app.use('/api/approval', createApprovalWorkbenchRouter(store, resolvePrincipal, {
    trustedOrigins: [origin], ...options,
  }))
  const server = app.listen(0, '127.0.0.1')
  servers.push(server)
  await new Promise<void>(resolve => server.once('listening', resolve))
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval`
  const request = (method: 'GET' | 'POST', path: string, headers: Record<string, string>, body = { action: 'approve' }) => fetch(`${base}${path}`, {
    method, headers: { 'content-type': 'application/json', ...headers },
    ...(method === 'POST' ? { body: JSON.stringify(body) } : {}),
  })
  return { request, resolvePrincipal, resolveActive }
}

const crossHeaders = (site = 'cross-site') => ({ origin, 'sec-fetch-site': site })

describe('bounded gateway origin exception', () => {
  it.each(['same-site', 'cross-site'])('requires an explicit host policy for %s reads and both writes', async site => {
    const f = await fixture()
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders(site))).status).toBe(403)
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it.each(['same-site', 'cross-site'])('permits %s only with exact origin and true policy, without rewriting headers', async site => {
    const policy = vi.fn((req: Request) => {
      expect(req.get('origin')).toBe(origin)
      expect(req.get('sec-fetch-site')).toBe(site)
      return true
    })
    const f = await fixture({ allowGatewayCrossOrigin: policy })
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders(site))).status).toBe(200)
    expect(policy).toHaveBeenCalledTimes(routes.length)
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(routes.length)
    expect(f.resolveActive).toHaveBeenCalledTimes(2)
    expect(f.resolveActive).toHaveBeenCalledWith(1, '123', 'approve', undefined)
  })

  it.each([false, undefined, null, 1, 'true', {}])('does not treat a truthy/non-boolean host result as authorization: %j', async value => {
    const policy = vi.fn(() => value as boolean)
    const f = await fixture({ allowGatewayCrossOrigin: policy })
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders())).status).toBe(403)
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it('fails closed when the host policy throws', async () => {
    const f = await fixture({ allowGatewayCrossOrigin: () => { throw new Error('verification unavailable') } })
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders())).status).toBe(403)
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it.each([undefined, '', 'null', 'https://untrusted.example', `${origin}/`, `${origin}:443`])('rejects missing/non-exact cross-origin sources before the callback: %s', async value => {
    const policy = vi.fn(() => true)
    const f = await fixture({ allowGatewayCrossOrigin: policy })
    const headers: Record<string, string> = { 'sec-fetch-site': 'cross-site' }
    if (value !== undefined) headers.origin = value
    for (const [method, path] of routes) expect((await f.request(method, path, headers)).status).toBe(403)
    expect(policy).not.toHaveBeenCalled()
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it.each([undefined, 'same-origin', 'none', '', 'unknown', 'cross-site, same-origin'])('does not apply the gateway exception without defined cross-site/same-site metadata: %s', site => {
    const policy = vi.fn(() => true)
    const req = { get: (key: string) => key === 'origin' ? origin : site } as Request
    expect(isTrustedApprovalGatewayOrigin(req, trustedOrigins, policy)).toBe(false)
    expect(policy).not.toHaveBeenCalled()
  })

  it.each([
    { site: undefined, read: 200, write: 200 },
    { site: 'same-origin', read: 200, write: 200 },
    { site: 'none', read: 200, write: 403 },
    { site: 'unknown', read: 403, write: 403 },
  ])('preserves the existing default path for metadata $site', async ({ site, read, write }) => {
    const policy = vi.fn(() => { throw new Error('not an eligible gateway request') })
    const f = await fixture({ allowGatewayCrossOrigin: policy })
    const headers: Record<string, string> = { origin }
    if (site !== undefined) headers['sec-fetch-site'] = site
    for (const [method, path] of routes) expect((await f.request(method, path, headers)).status).toBe(method === 'GET' ? read : write)
    expect(policy).not.toHaveBeenCalled()
  })

  it('does not replace an empty explicit allowlist with a true policy', async () => {
    const policy = vi.fn(() => true)
    const f = await fixture({ trustedOrigins: [], allowGatewayCrossOrigin: policy })
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders())).status).toBe(403)
    expect(policy).not.toHaveBeenCalled()
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
  })

  it('never substitutes the gateway policy for authenticated principal resolution', async () => {
    const f = await fixture({ allowGatewayCrossOrigin: () => true }, false)
    for (const [method, path] of routes) expect((await f.request(method, path, crossHeaders())).status).toBe(401)
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(routes.length)
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it.each(['same-origin', 'cross-site'])('requires JSON Content-Type on both %s session actions', async site => {
    const f = await fixture({ allowGatewayCrossOrigin: () => true })
    for (const path of ['/workbench/1/resolve', '/1/resolve/session']) {
      for (const contentType of ['', 'text/plain', 'application/x-www-form-urlencoded', 'application/problem+json']) {
        const response = await f.request('POST', path, { ...crossHeaders(site), 'content-type': contentType })
        expect(response.status).toBe(415)
      }
    }
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expect(f.resolveActive).not.toHaveBeenCalled()
  })

  it('accepts JSON with charset without weakening existing body validation', async () => {
    const f = await fixture({ allowGatewayCrossOrigin: () => true })
    for (const path of ['/workbench/1/resolve', '/1/resolve/session']) {
      const headers = { ...crossHeaders(), 'content-type': 'application/json; charset=utf-8' }
      expect((await f.request('POST', path, headers, { action: 'approve' })).status).toBe(200)
      expect((await f.request('POST', path, headers, { action: 'invalid' })).status).toBe(400)
    }
    expect(f.resolveActive).toHaveBeenCalledTimes(2)
  })
})
