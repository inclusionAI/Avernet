import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { WorkflowAutomationRepository } from '@avernet/workflow/server/repositories/workflow-automation-repository';
import type { ClawWebLifecycle } from '../bootstrap.js';
const state = vi.hoisted(() => ({ db: null as IDatabase | null,
  send: vi.fn(async (_input: {recipientUserId: string; title: string; text: string}) => ({ processQueryKey: 'controlled-receipt' })) }));
vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({db: state.db}), closeDatabase: vi.fn(),
}));
vi.mock('@avernet/clawevolve', async () => {
  const {Router} = await import('express');
  return {createClawevolveModule: () => ({start: async()=>{}, stop: async()=>{}, publicRouter: Router(), benchRouter: Router()})};
});
vi.mock('@avernet/clawinsight', async () => {
  const {Router} = await import('express');
  return {createInsightRuntime: () => ({service: {}, notificationSender: {sendNotification: state.send}}),
    createInsightManagementRuntime: () => ({ router: Router() }), createInsightRouter: () => Router(), createSessionRecoveryRouter: () => Router()};
});
// No AIS, automatic-analysis starter or real notification transport is available.
vi.mock('../repair-ais-execution.js', () => ({resolveRepairAisConfiguration: async()=>null}));
import {createClawWebBootstrap} from '../public-bootstrap.js';
let lifecycle: ClawWebLifecycle | void;
afterEach(async()=>{
  await lifecycle?.stop?.(); lifecycle=undefined;
  if(state.db)await state.db.close();state.db=null;
  vi.restoreAllMocks();vi.unstubAllEnvs();state.send.mockReset();
});
it('drains a manual completion through the public bootstrap repair timer without AIS, automatic-analysis configuration or a compensation worker', async()=>{
  const info=vi.spyOn(console,'info').mockImplementation(()=>{});
  const raw=new Database(':memory:');const db=new SqliteDatabase(raw);state.db=db;
  await runMigrations(db,'sqlite');
  raw.exec("INSERT INTO workflow_specs (workflow_id,spec_json,owner_id) VALUES ('wf','{}','334018'); INSERT INTO bot_workflow_permissions (bot_owner_id,workflow_id,can_edit) VALUES ('334018','wf',1)");
  const repo=new WorkflowAutomationRepository(db);
  const job=await repo.ensure('wf','auto_notice','manual-completion',{kind:'completion',title:'优化草稿已可审阅',text:'请审阅草稿',path:'/workflows/workspace?workflowId=wf&repairTaskId=task'},0);
  const polls: Array<()=>unknown>=[];const setIntervalOriginal=globalThis.setInterval;
  const repairTimers: Array<ReturnType<typeof setInterval>>=[];
  const policyRefreshTimers: Array<ReturnType<typeof setInterval>>=[];
  const compensationTimers: Array<ReturnType<typeof setInterval>>=[];
  vi.spyOn(globalThis,'setInterval').mockImplementation(((callback:()=>unknown,delay:number)=>{
    const timer=setIntervalOriginal(callback,delay);
    if(delay===15000){polls.push(callback);repairTimers.push(timer);}
    if(delay===10_000)policyRefreshTimers.push(timer);
    if(delay===5000)compensationTimers.push(timer);
    return timer;
  }) as typeof setInterval);
  vi.stubEnv('PORT','0');vi.stubEnv('CLAWWEB_PUBLIC_BASE_URL','http://127.0.0.1:5189');
  lifecycle=await createClawWebBootstrap().start({environment:'prod',profile:'public',config:{},configSources:[]});
  expect(info).toHaveBeenCalledWith(expect.stringContaining('"event":"consumer_configured"'));
  expect(info).toHaveBeenCalledWith(expect.stringContaining('"consumer":"notification_only"'));
  expect(info).toHaveBeenCalledWith(expect.stringContaining('"senderConfigured":true'));
  expect(polls).toHaveLength(1);
  expect(repairTimers).toHaveLength(1);
  expect(policyRefreshTimers).toHaveLength(1);
  expect(compensationTimers).toHaveLength(0);
  await polls[0]();
  await vi.waitFor(async()=>expect((await repo.get(job.id))?.status).toBe('done'));
  expect(state.send).toHaveBeenCalledOnce();
  expect(info).toHaveBeenCalledWith(expect.stringContaining('"event":"accepted"'));
  expect(state.send).toHaveBeenCalledWith({recipientUserId:'334018',title:'优化草稿已可审阅',text:'请审阅草稿\n\n[查看工作流并处理](http://127.0.0.1:5189/workflows/workspace?workflowId=wf&repairTaskId=task)'});
  await polls[0]();await vi.waitFor(()=>expect(state.send).toHaveBeenCalledOnce());
  const warn=vi.spyOn(console,'warn').mockImplementation(()=>{});
  state.send.mockRejectedValueOnce(new Error('HTTP 403 private-provider-secret'));
  const rejected=await repo.ensure('wf','auto_notice','provider-rejected',{kind:'completion',title:'草稿',text:'私密正文',path:'/task'},0);
  await polls[0]();await vi.waitFor(async()=>expect((await repo.get(rejected.id))?.status).toBe('retryable'));
  expect(warn).toHaveBeenCalledWith(expect.stringContaining('"reason":"NOTIFICATION_HTTP_REJECTED"'));
  expect(warn).toHaveBeenCalledWith(expect.stringContaining('"httpStatus":"403"'));
  expect(JSON.stringify(warn.mock.calls)).not.toContain('private-provider-secret');
  const clearing=vi.spyOn(globalThis,'clearInterval');
  await lifecycle?.stop?.();lifecycle=undefined;
  for (const timer of [repairTimers[0], policyRefreshTimers[0]]) {
    expect(clearing.mock.calls.filter(([handle]) => handle === timer)).toHaveLength(1);
  }
});
