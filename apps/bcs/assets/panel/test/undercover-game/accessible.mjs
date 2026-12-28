import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createRequire } from 'node:module';
import { mock } from 'node:test';
import { formatWithOptions } from 'node:util';
import { notebookScenario } from './fixtures/notebook.mjs';

const dom = new JSDOM('<main></main>', { url: 'http://preview.test' });
Object.assign(globalThis, {
  window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement,
  Node: dom.window.Node, getComputedStyle: dom.window.getComputedStyle, IS_REACT_ACT_ENVIRONMENT: true,
});
dom.window.HTMLElement.prototype.attachEvent = () => {};
dom.window.HTMLElement.prototype.detachEvent = () => {};
Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: window.localStorage });
Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: window.sessionStorage });
Object.assign(globalThis, { location: window.location, history: window.history });
window.console = console;

let resizeCallback;
globalThis.ResizeObserver = class {
  constructor(cb) { resizeCallback = cb; }
  observe() {}
  disconnect() {}
};
window.ResizeObserver = globalThis.ResizeObserver;

const { createRoot } = await import('react-dom/client');
const { createElement, act } = await import('react');
const { UndercoverGamePanel } = createRequire(import.meta.url)('../../dist/index.umd.js');

const frame = document.querySelector('main');
const root = createRoot(frame);
const originalFetch = globalThis.fetch;

const consoleWrites = ['log', 'info', 'warn', 'error', 'debug', 'dir', 'table', 'trace']
  .map(method => mock.method(console, method));
const storageWrites = mock.method(window.Storage.prototype, 'setItem');
const addressChanges = ['pushState', 'replaceState'].map(method => mock.method(window.history, method));
const requestUrls = [];

function assertNoPrivateWordLeak() {
  const secret = /雨伞|%e9%9b%a8%e4%bc%9e/i;
  const calls = spy => spy.mock.calls.map(call => formatWithOptions({ depth: null }, ...call.arguments));
  assert.doesNotMatch([JSON.stringify(window.localStorage), JSON.stringify(window.sessionStorage), ...calls(storageWrites)].join('\n'), secret, 'storage leak');
  assert.doesNotMatch([window.location.href, ...addressChanges.flatMap(calls), ...requestUrls].join('\n'), secret, 'URL leak');
  assert.doesNotMatch(consoleWrites.flatMap(calls).join('\n'), secret, 'console leak');
}

const room = () => frame.querySelector('[data-region="accessible-room"]');
const workflow = () => room().querySelector('[data-region="workflow"]');
const panelRoot = () => frame.querySelector('[data-panel-viewport]');

async function scene(mode, transformResponse) {
  const fixture = notebookScenario(mode);
  const baseFetch = fixture.fetch;
  fixture.fetch = async (url, init) => {
    requestUrls.push(String(url));
    const response = await baseFetch(url, init);
    return transformResponse ? transformResponse(url, response) : response;
  };
  globalThis.fetch = fixture.fetch;
  await act(async () => root.render(createElement(UndercoverGamePanel, fixture.params)));
  return fixture;
}

async function submitForm() {
  await act(async () => frame.querySelector('form').dispatchEvent(
    new window.Event('submit', { bubbles: true, cancelable: true })));
}

const findBtn = (label) => [...frame.querySelectorAll('button')].find(b => b.textContent === label);

