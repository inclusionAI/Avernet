// Offline audit of the four follow-up games. No network, DOM, or dependencies.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const { games, umdSha256 } = JSON.parse(readFileSync(new URL('./recheck.json', import.meta.url)));
assert.deepEqual(games.map(g => g.scenario), ['normal', 'unsent', 'accepted', 'recorded']);
const totals = { checkpoints: 0, nodes: 0, samples: 0, comparable: 0, exact: 0, pairs: 0, equal: 0 };

for (const { scenario, runs, posts, checkpoints, samples } of games) {
  // One browser seat. The original ballot reached BCS only in the accepted
  // failure case and normal play. Both restarts require a fresh response.
  const votes = { normal: [2, 4], unsent: [3, 5], accepted: [2, 3, 5], recorded: [3, 5] }[scenario];
  const pk = votes.at(-1) - 1;
  const expected = [[1, 'speak_4', 200], [pk, 'speak_4', 200], ...votes.map(n => [n, 'vote_4', 200])];
  assert.deepEqual(posts, expected.sort((a, b) => a[0] - b[0]));
  assert.deepEqual(runs.filter(r => r.fault).map(r => r.fault), scenario === 'normal' ? [] : ['vote_6', 'speak_5']);
  for (const [i, run] of runs.entries()) {
    const { timing, phase, fault } = run;
    assert.ok(Object.values(timing).every(([start, end]) =>
      fault || (Number.isInteger(start) && Number.isInteger(end) && start >= 0 && start <= end)));
    if (fault) {
      const next = runs[i + 1];
      assert.deepEqual([next.round, next.phase, next.attempt], [run.round, phase, run.attempt + 1]);
      continue;
    }
    const seats = run.round === 2 ? [1, 2, 3, 5, 6] : [1, 2, 3, 4, 5, 6];
    if (phase.endsWith('voting')) {
      assert.equal(Object.keys(timing).length, seats.length + 2);
      const ballots = seats.map(n => timing['vote_' + n]);
      const starts = ballots.map(t => t[0]), ends = ballots.map(t => t[1]);
      assert.ok(timing.vote_start[1] <= Math.min(...starts));
      assert.ok(Math.max(...starts) < Math.min(...ends));
      assert.ok(timing.tally[0] >= Math.max(...ends));
    } else {
      const speakers = phase === 'pk_speaking' ? [2, 4] : seats;
      const order = [...speakers.map(n => timing['speak_' + n]), timing.collect];
      assert.equal(order.length, Object.keys(timing).length);
      for (let j = 1; j < order.length; j++) assert.ok(order[j][0] >= order[j - 1][1]);
    }
  }

  // States follow the sorted keys of timing. Sample counts preserve stretches
  // of repeated readings, including the gaps with no comparable workflow.
  function compare(run, graph, panel) {
    const width = Object.keys(runs[run - 1].timing).length;
    for (const s of [graph, panel]) {
      assert.equal(s.length, width);
      assert.match(s, /^[PRCF]+$/);
    }
    return [...graph].filter((v, i) => v === panel[i]).length;
  }
  const nodes = totals.nodes;
  for (const [run, graph, panel] of checkpoints) {
    assert.equal(graph, panel);
    totals.checkpoints++;
    totals.nodes += compare(run, graph, panel);
  }
  console.log(scenario, checkpoints.length, 'checkpoints,', totals.nodes - nodes, 'node comparisons');
  for (const [count, run, graph, panel] of samples) {
    assert.ok(Number.isSafeInteger(count) && count > 0);
    totals.samples += count;
    if (run === 0) continue;
    totals.comparable += count;
    if (graph === panel) totals.exact += count;
    totals.pairs += graph.length * count;
    totals.equal += compare(run, graph, panel) * count;
  }
}
assert.deepEqual(totals, { checkpoints: 56, nodes: 383, samples: 2026, comparable: 1745, exact: 1481, pairs: 11833, equal: 11328 });
console.log({ umdSha256, ...totals });
