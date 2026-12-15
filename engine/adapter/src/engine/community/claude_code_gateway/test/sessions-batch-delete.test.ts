import { strict as assert } from 'node:assert';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { handleSessionsBatchDelete } from '../src/gateway/handlers/sessions.js';
import { SessionStore } from '../src/store.js';

async function withStore(run: (store: SessionStore, storePath: string) => Promise<void>) {
  const storePath = path.join(
    os.tmpdir(),
    `batch-delete-test-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.json`,
  );
  const store = new SessionStore(storePath, { writeDebounceMs: 1 });
  try {
    await run(store, storePath);
  } finally {
    await store.flush();
    if (fs.existsSync(storePath)) fs.unlinkSync(storePath);
  }
}

function seed(store: SessionStore, key: string, title: string, updatedAt: string) {
  store.set({
    gatewaySessionKey: key,
    acpSessionId: `acp-${key}`,
    title,
    createdAt: updatedAt,
    updatedAt,
    history: [],
  });
}

async function runBatchDelete(
  store: SessionStore,
  params: Record<string, unknown>,
  processingKeys: string[] = [],
) {
  let payload: Record<string, unknown> | undefined;
  const ctx = {
    response: (_id: string, ok: boolean, body?: unknown) => {
      assert.equal(ok, true);
      payload = body as Record<string, unknown>;
    },
  };
  const deps = {
    store,
    runtimeRegistry: {
      getStatus: (key: string) => ({ processing: processingKeys.includes(key) }),
    },
    interactionRegistry: {},
  };
  await handleSessionsBatchDelete(
    ctx as never,
    { id: 'req-1', params } as never,
    deps as never,
  );
  assert(payload, 'handler must respond');
  return payload as {
    dryRun: boolean;
    scanned: number;
    matched: number;
    candidates: number;
    deleted: number;
    skippedActive: number;
    skippedSystem: number;
    limitReached: boolean;
    sessions?: Array<{ key: string; hasActiveRun: boolean; deletable: boolean }>;
    failures: Array<{ key: string; reason: string }>;
  };
}

describe('sessions.batchDelete safety', () => {
  it('marks active sessions as non-deletable and skips them', async () => {
    await withStore(async (store) => {
      seed(store, 'session:temp-active', 'temp-active', '2026-12-16T00:00:00.000Z');
      seed(store, 'session:temp-idle', 'temp-idle', '2026-12-16T00:01:00.000Z');

      const preview = await runBatchDelete(
        store,
        { query: 'temp', matchMode: 'prefix', dryRun: true },
        [ 'session:temp-active' ],
      );

      assert.equal(preview.matched, 2);
      assert.equal(preview.candidates, 1);
      assert.equal(preview.skippedActive, 1);
      assert.equal(
        preview.sessions?.find(item => item.key === 'session:temp-active')
          ?.deletable,
        false,
      );

      const execute = await runBatchDelete(
        store,
        { query: 'temp', matchMode: 'prefix', dryRun: false },
        [ 'session:temp-active' ],
      );
      assert.equal(execute.deleted, 1);
      assert.equal(execute.skippedActive, 1);
      assert(store.getByGatewaySessionKey('session:temp-active'));
      assert.equal(store.getByGatewaySessionKey('session:temp-idle'), undefined);
    });
  });

  it('intersects explicit keys with the name query', async () => {
    await withStore(async (store) => {
      seed(store, 'session:temp-1', 'temp-1', '2026-12-16T00:00:00.000Z');
      seed(store, 'session:temp-2', 'temp-2', '2026-12-16T00:01:00.000Z');
      seed(store, 'session:keep', 'keep', '2026-12-16T00:02:00.000Z');

      const result = await runBatchDelete(store, {
        query: 'temp',
        matchMode: 'prefix',
        keys: [ 'session:temp-1', 'session:keep' ],
        dryRun: false,
      });

      assert.equal(result.matched, 1);
      assert.equal(result.deleted, 1);
      assert.equal(store.getByGatewaySessionKey('session:temp-1'), undefined);
      assert(store.getByGatewaySessionKey('session:temp-2'));
      assert(store.getByGatewaySessionKey('session:keep'));
    });
  });
});
