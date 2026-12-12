import Database from 'better-sqlite3'
import express, { type Request } from 'express'
import type { Server } from 'node:http'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { createApprovalWorkbenchRouter } from '../approval-workbench'
import { createApprovalRouter } from '../approval'
import { createApprovalWorkbenchStore } from '../../repositories/approval-workbench-store'
import type { ApprovalWorkbenchStore } from '../../services/approval-workbench'

const servers: Server[] = [], connections: SqliteDatabase[] = []
afterEach(async()=>{
  await Promise.all(servers.splice(0).map(server=>new Promise<void>(resolve=>server.close(()=>resolve()))))
  await Promise.all(connections.splice(0).map(db=>db.close()))
})
const origin = 'https://workbench.example'
const principal = async (req: Request) => {
  const user = req.headers.cookie?.match(/^session=(notifier|approver|dual|admin|stranger)$/)?.[1]
  if (!user) return null
  return {userId:({notifier:'123',approver:'456',dual:'789',admin:'999',stranger:'321'})[user]!,isAdmin:user==='admin'}
}
async function fixture(options: {allowGet?:boolean;allowPost?:boolean;override?:Partial<ApprovalWorkbenchStore>} = {}) {
  const raw = new Database(':memory:')
  raw.exec(`CREATE TABLE flow_runs(flow_id TEXT PRIMARY KEY,status TEXT); INSERT INTO flow_runs VALUES('f','waiting');
    CREATE TABLE approval_cards(id INTEGER PRIMARY KEY,flow_id TEXT,node_id TEXT,workflow_id TEXT,workflow_title TEXT,
      approval_type TEXT,message TEXT,card_fields_json TEXT,approver_ids TEXT,approver_names TEXT,approval_policy TEXT,
      approved_by TEXT,rejected_by TEXT,status TEXT,delivery_mode TEXT,created_at INTEGER,resolved_at INTEGER,comment TEXT,
      processed_at INTEGER,gmt_create INTEGER,gmt_modified INTEGER,notification_ids TEXT,notification_names TEXT,params_json TEXT,input_json TEXT,input_snapshot_at INTEGER);
    INSERT INTO approval_cards(id,flow_id,node_id,workflow_id,workflow_title,approval_type,message,card_fields_json,
      approver_ids,approver_names,approval_policy,approved_by,rejected_by,status,delivery_mode,created_at,
      notification_ids,notification_names,params_json,input_json,input_snapshot_at)
    VALUES(1,'f','n','wf','Workflow','review','Please review','[]','00456,789','Approver,Dual','all','','','pending','card-web',100,
      '00123,00789','Notifier,Dual','{"ticket":"literal_%"}','{"message":"INPUT snapshot"}',42)`)
  const db = new SqliteDatabase(raw);connections.push(db)
  const store = {...createApprovalWorkbenchStore(db),...options.override}
  const app = express(); app.use(express.json())
  app.use('/api/approval',createApprovalWorkbenchRouter(store,principal,{publicBaseUrl:origin,allowGet:options.allowGet,allowPost:options.allowPost}))
  app.use('/api/approval',createApprovalRouter(db,{
    resolveSessionIdentity:async req=>{const actor=await principal(req);return actor?{ok:true,userId:actor.userId}:{ok:false,error:'unauthenticated'}},
    dingTalk:{clientId:'test-client',corpId:'test-corp',exchangeAuthCode:async code=>code==='notifier-code'?{ok:true,userId:'123'}:{ok:false,error:'invalid code'}},
  }))
  const server = app.listen(0,'127.0.0.1');servers.push(server)
  await new Promise<void>(resolve=>server.once('listening',resolve))
  const base = `http://127.0.0.1:${(server.address() as {port:number}).port}/api/approval`
  const get = (path: string, user='notifier', headers: Record<string,string> = {}) => fetch(`${base}${path}`,{headers:{cookie:`session=${user}`,...headers}})
  const post = (path: string, body: unknown, user='notifier', headers: Record<string,string> = {}) => fetch(`${base}${path}`,{method:'POST',headers:{cookie:`session=${user}`,origin,'content-type':'application/json',...headers},body:JSON.stringify(body)})
  return {raw,store,get,post}
}

