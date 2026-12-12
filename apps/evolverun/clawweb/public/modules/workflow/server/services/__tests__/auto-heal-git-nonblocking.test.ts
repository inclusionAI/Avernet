// @vitest-environment node
import { expect, it, vi } from 'vitest';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createServer } from 'node:http';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import { getMaxDeployNumberFromGitTags } from '../clawflows-git-client.js';

it('serves HTTP while AutoHeal Git is waiting for its result', async () => {
  const root = await mkdtemp(path.join(tmpdir(), 'autoheal-git-delay-'));
  let entered!: () => void;
  const gitWaiting = new Promise<void>(resolve => { entered = resolve; });
  let releaseGit = () => {};
  const server = createServer((req, res) => {
    if (req.url === '/git-result') {
      releaseGit = () => res.end('deploy/wf/#7\n');
      entered();
    } else res.end('ok');
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  // The real Git subprocess waits for an explicit release, not an elapsed 800ms.
  // Abort only bounds a broken implementation; the passing path never waits on it.
  await writeFile(path.join(root, 'git'), `#!${process.execPath}
require('node:http').get(${JSON.stringify(`${baseUrl}/git-result`)},
  { signal: AbortSignal.timeout(5000) }, response => response.pipe(process.stdout));
`, { mode: 0o700 });
  vi.stubEnv('PATH', root + path.delimiter + process.env.PATH);
  const logs = vi.spyOn(console, 'info').mockImplementation(() => {});
  let settled = false;
  const pending = Promise.resolve(getMaxDeployNumberFromGitTags(root, 'wf')).then(value => { settled = true; return value; });
  try {
    await Promise.race([gitWaiting, pending]);
    const response = await fetch(`${baseUrl}/health`);
    expect(await response.text()).toBe('ok');
    expect(settled).toBe(false);
    releaseGit();
    expect(await pending).toBe(7);
  } finally {
    releaseGit();
    try { await pending; }
    finally {
      await new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); });
      vi.unstubAllEnvs(); logs.mockRestore(); await rm(root, { recursive: true, force: true });
    }
  }
});
