import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createRequire } from 'node:module';
import { workflowFixtures } from './fixtures/workflow-graphs.mjs';
import { notebookScenario } from './fixtures/notebook.mjs';

const dom = new JSDOM('<main></main>', { url: 'http://preview.test' });
Object.assign(globalThis, {
  window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement,
  Node: dom.window.Node, getComputedStyle: dom.window.getComputedStyle, IS_REACT_ACT_ENVIRONMENT: true,
});
dom.window.HTMLElement.prototype.attachEvent = () => {};
dom.window.HTMLElement.prototype.detachEvent = () => {};
Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: window.localStorage });
Object.assign(globalThis, { location: window.location, history: window.history });
window.console = console;

const { createRoot } = await import('react-dom/client');
const { createElement, act } = await import('react');
const { UndercoverGamePanel } = createRequire(import.meta.url)('../../dist/index.umd.js');
const frame = document.querySelector('main');
const root = createRoot(frame);

const scene = () => frame.querySelector('[data-region="night-banquet"]');
const workflow = () => frame.querySelector('[aria-label="本轮协作流程"]');
const toggle = async label => act(() => [...frame.querySelectorAll('button')].find(b => b.textContent === label).click());

async function mount({ params, fetch }, initial = false) {
  globalThis.fetch = fetch;
  await act(() => root.render(createElement(UndercoverGamePanel, { ...params, autoRefresh: false })));
  // 切换对局或观察者会重建面板，不继承其他玩家的主题偏好。
  if (initial) assert.equal(frame.querySelector("[data-panel-theme]")?.dataset.panelTheme, "room");
  if (frame.querySelector('[data-panel-theme="room"]')) await toggle('夜宴');
}

async function loadGraph({ graph, params }) {
  await mount({ params, fetch: async url => {
    const tail = new URL(String(url), location.href).pathname.split('/').at(-1);
    const data = tail === 'graph' ? graph : tail === 'pending-human-nodes' ? [] :
      { node: { ...graph.nodes.find(n => n.node_id === tail), run_id: graph.run.run_id } };
    return Response.json({code:20000, data});
  }});
}

try {
  await mount(notebookScenario('speech'), true);
  const seats = () => Array.from(scene().querySelectorAll('[data-seat]'), seat => seat.dataset.seat);
  const order = ['1','2','3','4','5','6'];
  assert.deepEqual(seats(), order);
  assert.match(scene().querySelector('.bubble').textContent, /^[1-5]号 · .+/);
  assert.doesNotMatch(scene().textContent, /雨伞/);

  const vote = notebookScenario('vote');
  await mount(vote);
  const choice = frame.querySelector('[name="vote-choice"]');
  await act(() => choice.click());
  for (const theme of ['夹页手记','裁决台账','裁决台账','夜宴']) {
    await toggle(theme);
    assert.equal(frame.querySelector('[name="vote-choice"]:checked').value, choice.value);
    assert.equal(vote.submissions.length, 0);
  }
  assert.deepEqual(seats(), order);
  assert.equal(scene().querySelector('.bubble'), null);
  assert.doesNotMatch(scene().textContent + workflow().textContent, /雨伞|未公开票面|我投|下雨时/);
  await mount(notebookScenario('pk'));
  assert.deepEqual([...scene().querySelectorAll('[data-pk]')].map(b => b.dataset.seat), ['2','6']);
  await mount(notebookScenario('out'));
  assert.equal(scene().querySelector('[data-out]').dataset.seat, '6');

  for (const [key, fixture] of Object.entries(workflowFixtures)) {
    await loadGraph(fixture);
    const flow = workflow();
    assert.ok(flow, key);
    assert.doesNotMatch(flow.textContent, /PRIVATE_ERROR|fixture-word|vote_ghost/);
    if (key === 'staleRun') {
      assert.equal(flow.querySelectorAll('[data-node-status]').length, 0);
      continue;
    }
    const nodes = [...flow.querySelectorAll('[data-node-status]')];
    assert.deepEqual(nodes.map(el => el.dataset.nodeStatus).sort(), fixture.graph.nodes.map(n => n.status).sort(), key);
    if (key === 'missingEdges') {
      assert.equal(flow.querySelector('details'), null);
    } else if (key === 'unknownNode') {
      assert.match(flow.textContent, /协作节点/);
    } else {
      const voting = fixture.params.phase.includes('vot');
      const steps = [...flow.querySelectorAll('.step')];
      assert.equal(steps.at(-1).querySelector('b').textContent, voting ? '主持人计票' : '主持人汇总');
      assert.deepEqual(steps.map(step => step.querySelectorAll('[data-node-status]').length),
        voting ? [1, nodes.length - 2, 1] : nodes.map(() => 1), key);
    }
    assert.equal(frame.querySelector('[data-night-result]'), null);
  }
  await mount(notebookScenario('finished'));
  assert.match(frame.querySelector('[data-night-result]').textContent, /平民阵营获胜/);
  await toggle('回到夜宴');
  await toggle('查看终局');
  assert.equal(frame.querySelectorAll('[role="dialog"]').length, 1);
  console.log('Night Banquet passed: seats, ballot, PK, elimination, public finale and ten workflow cases.');
} finally {
  await act(() => root.unmount());
}
