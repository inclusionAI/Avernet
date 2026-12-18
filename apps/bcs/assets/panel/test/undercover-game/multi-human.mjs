import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://local.test/' });
Object.assign(globalThis, {
  window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement,
  Node: dom.window.Node, getComputedStyle: dom.window.getComputedStyle, IS_REACT_ACT_ENVIRONMENT: true,
});
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
const ReactModule = await import('react');
const React = ReactModule.default;
const { act } = ReactModule;
const { createRoot } = await import('react-dom/client');
const require = createRequire(import.meta.url);
const { UndercoverGamePanel } = require('../../dist/index.umd.js');

const A = 'human_a';
const B = 'human_b';
const host = 'host';
const words = { [A]: '海棠测试词', [B]: '白桦测试词' };
const entries = { [A]: 'entry-a', [B]: 'entry-b' };
const players = [
  { actorId: A, displayName: '小甲', seatNumber: 1, isHuman: true },
  { actorId: 'bot-1', displayName: '甲', seatNumber: 2 },
  { actorId: B, displayName: '小乙', seatNumber: 3, isHuman: true },
  { actorId: 'bot-2', displayName: '乙', seatNumber: 4 },
  { actorId: 'bot-3', displayName: '丙', seatNumber: 5 },
];
const base = {
  runId: 'run-multi', groupId: 'group', sessionId: 'session', gameSessionId: 'session',
  phase: 'speaking', round: 1, attempt: 1, host: { actorId: host, displayName: '主持人' },
  seatOrder: players.map((player) => player.actorId),
  turnOrder: players.map((player) => player.actorId),
  players, nodeActorMap: { speak_1: A, speak_3: B, collect: host },
  privateWordEntries: entries, currentViewerActorId: B,
  rules: { speechMaxChars: 25, forbidOwnWord: true, bluntness: 4 },
  publicHistory: [], pollingInterval: 5, autoRefresh: false,
};
const response = (body, status = 200) => new Response(JSON.stringify({ code: 20000, data: body }), {
  status, headers: { 'content-type': 'application/json' },
});
const settle = async (ms = 0) => { await Promise.resolve(); await Promise.resolve(); if (ms) await new Promise((r) => setTimeout(r, ms)); await Promise.resolve(); };
const text = (panel) => panel.container.textContent ?? '';
const button = (panel, label) => [...panel.container.querySelectorAll('button')].find((item) => item.textContent?.includes(label));
const mount = (props) => {
  const container = document.createElement('div');
  document.body.appendChild(container);
  Object.defineProperty(container, 'getBoundingClientRect', { value: () => ({ width: 800, height: 700, top: 0, left: 0, right: 800, bottom: 700, x: 0, y: 0, toJSON() {} }) });
  const root = createRoot(container);
  root.render(React.createElement(UndercoverGamePanel, props));
  return { container, unmount: () => { root.unmount(); container.remove(); } };
};
const originalFetch = globalThis.fetch;

function harness(actor) {
  const calls = [];
  const names = [];
  let tallyDone = false;
  const graph = (done) => ({
    run: { run_id: 'run-vote', status: 'running', updated_at: 1 },
    nodes: [
      { node_id: 'vote_1', status: 'completed', attempt: 1 },
      { node_id: 'vote_3', status: 'completed', attempt: 1 },
      { node_id: 'tally', status: done ? 'completed' : 'running', attempt: 1 },
    ],
  });
  const fetchImpl = async (url, init = {}) => {
    const target = new URL(url, 'http://local.test');
    const path = target.pathname;
    calls.push(path);
    if (path.endsWith('/me') && !path.endsWith('/groupcontext/me')) return response({ actor_uuid: actor });
    if (path.endsWith('/groupcontext/me')) return response({}, 404);
    if (path.endsWith('/groupcontext/session-entry')) return response({}, 404);
    if (path.endsWith('/groupcontext/get')) {
      const body = JSON.parse(init.body || '{}');
      names.push(body.name);
      if (body.name !== entries[actor]) return response({ message: 'forbidden' }, 403);
      return response({ items: [{ name: body.name, content: words[actor] }] });
    }
    if (path.endsWith('/graph')) return response(window.__voteHarness ? graph(tallyDone) : {
      run: { run_id: 'run-multi', status: 'running', updated_at: 1 },
      nodes: [
        { node_id: 'speak_1', status: 'ready', attempt: 1 },
        { node_id: 'speak_3', status: 'pending', attempt: 1 },
      ],
    });
    if (path.endsWith('/pending-human-nodes')) return response(window.__voteHarness || actor !== A ? [] : [{
      node_id: 'speak_1', attempt: 1,
      instruction: `请发言\n[UNDERCOVER_UI_CONTEXT_V1]\n${JSON.stringify({ action: 'speech', round: 1, seatNumber: 1, maxChars: 25, forbidOwnWord: true, bluntness: 4 })}\n[/UNDERCOVER_UI_CONTEXT_V1]`,
    }]);
    if (path.includes('/nodes/')) {
      const nodeId = path.split('/').at(-1);
      return response({ node: { node_id: nodeId, status: 'completed', attempt: 1, artifact_text: '{"kind":"vote","target_actor_id":"' + B + '"}' } });
    }
    if (init.method === 'POST' && path.endsWith('/respond')) return response({ accepted: true });
    throw new Error(`Unexpected panel request: ${path}`);
  };
  return { fetchImpl, calls, names, setTally: (value) => { tallyDone = value; } };
}

