// Run with plain Node. No live group, credentials or network required.
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { states } from './sample.mjs';

const read = name => JSON.parse(readFileSync(new URL(name, import.meta.url), 'utf8'));
const runs = read('run-timing.json');
const { rows, orders, states: recordedStates, periodMs } = read('snapshots.json');
assert.deepEqual(recordedStates, states);
assert.deepEqual(runs.map(r => [r.round, r.phase]), [
  [1,'speaking'], [1,'voting'], [1,'pk_speaking'], [1,'pk_voting'], [2,'speaking'], [2,'voting'],
]);
assert.deepEqual(runs.map(r => r.run), [1,2,3,4,5,6]);

// Rows are recorded on the observer clock, including the gap while a UMD
// is remounting. The graph read and DOM read are sequential, not atomic.
const counts = { exact: 0, different: 0, switching: 0, missing: 0, readError: 0 };
const valid = (run, codes) => {
  assert.equal(codes.length, runs[run - 1].nodes.length);
  for (const c of codes) assert.ok(Object.values(states).includes(c));
};
// This fixture has no retries. These are the forward states of each
// successful execution. Preserve any observation where the DOM leads.
const rank = x => 'PARC'.indexOf(x);
let behind = 0, ahead = 0, unranked = 0, regressions = 0;
const lastDOM = new Map();
let last = 0, maxGap = 0, maxPair = 0, comparableNodes = 0, matchingNodes = 0;
for (const [ms, readMs, pairMs, run, server, view, dom] of rows) {
  assert.ok(ms >= last && readMs >= 0 && pairMs >= readMs);
  if (last) maxGap = Math.max(maxGap, ms - last);
  last = ms;
  maxPair = Math.max(maxPair, pairMs);
  if (server !== '!') valid(run, server);
  if (dom && dom !== '!') valid(view, dom);
  if (server === '!' || dom === '!') counts.readError++;
  else if (!dom) counts.missing++;
  else if (run !== view) counts.switching++;
  else {
    comparableNodes += server.length;
    for (let i = 0; i < server.length; i++) {
      const from = rank(server[i]), to = rank(dom[i]);
      if (server[i] === dom[i]) matchingNodes++;
      else if (from < 0 || to < 0) unranked++;
      else if (from > to) behind++;
      else ahead++;
      const previous = lastDOM.get(run);
      if (previous && to >= 0 && rank(previous[i]) > to) regressions++;
    }
    lastDOM.set(run, dom);
    if (server === dom) counts.exact++;
    else counts.different++;
  }
}
assert.equal(Object.values(counts).reduce((a,b) => a+b, 0), rows.length);

let edges = 0, nodes = 0, runningSeen = 0;
const lag = [];
for (const run of runs) {
  const samples = rows.filter(r => r[3] === run.run);
  const ids = run.nodes.map(n => n.node_id);
  const byId = Object.fromEntries(run.nodes.map(n => [n.node_id, n]));
  const finished = 'C'.repeat(ids.length);
  assert.deepEqual(orders.dom[run.run],ids);
  assert.deepEqual(orders.server[run.run],ids);
  assert.ok(run.clientReads.length > 0);
  assert.ok(samples.some(r => r[4].includes('R') && r[5] === run.run && r[4] === r[6]));
  assert.ok(samples.some(r => r[4] === finished && r[5] === run.run && r[6] === finished));
  assert.equal(lastDOM.get(run.run), finished);
  assert.equal(new Set(run.edges.map(e => e.source + '>' + e.target)).size, run.edges.length);
  assert.equal(new Set(ids).size, ids.length);
  for (const [i,n] of run.nodes.entries()) {
    assert.equal(n.status, 'completed');
    assert.equal(n.attempt, 0);
    assert.ok(Number.isInteger(n.started_at) && n.completed_at >= n.started_at);
    const server = samples.find(r => r[4][i] === 'C');
    const dom = samples.find(r => r[5] === run.run && r[6][i] === 'C');
    assert.ok(server && dom);
    // Time from the first observed completed graph read to the first DOM
    // observation of that completion. A state may change between the reads.
    lag.push(dom[0] + dom[2] - (server[0] + server[1]));
    if (samples.some(r => r[5] === run.run && r[6][i] === 'R')) runningSeen++;
  }
  const has = (from,to) => run.edges.some(e => e.source === from && e.target === to);
  for (const {source, target} of run.edges) assert.ok(byId[source].completed_at <= byId[target].started_at);
  const speech = ids.filter(id => id.startsWith('speak_')).sort((a,b) => byId[a].started_at - byId[b].started_at);
  const votes = ids.filter(id => /^vote_\d+$/.test(id));
  let overlap, wait;
  if (speech.length) {
    assert.equal(speech.length, run.round === 2 ? 5 : run.phase === 'pk_speaking' ? 2 : 6);
    for (let i = 0; i < speech.length; i++) {
      for (const successor of [...speech.slice(i+1),'collect']) assert.ok(has(speech[i], successor));
    }
    if (run.phase === 'pk_speaking') assert.deepEqual(speech.slice().sort(), ['speak_2','speak_4']);
  } else {
    assert.equal(votes.length, run.round === 1 ? 6 : 5);
    for (const v of votes) assert.ok(has('vote_start', v) && has(v, 'tally'));
    assert.equal(run.edges.length, 2 * votes.length);
    overlap = Math.min(...votes.map(v => byId[v].completed_at)) - Math.max(...votes.map(v => byId[v].started_at));
    assert.ok(overlap > 0);
    wait = byId.tally.started_at - Math.max(...votes.map(v => byId[v].completed_at));
    assert.ok(samples.some(r => r[5] === run.run && votes.every(v => r[4][ids.indexOf(v)] === 'R' && r[6][ids.indexOf(v)] === 'R')));
  }
  if (run.round === 2) assert.ok(!ids.some(id => id.endsWith('_4')));
  nodes += ids.length;
  edges += run.edges.length;
  console.log(run.round, run.phase, samples.length, 'samples', overlap ? 'ballot overlap ' + overlap + ' ms, tally gap ' + wait + ' ms' : speech.join(' > '));
}
assert.equal(nodes,39);
assert.equal(edges,73);
lag.sort((a,b) => a-b);
const percentile = p => lag[Math.ceil(p * lag.length) - 1];
console.log({ periodMs, samples:rows.length, ...counts, maxGap, maxPair });
assert.equal(matchingNodes + behind + ahead + unranked, comparableNodes);
console.log({ comparableNodes, matchingNodes, behind, ahead, unranked, regressions, finalMatches: runs.length });
console.log({ nodes, edges, runningSeen, completedSeen:lag.length, observedMs:{
  min:lag[0], median:percentile(0.5), p95:percentile(0.95), max:lag.at(-1),
}});
