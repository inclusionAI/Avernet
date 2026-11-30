import { expect, it } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { CallbackCompensationService } from '../service.js';
import type { CompensationTransport } from '../types.js';
import { CallbackCompensationSource } from '../../../repositories/callback-compensation-source.js';
import { fixture, NOW } from './fixture.js';
import { mysqlDialect, zdasDialect } from '@avernet/clawweb-shared/server/db/dialect';

it.each([mysqlDialect,zdasDialect])('$name source binds numeric Unix seconds and preserves inclusive completion boundaries',async dialect=>{
  const f=fixture();
  const start=NOW/1000-60, end=NOW/1000;
  for(const [flowId,completed_at] of [['before',start-1],['at-start',start],['middle',start+1],
    ['at-end',end],['after',end+1],['unfinished',null]] as const)f.run(flowId,{completed_at});
  f.run('other-workflow',{workflow_id:'other',completed_at:start});
  const parameters:unknown[][]=[];
  const database:IDatabase={dbType:dialect.name==='zdas'?'zdas':'mysql',dialect,
    async query<T>(sql:string,params?:unknown[]){parameters.push(params??[]);return f.db.query<T>(sql,params);},
    exec:f.db.exec.bind(f.db),transaction:f.db.transaction.bind(f.db),close:async()=>{}};
  try{
    const source=new CallbackCompensationSource(database);
    expect(await source.candidates('wf',{configId:'callback-string-id',
      from:new Date(start*1000).toISOString(),to:new Date(end*1000).toISOString()}))
      .toMatchObject({ flowIds: ['at-start','middle','at-end'] });
    expect(parameters[0]).toEqual(['wf',start,end,21]);
    expect(parameters[0].slice(1).every(value=>typeof value==='number')).toBe(true);
    // Fractional ISO bounds must not be rounded outward to include adjacent integer seconds.
    expect(await source.candidates('wf',{configId:'callback-string-id',
      from:new Date(start*1000+1).toISOString(),to:new Date(end*1000-1).toISOString()})).toMatchObject({ flowIds: ['middle'] });
    expect(parameters[1]).toEqual(['wf',start+0.001,end-0.001,21]);
  }finally{await f.close();}
});
it.each([mysqlDialect,zdasDialect])('$name accepts canonical BIGINT completion/retry strings without an evidence provider or key',async dialect=>{
  const f=fixture();f.run();f.config();
  const database:IDatabase={dbType:dialect.name==='zdas'?'zdas':'mysql',dialect,
    async query<T>(sql:string,params?:unknown[]){
      const rows=await f.db.query<T>(sql,params);
      if(sql.includes('FROM flow_runs'))for(const row of rows){
        const r=row as Record<string,unknown>;
        for(const field of ['completed_at','retry_epoch'])if(r[field]!=null)r[field]=String(r[field]);
      }
      return rows;
    },exec:f.db.exec.bind(f.db),transaction:fn=>f.db.transaction(()=>fn(database)),close:async()=>{}};
  const transport:CompensationTransport=async request=>{f.calls.push(request);return {status:204};};
  const service=new CallbackCompensationService(database,{environment:'pre',transport,now:()=>NOW});
  try{
    const source=new CallbackCompensationSource(database),snapshot=(await source.snapshot('wf','flow-1'))!;
    expect(snapshot.run.retry_epoch).toBe(0);expect(source.completedAt(snapshot)).toBe(NOW/1000-10);
    expect(await service.capabilities('wf')).toMatchObject({executionEnabled:true,blockedReasons:[]});
    const preview=await service.preview('wf','admin',{configId:'callback-string-id',flowIds:['flow-1']});
    expect(preview.items[0]).toMatchObject({status:'eligible',reasons:['NO_TERMINAL_CALLBACK_LOG']});
    // Read-only MySQL/ZDAS source normalization; no live database is claimed.
    expect(f.calls).toHaveLength(0);
  }finally{await service.close();await f.close();}
});
it.each([mysqlDialect,zdasDialect])('$name completion parsing rejects noncanonical/unsafe BIGINT values locally',async dialect=>{
  const f=fixture();const source=new CallbackCompensationSource({...f.db,dialect} as IDatabase);
  try{
    for(const value of [null,undefined,'',' ','01','1e9','1.0','-1',0.5,-1,NaN,Infinity,
      '9007199254740992',Number.MAX_SAFE_INTEGER+1,'8640000000001','2026-11-28T04:00:00Z'])
      expect(source.completedAt({run:{completed_at:value},nodes:[],trial:false,snapshotHash:''})).toBeNull();
    for(const value of [0,'0',NOW/1000,String(NOW/1000)])
      expect(source.completedAt({run:{completed_at:value},nodes:[],trial:false,snapshotHash:''})).toBe(Number(value));
  }finally{await f.close();}
});
