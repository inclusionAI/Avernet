import { afterEach, describe, expect, it, vi } from 'vitest'
import { bindingManagement } from '../binding-management'
import { api } from '../client'

vi.mock('../../hooks/useClientUser', () => ({ getClientUser: () => null }))

const wf = 'wf/1'
const workflow = '/api/workflows/wf%2F1'
const base = `${workflow}/binding-management`
const permissions = `${base}/permissions`
const access = { canView: 1, canExecute: 0, canEdit: 1 }
const grant = { ...access, botOwnerId: 'owner', botId: 'bot' }
const lock = { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '9007199254740993', expectedRevision: '7' } as const
const calls = [
  { send: () => bindingManagement.list(wf), method: 'GET', url: permissions },
  { send: () => bindingManagement.create(wf, grant), method: 'POST', url: permissions, body: grant },
  { send: () => bindingManagement.delete(wf, 8), method: 'DELETE', url: `${permissions}/8` },
  { send: () => bindingManagement.listReleases(wf, 12), method: 'GET', url: `${base}/releases?limit=12` },
  { send: () => bindingManagement.saveAccess(wf, 8, access), method: 'PUT', url: `${permissions}/8/access`, body: access },
  { send: () => bindingManagement.saveVersionConfig(wf, 8, lock), method: 'PUT', url: `${permissions}/8/version-config`, body: lock },
]

describe('workflow permission clients', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('keeps the original ACL and versions contracts', async () => {
    const fetch = vi.fn(async (_url: string, _init: RequestInit) => Response.json({}))
    vi.stubGlobal('fetch', fetch)
    await api.workflows.botPermissions.list(wf)
    await api.workflows.botPermissions.upsert(wf, grant)
    await api.workflows.botPermissions.delete(wf, 8)
    await api.workflows.listVersions(wf)
    expect(fetch.mock.calls.every(([, init]) => !new Headers(init.headers).has('x-clawweb-binding-management'))).toBe(true)
    expect(fetch.mock.calls.map(([url, init]) => [url, init.method ?? 'GET', init.body])).toEqual([
      [`${workflow}/bot-permissions`, 'GET', undefined],
      [`${workflow}/bot-permissions`, 'PUT', JSON.stringify(grant)],
      [`${workflow}/bot-permissions?permissionId=8`, 'DELETE', undefined],
      [`${workflow}/versions?limit=50`, 'GET', undefined],
    ])
  })

  it.each([200, 401, 403, 404, 409, 503])('makes exactly one scoped request per management operation on HTTP %i', async status => {
    const fetch = vi.fn(async (_url: string, _init: RequestInit) => Response.json({}, { status }))
    vi.stubGlobal('fetch', fetch)
    for (const { send, method, url, body } of calls) {
      fetch.mockClear()
      if (status === 200) await expect(send()).resolves.toEqual({})
      else await expect(send()).rejects.toMatchObject({ status })
      expect(new Headers(fetch.mock.calls[0][1].headers).get('x-clawweb-binding-management')).toBe('1')
      expect(fetch.mock.calls.map(([path, init]) => [path, init.method ?? 'GET', init.body])).toEqual([
        [url, method, JSON.stringify(body)],
      ])
    }
  })
})
