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
const consoleWrites = ['log', 'info', 'warn', 'error', 'debug'].map((method) => mock.method(console, method));
const storageWrites = mock.method(window.Storage.prototype, 'setItem');
const addressChanges = ['pushState', 'replaceState'].map((method) => mock.method(window.history, method));
const mosaic = () => frame.querySelector('[data-region="evidence-mosaic"]');
const workflow = () => mosaic().querySelector('[data-region="mosaic-workflow"]');

function assertNoLeak() {
  const calls = (spy) => spy.mock.calls.map((call) => formatWithOptions({ depth: null }, ...call.arguments));
  const privatePattern = /雨伞|%e9%9b%a8%e4%bc%9e|未公开票面/;
  assert.doesNotMatch([JSON.stringify(window.localStorage), ...calls(storageWrites)].join('\n'), privatePattern, 'storage leak');
  assert.doesNotMatch([window.location.href, ...addressChanges.flatMap(calls)].join('\n'), privatePattern, 'url leak');
  assert.doesNotMatch(consoleWrites.flatMap(calls).join('\n'), /雨伞|%e9%9b%a8%e4%bc%9e/, 'console word leak');
}

async function load(mode) {
  const fixture = notebookScenario(mode);
  globalThis.fetch = fixture.fetch;
  await act(() => root.render(createElement(UndercoverGamePanel, fixture.params)));
  await act(async () => {});
  return fixture;
}

const button = (label) => [...frame.querySelectorAll('button')].find((item) => item.textContent === label);
async function ensureMosaic() {
  if (!mosaic()) await act(() => button('证据拼图').click());
}

try {
  await load('speech');
  assert.equal(mosaic(), null);
  await ensureMosaic();
  assert.equal(button('证据拼图').getAttribute('aria-pressed'), 'true');
  assert.equal(mosaic().querySelectorAll('.mosaic-tile[data-seat]').length, 6);
  assert.equal(workflow().querySelectorAll('.step').length, 7);
  assert.doesNotMatch(mosaic().textContent, /雨伞/);

  const first = mosaic().querySelector('.mosaic-tile');
  const second = mosaic().querySelectorAll('.mosaic-tile')[1];
  const mark = first.querySelector('.mosaic-mark');
  mark.focus();
  assert.equal(document.activeElement, mark);
  await act(() => mark.click());
  assert.equal(mark.textContent, '待核');
  await act(() => {
    first.focus();
    first.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
  });
  assert.equal(document.activeElement, second, 'arrow navigation moves real focus');
  assertNoLeak();

  const voteFixture = await load('vote');
  await ensureMosaic();
  assert.match(mosaic().textContent, /投票阶段仅展示已公布记录/);
  assert.doesNotMatch(mosaic().textContent, /雨伞|未公开票面/);
  assertNoLeak();
  assert.equal(voteFixture.submissions.length, 0);

  await load('pk');
  await ensureMosaic();
  assert.match(mosaic().textContent, /PK 发言/);
  assert.equal(workflow().querySelectorAll('.step').length, 3);

  await load('pk-vote');
  await ensureMosaic();
  assert.match(mosaic().textContent, /PK 投票/);
  assert.equal(workflow().querySelectorAll('.node').length, 8);
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]').length, 1);

  await load('out');
  await ensureMosaic();
  assert.equal(mosaic().querySelector('.mosaic-tile[data-seat="6"]').getAttribute('data-out'), 'true');

  await load('finished');
  await ensureMosaic();
  assert.ok(mosaic());
  assert.ok(frame.querySelector('[data-region="game-over-overlay"]'));
  console.log('Evidence Mosaic passed: five states, workflow, keyboard marks, PK rules, privacy, and memory-only notes.');
} finally {
  await act(() => root.unmount());
  for (const spy of [...consoleWrites, storageWrites, ...addressChanges]) spy.mock.restore();
}