try {
  // 1. Speech state: activate accessible-high-contrast theme, verify shared Workflow serial order,
  //    coexistence with existing themes, 0-based retry, dual-coded badges, keyboard navigation, narrow/wide, privacy.
  let graphAttempt = 0, detailAttempt = 0, nodeStatus = 'completed';
  const speech = await scene('speech', async (url, response) => {
    if (!url.endsWith('/graph') && !url.endsWith('/nodes/speak_2')) return response;
    const payload = await response.json();
    if (url.endsWith('/graph')) {
      Object.assign(payload.data.nodes.find(n => n.node_id === 'speak_2'), { attempt: graphAttempt, status: nodeStatus });
    } else {
      payload.data.node.attempt = detailAttempt;
      if (detailAttempt === 1) payload.data.node.artifact_text = '重试后的大字公开发言。';
    }
    return Response.json(payload);
  });

  assert.equal(room(), null, 'default theme remains pixel room');
  // Existing themes remain available alongside accessible-high-contrast
  for (const label of ['夹页手记', '裁决台账', '夜航电台', '回到现场', '无障碍大字']) {
    assert.ok(findBtn(label), `toolbar button ${label} must exist`);
  }
  await act(async () => findBtn('夹页手记').click());
  assert.ok(frame.querySelector('[data-region="notebook"]'));
  await act(async () => findBtn('裁决台账').click());
  assert.ok(frame.querySelector('[data-region="tribunal-ledger"]'));
  await act(async () => findBtn('夜航电台').click());
  assert.ok(frame.querySelector('[data-region="radio"]'));
  await act(async () => findBtn('回到现场').click());
  assert.ok(frame.querySelector('[data-region="return-line"]'));
  await act(async () => findBtn('无障碍大字').click());
  assert.equal(findBtn('无障碍大字').getAttribute('aria-pressed'), 'true');
  assert.equal(panelRoot().getAttribute('data-panel-theme'), 'accessible-high-contrast');
  assert.ok(room());

  // Dual-coded badges + verified live speech + shared Workflow with 7 steps and transitive closure dependencies
  assert.match(room().textContent, /✓ 已发言/);
  assert.match(room().textContent, /★ 轮到你/);
  assert.match(room().textContent, /我会记得把它带回来/);
  assert.equal(workflow().querySelectorAll('.step').length, 7);
  assert.match(workflow().textContent, /按顺序发言/);
  assert.match(workflow().querySelector('.dependencies').textContent, /1号、2号、3号、4号、5号、6号 → 主持人汇总/);
  assert.ok(workflow().querySelector('.step[aria-current="step"]'));

  // Private word is hidden by default and NEVER appears in room or workflow
  assert.doesNotMatch(room().textContent, /雨伞/);
  assert.doesNotMatch(workflow().textContent, /雨伞/);
  assert.match(frame.querySelector('[data-region="action-dock"]').textContent, /••••/);
  assertNoPrivateWordLeak();

  // Retry & zero-based attempt consistency
  const refresh = () => act(async () => frame.querySelector('button[aria-label="刷新游戏状态"]').click());
  graphAttempt = 1;
  nodeStatus = 'running';
  await refresh();
  assert.doesNotMatch(room().textContent, /我会记得把它带回来/);
  assert.equal(workflow().querySelector('[data-node-id="speak_2"]').getAttribute('data-node-status'), 'running');
  nodeStatus = 'completed';
  await refresh();
  assert.doesNotMatch(room().textContent, /我会记得把它带回来/);
  detailAttempt = 1;
  await refresh();
  assert.match(room().textContent, /重试后的大字公开发言/);

  // Full keyboard navigation across seat cards: ArrowDown/ArrowRight/ArrowUp/End/Home + Enter/click detail + Esc focus restore
  const seatButtons = [...room().querySelectorAll('[data-region="accessible-seats"] button.seat')];
  assert.equal(seatButtons.length, 6);
  seatButtons[0].focus();
  await act(() => seatButtons[0].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })));
  assert.equal(document.activeElement, seatButtons[1]);
  await act(() => seatButtons[1].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })));
  assert.equal(document.activeElement, seatButtons[2]);
  await act(() => seatButtons[2].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true })));
  assert.equal(document.activeElement, seatButtons[1]);
  await act(() => seatButtons[1].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true })));
  assert.equal(document.activeElement, seatButtons[5]);
  await act(() => seatButtons[5].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true })));
  assert.equal(document.activeElement, seatButtons[0]);

  await act(async () => seatButtons[1].click());
  assert.ok(frame.querySelector('[data-region="panel-overlay"]'));
  await act(() => window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await new Promise(r => setTimeout(r, 10));
  assert.equal(frame.querySelector('[data-region="panel-overlay"]'), null);
  assert.equal(document.activeElement, seatButtons[1]);

  // Round history selector
  const roundSelect = room().querySelector('select[aria-label="查看轮次"]');
  await act(() => {
    roundSelect.value = '1-regular';
    roundSelect.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
  assert.match(room().textContent, /用完要晾一下/);

  // Narrow (<=360px) and wide responsiveness preserve draft & theme
  const revealBtn = findBtn('显示');
  await act(() => revealBtn.click());
  assert.match(frame.querySelector('[data-region="action-dock"]').textContent, /雨伞/);
  assert.doesNotMatch(room().textContent, /雨伞/);
  assertNoPrivateWordLeak();

  const textarea = frame.querySelector('textarea');
  await act(() => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(textarea, '雨天需要它。');
    textarea.dispatchEvent(new window.Event('input', { bubbles: true }));
    resizeCallback([{ borderBoxSize: [{ inlineSize: 360 }], contentRect: { width: 360 } }]);
  });
  assert.equal(panelRoot().getAttribute('data-layout'), 'narrow');
  assert.equal(frame.querySelector('textarea').value, '雨天需要它。');
  await act(() => resizeCallback([{ borderBoxSize: [{ inlineSize: 320 }], contentRect: { width: 320 } }]));
  assert.equal(panelRoot().getAttribute('data-layout'), 'narrow');
  await act(() => resizeCallback([{ borderBoxSize: [{ inlineSize: 760 }], contentRect: { width: 760 } }]));
  assert.equal(panelRoot().getAttribute('data-layout'), 'wide');

  // 2. Late speech submission -> Voting transition: zero leakage of private word, raw speech, or vote targets;
  //    shared parallel workflow verified; Esc cancels selection; abstain requires two-step confirmation.
  const lateArrival = Promise.withResolvers();
  globalThis.fetch = async (url, init) => {
    const response = await speech.fetch(url, init);
    if (init?.method === 'POST') await lateArrival.promise;
    return response;
  };
  await submitForm();
  assert.equal(speech.submissions.length, 1);
  assertNoPrivateWordLeak();

  const vote = await scene('vote');
  const staleRequests = [];
  globalThis.fetch = (url, init) => {
    if (String(url).includes(speech.params.runId)) staleRequests.push(url);
    return vote.fetch(url, init);
  };
  await act(async () => lateArrival.resolve());
  assertNoPrivateWordLeak();
  assert.deepEqual(staleRequests, [], 'late speech completion must not poll previous run');

  // Shared Workflow shows vote_start -> parallel vote_N fan-out -> tally convergence
  assert.match(workflow().textContent, /开票准备.*并行.*主持人计票/);
  assert.equal(workflow().querySelectorAll('[data-parallel="true"]').length, 1);
  assert.equal(workflow().querySelectorAll('[data-parallel="true"] .node').length, 6);
  assert.equal(workflow().querySelector('[data-node-id="tally"]').getAttribute('data-node-status'), 'pending');

  // Strict voting privacy: room and workflow never leak vote targets, unredacted speeches, or secret word
  assert.doesNotMatch(frame.innerHTML, /未公开票面|重试后的大字公开发言|我在意它合起来有多长|雨伞|雨天需要它/);
  assert.match(room().textContent, /■ 已投票/);
  assert.match(room().textContent, /▶ 投票中/);
  assert.doesNotMatch(room().textContent, /▶ 发言中/);
  assert.match(room().textContent, /★ 轮到你/);

  // Esc key cancels unsubmitted vote choice & confirmation
  const firstRadio = frame.querySelector('input[type="radio"]');
  const confirmBox = frame.querySelector('input[type="checkbox"]');
  await act(() => firstRadio.click());
  await act(() => confirmBox.click());
  assert.equal(firstRadio.checked, true);
  assert.equal(confirmBox.checked, true);
  await act(() => panelRoot().dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })));
  assert.equal(frame.querySelector('input[type="radio"]:checked'), null);
  assert.equal(frame.querySelector('input[type="checkbox"]').checked, false);
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);

  // Abstain two-step confirmation (selecting another option also resets the cancel notice)
  const abstainRadio = [...frame.querySelectorAll('input[type="radio"]')].find(el => el.value === '__abstain__');
  assert.ok(abstainRadio);
  await act(() => abstainRadio.click());
  assert.doesNotMatch(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /轮到你投票/);
  assert.equal(frame.querySelector('button[type="submit"]').disabled, true, 'abstain requires explicit confirmation');
  assert.equal(vote.submissions.length, 0);
  await act(() => frame.querySelector('input[type="checkbox"]').click());
  assert.equal(frame.querySelector('button[type="submit"]').disabled, false);
  await submitForm();
  assert.deepEqual(JSON.parse(vote.submissions[0].content), { kind: 'vote', abstain: true });

  // 3. Tie-break PK speaking & voting + regression test: Esc cancel notice resets on next phase without re-selecting
  await scene('pk');
  assert.match(room().textContent, /平票加赛 PK/);
  assert.equal(room().querySelectorAll('[data-pk-candidate="true"]').length, 2);
  assert.equal(workflow().querySelectorAll('.node').length, 3);

  await scene('pk-vote');
  assert.match(room().textContent, /平票加赛 PK/);
  const pkRadio = frame.querySelector('input[type="radio"]');
  assert.ok(pkRadio);
  assert.equal(frame.querySelector('input[value="__abstain__"]'), null, 'PK vote forbids abstention');
  await act(() => pkRadio.click());
  await act(() => panelRoot().dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })));
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);

  // Entering another active phase directly after Esc clears the stale cancel notice
  await scene('speech');
  assert.doesNotMatch(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /轮到你发言/);

  // Re-trigger Esc cancel in pk-vote, then transition directly into spectator (out) phase
  await scene('pk-vote');
  await act(() => frame.querySelector('input[type="radio"]').click());
  await act(() => panelRoot().dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })));
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);

  // 4. Eliminated viewer (out)
  await scene('out');
  assert.doesNotMatch(frame.querySelector('[aria-live="polite"]').textContent, /已取消当前投票选择/);
  assert.match(frame.querySelector('[aria-live="polite"]').textContent, /位玩家已完成/);
  assert.match(room().textContent, /你已出局 · 观战模式/);
  const eliminatedSeat = room().querySelector('[data-actor-id="human"]');
  assert.equal(eliminatedSeat.getAttribute('data-player-state'), 'eliminated');
  assert.match(eliminatedSeat.textContent, /✕ 已出局/);
  assert.equal(frame.querySelector('textarea'), null);
  assert.equal(frame.querySelector('form'), null);

  // 5. Game Over (finished)
  await scene('finished');
  const dialog = frame.querySelector('[role="dialog"][aria-label="游戏结束"]');
  assert.ok(dialog);
  assert.match(dialog.textContent, /平民.*胜/);
  const backBtn = [...dialog.querySelectorAll('button')].find(b => b.textContent === '回到大字视图');
  assert.ok(backBtn);
  assert.equal(document.activeElement, backBtn);
  await act(() => backBtn.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })));
  assert.equal(frame.querySelector('[role="dialog"][aria-label="游戏结束"]'), null);
  assert.match(room().textContent, /本局已结束/);
  assert.equal(frame.querySelector('form'), null);
  assert.ok([...workflow().querySelectorAll('.node')].every(n => n.getAttribute('data-node-status') === 'completed'));

  assertNoPrivateWordLeak();
  console.log('Accessible High Contrast passed: 5 states, shared Workflow, theme coexistence, keyboard nav, narrow/wide, abstain confirmation, and strict privacy.');
} finally {
  await act(() => root.unmount());
  globalThis.fetch = originalFetch;
  mock.restoreAll();
  dom.window.close();
}
