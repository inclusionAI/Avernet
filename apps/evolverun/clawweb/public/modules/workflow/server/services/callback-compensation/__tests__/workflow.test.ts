import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fixture, type Fixture } from './fixture.js';
let f: Fixture;
beforeEach(() => { f=fixture(); f.run(); f.config(); });
afterEach(async () => { await f.close(); });
const input = { configId:'callback-string-id',flowIds:['flow-1'] };
const createInput = (p: any) => ({ previewId:p.previewId,itemIds:[p.items[0].itemId],reason:'Reviewed notification recovery',requestKey:'request-key-12345' });

describe('durable ownership, freezing, request idempotency', () => {
  it('concurrent identical create calls return the same batch; reason/selection changes conflict', async () => {
    const s=f.service(), p=await s.preview('wf','admin',input), body=createInput(p);
    const results=await Promise.all(Array.from({length:8},()=>s.create('wf','admin',body)));
    expect(new Set(results.map(b=>b.batchId)).size).toBe(1);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({n:1});
    await expect(s.create('wf','admin',{...body,reason:'A different recovery reason'})).rejects.toMatchObject({code:'REQUEST_KEY_CONFLICT'});
    const another=await s.preview('wf','admin',input);
    await expect(s.create('wf','admin',{...body,previewId:another.previewId})).rejects.toMatchObject({code:'REQUEST_KEY_CONFLICT'});
    f.advance(16*60_000);
    expect((await s.create('wf','admin',body)).batchId).toBe(results[0].batchId);
  });
  it('distinct previews/operators can create separate items until a success-event log exists', async () => {
    const s=f.service(),p1=await s.preview('wf','admin',input),p2=await s.preview('wf','admin2',input);
    const results=await Promise.all([s.create('wf','admin',createInput(p1)),s.create('wf','admin2',createInput(p2))]);
    expect(new Set(results.map(result=>result.batchId)).size).toBe(2);
    const tokens=f.raw.prepare('SELECT delivery_key FROM workflow_callback_compensation_items').all() as {delivery_key:string}[];
    expect(tokens).toHaveLength(2);expect(new Set(tokens.map(row=>row.delivery_key)).size).toBe(2);
    // Local item ownership does not establish receiver delivery idempotency.
    f.log({status:'failed',config_id:'other',callback_url:'https://different.example.test'});
    await s.tick();
    expect(f.calls).toHaveLength(0);
    for(const [index,actor] of ['admin','admin2'].entries())
      expect((await s.get('wf',actor,results[index].batchId)).items[0]).toMatchObject({state:'skipped',reason:'CALLBACK_LOG_EXISTS'});
  });
  it.each([
    ["CREATE TRIGGER fail_batch BEFORE INSERT ON workflow_callback_compensation_batches BEGIN SELECT RAISE(ABORT, 'storage policy failure'); END",'SQLITE_CONSTRAINT_TRIGGER'],
    ['ALTER TABLE workflow_callback_compensation_batches ADD COLUMN storage_guard INTEGER NOT NULL DEFAULT 1 CHECK(storage_guard=0)','SQLITE_CONSTRAINT_CHECK'],
    ['ALTER TABLE workflow_callback_compensation_batches ADD COLUMN storage_guard TEXT NOT NULL','SQLITE_CONSTRAINT_NOTNULL'],
  ])('propagates non-unique database constraint failure (%s), not a reservation conflict',async(sql,code)=>{
    const s=f.service(),p=await s.preview('wf','admin',input);f.raw.exec(sql);
    await expect(s.create('wf','admin',createInput(p))).rejects.toMatchObject({code});
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({n:0});
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_items').get()).toEqual({n:0});
    expect(f.calls).toHaveLength(0);
  });
  it('expired preview cannot create new batch', async () => {
    const s=f.service(),p=await s.preview('wf','admin',input); f.advance(15*60_000);
    await expect(s.create('wf','admin',createInput(p))).rejects.toMatchObject({code:'PREVIEW_EXPIRED'});
  });
  it.each(['admin2',''])('preview/batch never usable by another or missing actor %j', async actor => {
    const {service:s,preview:p,batch}=await f.queued();
    await expect(s.create('wf',actor,{...createInput(p),requestKey:'another-key'})).rejects.toMatchObject({status:actor?404:403});
    await expect(s.get('wf',actor,batch.batchId)).rejects.toMatchObject({status:actor?404:403});
    await expect(s.stop('wf',actor,batch.batchId)).rejects.toMatchObject({status:actor?404:403});
  });
  it('cross-workflow and cross-environment ownership is enforced end-to-end', async () => {
    const {service:s,preview:p,batch}=await f.queued();
    await expect(s.create('other','admin',createInput(p))).rejects.toMatchObject({status:404});
    await expect(s.get('other','admin',batch.batchId)).rejects.toMatchObject({status:404});
    const prod=f.service({environment:'prod'});
    await expect(prod.create('wf','admin',createInput(p))).rejects.toMatchObject({status:404});
    await expect(prod.get('wf','admin',batch.batchId)).rejects.toMatchObject({status:404});
    await prod.tick(); expect(f.calls).toHaveLength(0);
    await expect(s.preview('other','admin',input)).rejects.toMatchObject({code:'CONFIG_NOT_FOUND'});
  });
  it.each(['short','x'.repeat(501)])('reason bounds: %j',async reason=>{
    const s=f.service(),p=await s.preview('wf','admin',input);
    await expect(s.create('wf','admin',{...createInput(p),reason})).rejects.toMatchObject({code:'REASON_REQUIRED_10_500'});
  });
  it('cannot select unknown or already-recorded items',async()=>{
    const s=f.service(),p=await s.preview('wf','admin',input);
    await expect(s.create('wf','admin',{...createInput(p),itemIds:['outside-preview']})).rejects.toMatchObject({code:'SELECTION_NOT_ELIGIBLE'});
    f.log(); const delivered=await s.preview('wf','admin',input);
    await expect(s.create('wf','admin',createInput(delivered))).rejects.toMatchObject({code:'SELECTION_NOT_ELIGIBLE'});
  });
  it.each([
    "UPDATE flow_runs SET status='running'", "UPDATE flow_runs SET retry_epoch=retry_epoch+1",
    "UPDATE flow_runs SET result_json='\"changed\"'", "UPDATE node_executions SET output_json='\"changed\"'",
    "UPDATE flow_runs SET current_phase='P7'",
  ])('rejects run/node/retry-fence drift on create: %s',async sql=>{
    const s=f.service(),p=await s.preview('wf','admin',input); f.raw.exec(sql);
    await expect(s.create('wf','admin',createInput(p))).rejects.toMatchObject({code:'RUN_SNAPSHOT_DRIFT'});
    expect(f.calls).toHaveLength(0);
  });
  it.each(["UPDATE http_callback_configs SET secret='rotated'", "UPDATE http_callback_configs SET enabled=0",
    "UPDATE http_callback_configs SET timeout_ms=9000", "UPDATE http_callback_configs SET url='https://other.example.test'",
    "UPDATE http_callback_configs SET include_node_output=1"] )('freezes config including secret/output/url on create: %s',async sql=>{
    const s=f.service(),p=await s.preview('wf','admin',input); f.raw.exec(sql);
    await expect(s.create('wf','admin',createInput(p))).rejects.toMatchObject({code:'CONFIG_DRIFT'});
  });
  it('pending compensation state is not delivery history; a log suppresses even a new callback config',async()=>{
    const {service:s}=await f.queued();
    f.config('new-config',{url:'https://cortex.example.test/new-version'});
    const nextInput={configId:'new-config',flowIds:['flow-1']};
    expect((await s.preview('wf','admin',nextInput)).items[0])
      .toMatchObject({status:'eligible',reasons:['NO_TERMINAL_CALLBACK_LOG']});
    f.log({status:'unknown',config_id:'deleted-config',callback_url:'https://different.example.test'});
    expect((await s.preview('wf','admin',nextInput)).items[0])
      .toMatchObject({status:'delivered',reasons:['CALLBACK_LOG_EXISTS']});
  });
  it('a success-event log appearing between preview and create rejects the selection',async()=>{
    const s=f.service(),p=await s.preview('wf','admin',input);
    f.log({status:'failed',config_id:'other',callback_url:'https://different.example.test'});
    await expect(s.create('wf','admin',createInput(p))).rejects.toMatchObject({code:'CALLBACK_LOG_EXISTS'});
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({n:0});
    expect(f.calls).toHaveLength(0);
  });
  it('callback-log read failure on create propagates without creating a batch',async()=>{
    const s=f.service(),p=await s.preview('wf','admin',input);f.raw.exec('DROP TABLE http_callback_logs');
    await expect(s.create('wf','admin',createInput(p))).rejects.toThrow(/no such table/);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({n:0});
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_items').get()).toEqual({n:0});
    expect(f.calls).toHaveLength(0);
  });
  it('all plaintext storage and DTOs exclude body values and signing secrets',async()=>{
    const {batch,preview}=await f.queued();
    const tables=['workflow_callback_compensation_previews','workflow_callback_compensation_batches','workflow_callback_compensation_items'];
    const stored=tables.flatMap(t=>f.raw.prepare(`SELECT * FROM ${t}`).all());
    expect(JSON.stringify([batch,preview,stored])).not.toMatch(/SENSITIVE|TEST-TOKEN|fake|secret_param/);
    const row=f.raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_items').get() as {frozen_cipher:string};
    const frozen=JSON.parse(row.frozen_cipher);
    expect(frozen).toMatchObject({workflowId:'wf',flowId:'flow-1',configId:'callback-string-id',
      snapshotHash:expect.stringMatching(/^[a-f0-9]{64}$/),configHash:expect.stringMatching(/^[a-f0-9]{64}$/)});
    for(const field of ['rawBody','rawBodyHash','secret','evidence','protectionKey'])expect(frozen).not.toHaveProperty(field);
  });
  it('metadata cannot widen node-output inclusion beyond the checked callback config',async()=>{
    const {batch,service:s}=await f.queued();
    const row=f.raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_items').get() as {frozen_cipher:string};
    const frozen=JSON.parse(row.frozen_cipher);frozen.includeNodeOutput=true;
    f.raw.prepare('UPDATE workflow_callback_compensation_items SET frozen_cipher=?').run(JSON.stringify(frozen));
    await s.tick();
    expect((await s.get('wf','admin',batch.batchId)).items[0])
      .toMatchObject({state:'skipped',reason:'FROZEN_SNAPSHOT_INVALID',auditPending:false});
    expect(f.calls).toHaveLength(0);
  });
  it.each(['v1.invalid.invalid.invalid','not-json','null','[]'])('invalid or legacy frozen record %s cannot execute',async value=>{
    const {batch,service:s}=await f.queued();
    f.raw.prepare('UPDATE workflow_callback_compensation_items SET frozen_cipher=?').run(value);
    await s.tick();await s.tick();expect(f.calls).toHaveLength(0);
    const result=await s.get('wf','admin',batch.batchId);
    expect(result.items[0]).toMatchObject({state:'skipped',reason:'FROZEN_SNAPSHOT_INVALID',auditPending:false});
    expect(result.counts).toMatchObject({queued:0,skipped:1});
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({n:0});
  });
});
