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
Object.assign(globalThis, { location: window.location, history: window.history });
window.console = console;

const { createRoot } = await import('react-dom/client');
const { createElement, act } = await import('react');
const { UndercoverGamePanel } = createRequire(import.meta.url)('../../dist/index.umd.js');
const frame = document.querySelector('main');
const root = createRoot(frame);
const consoleWrites = ['log', 'info', 'warn', 'error', 'debug'].map((m) => mock.method(console, m));
const storageWrites = mock.method(window.Storage.prototype, 'setItem');
const addressChanges = ['pushState', 'replaceState'].map((m) => mock.method(window.history, m));
const ledger = () => frame.querySelector('[data-region="tribunal-ledger"]');
const wf = () => ledger().querySelector('[data-region="notebook-workflow"]');

function assertNoLeak() {
  const secret = /雨伞|%e9%9b%a8%e4%bc%9e|suspect|可疑/i;
  const calls = (spy) => spy.mock.calls.map((c) => formatWithOptions({ depth: null }, ...c.arguments));
  assert.doesNotMatch([JSON.stringify(window.localStorage), ...calls(storageWrites)].join('\n'), secret, 'storage leak');
  assert.doesNotMatch([window.location.href, ...addressChanges.flatMap(calls)].join('\n'), secret, 'url leak');
  assert.doesNotMatch(consoleWrites.flatMap(calls).join('\n'), /雨伞|%e9%9b%a8%e4%bc%9e/i, 'console word leak');
}

async function load(mode) {
  const fixture = notebookScenario(mode);
  globalThis.fetch = fixture.fetch;
  await act(() => root.render(createElement(UndercoverGamePanel, fixture.params)));
  return fixture;
}

const findBtn = (label) => [...frame.querySelectorAll('button')].find((b) => b.textContent === label);

try {
  // 1. Speech state + toggle switching + memory-only suspicion marks
  await load('speech');
  assert.equal(ledger(), null);
  await act(() => findBtn('裁决台账').click());
  assert.equal(findBtn('裁决台账').getAttribute('aria-pressed'), 'true');
  assert.equal(ledger().querySelectorAll('article[data-seat]').length, 6);
  assert.equal(wf().querySelectorAll('.step').length, 7);
  assert.doesNotMatch(ledger().textContent, /雨伞/);

  // Cycle memory-only mark on seat 2: none -> suspect -> trust -> none
  const markBtn = ledger().querySelector('article[data-seat="2"] button.mk');
  assert.equal(markBtn.textContent, '标注疑点');
  await act(() => markBtn.click());
  assert.equal(markBtn.textContent, '可疑');
  assert.equal(markBtn.getAttribute('aria-pressed'), 'true');
  await act(() => markBtn.click());
  assert.equal(markBtn.textContent, '可信');
  await act(() => markBtn.click());
  assert.equal(markBtn.textContent, '标注疑点');

  // Switch views without crashing
  await act(() => findBtn('夹页手记').click());
  assert.equal(ledger(), null);
  assert.ok(frame.querySelector('[data-region="notebook"]'));
  await act(() => findBtn('裁决台账').click());
  assert.ok(ledger());
  assertNoLeak();

  // 2. Voting state: private word & ballots never leak; published round 1 history works via selector
  const voteFixture = await load('vote');
  assert.match(ledger().textContent, /投票阶段仅展示已公布记录/);
  assert.doesNotMatch(ledger().textContent, /雨伞/);
  const roundSelect = ledger().querySelector('select[aria-label="台账轮次"]');
  await act(() => {
    roundSelect.value = '1-regular';
    roundSelect.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
  assert.match(ledger().textContent, /总是放在门边/);
  const markSeat2 = ledger().querySelector('article[data-seat="2"] button.mk');
  await act(() => markSeat2.click());
  assert.equal(markSeat2.textContent, '可疑');
  // Ballot must remain unaffected by suspicion mark
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]:checked').length, 0);
  assert.equal(voteFixture.submissions.length, 0);
  assertNoLeak();

  // 3. PK speaking: only 2 tied candidates in turnOrder + workflow
  await load('pk');
  assert.match(ledger().textContent, /PK 发言（仅候选）/);
  assert.equal(wf().querySelectorAll('.step').length, 3); // 2 candidates + collect

  // 4. PK voting: ALL 6 living voters in workflow, vote targets restricted to tied candidates
  await load('pk-vote');
  assert.match(ledger().textContent, /PK 投票（全员存活可投，限候选）/);
  assert.equal(wf().querySelectorAll('.node').length, 8); // vote_start + 6 voters + tally
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]').length, 1); // only other tied candidate

  // 5. Out state: eliminated seat stays in slot
  await load('out');
  assert.ok(ledger().querySelector('article[data-seat="6"][data-o="true"]'));
  assert.match(ledger().textContent, /已出局/);

  // 6. Finished state
  await load('finished');
  assert.ok(ledger());
  assert.ok(frame.querySelector('[data-region="game-over-overlay"]'));

  console.log('Tribunal Ledger passed: all states, PK rules, memory-only marks, privacy, and theme switching.');
} finally {
  await act(() => root.unmount());
  for (const spy of [...consoleWrites, storageWrites, ...addressChanges]) spy.mock.restore();
}
