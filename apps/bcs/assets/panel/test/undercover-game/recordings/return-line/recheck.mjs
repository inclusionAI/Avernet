// Offline consistency checks on public node states, counters and relative times.
// The movie is separate from the two pairs. No credentials or live service needed.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';

const file = path => readFileSync(new URL(path, import.meta.url));
const digest = path => createHash('sha256').update(file(path)).digest('hex');
const { games, movieSha256, builds, replay, exits } = JSON.parse(file('./recheck.json'));
assert.equal(digest('../return-line.mp4'), movieSha256);
assert.notEqual(builds[0], builds[1]);

const phases = ['speaking', 'voting', 'voting', 'pk_speaking', 'pk_voting', 'speaking', 'speaking', 'voting'];
const ordinals = [1, 1, 1, 2, 2, 2, 2, 3, 4, 5, 6, 6, 7, 8, 8];
const lanes = ['offline', 'graph', 'pending-human-nodes', 'graph', 'pending-human-nodes'];
const integer = x => Number.isSafeInteger(x) && x >= 0;
const sum = a => a.reduce((n, v) => n + v, 0);
const median = a => {
  const sorted = [...a].sort((x, y) => x - y);
  return (sorted[Math.floor((a.length - 1) / 2)] + sorted[Math.floor(a.length / 2)]) / 2;
};

function checkRun(run, index) {
  const { timing, phase, stop } = run;
  const seats = index >= 5 ? [1, 2, 3, 5, 6] : index === 3 ? [2, 4] : [1, 2, 3, 4, 5, 6];
  const voting = phase.endsWith('voting');
  const players = seats.map(n => (voting ? 'vote_' : 'speak_') + n);
  const expected = [...players, ...(voting ? ['vote_start', 'tally'] : ['collect'])];
  assert.deepEqual(Object.keys(timing).sort(), expected.sort());
  assert.equal(run.round, index < 5 ? 1 : 2);
  assert.equal(run.attempt, [2, 6].includes(index) ? 2 : 1);
  assert.equal(stop, ({1: 'vote_6', 5: 'speak_5'})[index] ?? null);
  assert.equal(run.status, stop ? 'failed' : 'completed');
  for (const [start, end] of Object.values(timing)) {
    assert.ok((integer(start) && integer(end) && end >= start) ||
      (stop && (start === null || integer(start)) && end === null));
  }
  if (stop) return;
  const starts = players.map(id => timing[id][0]);
  const ends = players.map(id => timing[id][1]);
  if (voting) {
    assert.ok(timing.vote_start[1] <= Math.min(...starts));
    assert.ok(Math.max(...starts) < Math.min(...ends));
    assert.ok(timing.tally[0] >= Math.max(...ends));
  } else {
    const order = [...players, 'collect'];
    for (let i = 1; i < order.length; i++) assert.ok(timing[order[i]][0] >= timing[order[i - 1]][1]);
  }
}

function measure(batch, current) {
  let checks = 0, nodes = 0, all = 0, exact = 0, gaps = 0, votes = 0, same = 0, focus = 0;
  const delays = [];
  for (const game of batch) {
    const { runs, posts, probes, checkpoints, samples, cost } = game;
    assert.equal(game.sha, builds[Number(current)]);
    assert.deepEqual(runs.map(r => r.phase), phases);
    runs.forEach(checkRun);
    const sent = game.scenario === 'accepted';
    const turns = sent ? [1, 2, 3, 4, 5] : [1, 3, 4, 5];
    assert.deepEqual(posts, turns.map(n => [n, n, [1, 4].includes(n) ? 'speak_4' : 'vote_4', 200]));
    assert.equal(game.reopenedEmpty, true);
    assert.ok(integer(game.elapsed) && game.elapsed > 0);
    assert.ok(Object.values(cost).every(integer));
    assert.equal(cost.vote === 0, current);
    assert.deepEqual(probes.map(p => p.lane), lanes);
    for (const [i, p] of probes.entries()) {
      const vote = i >= 3;
      const run = vote ? 2 : 1;
      assert.deepEqual([p.kind, p.ordinal], [vote ? 'vote' : 'speech', run]);
      assert.ok(p.retained && p.hidden && p.released && p.recoveredMs > 0);
      assert.ok(p.start < p.retry && p.start + p.failedMs <= p.retry);
      if (i) assert.ok(p.aborted && p.failedRoutes.includes(p.lane));
      assert.deepEqual([p.before, p.during, p.post], Array(3).fill(Number(vote)));
      assert.deepEqual([p.initialChecks, p.restoredChecks], vote ? [2, 2] : [0, 0]);
      // A scheduled graph read can overlap the manual recheck.
      assert.ok(p.reads.every(([, ordinal]) => ordinal === run));
      const routes = p.reads.map(([route]) => route).sort();
      assert.deepEqual(routes, routes.length === 3 ? ['graph', 'graph', 'pending'] : ['graph', 'pending']);
      assert.equal(p.focus, vote ? (current ? 'selected' : 'other') : 'text');
      if (current && vote) assert.ok(p.spaceKept && p.tabConfirm);
      delays.push(p.recoveredMs);
      if (p.focus === 'selected') focus++;
    }
    const valid = (n, s) => s.length === Object.keys(runs[n - 1].timing).length && /^[PRCF]+$/.test(s);
    // Checkpoints wait for alignment. Compare observer, response and displayed states.
    assert.deepEqual(checkpoints.map(row => row[4]), ordinals);
    for (const [label, , shown, read, run, requested, returned, graph, response, screen] of checkpoints) {
      assert.ok(read <= shown && valid(run, graph));
      assert.deepEqual([requested, returned, response, screen], [run, run, graph, graph]);
      if (label.endsWith('-stopped')) assert.ok(graph.includes('F'));
      if (label === 'final') assert.match(graph, /^C+$/);
      checks++;
      nodes += graph.length;
    }
    // Periodic samples do not wait. Keep every disagreement and gap.
    for (const [count, n, graph, screen] of samples) {
      assert.ok(integer(count) && count > 0);
      if (n === 0) {
        assert.ok(['nodes', 'other', 'transition'].includes(graph));
        gaps += count;
        continue;
      }
      assert.ok(valid(n, graph) && valid(n, screen));
      all += count;
      if (graph === screen) exact += count;
      if (runs[n - 1].phase.endsWith('voting')) {
        votes += count;
        if (graph === screen) same += count;
      }
    }
  }
  const reads = sum(batch.map(g => sum(Object.values(g.cost))));
  const perMinute = +(reads * 60000 / sum(batch.map(g => g.elapsed))).toFixed(2);
  return { checks, nodes, all, exact, gaps, votes, same, focus, retryMs: median(delays),
    ballotReads: sum(batch.map(g => g.cost.vote)), reads, perMinute };
}

