import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { JSDOM } from 'jsdom';
import { createRequire } from 'node:module';
import { mock } from 'node:test';
import { formatWithOptions } from 'node:util';
import { readFileSync } from 'node:fs';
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
let root = createRoot(frame);
Object.defineProperty(window.crypto, 'subtle', { configurable: true, value: {
  async digest(_, data) { return createHash('sha256').update(data).digest(); },
} });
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
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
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
  assert.equal(mosaic().querySelectorAll('.c[data-seat]').length, 6);
  // The host can be wide while the panel container is 320/360px. Keep this
  // contract close to the theme so a future edit does not regress to viewport
  // media queries and recreate the narrow-panel horizontal overflow.
  const mosaicStyles = readFileSync(new URL('../../src/undercover-game/evidenceMosaicStyle.ts', import.meta.url), 'utf8');
  assert.match(mosaicStyles, /min-width:0/);
  assert.match(mosaicStyles, /overflow:hidden/);
  assert.match(mosaicStyles, /container-type:inline-size/);
  assert.match(mosaicStyles, /@container \(max-width:360px\)/);
  assert.equal(workflow().querySelectorAll('.step').length, 7);
  assert.doesNotMatch(mosaic().textContent, /雨伞/);

  const first = mosaic().querySelector('.c');
  const second = mosaic().querySelectorAll('.c')[1];
  const mark = first.querySelector('.mk');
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

  // A host can replace the panel when the run moves to the next phase. The
  // selected theme must survive that remount without restoring a ballot.
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const themeKey = Array.from({ length: window.sessionStorage.length }, (_, index) => window.sessionStorage.key(index))
    .find((key) => key?.startsWith('avernet.line.1.'));
  assert.ok(themeKey, 'mosaic theme is persisted for a host remount');
  assert.equal(window.sessionStorage.getItem(themeKey), JSON.stringify('mosaic'));
  await act(() => root.unmount());
  root = createRoot(frame);

  const voteFixture = await load('vote');
  assert.ok(frame.querySelector('[data-panel-theme="mosaic"]'), 'mosaic theme is restored after a phase remount');
  await ensureMosaic();
  assert.match(mosaic().textContent, /投票阶段仅展示已公布记录/);
  assert.doesNotMatch(mosaic().textContent, /雨伞|未公开票面/);
  assertNoLeak();
  assert.equal(voteFixture.submissions.length, 0);
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]:checked').length, 0,
    'a phase remount does not restore a previous ballot');

  // A ballot is only an in-memory draft until the player confirms it. After a
  // confirmed submission, mounting the next host snapshot must start with no
  // selected choice and no hidden persistence channel.
  const voteChoice = frame.querySelector('input[name="vote-choice"]');
  assert.ok(voteChoice, 'vote choice is rendered');
  await act(() => voteChoice.click());
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]:checked').length, 1);
  const confirmVote = frame.querySelector('input[type="checkbox"]');
  assert.ok(confirmVote, 'vote confirmation is rendered');
  await act(() => confirmVote.click());
  const submitVote = [...frame.querySelectorAll('button')].find((item) => item.textContent === '确认并投票');
  assert.ok(submitVote, 'vote submit button is rendered');
  await act(async () => {
    submitVote.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  assert.equal(voteFixture.submissions.length, 1, 'confirmed vote is sent to the host');
  await act(() => root.unmount());
  root = createRoot(frame);
  const remountedVoteFixture = await load('vote');
  assert.equal(remountedVoteFixture.submissions.length, 0);
  assert.equal(frame.querySelectorAll('input[name="vote-choice"]:checked').length, 0,
    'a confirmed ballot is not restored after remount');
  assertNoLeak();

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
  assert.equal(mosaic().querySelector('.c[data-seat="6"]').getAttribute('data-out'), 'true');

  await load('finished');
  await ensureMosaic();
  assert.ok(mosaic());
  assert.ok(frame.querySelector('[data-region="game-over-overlay"]'));
  console.log('Evidence Mosaic passed: five states, workflow, keyboard marks, PK rules, privacy, and memory-only notes.');
} finally {
  await act(() => root.unmount());
  for (const spy of [...consoleWrites, storageWrites, ...addressChanges]) spy.mock.restore();
}
