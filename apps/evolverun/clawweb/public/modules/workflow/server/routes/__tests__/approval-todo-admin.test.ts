// @vitest-environment node
import express from 'express'
import type { AddressInfo } from 'node:net'
import type { Server } from 'node:http'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TodoIndexUnavailable, type TodoStore } from '../../../shared/approval-todo-admin.js'
import { createApprovalTodoAdminRouter } from '../approval-todo-admin.js'

const origin = 'https://workspace.example'
const servers: Server[] = []
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(done => server.close(() => done()))))
})
async function setup(options: Parameters<typeof createApprovalTodoAdminRouter>[2] = {}) {
  const store = {
    readPollEnabled: vi.fn<TodoStore['readPollEnabled']>(async () => true),
    search: vi.fn<TodoStore['search']>(async () => ({ items: [], nextBeforeId: 88 })),
    preview: vi.fn<TodoStore['preview']>(async () => []),
    apply: vi.fn<TodoStore['apply']>(async () => [
      {cardId: 2, outcome: 'applied', reason: '已处理'}, {cardId: 1, outcome: 'skipped', reason: '条件已变化'},
    ]),
  }
  const audit = vi.fn()
  const identity = vi.fn(async (req: express.Request) => req.get('cookie') === 'session=admin'
    ? { userId: 'verified-admin', isAdmin: true } : req.get('cookie') === 'session=user' ? { userId: 'member', isAdmin: false } : null)
  const app = express(); app.use(express.json())
  app.use('/api/approval/todo-admin', createApprovalTodoAdminRouter(store, identity, { trustedOrigins: [origin], audit, ...options }))
  const server = app.listen(0, '127.0.0.1'); servers.push(server)
  await new Promise<void>(done => server.once('listening', done))
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval/todo-admin`
  const post = (path: string, data: unknown, headers: Record<string, string> = {}) => fetch(`${base}/${path}`, {
    method: 'POST', body: JSON.stringify(data), headers: { origin, cookie: 'session=admin', 'content-type': 'application/json', ...headers },
  })
  return { base, post, store, audit, identity }
}
const batch = { mode: 'orphan', cardIds: [2, 1], confirmation: '删除' }
describe('browser session admin API', () => {
  it.each(['search', 'preview', 'apply', 'poll-policy'])('%s rejects anonymous and non-admin users even with spoofed identity', async path => {
    const { post, store } = await setup()
    for (const [cookie, status] of [['', 401], ['session=user', 403]] as const) {
      const res = await post(path, batch, { cookie, 'x-user-id': 'verified-admin', 'x-is-admin': 'true' })
      expect(res.status).toBe(status); expect(res.headers.get('cache-control')).toContain('no-store')
    }
    Object.values(store).forEach(mock => expect(mock).not.toHaveBeenCalled())
  })
  it('reads only the persisted switch, without exposing YAML or providing a second write action', async () => {
    const { post, store, audit } = await setup()
    expect((await post('poll-policy', { enabled: false })).status).toBe(400)
    expect(store.readPollEnabled).not.toHaveBeenCalled()
    const current = await post('poll-policy', {})
    expect(current.headers.get('cache-control')).toContain('no-store')
    expect(await current.json()).toEqual({ enabled: true, configUrl: null })
    store.readPollEnabled.mockRejectedValueOnce(new Error('private DB diagnostics'))
    const failed = await post('poll-policy', {})
    expect(failed.status).toBe(503)
    expect(await failed.json()).toMatchObject({ code: 'UNAVAILABLE' })
    expect(store.apply).not.toHaveBeenCalled(); expect(audit).not.toHaveBeenCalled()
  })
  it('advertises the host-configured editor, not the origin of an embedded request', async () => {
    const { post, store } = await setup({ hasAppConfigPage: true, publicBaseUrl: 'https://clawweb.example/workflows' })
    store.readPollEnabled.mockResolvedValueOnce(false)
    expect(await (await post('poll-policy', {})).json()).toEqual({ enabled: false, configUrl: 'https://clawweb.example/app-config' })
  })
  it('rejects disallowed origins, missing origin, wrong fetch metadata and non-browser transport', async () => {
    const { post, identity, base } = await setup()
    for (const headers of [{ origin: 'https://other.example' }, {origin: ''}, {'sec-fetch-site': 'same-site'}, {'sec-fetch-site': 'cross-site'}, {'sec-fetch-site': 'none'}]) {
      expect((await post('apply', batch, headers)).status).toBe(403)
    }
    expect(identity).not.toHaveBeenCalled(); expect((await fetch(`${base}/apply`)).status).toBe(404)
  })
  it('allows exact cross-origin only with affirmative host verification', async () => {
    const hook = vi.fn(() => true); const { post } = await setup({allowTrustedCrossOrigin: hook})
    expect((await post('search', { mode: 'orphan' }, { 'sec-fetch-site': 'cross-site' })).status).toBe(200)
    expect((await post('search', { mode: 'orphan' }, { origin: 'https://other.example', 'sec-fetch-site': 'cross-site' })).status).toBe(403)
    expect(hook).toHaveBeenCalledTimes(1)
  })
  it('validates search, cursors, batch size, IDs, content type and mode-specific confirmations without executing SQL', async () => {
    const { post, store } = await setup()
    for (const input of [{mode:'any'}, { mode:'orphan', beforeId:0 }, { mode:'orphan', q:'a'.repeat(257) }, {mode:'compensate', from:4,to:3}, { mode:'orphan',status:'other' }]) {
      expect((await post('search', input)).status).toBe(400)
    }
    for (const input of [[], [0], [1,1], ['1',1], ['02'], ['9223372036854775808'], ['3.0'], [1.5], [Number.MAX_SAFE_INTEGER + 1], Array.from({length:51}, (_,i)=>i+1)]) {
      expect((await post('preview', { mode:'orphan',cardIds:input })).status).toBe(400)
    }
    for (const input of [{ ...batch, confirmation:'补入' }, { ...batch, mode:'compensate' }, {...batch, actorId:'other'}]) {
      expect((await post('apply', input)).status).toBe(400)
    }
    expect((await post('apply', batch, {'content-type':'text/plain'})).status).toBe(415)
    Object.values(store).forEach(mock => expect(mock).not.toHaveBeenCalled())
  })
  it.each([['orphan','删除'], ['compensate','补入']])('%s separates search/preview from audited apply', async (mode, confirmation) => {
    const { post, store, audit } = await setup(); const query = { mode, q: ' wf ', beforeId: 100, from: 0, to: 50, status:'approved' }
    const page = await post('search', query); expect(await page.json()).toEqual({items:[], nextBeforeId:88})
    expect(store.search).toHaveBeenCalledWith({...query,q:'wf'})
    const preview = await post('preview', { mode, cardIds:[2,1] }); expect(await preview.json()).toEqual({items:[]}); expect(store.preview).toHaveBeenCalledWith(mode,[2,1])
    expect(store.apply).not.toHaveBeenCalled(); expect(audit).not.toHaveBeenCalled()
    const res = await post('apply', { mode, cardIds:[2,1], confirmation }); expect(res.status).toBe(200)
    expect((await res.json()).results.map((r:{outcome:string})=>r.outcome)).toEqual(['applied','skipped'])
    expect(audit).toHaveBeenCalledWith({actorId:'verified-admin',mode,applied:[2],skipped:[1]})
  })
  it('round-trips adjacent BIGINT IDs and cursors without converting them to JS numbers', async () => {
    const {post, store, audit} = await setup()
    const ids = ['9223372036854775807', '9223372036854775806', '9007199254740992']
    store.search.mockResolvedValueOnce({items:[], nextBeforeId:ids[0]})
    expect(await (await post('search', {mode:'orphan', beforeId:ids[1]})).json()).toEqual({items:[],nextBeforeId:ids[0]})
    expect(store.search).toHaveBeenCalledWith({mode:'orphan',beforeId:ids[1]})
    const results = ids.map(cardId => ({cardId,outcome:'applied' as const,reason:'orphan_deleted'}))
    store.apply.mockResolvedValueOnce(results)
    expect(await (await post('apply',{mode:'orphan',cardIds:ids,confirmation:'删除'})).json()).toEqual({results})
    expect(store.apply).toHaveBeenCalledWith('orphan',ids)
    expect(audit).toHaveBeenCalledWith({actorId:'verified-admin',mode:'orphan',applied:ids,skipped:[]})
    expect((await post('search',{mode:'orphan',beforeId:'9223372036854775808'})).status).toBe(400)
  })
  it('distinguishes an absent optional index from a failed query, without masking either as an empty page', async () => {
    const { post, store, audit } = await setup()
    store.search.mockRejectedValueOnce(new TodoIndexUnavailable()); store.apply.mockRejectedValueOnce(new Error('secret internal database path'))
    const missing = await post('search',{mode:'compensate'}); expect(missing.status).toBe(503); expect((await missing.json()).code).toBe('READY_INDEX_UNAVAILABLE')
    const failed = await post('apply',batch); expect(failed.status).toBe(503); expect(await failed.text()).not.toContain('secret'); expect(audit).not.toHaveBeenCalled()
    expect((await post('search',{mode:'orphan'})).status).toBe(200)
  })
})
