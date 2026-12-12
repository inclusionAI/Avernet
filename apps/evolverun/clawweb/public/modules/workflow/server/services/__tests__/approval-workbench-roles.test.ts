import { describe, expect, it, vi } from 'vitest'
import { searchApprovalWorkbench, type ApprovalWorkbenchCard, type ApprovalWorkbenchFilters, type ApprovalWorkbenchStore } from '../approval-workbench'

const user = {userId:'123',isAdmin:false}, admin = {userId:'999',isAdmin:true}
function card(id: number, overrides: Partial<ApprovalWorkbenchCard> = {}): ApprovalWorkbenchCard {
  return {id,flow_id:`f${id}`,node_id:'n',workflow_id:'wf',workflow_title:'Title',message:null,
    approver_ids:'456',approver_names:'Approver',notification_ids:'00123',notification_names:'Recipient',
    approved_by:'',rejected_by:'',status:'pending',delivery_mode:'card-web',created_at:1000-id,
    run_status:'waiting',is_latest:1,params_json:'{"ticket":"A_B%\\\\"}',input_json:'{"message":"NeedLE"}',input_snapshot_at:42,...overrides}
}
function store(rows: ApprovalWorkbenchCard[]): ApprovalWorkbenchStore {
  return {scan:vi.fn(async(before, limit) => rows.filter(r=>!before || r.created_at < before.createdAt || (r.created_at === before.createdAt && r.id < before.id)).slice(0,limit))}
}

describe('notification role', () => {
  it('uses exact normalized notification membership, not approver or owner membership', async () => {
    const db = store([card(1),card(2,{notification_ids:'9123'}),card(3,{notification_ids:'1234'}),card(4,{notification_ids:null,approver_ids:'123'}),card(5,{notification_ids:''})])
    const result = await searchApprovalWorkbench(db,user,{role:'notifier',personalStatus:'pending'})
    expect(result.role).toBe('notifier')
    expect(result.items).toHaveLength(1)
    expect(result.items[0]).toMatchObject({cardId:1,personalStatus:null,taskStatus:'pending',canAct:false,notificationIds:['00123'],notificationNames:['Recipient'],approverNames:['Approver'],inputSnapshotAt:42})
    expect(db.scan).toHaveBeenCalledWith(null,2,expect.objectContaining({empId:'123',role:'notifier'}))
  })
  it('treats notification handled as a terminal card, not a personal vote', async () => {
    const db = store([card(1,{approver_ids:'123,456',approved_by:'00123'}),card(2,{status:'approved',approved_by:'456'}),card(3,{status:'rejected',rejected_by:'456'})])
    const pending = await searchApprovalWorkbench(db,user,{role:'notifier',personalStatus:'pending'})
    expect(pending.items).toMatchObject([{cardId:1,personalStatus:'approved',taskStatus:'pending',canAct:false}])
    const handled = await searchApprovalWorkbench(db,user,{role:'notifier',personalStatus:'handled'})
    expect(handled.items).toMatchObject([{cardId:2,personalStatus:null,taskStatus:'approved',canAct:false},{cardId:3,personalStatus:null,taskStatus:'rejected',canAct:false}])
    expect((await searchApprovalWorkbench(db,user,{role:'notifier',personalStatus:'approved'})).items.map(x=>x.cardId)).toEqual([2])
    expect((await searchApprovalWorkbench(db,user,{role:'notifier',personalStatus:'rejected'})).items.map(x=>x.cardId)).toEqual([3])
  })
  it('only lists pending notifications with a confirmed active run and latest card', async () => {
    const rows = [card(1),card(2,{run_status:'cancelled'}),card(3,{run_status:null}),card(4,{is_latest:0}),card(5,{is_latest:undefined}),card(6,{status:'approved',run_status:null,is_latest:0})]
    expect((await searchApprovalWorkbench(store(rows),user,{role:'notifier',personalStatus:'pending'})).items.map(x=>x.cardId)).toEqual([1])
    expect((await searchApprovalWorkbench(store(rows),user,{role:'notifier',personalStatus:'handled'})).items.map(x=>x.cardId)).toEqual([6])
  })
  it('allows a dual-role actor to act only until their own vote or the task ceases to be active', async () => {
    const rows = [card(1,{approver_ids:'00123'}),card(2,{approver_ids:'123',approved_by:'00123'}),card(3,{approver_ids:'123',rejected_by:'123'}),card(4,{approver_ids:'123',status:'approved'})]
    expect((await searchApprovalWorkbench(store(rows),user,{role:'notifier'})).items.map(x=>x.canAct)).toEqual([true,false,false,false])
  })
  it('never transfers the target employee privilege to the admin actor', async () => {
    const db = store([card(1,{approver_ids:'00123'}),card(2,{approver_ids:'999,123'}),card(3,{approver_ids:'999,123',approved_by:'00999'})])
    expect((await searchApprovalWorkbench(db,admin,{empId:'123',role:'notifier'})).items.map(x=>x.canAct)).toEqual([false,true,false])
    expect((await searchApprovalWorkbench(db,admin,{empId:'123'})).items.map(x=>x.canAct)).toEqual([false,true,false])
  })
  it('preserves legacy UNKNOWN notifications without inferring from approvers', async () => {
    const result = await searchApprovalWorkbench(store([card(1,{approver_ids:'123',notification_ids:null,notification_names:null,params_json:null,input_json:null,input_snapshot_at:null})]),user,{})
    expect(result.role).toBe('approver')
    expect(result.items[0]).toMatchObject({notificationIds:null,notificationNames:null,paramsJson:null,inputJson:null,inputSnapshotAt:null})
  })
  it('keeps admin all scope card-centric and existing matchedApprovers meaningful', async () => {
    const db = store([card(1,{notification_ids:'00123,123,456',approver_ids:'00123,456',approved_by:'123'}),card(2,{status:'approved',approved_by:'456'}),card(3,{notification_ids:null})])
    const result = await searchApprovalWorkbench(db,admin,{scope:'all',role:'notifier',personalStatus:'pending'})
    expect(result.items).toMatchObject([{cardId:1,personalStatus:null,matchedApprovers:[{empId:'00123',personalStatus:'approved'},{empId:'456',personalStatus:'pending'}],canAct:false}])
    const handled = await searchApprovalWorkbench(db,admin,{scope:'all',role:'notifier',personalStatus:'handled'})
    expect(handled.items.map(x=>x.cardId)).toEqual([2])
    expect(result).not.toHaveProperty('total')
    await expect(searchApprovalWorkbench(db,user,{scope:'all',role:'notifier'})).rejects.toMatchObject({code:'FORBIDDEN'})
    await expect(searchApprovalWorkbench(db,user,{empId:'456',role:'notifier'})).rejects.toMatchObject({code:'FORBIDDEN'})
  })
})