describe('role-aware authenticated workbench routes', () => {
  it('returns role echo, snapshots, names and actor permissions without changing existing date formats', async () => {
    const {get} = await fixture()
    const response = await get('/search?role=notifier&personalStatus=pending')
    expect(response.status).toBe(200);expect(response.headers.get('cache-control')).toBe('no-store')
    const data = await response.json()
    expect(data).toMatchObject({role:'notifier',page:{returned:1,hasMore:false,nextCursor:null},items:[{cardId:1,notificationIds:['00123','00789'],notificationNames:['Notifier','Dual'],approverNames:['Approver','Dual'],personalStatus:null,taskStatus:'pending',canAct:false,inputSnapshotAt:42,createdAt:'1970-01-01T00:01:40.000Z',approvalUrl:`${origin}/approval/1`}]})
    expect(data.items[0].paramsJson).toBeNull()
    expect(data.items[0].inputJson).toBeNull()
    expect((await(await get('/search?role=notifier&inputKeyword=literal_%25')).json()).items).toEqual([])
    expect((await(await get('/search?role=notifier&inputKeyword=literal_%25','dual')).json()).items[0].paramsJson).toBe('{"ticket":"literal_%"}')
    expect(data).not.toHaveProperty('total')
    expect((await(await get('/search','approver')).json()).role).toBe('approver')
    expect((await(await get('/search?role=notifier','dual')).json()).items[0].canAct).toBe(true)
    expect((await(await get('/search?empId=789','admin')).json()).items[0].canAct).toBe(false)
    expect((await get('/search?empId=789&role=notifier')).status).toBe(403)
  })
  it('uses the explicit detail projection and authorizes exact normalized notifier membership read-only', async () => {
    const {get,store,raw} = await fixture()
    const projection = vi.spyOn(store,'findWorkbenchById'), legacy = vi.spyOn(store,'findById')
    let response = await get('/workbench/1')
    expect(response.status).toBe(200)
    expect(await response.json()).toMatchObject({id:1,canAct:false,taskStatus:'pending',notificationIds:['00123','00789'],inputSnapshotAt:42,createdAt:100,paramsJson:null,inputJson:null})
    expect(projection).toHaveBeenCalledWith(1);expect(legacy).not.toHaveBeenCalled()
    expect((await(await get('/workbench/1','approver')).json()).canAct).toBe(true)
    expect((await(await get('/workbench/1','dual')).json()).canAct).toBe(true)
    expect((await(await get('/workbench/1','admin')).json()).canAct).toBe(false)
    expect((await get('/workbench/1','stranger')).status).toBe(403)
    raw.exec("UPDATE approval_cards SET notification_ids='9123,1234'")
    expect((await get('/workbench/1')).status).toBe(403)
    raw.exec('UPDATE approval_cards SET notification_ids=NULL')
    expect((await get('/workbench/1')).status).toBe(403)
    response = await get('/workbench/1','approver')
    expect(await response.json()).toMatchObject({notificationIds:null})
  })
  it('fails closed rather than silently falling back to the legacy detail reader', async () => {
    const legacy = vi.fn().mockResolvedValue({id:1})
    const {get} = await fixture({override:{findWorkbenchById:undefined,findById:legacy}})
    expect((await get('/workbench/1')).status).toBe(503)
    expect(legacy).not.toHaveBeenCalled()
  })
  it('grants no notification-only rights on either old action endpoint or workbench resolve', async () => {
    const {raw,get,post} = await fixture()
    expect((await get('/workbench/1')).status).toBe(200)
    for (const path of ['/workbench/1/resolve','/1/resolve/session']) {
      expect((await post(path,{action:'approve',empId:'456',role:'approver'})).status).toBe(403)
      expect((await post(path,{action:'approve'},'admin')).status).toBe(403)
    }
    expect((await post('/1/resolve',{action:'approve',empId:'456',authCode:'notifier-code'})).status).toBe(403)
    expect(raw.prepare('SELECT approved_by,rejected_by,status FROM approval_cards').get()).toEqual({approved_by:'',rejected_by:'',status:'pending'})
    expect((await post('/workbench/1/resolve',{action:'approve'},'dual')).status).toBe(200)
    expect((await(await get('/search?role=notifier&personalStatus=pending','dual')).json()).items[0]).toMatchObject({canAct:false,personalStatus:'approved',taskStatus:'pending'})
    expect((await post('/workbench/1/resolve',{action:'reject'},'dual')).status).toBe(409)
  })
  it('retains current/latest status safety rather than deriving workflow state from snapshots', async () => {
    const {raw,get,post} = await fixture()
    raw.exec("UPDATE flow_runs SET status='cancelled'")
    expect((await(await get('/search?role=notifier&personalStatus=pending')).json()).items).toEqual([])
    expect((await(await get('/workbench/1','dual')).json()).canAct).toBe(false)
    expect((await post('/workbench/1/resolve',{action:'approve'},'dual')).status).toBe(409)
    raw.exec("UPDATE approval_cards SET status='rejected',rejected_by='456'")
    expect((await(await get('/search?role=notifier&personalStatus=handled')).json()).items[0]).toMatchObject({taskStatus:'rejected',personalStatus:null,canAct:false,inputSnapshotAt:42})
  })
  it('preserves read-origin, verified session and administrator boundaries for both roles', async () => {
    const {get,post} = await fixture()
    for (const path of ['/search?role=notifier','/workbench/1']) {
      expect((await get(path,'invalid',{'x-user-id':'123','x-is-admin':'true'})).status).toBe(401)
      expect((await get(path,'notifier',{origin:'https://evil.example'})).status).toBe(403)
      expect((await get(path,'notifier',{'sec-fetch-site':'same-site'})).status).toBe(403)
      expect((await get(path,'notifier',{origin,'sec-fetch-site':'same-origin'})).status).toBe(200)
    }
    expect((await get('/search?role=notifier&scope=all')).status).toBe(403)
    expect((await get('/search?role=notifier&scope=all','admin')).status).toBe(200)
    expect((await post('/workbench/1/resolve',{action:'approve'},'dual',{origin:'https://evil.example'})).status).toBe(403)
    expect((await post('/workbench/1/resolve',{action:'approve'},'invalid')).status).toBe(401)
  })
  it.each(['role=owner','role=notifier&role=approver','inputKeyword=x&inputKeyword=y',`inputKeyword=${'x'.repeat(257)}`])('rejects malformed new filters (%s)', async query => {
    const {get} = await fixture()
    expect((await get(`/search?${query}`)).status).toBe(400)
  })
  it('keeps POST search opt-in and host-authenticated with GET independently disabled', async () => {
    const {post,get} = await fixture({allowGet:false,allowPost:true})
    expect((await get('/search?role=notifier')).status).not.toBe(200)
    expect((await post('/search',{role:'notifier',inputKeyword:'literal_%',limit:1})).status).toBe(200)
    expect((await post('/search',{role:'notifier',inputKeyword:'literal_%'},'invalid',{'x-user-id':'123'})).status).toBe(401)
    expect((await post('/search',{role:'notifier',scope:'all'})).status).toBe(403)
    const all = await post('/search',{role:'notifier',scope:'all',inputKeyword:'SNAPSHOT'},'admin')
    expect(all.status).toBe(200);expect(await all.json()).toMatchObject({role:'notifier',scope:'all',items:[{cardId:1,canAct:false}]})
    expect((await post('/search',{role:'notifier',inputKeyword:['literal_%']})).status).toBe(400)
    expect((await post('/search',{role:'notifier',inputKeyword:'x'.repeat(257)})).status).toBe(400)
  })
  it('isolates HTTP cursors by role and keyword but accepts the explicit default role and equivalent case', async () => {
    const {raw,get} = await fixture()
    raw.exec('INSERT INTO approval_cards SELECT 2,flow_id,node_id,workflow_id,workflow_title,approval_type,message,card_fields_json,approver_ids,approver_names,approval_policy,approved_by,rejected_by,status,delivery_mode,99,resolved_at,comment,processed_at,gmt_create,gmt_modified,notification_ids,notification_names,params_json,input_json,input_snapshot_at FROM approval_cards WHERE id=1')
    raw.exec("UPDATE approval_cards SET approved_by='456'")
    const first = await(await get('/search?personalStatus=handled&limit=1&inputKeyword=snapshot','approver')).json()
    const cursor = encodeURIComponent(first.nextCursor)
    expect(first.nextCursor).toBeTruthy()
    expect((await get(`/search?role=notifier&personalStatus=handled&inputKeyword=snapshot&cursor=${cursor}`,'approver')).status).toBe(400)
    expect((await get(`/search?personalStatus=handled&inputKeyword=other&cursor=${cursor}`,'approver')).status).toBe(400)
    const second = await get(`/search?role=approver&personalStatus=handled&inputKeyword=SNAPSHOT&cursor=${cursor}`,'approver')
    expect(second.status).toBe(200);expect((await second.json()).items.map((item:{cardId:number})=>item.cardId)).toEqual([2])
  })
  it('returns no-store 503 on scan, detail or run-state failures without leaking driver contents', async () => {
    const log = vi.spyOn(console,'error').mockImplementation(()=>{})
    try {
      for (const override of [
        {scan:vi.fn().mockRejectedValue(new Error('private driver input'))},
        {findWorkbenchById:vi.fn().mockRejectedValue(new Error('private driver input'))},
        {findRunStatus:vi.fn().mockRejectedValue(new Error('private driver input'))},
      ]) {
        const {get} = await fixture({override})
        const response = await get('scan' in override?'/search?role=notifier':'/workbench/1')
        expect(response.status).toBe(503);expect(response.headers.get('cache-control')).toBe('no-store')
        expect(await response.text()).not.toContain('private driver input')
      }
      expect(JSON.stringify(log.mock.calls)).not.toContain('private driver input')
    } finally { log.mockRestore() }
  })
})


