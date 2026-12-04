import Database from 'better-sqlite3'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { createApprovalWorkbenchStore } from '../approval-workbench-store'
import { ApprovalCardRepository } from '../approval-card-repository'
import { searchApprovalWorkbench } from '../../services/approval-workbench'

const connections: SqliteDatabase[] = []
afterEach(async()=>{await Promise.all(connections.splice(0).map(db=>db.close()))})
function fixture() {
  const raw = new Database(':memory:')
  // No launch input columns on flow_runs: the workbench may join status, never live inputs.
  raw.exec(`CREATE TABLE flow_runs(flow_id TEXT PRIMARY KEY,status TEXT);
    CREATE TABLE approval_cards(id INTEGER PRIMARY KEY,flow_id TEXT,node_id TEXT,workflow_id TEXT,workflow_title TEXT,
      approval_type TEXT,message TEXT,card_fields_json TEXT,approver_ids TEXT,approver_names TEXT,approval_policy TEXT,
      approved_by TEXT,rejected_by TEXT,status TEXT,delivery_mode TEXT,created_at INTEGER,resolved_at INTEGER,comment TEXT,
      processed_at INTEGER,gmt_create INTEGER,gmt_modified INTEGER,notification_ids TEXT,notification_names TEXT,params_json TEXT,input_json TEXT,input_snapshot_at INTEGER)`)
  const db = new SqliteDatabase(raw); connections.push(db)
  const insert = (id: number, overrides: Record<string, string | number | null> = {}) => {
    const row = {id,flow_id:`f${id}`,node_id:'n',workflow_id:'wf',workflow_title:'Title',approval_type:'review',message:'Review',
      card_fields_json:'[]',approver_ids:'456',approver_names:'Approver',approval_policy:'all',approved_by:'',rejected_by:'',
      status:'pending',delivery_mode:'card-web',created_at:1000-id,notification_ids:'00123',notification_names:'Recipient',
      params_json:null,input_json:null,input_snapshot_at:null,...overrides}
    raw.prepare(`INSERT OR IGNORE INTO flow_runs VALUES(?, 'waiting')`).run(row.flow_id)
    raw.prepare(`INSERT INTO approval_cards(${Object.keys(row).join(',')}) VALUES(${Object.keys(row).map(()=>'?').join(',')})`).run(...Object.values(row))
  }
  return {raw,db,store:createApprovalWorkbenchStore(db),insert}
}
const user = {userId:'123',isAdmin:false}
const inputViewer = {...user,isAdmin:true}

