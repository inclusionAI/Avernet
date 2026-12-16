import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const cli = fileURLToPath(new URL('../cli.mjs', import.meta.url));
// Do not inherit any deployment config, credentials, NODE_OPTIONS or MYSQL_*.
export const testEnv = { PATH: process.env.PATH };
export function invoke(args, env = {}, { interrupt } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [cli, ...args], { env: { ...testEnv, ...env }, stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '', err = '', signalled = false;
    const watchdog = setTimeout(() => child.kill('SIGKILL'), 20000);
    child.stdout.setEncoding('utf8').on('data', chunk => {
      out += chunk;
      if (interrupt && !signalled && out.includes('\n')) { signalled = true; child.kill(interrupt); }
    });
    child.stderr.setEncoding('utf8').on('data', chunk => err += chunk);
    child.on('error', reject);
    child.on('close', (code, signal) => { clearTimeout(watchdog); resolve({ code, signal, out, err }); });
  });
}
export async function output(args, env, opts) {
  const result = await invoke(args, env, opts);
  assert.equal(result.code, 0, JSON.stringify(result));
  assert.equal(result.err, '');
  return result.out;
}