describe('literal stored input filter and pagination', () => {
  it('ORs params and input text case-insensitively and ANDs every existing filter', async () => {
    const rows = [card(1,{params_json:JSON.stringify('NeedLE'),input_json:null}),card(2),card(3,{workflow_id:'other'}),card(4,{status:'approved'}),card(5,{params_json:null,input_json:null}),card(6)]
    const result = await searchApprovalWorkbench(store(rows),{...user,isAdmin:true},{role:'notifier',inputKeyword:'needle',workflowId:'wf',status:'pending',createdFrom:995,createdTo:1000})
    expect(result.items.map(x=>x.cardId)).toEqual([1,2])
    expect(result.items[0].paramsJson).toBe(JSON.stringify('NeedLE'))
    expect((await searchApprovalWorkbench(store(rows),{...user,isAdmin:true},{role:'notifier',inputKeyword:'needle',flowId:'f2'})).items.map(x=>x.cardId)).toEqual([2])
  })
  it.each(['%', '_', '\\', ' x ', "' OR 1=1 --"] )('treats %j literally, including spaces', async keyword => {
    const result = await searchApprovalWorkbench(store([card(1,{input_json:JSON.stringify(`prefix${keyword}suffix`)}),card(2,{params_json:null,input_json:JSON.stringify('unrelated')})]),{...user,isAdmin:true},{role:'notifier',inputKeyword:keyword})
    expect(result.items.map(x=>x.cardId)).toEqual([1])
  })
  it('filters exact membership and snapshots before cursor and numbered-range pagination across chunks', async () => {
    const rows = Array.from({length:430},(_,i)=>card(i+1,{notification_ids:i%3===0?'9123':'00123',input_json:JSON.stringify(i%5===0?'needle':'other'),params_json:null}))
    const filters: ApprovalWorkbenchFilters = {role:'notifier',inputKeyword:'NEEDLE',personalStatus:'pending',limit:3}
    const first = await searchApprovalWorkbench(store(rows),{...user,isAdmin:true},filters)
    expect(first.items.map(x=>x.cardId)).toEqual([6,11,21])
    const second = await searchApprovalWorkbench(store(rows),{...user,isAdmin:true},{...filters,cursor:first.nextCursor!})
    expect(second.items.map(x=>x.cardId)).toEqual([26,36,41])
    const ranged = await searchApprovalWorkbench(store(rows),{...user,isAdmin:true},{...filters,limit:undefined,start:4,end:6})
    expect(ranged.items).toEqual(second.items)
    const db = store(rows)
    const beyondChunk = await searchApprovalWorkbench(db,{...user,isAdmin:true},{...filters,start:29,end:30,limit:undefined})
    expect(beyondChunk.items.map(x=>x.cardId)).toEqual([216,221])
    expect(vi.mocked(db.scan).mock.calls.length).toBeGreaterThan(1)
  })
  it('isolates cursors by role and keyword, accepts equivalent keyword case, and rejects malformed inputs', async () => {
    const db = store([card(1,{approver_ids:'123'}),card(2,{approver_ids:'123'})])
    const first = await searchApprovalWorkbench(db,{...user,isAdmin:true},{role:'notifier',inputKeyword:'needle',limit:1})
    for (const filters of [{role:'approver',inputKeyword:'needle'}, {role:'notifier',inputKeyword:'other'}] as const) {
      await expect(searchApprovalWorkbench(db,{...user,isAdmin:true},{...filters,cursor:first.nextCursor!})).rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    }
    expect((await searchApprovalWorkbench(db,{...user,isAdmin:true},{role:'notifier',inputKeyword:'NEEDLE',cursor:first.nextCursor!})).items.map(x=>x.cardId)).toEqual([2])
    await expect(searchApprovalWorkbench(db,{...user,isAdmin:true},{role:'owner'} as never)).rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    await expect(searchApprovalWorkbench(db,{...user,isAdmin:true},{inputKeyword:'x'.repeat(257)})).rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    await expect(searchApprovalWorkbench(db,{...user,isAdmin:true},{inputKeyword:42} as never)).rejects.toMatchObject({code:'INVALID_ARGUMENT'})
    expect((await searchApprovalWorkbench(db,{...user,isAdmin:true},{role:'notifier',inputKeyword:'x'.repeat(256)})).items).toEqual([])
  })
  it('propagates a DB failure rather than returning empty or partial results', async () => {
    const error = new Error('database offline')
    const db = {scan:vi.fn().mockResolvedValueOnce(Array.from({length:200},(_,i)=>card(i+1,{notification_ids:i===0?'123':'9123'}))).mockRejectedValueOnce(error)}
    await expect(searchApprovalWorkbench(db,{...user,isAdmin:true},{role:'notifier',limit:3})).rejects.toBe(error)
  })
})