describe('workbench snapshot storage queries', () => {
  it('uses an explicit opt-in projection while legacy repository reads exclude snapshots', async () => {
    const {store,db,insert} = fixture()
    insert(1,{params_json:'{"ticket":"snapshot"}',input_json:'{"message":"safe"}',input_snapshot_at:1234})
    const workbench = await store.findWorkbenchById!(1)
    expect(workbench).toMatchObject({params_json:'{"ticket":"snapshot"}',input_json:'{"message":"safe"}',input_snapshot_at:1234,notification_ids:'00123'})
    const legacy = await new ApprovalCardRepository(db).findById(1)
    for (const key of ['params_json','input_json','input_snapshot_at','notification_ids','notification_names']) expect(legacy).not.toHaveProperty(key)
    expect(await store.findWorkbenchById!(99)).toBeNull()
  })
  it.each(['%', '_', '\\', 'A_%\\B', "' OR 1=1 --", 'literal value'])('uses literal SQL substring %j in either input text', async keyword => {
    const {store,insert} = fixture()
    insert(1,{params_json:JSON.stringify(`prefix${keyword.toUpperCase()}suffix`)})
    insert(2,{input_json:JSON.stringify(`prefix${keyword.toLowerCase()}suffix`)})
    insert(3,{input_json:JSON.stringify('unrelated')})
    insert(4,{input_json:JSON.stringify(keyword),workflow_id:'other'})
    const result = await searchApprovalWorkbench(store,inputViewer,{role:'notifier',inputKeyword:JSON.stringify(keyword).slice(1,-1),workflowId:'wf'})
    expect(result.items.map(item=>item.cardId)).toEqual([1,2])
    expect(result.items[0].inputSnapshotAt).toBeNull()
  })
  it.each([['ÄPFEL','äpfel'],['Kelvin','kelvin']])('does not discard Unicode case-insensitive candidates (%s)', async (value,keyword) => {
    const {store,insert} = fixture()
    insert(1,{input_json:JSON.stringify(value)}); insert(2,{input_json:JSON.stringify('unrelated')})
    expect((await searchApprovalWorkbench(store,inputViewer,{role:'notifier',inputKeyword:JSON.stringify(keyword).slice(1,-1)})).items.map(item=>item.cardId)).toEqual([1])
  })
  it('checks exact role membership before keyset and numbered-range pagination, not just broad SQL INSTR', async () => {
    const {store,insert} = fixture()
    for (let id=1;id<=430;id++) insert(id,{notification_ids:id%2?' 9123 , 1234 ':' 000123 , 456 ',input_json:JSON.stringify('KEYword')})
    const filters = {role:'notifier' as const,inputKeyword:'keyword',limit:2}
    const first = await searchApprovalWorkbench(store,inputViewer,filters)
    expect(first.items.map(item=>item.cardId)).toEqual([2,4])
    const second = await searchApprovalWorkbench(store,inputViewer,{...filters,cursor:first.nextCursor!})
    expect(second.items.map(item=>item.cardId)).toEqual([6,8])
    const range = await searchApprovalWorkbench(store,inputViewer,{...filters,limit:undefined,start:102,end:103})
    expect(range.items.map(item=>item.cardId)).toEqual([204,206])
  })
  it('requires an active current run for notification pending but keeps terminal notification history', async () => {
    const {raw,store,insert} = fixture()
    insert(1);insert(2,{flow_id:'f1'});insert(3);insert(4);insert(5);insert(6,{status:'approved'})
    raw.exec("UPDATE flow_runs SET status='cancelled' WHERE flow_id='f3'; DELETE FROM flow_runs WHERE flow_id='f4'; UPDATE flow_runs SET status='unknown' WHERE flow_id='f5'; DELETE FROM flow_runs WHERE flow_id='f6'")
    expect((await searchApprovalWorkbench(store,user,{role:'notifier',personalStatus:'pending'})).items.map(item=>item.cardId)).toEqual([2])
    expect((await searchApprovalWorkbench(store,user,{role:'notifier',personalStatus:'handled'})).items).toMatchObject([{cardId:6,personalStatus:null,taskStatus:'approved',canAct:false}])
  })
  it('never grants notification-only actors an approval vote and permits dual-role actors once', async () => {
    const {raw,store,insert} = fixture()
    insert(1);insert(2,{approver_ids:'00123,456'})
    expect(await store.resolveActive!(1,'123','approve')).toMatchObject({ok:false,error:'您不是此审批的授权审批人'})
    expect(raw.prepare('SELECT approved_by,rejected_by,status FROM approval_cards WHERE id=1').get()).toEqual({approved_by:'',rejected_by:'',status:'pending'})
    expect(await store.resolveActive!(2,'123','approve')).toMatchObject({ok:true,status:'pending',approvedBy:['00123']})
    const result = await searchApprovalWorkbench(store,user,{role:'notifier',personalStatus:'pending'})
    expect(result.items.map(item=>item.canAct)).toEqual([false,false])
    expect(await store.resolveActive!(2,'00123','reject')).toMatchObject({ok:false,error:'您已处理此审批，请刷新工作台'})
  })
  it('does not treat an empty approval CSV or blank actor as employee zero', async () => {
    const {store,insert} = fixture()
    insert(1,{approver_ids:' , '})
    insert(2,{approver_ids:'000'})
    expect(await store.resolveActive!(1,'0','approve')).toMatchObject({ok:false,error:'您不是此审批的授权审批人'})
    expect(await store.resolveActive!(2,' ','approve')).toMatchObject({ok:false,error:'您不是此审批的授权审批人'})
  })
  it('keeps NULL notification recipients unknown while known empty lists stay empty', async () => {
    const {store,insert} = fixture()
    insert(1,{approver_ids:'123',notification_ids:null,notification_names:null})
    insert(2,{approver_ids:'123',notification_ids:'',notification_names:''})
    expect((await searchApprovalWorkbench(store,user,{})).items.map(item=>item.notificationIds)).toEqual([null,[]])
    expect((await searchApprovalWorkbench(store,user,{role:'notifier'})).items).toEqual([])
  })
  it('fails closed when snapshot queries fail instead of silently treating storage errors as legacy NULL', async () => {
    const {db,store,insert} = fixture();insert(1)
    const query = vi.spyOn(db,'query').mockRejectedValue(new Error('storage unavailable'))
    await expect(store.findWorkbenchById!(1)).rejects.toThrow('storage unavailable')
    await expect(searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:'needle'})).rejects.toThrow('storage unavailable')
    query.mockRestore()
  })
})

