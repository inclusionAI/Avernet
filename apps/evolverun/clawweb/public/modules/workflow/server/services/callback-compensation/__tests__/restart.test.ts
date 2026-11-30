import { expect, it } from 'vitest';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { CallbackCompensationService } from '../service.js';
import { fixture, NOW } from './fixture.js';
it.each(['succeeded', 'completed', 'failed', 'cancelled', 'canceled', 'aborted'].flatMap(runStatus =>
  (['queued', 'sending'] as const).map(state => ({ runStatus, state }))))
  ('real file SQLite closes/reopens and safely recovers $runStatus / $state',async ({ runStatus, state })=>{
  const directory=mkdtempSync(join(tmpdir(),'cb-compensation-'));const path=join(directory,'durable.sqlite');
  const f=fixture(path);let restarted:CallbackCompensationService|undefined;let reopened:SqliteDatabase|undefined;
  try {
    f.run('flow-1', { status: runStatus, result_json: ['succeeded', 'completed'].includes(runStatus) ? '{}' : null });
    const notifyEvent = ['succeeded', 'completed'].includes(runStatus) ? 'workflow_succeeded' : runStatus === 'failed' ? 'workflow_failed' : 'workflow_cancelled';
    f.config('callback-string-id', { notify_on: JSON.stringify([notifyEvent]) });const {batch}=await f.queued();
    const frozen=rawMetadata(f.raw);
    expect(frozen).toMatchObject({workflowId:'wf',flowId:'flow-1',configId:'callback-string-id', metadataVersion: 2, runStatus, notifyEvent });
    expect(frozen).not.toHaveProperty('rawBody');
    if(state==='sending')f.raw.prepare("UPDATE workflow_callback_compensation_items SET state='sending',sending_until_ms=?").run(NOW-1);
    await f.close();const raw=new Database(path);reopened=new SqliteDatabase(raw);let posts=0;
    restarted=new CallbackCompensationService(reopened,{environment:'pre',now:()=>NOW+16*60_000,
      transport:async()=>{posts++;return{status:204};}});
    await restarted.tick();await restarted.tick();const result=await restarted.get('wf','admin',batch.batchId);
    expect(result.items[0].state).toBe(state==='queued'?'received':'unknown');expect(posts).toBe(state==='queued'?1:0);
    expect(raw.prepare('SELECT notify_event FROM http_callback_logs').all()).toEqual([{ notify_event: notifyEvent }]);
    expect(result.items[0]).toMatchObject({ runStatus, notifyEvent, auditPending: false });
    expect(rawMetadata(raw)).toEqual(frozen);
  }finally{await restarted?.close();await reopened?.close();await f.close();rmSync(directory,{recursive:true,force:true});}
});

function rawMetadata(raw: Database.Database) {
  const row=raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_items').get() as {frozen_cipher:string};
  return JSON.parse(row.frozen_cipher);
}