describe('workbench detail CSV name alignment', () => {
  it.each([
    {label:'leading empty slot',csv:', Alex , Chris ',expected:['','Alex','Chris']},
    {label:'middle empty slot',csv:' Alex , , Chris ',expected:['Alex','','Chris']},
    {label:'trailing empty slot',csv:' Alex , Chris ,',expected:['Alex','Chris','']},
    {label:'all empty slots',csv:',,',expected:['','','']},
    {label:'missing names',csv:null,expected:[]},
    {label:'empty names',csv:'',expected:[]},
    {label:'blank names',csv:'  ',expected:[]},
  ])('preserves $label in authenticated detail responses', async ({csv,expected}) => {
    const {raw,get} = await fixture()
    raw.prepare("UPDATE approval_cards SET approver_ids='001,002,003',notification_ids='004,005,006',approver_names=?,notification_names=?").run(csv,csv)
    const response = await get('/workbench/1','admin')
    expect(response.status).toBe(200)
    expect(await response.json()).toMatchObject({approverIds:['001','002','003'],notificationIds:['004','005','006'],
      approverNames:expected,notificationNames:csv == null ? null : expected,canAct:false})
  })
  it('continues to trim and filter empty identity and decision entries', async () => {
    const {raw,get} = await fixture()
    raw.exec("UPDATE approval_cards SET approver_ids=' ,00456, ,789, ',notification_ids=' ,00123, ,00789, ',approved_by=' ,00456, ',rejected_by=' ,789, '")
    const response = await get('/workbench/1')
    expect(response.status).toBe(200)
    expect(await response.json()).toMatchObject({approverIds:['00456','789'],notificationIds:['00123','00789'],approvedBy:['00456'],rejectedBy:['789'],canAct:false})
  })
})

