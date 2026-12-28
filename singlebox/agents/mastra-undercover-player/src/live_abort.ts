import { config } from 'dotenv';
import { Agent } from '@mastra/core/agent';
import { Runtime } from './runtime.js';

config({ path: '../../.env.local' });
process.env.DEEPSEEK_API_KEY ??= process.env.OPENCLAW_OPENAI_API_KEY;
if (!process.env.DEEPSEEK_API_KEY) throw new Error('Missing local DeepSeek API key');

const events: Record<string, any>[] = [];
let fetchStarted!: () => void;
const requestStarted = new Promise<void>(resolve => { fetchStarted = resolve; });
const originalFetch = globalThis.fetch;
globalThis.fetch = (input, init) => {
  const result = originalFetch(input, init);
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
  if (new URL(url).hostname === 'api.deepseek.com') fetchStarted();
  return result;
};
const agent = new Agent({ id: 'abort-evidence', name: 'abort-evidence', instructions: '请回答问题。', model: 'deepseek/deepseek-flash' });
const runtime = new Runtime(frame => events.push(frame as Record<string, any>), async (_message, _session, signal) => {
  const result = await agent.generate('请详细讲述一个很长的故事。', { abortSignal: signal });
  return result.text;
});
await runtime.dispatch({ type: 'req', id: 'live-run', method: 'chat.send', params: { session_key: 'test:live', bcs_session_id: 'test:live', message: {} } });
let timer: ReturnType<typeof setTimeout> | undefined;
await Promise.race([requestStarted, new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error('DeepSeek request not observed')), 15000); })]);
clearTimeout(timer);
await runtime.dispatch({ type: 'req', id: 'abort', method: 'chat.abort', params: { session_key: 'test:live', run_id: 'live-run' } });
await new Promise(resolve => setTimeout(resolve, 1000));
const response = events.find(e => e.id === 'abort');
const states = events.filter(e => e.type === 'event').map(e => e.payload.state);
if (!response?.ok || response.payload.aborted_run_ids[0] !== 'live-run' || states.includes('final') || states.includes('error')) throw new Error('Live cancellation not confirmed');
console.log(JSON.stringify({ requestStarted: true, abortConfirmed: true, eventStates: states, lateFinalOrError: false }));
runtime.close();
