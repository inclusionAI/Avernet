// @vitest-environment node
import express from 'express'
import type { Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { parseApprovalCardContent } from '../../../shared/approval-display.js'
import type { ApprovalWorkbenchDetail, ApprovalWorkbenchStore } from '../../services/approval-workbench.js'
import { createApprovalWorkbenchRouter } from '../approval-workbench.js'

const origin = 'https://workbench.example'
const servers: Server[] = []
afterEach(async () => {
  vi.restoreAllMocks()
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))))
})

async function fixture(cardFieldsJson: string | null) {
  const card: ApprovalWorkbenchDetail = {
    id: 1, flow_id: 'flow', node_id: 'review', workflow_id: 'workflow', workflow_title: 'Review',
    approval_type: 'HUMAN_CONFIRM', message: 'Please review', card_fields_json: cardFieldsJson,
    approver_ids: '00123', approver_names: 'Approver', notification_ids: '00456', notification_names: 'Notifier',
    approval_policy: 'any', approved_by: '', rejected_by: '', status: 'pending', delivery_mode: 'card-web',
    created_at: 100, resolved_at: null, comment: null,
  }
  const store = {
    scan: vi.fn<ApprovalWorkbenchStore['scan']>(async () => []),
    findById: vi.fn<NonNullable<ApprovalWorkbenchStore['findById']>>(async () => card),
    findWorkbenchById: vi.fn<NonNullable<ApprovalWorkbenchStore['findWorkbenchById']>>(async () => card),
    findRunStatus: vi.fn<NonNullable<ApprovalWorkbenchStore['findRunStatus']>>(async () => 'waiting'),
    findLatestCardId: vi.fn<NonNullable<ApprovalWorkbenchStore['findLatestCardId']>>(async () => 1),
    resolveActive: vi.fn<NonNullable<ApprovalWorkbenchStore['resolveActive']>>(async () => ({
      ok: true, status: 'approved', approvedBy: ['00123'], rejectedBy: [],
    })),
  }
  const resolvePrincipal = vi.fn<Parameters<typeof createApprovalWorkbenchRouter>[1]>(async req => {
    if (req.headers.cookie === 'session=approver') return { userId: '123', isAdmin: false }
    return null
  })
  const app = express()
  app.use('/api/approval', createApprovalWorkbenchRouter(store, resolvePrincipal, { publicBaseUrl: origin }))
  const server = app.listen(0, '127.0.0.1')
  servers.push(server)
  await new Promise<void>(resolve => server.once('listening', resolve))
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/approval`
  const get = (path = '/workbench/1', headers: Record<string, string> = {}) => fetch(`${base}${path}`, {
    headers: { cookie: 'session=approver', origin, 'sec-fetch-site': 'same-origin', ...headers },
  })
  return { get, store, resolvePrincipal }
}

function expectReadOnlyDetail(store: Awaited<ReturnType<typeof fixture>>['store']) {
  expect(store.findWorkbenchById).toHaveBeenCalledWith(1)
  expect(store.findById).not.toHaveBeenCalled()
  expect(store.scan).not.toHaveBeenCalled()
  expect(store.resolveActive).not.toHaveBeenCalled()
}

const malformed: Array<[string, string]> = [
  ['invalid JSON syntax', '{"private-content":'],
  ['empty persisted string', ''],
  ['trailing JSON data', '[] private-content'],
  ['string root', '"private-content"'],
  ['number root', '42'],
  ['boolean root', 'true'],
  ['object fields', '{"fields":{"label":"private-content","value":"hidden"}}'],
  ['string fields', '{"fields":"private-content"}'],
  ['null fields', '{"fields":null}'],
  ['null legacy field', '[null]'],
  ['non-object legacy field', '["private-content"]'],
  ['array legacy field', '[[]]'],
  ['missing field label', '[{"value":"private-content"}]'],
  ['non-string field label', '[{"label":1,"value":"private-content"}]'],
  ['missing field value', '[{"label":"private-content"}]'],
  ['null field value', '[{"label":"private-content","value":null}]'],
  ['object field value', '[{"label":"private-content","value":{"secret":"hidden"}}]'],
  ['array field value', '[{"label":"private-content","value":[]}]'],
  ['mixed valid and invalid fields', '[{"label":"Valid","value":"kept"},null]'],
  ['invalid envelope field entry', '{"fields":[{"label":"private-content","value":{}}],"sections":[]}'],
  ['object sections', '{"fields":[],"sections":{"private-content":"hidden"}}'],
  ['string sections', '{"sections":"private-content"}'],
  ['null sections', '{"sections":null}'],
  ['boolean sections', '{"sections":false}'],
]

describe('approval workbench persisted content boundary', () => {
  it.each(malformed)('returns sanitized no-store 503 for %s instead of actionable empty content', async (_name, raw) => {
    const errorLog = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { get, store } = await fixture(raw)
    const response = await get()
    expect(response.status).toBe(503)
    expect(response.headers.get('cache-control')).toBe('no-store')
    const body = await response.json()
    expect(body).toEqual({ message: '审批详情暂不可用' })
    for (const key of ['canAct', 'cardFields', 'sections', 'display', 'error', 'stack']) {
      expect(body).not.toHaveProperty(key)
    }
    expectReadOnlyDetail(store)
    expect(errorLog).not.toHaveBeenCalled()
  })

  const sections = [{
    id: 'review', title: 'Review decisions', style: 'warning', description: 'Choose a decision',
    fields: [{ id: 'decision', label: 'Decision', expected: 'proposed', actual: 'current',
      customizable: true, placeholder: 'Custom decision', actions: [
        { key: 'accept', label: 'Accept proposal', type: 'primary', autoFill: 'proposed' },
        { key: 'keep', label: 'Keep current', type: 'default' },
      ],
    }],
  }]
  const display = { title: 'Review title', confirmLabel: 'Confirm decision', rejectLabel: 'Reject', footer: '' }
  const scalarFields = [
    { label: 'Ticket', value: 'T-1' }, { label: 'Count', value: 0 },
    { label: 'Enabled', value: true }, { label: 'Disabled', value: false },
  ]
  const normalizedFields = scalarFields.map(field => ({ label: field.label, value: String(field.value) }))
  const valid: Array<[string, string | null, { cardFields: Array<{ label: string; value: string }>; sections?: unknown[]; display?: unknown }]> = [
    ['historical SQL null', null, { cardFields: [] }],
    ['JSON null root', 'null', { cardFields: [] }],
    ['empty legacy fields', '[]', { cardFields: [] }],
    ['populated legacy scalar fields', JSON.stringify(scalarFields), { cardFields: normalizedFields }],
    ['complete envelope', JSON.stringify({ fields: scalarFields, sections, display }), { cardFields: normalizedFields, sections, display }],
    ['fields-only envelope', JSON.stringify({ fields: scalarFields }), { cardFields: normalizedFields }],
    ['sections-only envelope', JSON.stringify({ sections }), { cardFields: [], sections }],
    ['display-only envelope', JSON.stringify({ display }), { cardFields: [], display }],
    ['empty envelope', '{}', { cardFields: [] }],
    ['empty sections', '{"sections":[]}', { cardFields: [], sections: [] }],
    ['opaque nested sections for frontend validation', '{"sections":[null,7,{"future":{"nested":true}}]}', {
      cardFields: [], sections: [null, 7, { future: { nested: true } }],
    }],
  ]
  it.each(valid)('preserves %s and existing current approver actionability', async (_name, raw, content) => {
    const { get, store } = await fixture(raw)
    const response = await get()
    expect(response.status).toBe(200)
    expect(response.headers.get('cache-control')).toBe('no-store')
    const body = await response.json()
    expect(body).toMatchObject({ id: 1, status: 'pending', runStatus: 'waiting', canAct: true })
    expect({ cardFields: body.cardFields, sections: body.sections, display: body.display }).toEqual({
      cardFields: content.cardFields, sections: content.sections, display: content.display,
    })
    expect(store.findRunStatus).toHaveBeenCalledWith('flow')
    expect(store.findLatestCardId).toHaveBeenCalledWith('flow', 'review')
    expectReadOnlyDetail(store)
  })

  it('keeps malformed detail content behind the origin and authentication guards', async () => {
    const { get, store, resolvePrincipal } = await fixture('{private-content')
    expect((await get('/workbench/1', { origin: 'https://untrusted.example' })).status).toBe(403)
    expect(resolvePrincipal).not.toHaveBeenCalled()
    const unauthenticated = await get('/workbench/1', { cookie: 'session=invalid' })
    expect(unauthenticated.status).toBe(401)
    expect(unauthenticated.headers.get('cache-control')).toBe('no-store')
    expect(resolvePrincipal).toHaveBeenCalledTimes(1)
    for (const method of Object.values(store)) expect(method).not.toHaveBeenCalled()
  })

  it('does not inspect stored content or touch the store when reading the verified principal', async () => {
    const { get, store } = await fixture('{private-content')
    const response = await get('/principal')
    expect(response.status).toBe(200)
    expect(response.headers.get('cache-control')).toBe('no-store')
    expect(await response.json()).toEqual({ userId: '123', isAdmin: false })
    for (const method of Object.values(store)) expect(method).not.toHaveBeenCalled()
  })
})

describe('shared approval content parser remains tolerant outside the workbench boundary', () => {
  it.each([
    '{invalid',
    '{"fields":"private-content","sections":{}}',
    '[null,{"label":"private-content","value":{}}]',
  ])('still tolerates %s without throwing', raw => {
    expect(parseApprovalCardContent(raw)).toEqual({ fields: [] })
  })
})