assert.deepEqual(games.map(g => g.scenario), ['unsent', 'accepted', 'unsent', 'accepted', 'film']);
const earlier = measure(games.slice(0, 2), false);
const current = measure(games.slice(2, 4), true);
const film = measure(games.slice(4), true);
assert.deepEqual(earlier, { checks: 30, nodes: 208, all: 1049, exact: 869, gaps: 132,
  votes: 509, same: 405, focus: 0, retryMs: 84.5, ballotReads: 43, reads: 498, perMinute: 96.38 });
assert.deepEqual(current, { checks: 30, nodes: 208, all: 965, exact: 832, gaps: 120,
  votes: 499, same: 429, focus: 4, retryMs: 121.5, ballotReads: 0, reads: 474, perMinute: 99.74 });
assert.deepEqual([film.checks, film.nodes, film.ballotReads], [15, 104, 0]);
console.table({ earlier, current, film });

// Zero-latency replay summaries. Each offset reuses the same 16 voting traces.
assert.deepEqual(replay.map(r => r[0]), [0, 250, 500, 750]);
for (const [, pairs] of replay) {
  assert.equal(pairs.length, 16);
  for (const [a, b] of pairs) assert.ok(integer(a) && integer(b) && b <= a);
}
const pairs = replay.flatMap(r => r[1]);
assert.deepEqual([0, 1].map(i => sum(pairs.map(p => p[i]))), [199904, 154286]);
assert.equal(pairs.filter(([a, b]) => b < a).length, 62);
console.log('Film and evidence verified. Replay summaries: 62 shorter, 2 unchanged.');

// The movie stays pinned to the previous release. The four later sessions
// cover both shortcuts, in opposite build orders, with a fresh run each time.
assert.equal(builds[1], 'd916d4d24c7f6d8175e795e0e0e1ee5316c0bdfdace341029b254d14d6f6821f');
assert.deepEqual(exits.map(x => x.target), ['notebook', 'notebook', 'room', 'room']);
const latest = exits[1].sha;
assert.match(latest, /^[a-f0-9]{64}$/);
assert.ok(!builds.includes(latest));
for (const [i, x] of exits.entries()) {
  const fixed = i === 1 || i === 2;
  assert.equal(x.sha, fixed ? latest : builds[1]);
  assert.ok(x.served.length > 0 && x.served.every(hash => hash === x.sha));
  assert.equal(x.status, 'failed');
  assert.deepEqual(x.during, { theme: fixed ? 'line' : x.target, form: !fixed, checks: fixed ? 0 : 2,
    enabled: !fixed, verifying: fixed, point: fixed });
  assert.deepEqual(x.after, { theme: x.target, form: false });
  assert.deepEqual(x.submissions, [1, 1, 1]); // Only the earlier speech had been sent.
  assert.deepEqual(x.submittedRuns, [1, 3, 4, 5]);
  assert.equal(x.voteReads, 0);
  assert.equal(x.reopenedEmpty, true);
  assert.deepEqual(x.failures, lanes.map(lane => [lane, true, true, 0]));
  assert.deepEqual(x.checkpoints.map(p => p[0]), ordinals);
  for (const [run, requested, returned, graph, response, screen] of x.checkpoints) {
    assert.match(graph, /^[PRCF]+$/);
    assert.equal(graph.length, Object.keys(games[2].runs[run - 1].timing).length);
    assert.deepEqual([requested, returned, response, screen], [run, run, graph, graph]);
  }
  assert.match(x.checkpoints[6][3], /F/);
  assert.match(x.checkpoints[11][3], /F/);
  assert.match(x.checkpoints.at(-1)[3], /^C+$/);
}
if (process.argv.includes('--check-build')) {
  assert.equal(digest('../../../../dist/index.umd.js'), latest, 'use the build from the latest two exit checks');
}
console.log('Both exits checked. Four sessions, 60 checkpoints, no extra submissions.');