describe('workbench CSV name alignment', () => {
  it.each([
    {label:'leading empty slot',csv:', Alex , Chris ',expected:['','Alex','Chris']},
    {label:'middle empty slot',csv:' Alex , , Chris ',expected:['Alex','','Chris']},
    {label:'trailing empty slot',csv:' Alex , Chris ,',expected:['Alex','Chris','']},
    {label:'all empty slots',csv:',,',expected:['','','']},
    {label:'missing names',csv:null,expected:[]},
    {label:'omitted names',csv:undefined,expected:[]},
    {label:'empty names',csv:'',expected:[]},
    {label:'blank names',csv:'  ',expected:[]},
  ])('preserves $label in list responses for both roles', async ({csv,expected}) => {
    const db = store([card(1,{approver_ids:'001,002,003',notification_ids:'001,002,003',approver_names:csv,notification_names:csv})])
    for (const role of ['approver','notifier'] as const) {
      const {items} = await searchApprovalWorkbench(db,{userId:'1',isAdmin:false},{role})
      expect(items).toHaveLength(1)
      expect(items[0]).toMatchObject({approverIds:['001','002','003'],notificationIds:['001','002','003'],
        approverNames:expected,notificationNames:csv == null ? null : expected})
    }
  })
  it('continues to trim and filter empty identity and decision entries', async () => {
    const db = store([card(1,{approver_ids:' , 001, ,002,003, ',notification_ids:' , 001, ,002,003, ',approved_by:' , 002, ',rejected_by:' , 003, '})])
    const {items} = await searchApprovalWorkbench(db,{userId:'1',isAdmin:false},{role:'notifier'})
    expect(items[0]).toMatchObject({approverIds:['001','002','003'],notificationIds:['001','002','003'],personalStatus:'pending',canAct:true})
  })
})
