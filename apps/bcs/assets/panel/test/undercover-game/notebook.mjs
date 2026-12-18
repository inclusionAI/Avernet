import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createRequire } from 'node:module';
import { mock } from 'node:test';
import { formatWithOptions } from 'node:util';
import { testReturnLine } from './return-line.mjs';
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
const region = () => frame.querySelector('[data-region="notebook"]');
const workflow = () => region().querySelector('[data-region="notebook-workflow"]');
async function scene(mode, transformResponse, configure, attempt) {
  const fixture = notebookScenario(mode, attempt);
  configure?.(fixture.params);
  const fetch = fixture.fetch;
  fixture.fetch = async (url, init) => {
    requestUrls.push(String(url));
    const response = await fetch(url, init);
    return transformResponse ? transformResponse(url, response) : response;
  };
  globalThis.fetch = fixture.fetch;
  await act(async () => root.render(createElement(UndercoverGamePanel, fixture.params)));
  return fixture;
}
async function choose(label, value) {
  const field = region().querySelector('select[aria-label="' + label + '"]');
  assert.ok(field);
  await act(() => {
    field.value = value;
    field.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
}
async function submitForm() {
  await act(() => frame.querySelector('form').dispatchEvent(
    new window.Event('submit', { bubbles: true, cancelable: true })));
}
try {
  // Production graph nodes count from zero, independently of the referee's round attempt.
  let graphAttempt = 0, detailAttempt = 0, nodeStatus = 'completed';
  const speech = await scene('speech', async (url, response) => {
    if (!url.endsWith('/graph') && !url.endsWith('/nodes/speak_2')) return response;
    const payload = await response.json();
    if (url.endsWith('/graph')) {
      Object.assign(payload.data.nodes.find(node => node.node_id === 'speak_2'), {
        attempt: graphAttempt, status: nodeStatus,
      });
    } else {
      payload.data.node.attempt = detailAttempt;
      if (detailAttempt === 1) payload.data.node.artifact_text = '重试后的公开发言。';
    }
    return Response.json(payload);
  });
  assert.equal(region(), null);
  const toggle = [...frame.querySelectorAll('button')].find(button => button.textContent === '夹页手记');
  await act(() => toggle.click());
  assert.equal(toggle.getAttribute('aria-pressed'), 'true');
  assert.match(region().textContent, /我会记得把它带回来/);
  assert.match(region().textContent, /我在意它合起来有多长/);
  assert.equal(workflow().querySelectorAll('.step').length, 7);
  assert.doesNotMatch(region().textContent, /雨伞/);
  const refresh = () => act(() => frame.querySelector('button[aria-label="刷新游戏状态"]').click());
  graphAttempt = 1;
  nodeStatus = 'running';
  await refresh();
  assert.doesNotMatch(region().textContent, /我会记得把它带回来/);
  nodeStatus = 'completed';
  await refresh(); // The graph advanced before node detail caught up.
  assert.doesNotMatch(region().textContent, /我会记得把它带回来/);
  detailAttempt = 1;
  await refresh();
  assert.match(region().textContent, /重试后的公开发言/);
  assert.doesNotMatch(region().textContent, /我会记得把它带回来/);
  await choose('第一枚夹签', 'lu');
  await choose('阅读轮次', '1-regular');
  assert.match(region().textContent, /用完要晾一下/);

  // The host can start voting before the previous speech response reaches the browser.
  const arrival = Promise.withResolvers();
  globalThis.fetch = async (url, init) => {
    const response = await speech.fetch(url, init);
    if (init?.method === 'POST') await arrival.promise;
    return response;
  };
  await act(() => [...frame.querySelectorAll('button')].find(button => button.textContent === '显示').click());
  assert.match(frame.textContent, /雨伞/);
  assertPrivateSurfaces();
  const textarea = frame.querySelector('textarea');
  await act(() => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(textarea, '雨天需要它。');
    textarea.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await submitForm();
  assert.equal(speech.submissions.length, 1);
  assertPrivateSurfaces();
  const vote = await scene('vote');
  const oldRequests = [];
  globalThis.fetch = (url, init) => {
    if (String(url).includes(speech.params.runId)) oldRequests.push(url);
    return vote.fetch(url, init);
  };
  await act(async () => arrival.resolve());
  assertPrivateSurfaces();
  assert.deepEqual(oldRequests, [], 'A late response must not refresh the previous run');
  assert.equal(frame.querySelector('input[type="radio"]')?.disabled, false);
  assert.match(region().textContent, /用完要晾一下/);
  assert.match(workflow().textContent, /开票准备.*并行.*主持人计票/);
  assert.doesNotMatch(frame.innerHTML, /未公开票面|重试后的公开发言|我在意它合起来有多长|雨伞|雨天需要它/);
  assert.equal(frame.querySelector('input[type="radio"]:checked'), null);
  const abstain = [...frame.querySelectorAll('input[type="radio"]')].find(el => el.parentElement.textContent.includes('弃权'));
  assert.ok(abstain);
  await act(() => abstain.click());
  assert.equal(vote.submissions.length, 0);
  const confirm = frame.querySelector('input[type="checkbox"]');
  assert.ok(confirm);
  await act(() => confirm.click());
  await submitForm();
  assert.deepEqual(JSON.parse(vote.submissions[0].content), {kind:'vote',abstain:true});
  await scene('pk');
  assert.match(region().textContent, /平票加赛/);
  assert.equal(workflow().querySelectorAll('.node').length, 3);
  await scene('pk-vote');
  assert.ok(frame.querySelector('input[type="radio"]'));
  assert.ok(![...frame.querySelectorAll('input[type="radio"]')].some(el=>el.parentElement.textContent.includes('弃权')));
  await scene('out');
  assert.match(region().textContent, /已出局.*6号/s);
  assert.equal(frame.querySelector('textarea'), null);
  await scene('finished');
  assert.match(frame.querySelector('[role="dialog"]').textContent, /平民.*胜/);
  assert.equal(frame.querySelector('form'), null);
  console.log('Seat Notebook passed: five states, independent pins and ballot, phase privacy, graph ordering and abstention.');
  await testReturnLine({ frame, act, scene, submitForm, assertPrivateSurfaces });
} finally {
  await act(() => root.unmount());
  globalThis.fetch = originalFetch;
  mock.restoreAll();
  dom.window.close();
}
