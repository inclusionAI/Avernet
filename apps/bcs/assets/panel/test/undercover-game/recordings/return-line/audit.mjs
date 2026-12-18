// node audit.mjs, standard Node library only. The files hold no instructions or artifacts.
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const read = name => JSON.parse(readFileSync(new URL(name, import.meta.url), 'utf8'));
const runs = read('run-timing.json');
const shots = read('snapshots.json');
assert.deepEqual(runs.map(r => [r.round, r.phase]), [
  [1,'speaking'],[1,'voting'],[1,'pk_speaking'],[1,'pk_voting'],[2,'speaking'],[2,'voting'],
]);
assert.equal(new Set(runs.map(x=>x.run)).size,6);
let total=0, edges=0, matched=0;
for (const run of runs) {
  const samples=shots.filter(s=>s.run===run.run);
  const byId=Object.fromEntries(run.nodes.map(x=>[x.node_id,x]));
  const ids=Object.keys(byId);
  assert.equal(samples.length,2);
  for (const s of samples) {
    assert.equal(s.phase,run.phase);
    assert.equal(s.round,run.round);
    assert.deepEqual(Object.keys(s.dom).sort(),ids.slice().sort());
    assert.deepEqual(s.server,s.dom);
    matched+=ids.length;
  }
  assert.ok(Object.values(samples[0].server).includes('running'));
  assert.ok(Object.values(samples[1].server).every(x=>x==='completed'));
  for(const n of run.nodes){
    assert.equal(n.status,'completed');
    assert.ok(Number.isInteger(n.started_at)&&n.completed_at>=n.started_at);
  }
  const has=(source,target)=>run.edges.some(e=>e.source===source&&e.target===target);
  for(const {source,target} of run.edges)assert.ok(byId[source].completed_at<=byId[target].started_at);
  const speech=ids.filter(id=>id.startsWith('speak_')).sort((a,b)=>byId[a].started_at-byId[b].started_at);
  const votes=ids.filter(id=>/^vote_\d+$/.test(id));
  let overlap;
  if (speech.length){
    assert.equal(speech.length,run.round===2?5:run.phase==='pk_speaking'?2:6);
    for(let i=0;i<speech.length;i++){
      for(const successor of [...speech.slice(i+1),'collect'])assert.ok(has(speech[i],successor));
    }
    if(run.phase==='pk_speaking')assert.deepEqual(speech.slice().sort(),['speak_2','speak_4']);
  } else {
    assert.equal(votes.length,run.round===1?6:5);
    for (const v of votes) assert.ok(has('vote_start',v)&&has(v,'tally'));
    assert.equal(run.edges.length,2*votes.length);
    overlap=Math.min(...votes.map(v=>byId[v].completed_at))-Math.max(...votes.map(v=>byId[v].started_at));
    assert.ok(overlap>0);
    assert.ok(votes.every(v=>samples[0].server[v]==='running'));
  }
  if(run.round===2)assert.ok(!ids.some(id=>id.endsWith('_4')));
  total+=ids.length;edges+=run.edges.length;
  console.log(run.round,run.phase,ids.length,'nodes',overlap?'all ballots overlapped for '+overlap+' ms':speech.join(' > '));
}
assert.equal(shots.length,12);
assert.equal(total,39);
assert.equal(matched,78);
console.log({runs:runs.length,uniqueNodes:total,checkedEdges:edges,compared:matched,mismatches:0});