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
    skippedOutOfScope: number;
    limitReached: boolean;
    sessions?: Array<{ key: string; hasActiveRun: boolean; deletable: boolean }>;
    failures: Array<{ key: string; reason: string }>;
  };
}

async function expectRejected(
  store: SessionStore,
  params: Record<string, unknown>,
  messagePattern: RegExp,
) {
  let errorPayload: Record<string, unknown> | undefined;
  const ctx = {
    response: (_id: string, ok: boolean, _body?: unknown, error?: unknown) => {
      assert.equal(ok, false);
      errorPayload = error as Record<string, unknown>;
    },
  };
  const deps = {
    store,
    runtimeRegistry: { getStatus: () => ({ processing: false }) },
    interactionRegistry: {},
  };
  await handleSessionsBatchDelete(
    ctx as never,
    { id: 'req-1', params } as never,
    deps as never,
  );
  assert.equal(errorPayload?.code, 'INVALID_REQUEST');
  assert.match(String(errorPayload?.message), messagePattern);
}

const USER = 'user-1';
const AGENT = 'agent-1';

function key(name: string, user = USER, agent = AGENT): string {
  return `agent:${agent}:session:${name}:user:${user}`;
}

function scoped(params: Record<string, unknown>): Record<string, unknown> {
  return { userId: USER, agentId: AGENT, ...params };
}

describe('sessions.batchDelete safety', () => {
  it('marks active sessions as non-deletable and skips them', async () => {
    await withStore(async (store) => {
      seed(store, key('temp-active'), 'temp-active', '2026-12-16T00:00:00.000Z');
      seed(store, key('temp-idle'), 'temp-idle', '2026-12-16T00:01:00.000Z');

      const preview = await runBatchDelete(
        store,
        scoped({ query: 'temp', matchMode: 'prefix', dryRun: true }),
        [ key('temp-active') ],
      );

      assert.equal(preview.matched, 2);
      assert.equal(preview.candidates, 1);
      assert.equal(preview.skippedActive, 1);
      assert.equal(
        preview.sessions?.find(item => item.key === key('temp-active'))
          ?.deletable,
        false,
      );

      const execute = await runBatchDelete(
        store,
        scoped({ query: 'temp', matchMode: 'prefix', dryRun: false }),
        [ key('temp-active') ],
      );
      assert.equal(execute.deleted, 1);
      assert.equal(execute.skippedActive, 1);
      assert(store.getByGatewaySessionKey(key('temp-active')));
      assert.equal(store.getByGatewaySessionKey(key('temp-idle')), undefined);
    });
  });

  it('intersects explicit keys with the name query', async () => {
    await withStore(async (store) => {
      seed(store, key('temp-1'), 'temp-1', '2026-12-16T00:00:00.000Z');
      seed(store, key('temp-2'), 'temp-2', '2026-12-16T00:01:00.000Z');
      seed(store, key('keep'), 'keep', '2026-12-16T00:02:00.000Z');

      const result = await runBatchDelete(store, scoped({
        query: 'temp',
        matchMode: 'prefix',
        keys: [ key('temp-1'), key('keep') ],
        dryRun: false,
      }));

      assert.equal(result.matched, 1);
      assert.equal(result.deleted, 1);
      assert.equal(store.getByGatewaySessionKey(key('temp-1')), undefined);
      assert(store.getByGatewaySessionKey(key('temp-2')));
      assert(store.getByGatewaySessionKey(key('keep')));
    });
  });

  it('never touches sessions outside the caller user/agent scope', async () => {
    await withStore(async (store) => {
      seed(store, key('temp-mine'), 'temp-mine', '2026-12-16T00:00:00.000Z');
      seed(store, key('temp-other-user', 'user-2'), 'temp-other-user', '2026-12-16T00:01:00.000Z');
      seed(store, key('temp-other-agent', USER, 'agent-2'), 'temp-other-agent', '2026-12-16T00:02:00.000Z');
      seed(store, 'session:temp-legacy', 'temp-legacy', '2026-12-16T00:03:00.000Z');

      const result = await runBatchDelete(store, scoped({
        query: 'temp',
        matchMode: 'prefix',
        dryRun: false,
      }));

      assert.equal(result.matched, 1);
      assert.equal(result.deleted, 1);
      assert.equal(result.skippedOutOfScope, 3);
      assert.equal(store.getByGatewaySessionKey(key('temp-mine')), undefined);
      assert(store.getByGatewaySessionKey(key('temp-other-user', 'user-2')));
      assert(store.getByGatewaySessionKey(key('temp-other-agent', USER, 'agent-2')));
      assert(store.getByGatewaySessionKey('session:temp-legacy'));
    });
  });

  it('rejects a non-boolean dryRun instead of coercing it', async () => {
    await withStore(async (store) => {
      seed(store, key('temp-1'), 'temp-1', '2026-12-16T00:00:00.000Z');

      await expectRejected(
        store,
        scoped({ query: 'temp', dryRun: 'false' }),
        /dryRun must be a boolean/,
      );
      assert(store.getByGatewaySessionKey(key('temp-1')), 'session must survive');
    });
  });

  it('rejects batch delete without a user/agent scope', async () => {
    await withStore(async (store) => {
      seed(store, key('temp-1'), 'temp-1', '2026-12-16T00:00:00.000Z');

      await expectRejected(
        store,
        { query: 'temp', dryRun: false },
        /userId and agentId are required/,
      );
      assert(store.getByGatewaySessionKey(key('temp-1')), 'session must survive');
    });
  });
});
