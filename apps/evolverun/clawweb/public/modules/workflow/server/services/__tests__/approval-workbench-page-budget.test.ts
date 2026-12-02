// @vitest-environment node
import { Buffer } from 'node:buffer'
import { describe, expect, it, vi } from 'vitest'
import { APPROVAL_INPUT_JSON_MAX_BYTES } from '@avernet/clawweb-shared/server/approval-input'
import { searchApprovalWorkbench, type ApprovalWorkbenchCard, type ApprovalWorkbenchItem, type ApprovalWorkbenchStore } from '../approval-workbench'

const PAGE_BYTES = 32 * 1024 * 1024
// >64 KiB per field, with a UTF-8 byte count very different from JS string length.
const input = JSON.stringify('界'.repeat(80_000) + 'NeedLE')
const itemBytes = 2 * Buffer.byteLength(input, 'utf8')
const fits = Math.floor(PAGE_BYTES / itemBytes)
const user = {userId:'123',isAdmin:false}
function card(id: number, overrides: Partial<ApprovalWorkbenchCard> = {}): ApprovalWorkbenchCard {
  return {id,flow_id:`f${id}`,node_id:'n',workflow_id:'wf',workflow_title:null,message:null,
    approver_ids:'00123',notification_ids:'00123',approved_by:'',rejected_by:'',status:'pending',delivery_mode:'card-web',
    created_at:100_000-id,run_status:'waiting',is_latest:1,params_json:input,input_json:input,...overrides}
}
function store(rows: ApprovalWorkbenchCard[]): ApprovalWorkbenchStore {
  const sorted = [...rows].sort((a,b) => b.created_at-a.created_at || b.id-a.id)
  return {scan:vi.fn(async(before, limit) => sorted.filter(row => !before || row.created_at < before.createdAt ||
    (row.created_at === before.createdAt && row.id < before.id)).slice(0,limit))}
}
const ids = (items: ApprovalWorkbenchItem[]) => items.map(item => item.cardId)
const bytes = (items: ApprovalWorkbenchItem[]) => items.reduce((sum,item) => sum +
  Buffer.byteLength(item.paramsJson ?? '', 'utf8') + Buffer.byteLength(item.inputJson ?? '', 'utf8'), 0)

