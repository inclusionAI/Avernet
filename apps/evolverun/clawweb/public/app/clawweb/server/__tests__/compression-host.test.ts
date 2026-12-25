import { describe, expect, it } from 'vitest';
import express from 'express';
import { request } from 'node:http';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { localCompressionHost } from '../compression-host.js';
import type { ClawWebStartContext } from '../bootstrap.js';

const context = {
  environment: 'dev',
  profile: 'public',
} as ClawWebStartContext;

async function withHost(assert: (baseUrl: string, host: NonNullable<ReturnType<typeof localCompressionHost>>) => Promise<void>) {
  let server: Server | null = null;
  const app = express();
  server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('Missing server address');
  const baseUrl = `http://127.0.0.1:${address.port}`;
  const host = localCompressionHost(context, baseUrl);
  if (!host) throw new Error('Missing compression host');
  app.get('/admin', async (req, res) => {
    const actor = await host.resolveAdmin(req);
    res.json({ actor });
  });
  try {
    await assert(baseUrl, host);
  } finally {
    await new Promise<void>(resolve => { server?.close(() => resolve()); });
  }
}

describe('localCompressionHost', () => {
  it('accepts only a local dev origin in the public dev profile', () => {
    expect(localCompressionHost(context, undefined)).toBeUndefined();
    expect(() => localCompressionHost({ ...context, environment: 'production' as ClawWebStartContext['environment'], profile: 'public' }, 'http://127.0.0.1:4444'))
      .toThrow('TRACECOMP_DEV_ORIGIN requires an exact loopback HTTP origin and the public dev profile');
    expect(() => localCompressionHost(context, 'http://localhost:4444/path'))
      .toThrow('TRACECOMP_DEV_ORIGIN requires an exact loopback HTTP origin and the public dev profile');
  });

  it('resolves the dev identity on a loopback request and rejects forwarded or foreign-host requests', async () => {
    await withHost(async (baseUrl, host) => {
      const direct = await (await fetch(`${baseUrl}/admin`)).json();
      expect(direct).toEqual({ actor: 'dev_local' });

      const forwarded = await (await fetch(`${baseUrl}/admin`, { headers: { 'x-forwarded-for': '127.0.0.1' } })).json();
      expect(forwarded).toEqual({ actor: null });

      const port = Number(new URL(baseUrl).port);
      const foreignHost = await new Promise<Record<string, unknown>>((resolve, reject) => {
        const outgoing = request({ host: '127.0.0.1', port, path: '/admin', headers: { host: 'example.test' } }, response => {
          let body = '';
          response.on('data', chunk => { body += chunk; });
          response.on('end', () => {
            try { resolve(JSON.parse(body)); } catch (error) { reject(error); }
          });
        });
        outgoing.on('error', reject);
        outgoing.end();
      });
      expect(foreignHost).toEqual({ actor: null });
    });
  });
});