it('searches only authorized sanitized snapshots and never raw hidden values', async () => {
  const {store,db,insert} = fixture();
  insert(1,{approver_ids:'00123',params_json:JSON.stringify({visible:'NeedLE',password:'placeholder',nested:[{_clawmind_state:{value:'placeholder'},apiKey:'placeholder'}]}),input_json:JSON.stringify({more:'Other visible'})});
  insert(2,{params_json:JSON.stringify({visible:'notification-only-hidden'})});
  for (const keyword of ['placeholder','notification-only-hidden']) {
    expect((await searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:keyword})).items).toEqual([]);
  }
  const result = await searchApprovalWorkbench(store,user,{role:'notifier'});
  expect(result.items[0]).toMatchObject({paramsJson:'{"visible":"NeedLE","password":"[REDACTED]","nested":[{"apiKey":"[REDACTED]"}]}',inputJson:'{"more":"Other visible"}'});
  expect(result.items[1]).toMatchObject({paramsJson:null,inputJson:null});
  const query = vi.spyOn(db,'query');
  expect((await searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:'needle'})).items.map(item=>item.cardId)).toEqual([1]);
  const scanSql = query.mock.calls.find(([sql])=>sql.includes('r.status AS run_status'))![0];
  expect(scanSql).not.toMatch(/r\.params_json|r\.input_json|LOWER\(|INSTR\([^)]*(?:params_json|input_json)/);
});

it('paginates only visible matches across multiple scan chunks, not raw hidden hits', async () => {
  const {store,insert} = fixture();
  for (let id=1;id<=650;id++) insert(id,{approver_ids:id%101===0?'00123':'456',params_json:JSON.stringify({password:'needle',visible:id%101===0?'NeedLE':'no-match'})});
  const first = await searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:'needle',limit:2});
  expect(first.items.map(item=>item.cardId)).toEqual([101,202]);
  const second = await searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:'NEEDLE',limit:2,cursor:first.nextCursor!});
  expect(second.items.map(item=>item.cardId)).toEqual([303,404]);
  const range = await searchApprovalWorkbench(store,user,{role:'notifier',inputKeyword:'needle',start:5,end:6});
  expect(range.items.map(item=>item.cardId)).toEqual([505,606]);
  expect(range.nextCursor).toBeNull();
});

it('never reads live inputs, even if the run schema lacks those columns or the run is deleted', async () => {
  const {raw,store,insert} = fixture();
  insert(1,{approver_ids:'123',status:'approved',approved_by:'123',params_json:'{"original":true}',input_json:'{"card":"kept"}',input_snapshot_at:42});
  raw.exec('DELETE FROM flow_runs');
  expect(await store.findWorkbenchById!(1)).toMatchObject({params_json:'{"original":true}',input_json:'{"card":"kept"}',input_snapshot_at:42});
  expect((await searchApprovalWorkbench(store,user,{personalStatus:'handled',inputKeyword:'kept'})).items).toMatchObject([{cardId:1,paramsJson:'{"original":true}',inputJson:'{"card":"kept"}',canAct:false}]);
});

it('bounds each input-bearing SQL scan to two cards without truncating >64KiB inputs', async () => {
  const {db,store,insert} = fixture();
  const params = JSON.stringify({keep:'界'.repeat(30_000)}), input = JSON.stringify({text:'x'.repeat(70_000),find:'NeedLE'});
  for (let id=1;id<=5;id++) insert(id,{approver_ids:'00123',params_json:params,input_json:input});
  const query = vi.spyOn(db,'query');
  const first = await searchApprovalWorkbench(store,user,{inputKeyword:'needle',limit:3});
  expect(first.items.map(item=>item.cardId)).toEqual([1,2,3]);
  for (const item of first.items) expect(item).toMatchObject({paramsJson:params,inputJson:input});
  const scans = query.mock.calls.filter(([sql])=>sql.includes('r.status AS run_status'));
  expect(scans.length).toBeGreaterThan(1);
  for (const [sql,parameters] of scans) {
    expect(sql).toMatch(/LIMIT \?$/);
    expect(parameters!.at(-1)).toBe(2);
    expect(sql).not.toMatch(/SUBSTR|LEFT\(|r\.params_json|r\.input_json|LOWER\(/i);
  }
  const second = await searchApprovalWorkbench(store,user,{inputKeyword:'NEEDLE',limit:3,cursor:first.nextCursor!});
  expect(second.items.map(item=>item.cardId)).toEqual([4,5]);
  expect(second.nextCursor).toBeNull();
});