it('only returns and searches sanitized snapshots to real approvers or verified admins, never by display name', async () => {
  const {raw,get} = await fixture();
  raw.prepare('UPDATE approval_cards SET params_json=?,input_json=?,notification_names=?,approver_names=?').run(
    JSON.stringify({visible:'Safe visible',password:'hidden-pass',nested:[{_clawmind_state:{value:'hidden-runtime'},accessToken:'hidden-token'}]}),
    JSON.stringify({keep:'visible-input'}),'456,999','123,321');
  for (const actor of ['notifier','approver','dual','admin']) {
    const detail = await get('/workbench/1',actor);
    expect(detail.status).toBe(200);
    const body = await detail.json();
    if (actor === 'notifier') {
      expect(body).toMatchObject({paramsJson:null,inputJson:null,canAct:false});
      expect((await(await get('/search?role=notifier&inputKeyword=visible',actor)).json()).items).toEqual([]);
    } else {
      expect(body).toMatchObject({paramsJson:'{"visible":"Safe visible","password":"[REDACTED]","nested":[{"accessToken":"[REDACTED]"}]}',inputJson:'{"keep":"visible-input"}'});
    }
    for (const hidden of ['hidden-pass','hidden-runtime','hidden-token']) {
      expect((await(await get(`/search?scope=all&inputKeyword=${hidden}`,'admin')).json()).items).toEqual([]);
    }
  }
  expect((await get('/workbench/1','stranger')).status).toBe(403);
});

it('keeps detail and search input snapshots stable when run fields change or disappear', async () => {
  const {raw,get} = await fixture();
  // Workbench storage must not depend on these source columns on read.
  raw.exec("ALTER TABLE flow_runs ADD COLUMN params_json TEXT; ALTER TABLE flow_runs ADD COLUMN input_json TEXT; UPDATE flow_runs SET params_json='{}',input_json='{}'");
  const first = await(await get('/workbench/1','approver')).json();
  expect(first).toMatchObject({paramsJson:'{"ticket":"literal_%"}',inputJson:'{"message":"INPUT snapshot"}',inputSnapshotAt:42});
  raw.exec("UPDATE flow_runs SET params_json='null',input_json='null'; UPDATE approval_cards SET approved_by='00456',status='approved'");
  let detail = await(await get('/workbench/1','approver')).json();
  expect(detail).toMatchObject({paramsJson:first.paramsJson,inputJson:first.inputJson,inputSnapshotAt:42,canAct:false});
  raw.exec('DELETE FROM flow_runs');
  detail = await(await get('/workbench/1','approver')).json();
  expect(detail).toMatchObject({paramsJson:first.paramsJson,inputJson:first.inputJson,inputSnapshotAt:42,runStatus:null});
  expect((await(await get('/search?personalStatus=handled&inputKeyword=snapshot','approver')).json()).items).toMatchObject([{cardId:1,paramsJson:first.paramsJson,inputJson:first.inputJson,inputSnapshotAt:42,canAct:false}]);
});
