import { afterEach, expect, it } from 'vitest';
import express from 'express';
import type { Server } from 'node:http';
import { createApprovalRouter } from '../approval';
import type { ApprovalCardRow } from '../../repositories/approval-card-repository';
const servers: Server[]=[];
afterEach(async()=>{await Promise.all(servers.splice(0).map(s=>new Promise<void>((resolve,reject)=>s.close(err=>err?reject(err):resolve()))));});
async function fixture(content: unknown) {
 const row: ApprovalCardRow={id:1,flow_id:'flow-1',node_id:'review',workflow_id:'test',workflow_title:'流程',approval_type:'HUMAN_CONFIRM',message:'确认',card_fields_json:JSON.stringify(content),approver_ids:'reviewer',approver_names:'审核人',approval_policy:'any',approved_by:'',rejected_by:'',status:'pending',delivery_mode:'card-web',created_at:100,resolved_at:null,comment:null};
 const db={dialect:{driver:'sqlite'},dbType:'sqlite',transaction:async(fn:(tx:unknown)=>Promise<unknown>)=>fn(db),query:async(_sql:string,p:unknown[])=>p?.[0]===1?[{...row}]:[],exec:async(_sql:string,p:unknown[])=>{[row.approved_by,row.rejected_by,row.status,row.resolved_at,row.comment]=p as any;return {affectedRows:1};}};
 const app=express();app.use(express.json());app.use('/approval',createApprovalRouter(db as any, {
 dingTalk: {
   clientId: 'test-client-id',
   corpId: 'test-corp-id',
   exchangeAuthCode: async (authCode: string) => authCode === 'reviewer-code'
    ? { ok: true as const, userId: 'reviewer' }
    : authCode === 'stranger-code'
      ? { ok: true as const, userId: 'stranger' }
      : { ok: false as const, error: '授权码无效' },
  },
  resolveSessionIdentity: async (req) => req.headers.cookie === 'session=reviewer'
   ? { ok: true as const, userId: 'reviewer' }
   : req.headers.cookie === 'session=stranger'
     ? { ok: true as const, userId: 'stranger' }
     : { ok: false as const, error: '未登录' },
 }));
 const server=app.listen(0,'127.0.0.1');servers.push(server);await new Promise<void>(resolve=>server.once('listening',resolve));
 const base=`http://127.0.0.1:${(server.address() as any).port}/approval/1`;
 return {row,base};
}
it('serves legacy fields and configured display envelopes through the migrated API',async()=>{
 for(const content of [[{label:'任务',value:'T-1'}],{fields:[{label:'任务',value:'T-1'}],display:{title:'复核',confirmLabel:'执行处置',footer:''}}]){
  const {base}=await fixture(content);const data=await(await fetch(`${base}?empId=reviewer`)).json();
  expect(data.cardFields).toEqual([{label:'任务',value:'T-1'}]);expect(data.isApprover).toBe(true);
  if(!Array.isArray(content))expect(data.display).toEqual(content.display);else expect(data.display).toBeUndefined();
 }
});
it('uses the server-verified DingTalk user instead of a request empId for approval actions',async()=>{
 const {base}=await fixture([]);
 const submit=(authCode:string,empId?:string)=>fetch(`${base}/resolve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({authCode,empId,action:'approve',comment:'checked'})});
 expect((await submit('stranger-code','reviewer')).status).toBe(403);
 expect((await submit('reviewer-code','stranger')).status).toBe(200);
 const status=await(await fetch(`${base}/status`)).json();expect(status.status).toBe('approved');expect(status.resolvedAt).toBeGreaterThan(100);expect(status.approvedBy).toEqual(['reviewer']);
 expect((await submit('reviewer-code')).status).toBe(409);
});

it('rejects URL-era empId-only submissions and exposes public DingTalk auth config',async()=>{
 const {base,row}=await fixture([]);
 const config=await(await fetch(base.replace(/\/1$/, '/auth/dingtalk/config'))).json();
 expect(config).toEqual({clientId:'test-client-id',corpId:'test-corp-id'});
 const response=await fetch(`${base}/resolve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({empId:'reviewer',action:'approve'})});
 expect(response.status).toBe(401);
 expect((await response.json()).message).toBe('无法验证钉钉身份');
 expect(row.status).toBe('pending');
});

it('uses the server-verified ClawWeb session for workbench approval actions',async()=>{
 const {base,row}=await fixture([]);
 const submit=(cookie:string,empId?:string)=>fetch(`${base}/resolve/session`,{
  method:'POST',
  headers:{'Content-Type':'application/json',cookie,origin:new URL(base).origin},
  body:JSON.stringify({empId,action:'approve'}),
 });
 expect((await submit('session=stranger','reviewer')).status).toBe(403);
 expect(row.status).toBe('pending');
 expect((await submit('session=reviewer','stranger')).status).toBe(200);
 expect(row.approved_by).toBe('reviewer');
});

