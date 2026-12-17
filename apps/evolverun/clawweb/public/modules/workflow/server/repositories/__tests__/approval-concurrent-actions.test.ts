import { sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption'
import Database from 'better-sqlite3'
import { expect,it } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { ApprovalCardRepository } from '../approval-card-repository'
it('preserves both decisions when two approvers act concurrently',async()=>{
 const raw=new Database(':memory:');raw.exec(`CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY,status TEXT); INSERT INTO flow_runs VALUES('f','waiting'); CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT, node_id TEXT, workflow_id TEXT, workflow_title TEXT, approval_type TEXT, message TEXT, card_fields_json TEXT, approver_ids TEXT, approver_names TEXT, approval_policy TEXT, approved_by TEXT NOT NULL, rejected_by TEXT NOT NULL, status TEXT, delivery_mode TEXT, created_at INTEGER, resolved_at INTEGER, comment TEXT, processed_at INTEGER, gmt_create INTEGER NOT NULL DEFAULT (unixepoch()), gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())); INSERT INTO approval_cards (id,flow_id,node_id,workflow_id,workflow_title,approval_type,message,card_fields_json,approver_ids,approver_names,approval_policy,approved_by,rejected_by,status,delivery_mode,created_at,resolved_at,comment) VALUES(1,'f','n','wf',NULL,NULL,NULL,NULL,'123,456','A,B','all','','','pending','card-web',1,NULL,NULL);`)
 raw.exec(sqliteApprovalReadyDdl); raw.exec('ALTER TABLE flow_runs ADD COLUMN origin_bot_id TEXT; ALTER TABLE flow_runs ADD COLUMN completed_at INTEGER')
 const db=new SqliteDatabase(raw);try{
  const repo=new ApprovalCardRepository(db)
  const results=await Promise.all([repo.recordAction(1,'123','approve'),repo.recordAction(1,'456','approve')])
  const row=await repo.findById(1);expect(results.every(result=>result.ok)).toBe(true)
  expect(row?.approved_by.split(',').sort()).toEqual(['123','456']);expect(row?.status).toBe('approved')
  expect(raw.prepare('SELECT card_id, resolved_at FROM approval_ready_index').all()).toEqual([{card_id:1, resolved_at:row?.resolved_at}])
  expect(row?.gmt_create).toEqual(expect.any(Number));expect(row?.gmt_modified).toEqual(expect.any(Number))
 }finally{await db.close()}
})
it('returns a conflict after repeated compare-and-swap failures instead of losing an action',async()=>{
 const card={id:1,flow_id:'f',node_id:'n',delivery_mode:'card-web',approver_ids:'123',approved_by:'',rejected_by:'',status:'pending',approval_policy:'any'}
 const db={dbType:'sqlite',dialect:{driver:'sqlite'},transaction:async(fn:(tx:unknown)=>Promise<unknown>)=>fn(db),
  query:async(sql:string)=>sql.includes('FROM approval_cards')?[card]:[],exec:async()=>({affectedRows:0})}
 const result=await new ApprovalCardRepository(db as never).recordAction(1,'123','approve')
 expect(result).toMatchObject({ok:false,error:'审批状态已变更，请刷新后重试'})
})