describe('approval workbench bounded visible-input pages', () => {
  it('caps limit=100 by UTF-8 bytes and traverses all byte-limited pages without gaps or duplicates', async () => {
    const rows = Array.from({length:fits*2+7},(_,i) => card(i+1)), db = store(rows)
    const filters = {limit:100,inputKeyword:'needle'}
    let result = await searchApprovalWorkbench(db,user,filters)
    const found: number[] = [], sizes: number[] = []
    for (let page=0; ;page++) {
      expect(page).toBeLessThan(4)
      expect(bytes(result.items)).toBeLessThanOrEqual(PAGE_BYTES)
      expect(result.items.length).toBeLessThanOrEqual(100)
      expect(result.items[0].paramsJson === input).toBe(true)
      expect(result.items[0].inputJson === input).toBe(true)
      sizes.push(result.items.length); found.push(...ids(result.items))
      if (!result.nextCursor) break
      const decoded = JSON.parse(Buffer.from(result.nextCursor,'base64url').toString('utf8'))
      expect(decoded).toMatchObject({id:result.items.at(-1)!.cardId,createdAt:result.items.at(-1)!.createdAt})
      result = await searchApprovalWorkbench(db,user,{...filters,inputKeyword:'NEEDLE',cursor:result.nextCursor})
    }
    expect(sizes).toEqual([fits,fits,7])
    expect(found).toEqual(rows.map(row => row.id))
    expect(new Set(found).size).toBe(rows.length)
    expect(Buffer.byteLength(input,'utf8')).toBeGreaterThan(65_535)
    expect(vi.mocked(db.scan).mock.calls.every(([,limit]) => limit === 2)).toBe(true)
  })

  it('allows a complete maximum-size dual-field card, including an exact-budget trailing item', async () => {
    const maximum = JSON.stringify('x'.repeat(APPROVAL_INPUT_JSON_MAX_BYTES-2))
    expect(Buffer.byteLength(maximum,'utf8')).toBe(APPROVAL_INPUT_JSON_MAX_BYTES)
    const db = store([card(1,{params_json:maximum,input_json:maximum}),
      card(2,{params_json:'""',input_json:null}),card(3,{params_json:'"x"',input_json:null})])
    const first = await searchApprovalWorkbench(db,user,{limit:100})
    expect(ids(first.items)).toEqual([1,2])
    expect(bytes(first.items)).toBe(PAGE_BYTES)
    expect(first.items[0].paramsJson === maximum).toBe(true)
    expect(first.items[0].inputJson === maximum).toBe(true)
    expect(first.nextCursor).toBeTruthy()
    const next = await searchApprovalWorkbench(db,user,{limit:100,cursor:first.nextCursor!})
    expect(ids(next.items)).toEqual([3])
    expect(next.items[0].paramsJson).toBe('"x"')
    expect(next.nextCursor).toBeNull()
  })

  it('resumes correctly with tied timestamps and a count limit smaller than the byte capacity', async () => {
    const rows = Array.from({length:fits+3},(_,i) => card(i+1,{created_at:42})), db = store(rows)
    const first = await searchApprovalWorkbench(db,user,{limit:100})
    expect(ids(first.items)).toEqual(rows.map(row => row.id).reverse().slice(0,fits))
    const second = await searchApprovalWorkbench(db,user,{limit:2,cursor:first.nextCursor!})
    expect(ids(second.items)).toEqual([3,2])
    const third = await searchApprovalWorkbench(db,user,{limit:2,cursor:second.nextCursor!})
    expect(ids(third.items)).toEqual([1])
    expect(third.nextCursor).toBeNull()
  })

  it('charges only filtered, returned items and treats a numbered interval width as a maximum count', async () => {
    const excluded = [card(1,{approver_ids:'9123'}),card(2,{params_json:'"other"',input_json:'"other"'}),
      card(3,{workflow_id:'other'}),card(4,{approved_by:'123'}),card(5,{run_status:'cancelled'})]
    const matching = Array.from({length:fits+5},(_,i) => card(101+i)), db = store([...excluded,...matching])
    const filters = {workflowId:'wf',inputKeyword:'needle',personalStatus:'pending' as const}
    // Skip two qualifying records, then request at most fits+1 records. Internal
    // scan chunks and the byte budget must not consume numbered result positions.
    const first = await searchApprovalWorkbench(db,user,{...filters,start:3,end:fits+3})
    expect(ids(first.items)).toEqual(matching.slice(2,2+fits).map(row => row.id))
    expect(bytes(first.items)).toBeLessThanOrEqual(PAGE_BYTES)
    expect(first.nextCursor).toBeTruthy()
    const next = await searchApprovalWorkbench(db,user,{...filters,limit:1,cursor:first.nextCursor!})
    const byRemainingRange = await searchApprovalWorkbench(db,user,{...filters,start:3+first.items.length,end:fits+3})
    expect(ids(next.items)).toEqual([matching[2+fits].id])
    expect(byRemainingRange.items).toEqual(next.items)
    expect(vi.mocked(db.scan).mock.calls.length).toBeGreaterThan(2)
  })

  it('does not charge keyword misses or exact-membership misses before a byte-limited page', async () => {
    const misses = Array.from({length:8},(_,i) => card(i+1,i%2 ? {approver_ids:'9123'} :
      {params_json:JSON.stringify('界'.repeat(80_000)),input_json:JSON.stringify('界'.repeat(80_000))}))
    const matching = Array.from({length:fits+1},(_,i) => card(101+i)), db = store([...misses,...matching])
    const first = await searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'needle'})
    expect(ids(first.items)).toEqual(matching.slice(0,fits).map(row => row.id))
    const next = await searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'needle',cursor:first.nextCursor!})
    expect(ids(next.items)).toEqual([matching.at(-1)!.id])
    expect(next.nextCursor).toBeNull()
  })

  it('charges hidden or invalid NULL inputs zero bytes without weakening count limits or keyword visibility', async () => {
    const rows = [...Array.from({length:110},(_,i) => card(i+1,{approver_ids:'456'})),
      ...Array.from({length:10},(_,i) => card(111+i,{params_json:'NeedLE-invalid-json',input_json:'NeedLE-invalid-json'}))]
    const db = store(rows)
    expect(rows.slice(0,100).reduce((sum,row) => sum + Buffer.byteLength(row.params_json!) + Buffer.byteLength(row.input_json!),0))
      .toBeGreaterThan(PAGE_BYTES)
    const first = await searchApprovalWorkbench(db,user,{role:'notifier',limit:100})
    expect(ids(first.items)).toEqual(rows.slice(0,100).map(row => row.id))
    expect(first.items.every(item => item.paramsJson === null && item.inputJson === null)).toBe(true)
    expect(bytes(first.items)).toBe(0)
    const next = await searchApprovalWorkbench(db,user,{role:'notifier',limit:100,cursor:first.nextCursor!})
    expect(ids(next.items)).toEqual(rows.slice(100).map(row => row.id))
    expect(next.items.every(item => item.paramsJson === null && item.inputJson === null)).toBe(true)
    expect(bytes(next.items)).toBe(0)
    expect(next.nextCursor).toBeNull()
    const filtered = await searchApprovalWorkbench(db,user,{role:'notifier',limit:100,inputKeyword:'needle'})
    expect(filtered.items).toEqual([])
    expect(filtered.nextCursor).toBeNull()
  })

  it('charges sanitized output rather than raw credentials/runtime envelopes and never searches removed values', async () => {
    const source = JSON.stringify({password:'界'.repeat(80_000)+'hidden-needle',
      _clawmind_state:{text:'界'.repeat(80_000)+'hidden-needle'},keep:'visible'})
    const rows = Array.from({length:100},(_,i) => card(i+1,{params_json:source,input_json:source})), db = store(rows)
    const result = await searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'visible'})
    expect(result.items).toHaveLength(100)
    expect(bytes(result.items)).toBeLessThan(PAGE_BYTES)
    expect(result.items.every(item => item.paramsJson === '{"password":"[REDACTED]","keep":"visible"}')).toBe(true)
    expect(result.nextCursor).toBeNull()
    const hidden = await searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'hidden-needle'})
    expect(hidden.items).toEqual([])
    expect(hidden.nextCursor).toBeNull()
  })

  it('keeps byte-stop cursors bound to the actor, role, keyword and other filters', async () => {
    const db = store(Array.from({length:fits+1},(_,i) => card(i+1)))
    const first = await searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'needle'})
    expect(first.nextCursor).toBeTruthy()
    for (const changed of [{role:'notifier' as const},{inputKeyword:'other'},{workflowId:'other'}]) {
      await expect(searchApprovalWorkbench(db,user,{limit:100,inputKeyword:'needle',cursor:first.nextCursor!,...changed}))
        .rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    }
    await expect(searchApprovalWorkbench(db,{userId:'456',isAdmin:false},{limit:100,inputKeyword:'needle',cursor:first.nextCursor!}))
      .rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    await expect(searchApprovalWorkbench(db,user,{start:1,end:100,inputKeyword:'needle',cursor:first.nextCursor!}))
      .rejects.toMatchObject({code:'INVALID_ARGUMENT'})
  })
})