it('rejects unauthenticated workbench approval actions',async()=>{
 const {base,row}=await fixture([]);
 const response=await fetch(`${base}/resolve/session`,{
  method:'POST',
  headers:{'Content-Type':'application/json',origin:new URL(base).origin},
  body:JSON.stringify({action:'approve'}),
 });
 expect(response.status).toBe(401);
 expect((await response.json()).message).toBe('未登录');
 expect(row.status).toBe('pending');
});

it('does not expose a standalone auth-code exchange endpoint',async()=>{
 const {base}=await fixture([]);
 const response=await fetch(base.replace(/\/1$/, '/auth/dingtalk'),{
  method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({authCode:'reviewer-code'}),
 });
 expect(response.status).toBe(404);
});


it('retains missing and invalid approval responses', async () => {
  const {base}=await fixture([]);
  expect((await fetch(base.replace(/\/1$/, '/999'))).status).toBe(404);
  expect((await fetch(base.replace(/\/1$/, '/invalid'))).status).toBe(400);
});

it('keeps data resource section decisions in detail across resolve and detail reads', async () => {
 const sections=[{id:'assetSelection',title:'资产确认',items:[{id:'authAsset',label:'确认确权资产',expected:'recommended.table',customizable:true,actions:[{key:'accept',label:'使用推荐'},{key:'customize',label:'自定义'}]}]}];
 const {base,row}=await fixture({fields:[{label:'申请',value:'data resource'}],sections,display:{confirmLabel:'确认资产'}});
 const before=await(await fetch(`${base}?empId=reviewer`)).json();expect(before.sections).toEqual(sections);
 const detail={assetSelection:{authAsset:{action:'customize',value:'project.table'}}};
 const response=await fetch(`${base}/resolve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({authCode:'reviewer-code',action:'approve',comment:'已核对',detail})});
 expect(response.status).toBe(200);expect(row.delivery_mode).toBe('card-web');
 expect(JSON.parse(row.comment!)).toEqual({note:'已核对',detail});
 const after=await(await fetch(`${base}?empId=reviewer`)).json();expect(after.detail).toEqual(detail);expect(after.sections).toEqual(sections);
});

it('contains read and write driver errors before raw SQL/body/stacks reach a response or host logger', async () => {
 const {vi}=await import('vitest');
 const log=vi.spyOn(console,'error').mockImplementation(()=>{});
 const failure=Object.assign(new Error('private-message Alice Nora'),{sql:'private-insert {"secret":"business-json"}',sqlMessage:'private-sqlMessage',stack:'private-stack'});
 try {
  for(const operation of ['read','write']) {
   const row={id:1,flow_id:'f',node_id:'n',approver_ids:'reviewer',approved_by:'',rejected_by:'',status:'pending',approval_policy:'any'};
   const db={dialect:{driver:'sqlite'},dbType:'sqlite',transaction:async(fn:(tx:unknown)=>Promise<unknown>)=>fn(db),query:async(sql:string)=>{if(operation==='read')throw failure;return /FROM approval_cards/.test(sql) ? [row] : []},exec:async()=>{throw failure}};
   const forwarded=vi.fn();
   const app=express();app.use(express.json());app.use('/approval',createApprovalRouter(db as never,{resolveSessionIdentity:async()=>({ok:true,userId:'reviewer'}),dingTalk:{clientId:'client',corpId:'corp',exchangeAuthCode:async()=>({ok:true,userId:'reviewer'})}}));
   app.use(((error, _req, res, _next)=>{forwarded(error);res.status(500).json({message:'host error'})}) as express.ErrorRequestHandler);
   const server=app.listen(0,'127.0.0.1');servers.push(server);await new Promise<void>(resolve=>server.once('listening',resolve));
   const base=`http://127.0.0.1:${(server.address() as {port:number}).port}/approval`;
   const paths=operation==='read'?['/1','/1/status','/by-flow/f','/1/resolve/session']:['/1/resolve/session','/1/resolve'];
   for(const path of paths){
    const response=await fetch(base+path,path.includes('/resolve')?{method:'POST',headers:{'content-type':'application/json',origin:new URL(base).origin},body:JSON.stringify({action:'approve',authCode:'code',comment:'private-body'})}:{});
    expect(response.status).toBe(503);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.text()).not.toMatch(/private-|Alice|Nora|business-json|sqlMessage|stack/);
   }
   expect(forwarded).not.toHaveBeenCalled();
  }
  expect(JSON.stringify(log.mock.calls)).not.toMatch(/private-|Alice|Nora|business-json|sqlMessage|stack/);
 } finally {log.mockRestore()}
});
