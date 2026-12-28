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
const originalFetch = globalThis.fetch;
const consoleWrites = ['log', 'info', 'warn', 'error', 'debug', 'dir', 'table', 'trace']
  .map(method => mock.method(console, method));
const storageWrites = mock.method(window.Storage.prototype, 'setItem');
const addressChanges = ['pushState', 'replaceState'].map(method => mock.method(window.history, method));
const requestUrls = [];
function assertPrivateSurfaces() {
  const word = /雨伞|%e9%9b%a8%e4%bc%9e/i;
  const calls = spy => spy.mock.calls.map(call => formatWithOptions({ depth: null }, ...call.arguments));
  assert.doesNotMatch([JSON.stringify(window.localStorage), ...calls(storageWrites)].join('\n'), word, 'storage');
  assert.doesNotMatch([window.location.href, ...addressChanges.flatMap(calls), ...requestUrls].join('\n'), word, 'URL');
  assert.doesNotMatch(consoleWrites.flatMap(calls).join('\n'), word, 'console');
}
const region = () => frame.querySelector('[data-region="radio"]');
const workflow = () => region().querySelector('[data-region="radio-workflow"]');
const channel = seat => [...region().querySelectorAll('.channel')].find(button => button.dataset.seat === String(seat));
const selectedChannel = () => region().querySelector('.channel[aria-pressed="true"]');
async function scene(mode, transformResponse) {
  const fixture = notebookScenario(mode);
  const fetch = fixture.fetch;
  fixture.fetch = async (url, init) => {
    requestUrls.push(String(url));
    const response = await fetch(url, init);
    return transformResponse ? transformResponse(url, response) : response;
  };
  globalThis.fetch = fixture.fetch;
  await act(() => root.render(createElement(UndercoverGamePanel, fixture.params)));
  return fixture;
}
async function submitForm() {
  await act(() => frame.querySelector('form').dispatchEvent(
    new window.Event('submit', { bubbles: true, cancelable: true })));
}
async function press(key, target = selectedChannel()) {
  await act(() => target.dispatchEvent(new window.KeyboardEvent('keydown', { key, bubbles: true })));
}
try {
  const speech = await scene('speech');
  assert.equal(region(), null);
  const toggle = [...frame.querySelectorAll('button')].find(button => button.textContent === '夜航电台');
  await act(() => toggle.click());
  assert.equal(toggle.getAttribute('aria-pressed'), 'true');
  assert.equal(frame.querySelector('[data-panel-theme]').getAttribute('data-panel-theme'), 'radio');
  assert.ok(region());
  assert.equal(region().querySelectorAll('.channel').length, 6);
  assert.equal(workflow().querySelectorAll('.step').length, 7);
  assert.ok([...workflow().querySelectorAll('.step')].every(step => step.querySelectorAll('.node').length === 1), 'speech nodes progress serially');
  assert.equal(workflow().querySelector('[data-node-id="speak_1"]').dataset.nodeStatus, 'completed');
  assert.equal(workflow().querySelector('[data-node-id="speak_6"]').dataset.nodeStatus, 'ready');
  assert.doesNotMatch(region().textContent, /雨伞/);

  await act(() => channel(3).click());
  assert.equal(channel(3).getAttribute('aria-pressed'), 'true');
  assert.equal(region().querySelector('[data-region="radio-channel"]').dataset.channelSeat, '3');
  assert.match(region().textContent, /长短不一/);

  // Number keys and arrows move channels without needing a pointer.
  await act(() => channel(3).focus());
  await press('5');
  assert.equal(selectedChannel().dataset.seat, '5');
  await press('ArrowLeft');
  assert.equal(selectedChannel().dataset.seat, '4');
  await press('6');
  assert.equal(selectedChannel().dataset.seat, '6');
  await press('ArrowRight');
  assert.equal(selectedChannel().dataset.seat, '1');

  // The private word appears only after the player asks to reveal it in the action dock.
  const arrival = Promise.withResolvers();
  globalThis.fetch = async (url, init) => {
    const response = await speech.fetch(url, init);
    if (init?.method === 'POST') await arrival.promise;
    return response;
  };
  const showWord = [...frame.querySelectorAll('button')].find(button => button.textContent === '显示');
  await act(() => showWord.click());
  assert.match(frame.textContent, /雨伞/);
  assert.doesNotMatch(region().textContent, /雨伞/);
  assertPrivateSurfaces();
  const textarea = frame.querySelector('textarea');
  await act(() => textarea.focus());
  await press('2', textarea);
  assert.equal(selectedChannel().dataset.seat, '1', 'typing a number in the speech box must not switch channels');
  await act(() => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(textarea, '雨天需要它。');
    textarea.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await submitForm();
  assert.equal(speech.submissions.length, 1);
  assertPrivateSurfaces();

  // A late speech response must not refresh or leak into the voting run.
  const vote = await scene('vote');
  const oldRequests = [];
  globalThis.fetch = (url, init) => {
    if (String(url).includes(speech.params.runId)) oldRequests.push(url);
    return vote.fetch(url, init);
  };
  await act(async () => arrival.resolve());
  assertPrivateSurfaces();
  assert.deepEqual(oldRequests, [], 'A late response must not refresh the previous run');
  assert.equal(region().querySelectorAll('.channel').length, 6);
  assert.match(workflow().textContent, /开票准备.*并行.*主持人计票/);
  assert.equal(workflow().querySelectorAll('.step').length, 3);
  assert.equal(workflow().querySelectorAll('.step')[1].querySelectorAll('.node').length, 6);
  assert.equal(workflow().querySelectorAll('.node').length, 8);
  assert.match(region().textContent, /票向保密/);
  assert.doesNotMatch(region().textContent, /未公开票面|我投4号|投给|target_actor_id|雨伞|雨天需要它/);
  assert.doesNotMatch(workflow().textContent, /未公开票面|我投4号|投给|target_actor_id|雨伞|雨天需要它/);
  await act(() => channel(5).click());
  assert.match(region().textContent, /用完要晾一下/);
  assert.doesNotMatch(region().textContent, /未公开票面|我投4号|投给|target_actor_id/);
  assert.equal(frame.querySelector('input[type="radio"]:checked'), null);
  const abstain = [...frame.querySelectorAll('input[type="radio"]')].find(el => el.parentElement.textContent.includes('弃权'));
  assert.ok(abstain);
  await act(() => abstain.focus());
  // A radio-input keypress must not be intercepted by channel shortcuts.
  await press('2', abstain);
  assert.equal(selectedChannel().dataset.seat, '5');
  await act(() => abstain.click());
  assert.equal(vote.submissions.length, 0);
  const confirm = frame.querySelector('input[type="checkbox"]');
  assert.ok(confirm);
  await act(() => confirm.click());
  await submitForm();
  assert.deepEqual(JSON.parse(vote.submissions[0].content), { kind: 'vote', abstain: true });
  assertPrivateSurfaces();

  await scene('pk');
  assert.match(region().textContent, /平票加赛/);
  assert.equal(workflow().querySelectorAll('.node').length, 3);
  assert.equal(workflow().querySelectorAll('.step').length, 3);
  assert.doesNotMatch(region().textContent, /雨伞|雨天需要它/);

  await scene('pk-vote');
  assert.equal(workflow().querySelectorAll('.node').length, 8);
  assert.equal(workflow().querySelectorAll('.step').length, 3);
  assert.ok(frame.querySelector('input[type="radio"]'));
  assert.ok(![...frame.querySelectorAll('input[type="radio"]')].some(el => el.parentElement.textContent.includes('弃权')));

  await scene('out');
  assert.match(region().textContent, /已出局.*6号/s);
  assert.equal(channel(6).dataset.state, 'eliminated');
  assert.equal(frame.querySelector('textarea'), null);
  assert.match(workflow().textContent, /主持人汇总/);
  assert.doesNotMatch(region().textContent, /雨伞|雨天需要它/);

  await scene('finished');
  const dialog = frame.querySelector('[role="dialog"]');
  assert.ok(dialog);
  assert.match(dialog.textContent, /平民.*胜/);
  assert.match(dialog.textContent, /回到电台/);
  assert.equal(frame.querySelector('form'), null);
  assert.equal(workflow().querySelectorAll('.node').length, 8);
  await act(() => [...dialog.querySelectorAll('button')].find(button => button.textContent === '回到电台').click());
  assert.equal(frame.querySelector('[role="dialog"]'), null);
  assert.ok(region());
  assertPrivateSurfaces();
  console.log('Night Radio passed: five states, serial/parallel workflow, channel keyboard, abstention, and private-context screening.');
} finally {
  await act(() => root.unmount());
  globalThis.fetch = originalFetch;
  mock.restoreAll();
  dom.window.close();
}
