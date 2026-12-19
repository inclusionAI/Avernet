import 'dotenv/config';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname } from 'node:path';
import WebSocket from 'ws';
import { Runtime, type RequestFrame } from './runtime.js';
import { UndercoverPlayer } from './player.js';

process.env.DEEPSEEK_API_KEY ??= process.env.OPENCLAW_OPENAI_API_KEY;
const wsUrl = process.env.PLAYER_BCS_WS_URL ?? 'ws://127.0.0.1:21000/ws/bot';
const apiUrl = process.env.PLAYER_BCS_API_URL ?? 'http://127.0.0.1:21000';
const statePath = process.env.PLAYER_STATE_FILE ?? '.state/identity.json';
const name = process.env.PLAYER_NAME ?? 'Mastra卧底玩家';
const player = new UndercoverPlayer();
let token: string | undefined;
try {
  const identity = JSON.parse(await readFile(statePath, 'utf8')) as { token: string; endpoint: string };
  if (identity.endpoint && identity.endpoint !== wsUrl) throw new Error('Identity belongs to a different BCN endpoint');
  token = identity.token;
} catch (error) {
  if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
}

async function connect(): Promise<void> {
  const socket = new WebSocket(wsUrl, { handshakeTimeout: 15000, maxPayload: 1048576 });
  const send = (frame: object): void => { if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(frame)); };
  const runtime = new Runtime(send, (message, session, signal) => player.answer(message, session, signal));
  let timer: ReturnType<typeof setInterval> | undefined;
  try {
    await new Promise<void>((resolve, reject) => { socket.once('open', resolve); socket.once('error', reject); });
    const handshake = new Promise<Buffer>((resolve, reject) => {
      socket.once('message', data => resolve(data as Buffer));
      socket.once('close', () => reject(new Error('Connection closed during handshake')));
    });
    send({ type: 'req', id: 'connect', method: 'bot.connect', params: { protocol_version: 3, client_kind: 'mastra-undercover', ...(token ? { token } : {}) } });
    const response = JSON.parse((await handshake).toString());
    if (!response.ok || response.payload.protocol_version !== 3 || !response.payload.capabilities.unified_run_events || !response.payload.capabilities.canonical_session_id) throw new Error('BCN handshake failed');
    if (token && token !== response.payload.token) throw new Error('BCN identity changed');
    token = response.payload.token;
    await mkdir(dirname(statePath), { recursive: true });
    await writeFile(statePath, JSON.stringify({ endpoint: wsUrl, token, bot_uuid: response.payload.bot_uuid }), { mode: 0o600 });
    socket.on('message', data => { void runtime.dispatch(JSON.parse(data.toString()) as RequestFrame); });
    const onboard = await fetch(`${apiUrl}/bots/onboard`, { method: 'POST', headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' }, body: JSON.stringify({ name, summary: 'Mastra 谁是卧底玩家', skills: [], domains: [], scopes: [] }), signal: AbortSignal.timeout(15000) });
    if (!onboard.ok || !(await onboard.json() as { onboarded: boolean }).onboarded) throw new Error('BCN onboarding failed');
    console.log('Mastra player connected');
    timer = setInterval(() => send({ type: 'req', id: `heartbeat-${Date.now()}`, method: 'bot.status', params: {} }), 60000);
    await new Promise<void>(resolve => socket.once('close', () => resolve()));
  } finally {
    if (timer) clearInterval(timer);
    runtime.close();
    socket.terminate();
  }
}

while (true) {
  try { await connect(); } catch { console.error('BCN connection failed'); }
  await new Promise(resolve => setTimeout(resolve, 5000));
}
