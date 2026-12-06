// Trusted entrypoint inside a fresh, unprivileged OpenClaw container per turn.
const fs = require('node:fs');
const {spawnSync} = require('node:child_process');
const {soul, prompt, model} = JSON.parse(fs.readFileSync(0, 'utf8'));
const workspace = '/tmp/workspace';
fs.mkdirSync(workspace, {mode: 0o700});
fs.writeFileSync(workspace + '/SOUL.md', soul);
const config = {
  agents: {defaults: {workspace, skipBootstrap: true, model: {primary: 'eval/' + model}}},
  tools: {deny: ['*']},
  plugins: {enabled: false},
  models: {providers: {eval: {baseUrl: process.env.IFEVAL_LOOPBACK === '1' ? 'http://127.0.0.1:8081/v1' : 'http://model-proxy:8080/v1',
    // OpenClaw requires a value; the sandbox proxy does not use it for authentication.
    apiKey: require('node:crypto').randomUUID(),
    request: {allowPrivateNetwork: true},
    api: 'openai-completions', models: [{id: model, name: model, maxTokens: 512, contextWindow: 32768}]}}}
};
fs.writeFileSync('/tmp/openclaw.json', JSON.stringify(config), {mode: 0o600});
const result = spawnSync('openclaw', ['agent', '--local', '--agent', 'main', '--session-id', 'ifeval',
  '--message', prompt, '--json', '--timeout', '90'], {maxBuffer: 1024 * 1024, timeout: 100000,
  env: {...process.env, HOME: '/tmp', OPENCLAW_STATE_DIR: '/tmp/state', OPENCLAW_CONFIG_PATH: '/tmp/openclaw.json'}});
if (result.status !== 0) process.exit(1);
const run = JSON.parse(result.stdout.toString());
const meta = run.meta?.agentMeta;
const report = run.meta?.systemPromptReport;
const injected = report?.injectedWorkspaceFiles?.find(f => f.name === 'SOUL.md');
if (!injected || injected.missing || injected.truncated || !(injected.injectedChars > 0)
  || report.tools?.entries?.length !== 0) process.exit(5);
if (run.meta?.error || run.meta?.aborted || !meta || meta.model !== model || meta.provider !== 'eval'
  || !run.payloads?.length || run.payloads.some(x => x.isError || typeof x.text !== 'string')) process.exit(2);
// A CLI can report provider errors as ordinary assistant text. Require a completed
// model turn in the fresh session, not just a zero exit and a printable payload.
const dir = '/tmp/state/agents/main/sessions';
const events = fs.readdirSync(dir).filter(n => n.endsWith('.jsonl')).flatMap(n =>
  fs.readFileSync(dir + '/' + n, 'utf8').trim().split('\n').map(line => JSON.parse(line)));
const msg = events.filter(e => e.message?.role === 'assistant').at(-1)?.message;
if (msg?.stopReason !== 'stop' || msg.errorMessage || msg.model !== model) process.exit(3);
const text = run.payloads.map(x => x.text).join('\n');
if (!text.trim() || Buffer.byteLength(text) > 32768) process.exit(4);
process.stdout.write(JSON.stringify({text, tokens: meta.usage?.total ?? msg.usage?.totalTokens ?? 0}));