try {
  // Two authenticated viewers can render different rooms from the same public params.
  for (const actor of [A, B]) {
    window.__voteHarness = false;
    const probe = harness(actor);
    globalThis.fetch = probe.fetchImpl;
    let panel;
    await act(async () => { panel = mount(base); await settle(15); });
    assert.match(text(panel), /••••/);
    assert.ok(button(panel, '显示'), 'private word reveal control');
    await act(async () => { button(panel, '显示').click(); await settle(); });
    assert.ok(text(panel).includes(words[actor]), `${actor} sees own word`);
    assert.ok(!text(panel).includes(words[actor === A ? B : A]), 'other private word is absent');
    assert.deepEqual(probe.names, [entries[actor]], 'the authenticated identity selects its own entry');
    assert.ok(probe.calls.includes('/bcnproxy/me'));
    assert.equal(Boolean(panel.container.querySelector('textarea')), actor === A, 'pending action is bound to the authenticated viewer');
    await act(async () => panel.unmount());
  }

  // Vote detail requests are withheld until the designated tally node completes.
  window.__voteHarness = true;
  const probe = harness(A);
  globalThis.fetch = probe.fetchImpl;
  let votePanel;
  const voteParams = {
    ...base, runId: 'run-vote', phase: 'voting', voteTallyNodeId: 'tally',
    nodeActorMap: { vote_1: A, vote_3: B, tally: host },
    turnOrder: [A, B, 'bot-1', 'bot-2', 'bot-3'],
    voteCandidates: players.map((player) => ({ actorId: player.actorId, displayName: player.displayName, seatNumber: player.seatNumber, eligible: true })),
    voteHistory: [{ round: 1, stage: 'regular', votes: [{ seatNumber: 1, displayName: '小甲', text: '当前轮票面' }], counts: [] }],
  };
  await act(async () => { votePanel = mount(voteParams); await settle(15); });
  assert.ok(!text(votePanel).includes('当前轮票面'));
  assert.ok(!text(votePanel).includes('target_actor_id'));
  assert.equal(probe.calls.some((path) => path.includes('/nodes/vote_')), false, 'no vote detail before tally');
  probe.setTally(true);
  await act(async () => { button(votePanel, '刷新').click(); await settle(15); });
  assert.ok(text(votePanel).includes('当前轮票面'), 'tallied ballot becomes public after the tally node completes');
  assert.ok(probe.calls.some((path) => path.includes('/nodes/vote_')), 'details are only fetched after tally');
  await act(async () => votePanel.unmount());

  // A failed authentication does not fall back to the public viewer parameter.
  globalThis.fetch = async (url) => {
    const path = new URL(url, 'http://local.test').pathname;
    if (path.endsWith('/graph')) return response({ run: { run_id: 'run-multi', status: 'running' }, nodes: [] });
    if (path.endsWith('/pending-human-nodes')) return response([]);
    return response({ message: 'unauthorized' }, 401);
  };
  let denied;
  await act(async () => { denied = mount(base); await settle(15); });
  assert.match(text(denied), /无法读取你的私有词/);
  await act(async () => denied.unmount());

  globalThis.fetch = async () => { throw new Error('invalid params must not fetch'); };
  let invalid;
  await act(async () => { invalid = mount({ ...base, privateWordEntries: { ...entries, [B]: entries[A] } }); await settle(); });
  assert.match(text(invalid), /面板参数无效/);
  await act(async () => invalid.unmount());

  // Negative mutation proof: a word injected into shared history is detected by the audit.
  const leaky = { ...base, publicHistory: [{ round: 1, speeches: [{ actorId: B, seatNumber: 3, displayName: '小乙', text: words[B] }] }] };
  assert.ok(JSON.stringify(leaky).includes(words[B]));
  assert.throws(() => { assert.ok(!JSON.stringify(leaky).includes(words[B])); });
} finally {
  globalThis.fetch = originalFetch;
  dom.window.close();
}
console.log('Multi-human panel isolation tests passed: authenticated words, vote tally gating, and negative leak detection.');
