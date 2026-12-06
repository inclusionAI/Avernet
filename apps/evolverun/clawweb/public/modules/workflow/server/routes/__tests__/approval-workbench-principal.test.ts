// @vitest-environment node
import express from 'express'
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ApprovalPrincipal, ApprovalWorkbenchStore } from '../../services/approval-workbench.js'
import { createApprovalWorkbenchRouter } from '../approval-workbench.js'

type Options = NonNullable<Parameters<typeof createApprovalWorkbenchRouter>[2]>
type ResolvePrincipal = Parameters<typeof createApprovalWorkbenchRouter>[1]
const origin = 'https://workbench.example'
const servers: Server[] = []
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))))
})

async function fixture(resolve: ResolvePrincipal, options: Options = {}) {
  const resolvePrincipal = vi.fn(resolve)
  const scan = vi.fn<ApprovalWorkbenchStore['scan']>(async () => [])
  const findWorkbenchById = vi.fn<NonNullable<ApprovalWorkbenchStore['findWorkbenchById']>>(async () => null)
  const resolveActive = vi.fn<NonNullable<ApprovalWorkbenchStore['resolveActive']>>(async () => ({
    ok: true, status: 'approved', approvedBy: ['00123'], rejectedBy: [],
  }))
  const app = express()
  app.use('/api/approval', createApprovalWorkbenchRouter({ scan, findWorkbenchById, resolveActive }, resolvePrincipal, {
    publicBaseUrl: origin, ...options,
  }))
  const server = app.listen(0, '127.0.0.1')
  servers.push(server)
  await new Promise<void>(resolve => server.once('listening', resolve))
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval/principal`
  const request = (headers: Record<string, string> = {}, method = 'GET') => fetch(url, { method, headers })
  return { request, resolvePrincipal, scan, findWorkbenchById, resolveActive }
}

function expectNoStoreAccess(f: Awaited<ReturnType<typeof fixture>>) {
  expect(f.scan).not.toHaveBeenCalled()
  expect(f.findWorkbenchById).not.toHaveBeenCalled()
  expect(f.resolveActive).not.toHaveBeenCalled()
}

describe('approval workbench principal', () => {
  it.each([false, true])('returns only the verified principal with isAdmin=%s, without touching approval data', async isAdmin => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin, secret: 'server-only' }))
    const response = await f.request({ Origin: origin, 'Sec-Fetch-Site': 'same-origin', 'X-User-Id': 'spoofed' })
    expect(response.status).toBe(200)
    expect(response.headers.get('cache-control')).toBe('no-store')
    expect(await response.json()).toEqual({ userId: '00123', isAdmin })
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1)
    expectNoStoreAccess(f)
  })

  it('resolves identity and current roles on each request rather than caching an administrator response', async () => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin: true }))
    expect(await (await f.request()).json()).toEqual({ userId: '00123', isAdmin: true })
    f.resolvePrincipal.mockResolvedValueOnce({ userId: '00123', isAdmin: false })
    const response = await f.request()
    expect(response.headers.get('cache-control')).toBe('no-store')
    expect(await response.json()).toEqual({ userId: '00123', isAdmin: false })
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(2)
    expectNoStoreAccess(f)
  })

  it('uses the existing exact trusted-origin configuration for this endpoint', async () => {
    const alternate = 'https://portal.example'
    const f = await fixture(async () => ({ userId: '00123', isAdmin: false }), { trustedOrigins: [alternate] })
    expect((await f.request({ Origin: alternate, 'Sec-Fetch-Site': 'same-origin' })).status).toBe(200)
    expect((await f.request({ Origin: origin, 'Sec-Fetch-Site': 'same-origin' })).status).toBe(403)
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1)
    expectNoStoreAccess(f)
  })

  it.each<ApprovalPrincipal | null>([null, { userId: '', isAdmin: true }, { userId: ' \t ', isAdmin: true }])('rejects missing or blank verified identities: %j', async principal => {
    const f = await fixture(async () => principal)
    const response = await f.request({ 'X-User-Id': 'admin', 'X-Admin': 'true', cookie: 'userId=admin' })
    expect(response.status).toBe(401)
    expect(response.headers.get('cache-control')).toBe('no-store')
    expect(await response.json()).toEqual({ code: 'UNAUTHENTICATED', message: '请先登录' })
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1)
    expectNoStoreAccess(f)
  })

  it('fails closed without leaking resolver failures or downgrading an unavailable role lookup to a member', async () => {
    const f = await fixture(async () => { throw new Error('private role service failure') })
    const response = await f.request()
    expect(response.status).toBe(503)
    expect(response.headers.get('cache-control')).toBe('no-store')
    expect(await response.json()).toEqual({ code: 'UNAVAILABLE', message: '审批身份暂不可用' })
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1)
    expectNoStoreAccess(f)
  })

  it.each([
    { origin: 'https://untrusted.example', site: 'same-origin' },
    { origin, site: 'same-site' },
    { origin, site: 'cross-site' },
  ])('checks the existing browser-origin guard before identity resolution: %j', async ({ origin, site }) => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin: true }))
    const response = await f.request({ Origin: origin, 'Sec-Fetch-Site': site })
    expect(response.status).toBe(403)
    expect(await response.json()).toEqual({ message: '审批请求来源不可信' })
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expectNoStoreAccess(f)
  })

  it.each(['none', 'same-origin'])('shares the existing read policy for %s metadata without an Origin', async site => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin: false }))
    expect((await f.request({ 'Sec-Fetch-Site': site })).status).toBe(200)
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1)
    expectNoStoreAccess(f)
  })

  it('is not exposed when browser GET routes are disabled, even when POST search is enabled', async () => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin: true }), { allowGet: false, allowPost: true })
    expect((await f.request()).status).toBe(404)
    expect((await f.request({}, 'POST')).status).toBe(404)
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expectNoStoreAccess(f)
  })

  it('does not expose a POST principal route when browser reads are enabled', async () => {
    const f = await fixture(async () => ({ userId: '00123', isAdmin: true }), { allowGet: true })
    expect((await f.request({}, 'POST')).status).toBe(404)
    expect(f.resolvePrincipal).not.toHaveBeenCalled()
    expectNoStoreAccess(f)
  })
})
