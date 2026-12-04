import { strict as assert } from 'node:assert';
import { createBcsPlugin } from '../src/channel.js';
import { registerBcsCore } from '../src/core.js';
import { dispatchBcsChatSend } from '../src/delivery-context.js';
import {
  abortAllStreams,
  resolveGroupIdFromSessionKey,
  resolveBcsSessionIdFromSessionKey,
  withBcsDirectSessionScope,
} from '../src/inbound-handler.js';

describe('BCS direct-chat sessions', () => {
  afterEach(() => abortAllStreams());

  it('advertises direct chats to OpenClaw', () => {
    assert.deepEqual(createBcsPlugin().capabilities.chatTypes, [ 'direct' ]);
  });

  it('scopes direct sessions locally without changing host configuration', () => {
    const cfg = Object.freeze({
      session: Object.freeze({ dmScope: 'main', store: '/tmp/bcn-sessions.json' }),
      agents: { default: 'bot' },
    });
    const scoped = withBcsDirectSessionScope(cfg);
    assert.equal(scoped.session.dmScope, 'per-account-channel-peer');
    assert.equal(scoped.session.store, cfg.session.store);
    assert.equal(scoped.agents, cfg.agents);
    assert.equal(cfg.session.dmScope, 'main');
    assert.equal(withBcsDirectSessionScope({}).session.dmScope, 'per-account-channel-peer');
  });

  for (const dmScope of [ 'main', 'per-peer', 'per-channel-peer' ]) {
    it(`overrides BCS route binding scope ${dmScope} without mutating host bindings`, () => {
      const session = Object.freeze({ dmScope, groupScope: 'per-group' });
      const route = Object.freeze({
        type: 'route', agentId: 'editor',
        match: Object.freeze({ channel: ' BCS ', accountId: '*' }), session,
      });
      const legacyRoute = Object.freeze({ agentId: 'legacy', match: { channel: 'bcs' } });
      const other = Object.freeze({ agentId: 'personal', match: { channel: 'telegram' }, session });
      const acp = Object.freeze({ type: 'acp', agentId: 'acp', match: { channel: 'bcs' } });
      const cfg = Object.freeze({ bindings: Object.freeze([ route, legacyRoute, other, acp ]) });
      const scoped = withBcsDirectSessionScope(cfg);
      assert.equal(scoped.bindings?.[0].session?.dmScope, 'per-account-channel-peer');
      assert.equal(scoped.bindings?.[0].session?.groupScope, 'per-group');
      assert.equal(scoped.bindings?.[0].agentId, 'editor');
      assert.equal(scoped.bindings?.[0].match, route.match);
      assert.notEqual(scoped.bindings?.[0], route);
      assert.notEqual(scoped.bindings?.[0].session, session);
      assert.equal(scoped.bindings?.[1].session?.dmScope, 'per-account-channel-peer');
      assert.equal(scoped.bindings?.[1].agentId, 'legacy');
      assert.equal(scoped.bindings?.[2], other);
      assert.equal(scoped.bindings?.[3], acp);
      assert.equal(cfg.bindings[0], route);
      assert.equal(route.session.dmScope, dmScope);
      assert.equal('session' in legacyRoute, false);
    });
  }

  it('dispatches direct turns with unchanged BCS context and distinct session peers', async () => {
    const hostCfg = Object.freeze({
      session: Object.freeze({ dmScope: 'main' }),
      bindings: Object.freeze([ Object.freeze({
        agentId: 'editor', match: { channel: 'bcs', accountId: '*' },
        session: Object.freeze({ dmScope: 'main' }),
      }) ]),
    });
    const routes: any[] = [];
    const contexts: any[] = [];
    const recorded: any[] = [];
    const dispatched: any[] = [];
    const responses: any[] = [];
    const prompts = new Map<string, string | undefined>();
    let beforePrompt: (event: unknown, ctx: { sessionKey: string }) => { prependContext: string } | undefined =
      () => undefined;
    const runtime = {
      config: { async loadConfig() { return hostCfg; } },
      channel: {
        routing: {
          resolveAgentRoute(input: any) {
            routes.push(input);
            assert.equal(input.peer.kind, 'direct');
            assert.equal(input.cfg.session.dmScope, 'per-account-channel-peer');
            const binding = input.cfg.bindings[0];
            const effectiveScope = binding.session?.dmScope ?? input.cfg.session.dmScope;
            assert.equal(effectiveScope, 'per-account-channel-peer');
            assert.equal(binding.agentId, 'editor');
            // Model the SDK's account/channel/peer scoped direct session key.
            return {
              agentId: binding.agentId,
              sessionKey: `agent:${binding.agentId}:bcs:${input.accountId}:direct:${input.peer.id}`,
            };
          },
        },
        reply: {
          finalizeInboundContext(ctx: any) { contexts.push(ctx); return ctx; },
          async dispatchReplyWithBufferedBlockDispatcher(input: any) {
            await Promise.resolve();
            dispatched.push(input);
            prompts.set(input.ctx.SessionKey, beforePrompt({}, { sessionKey: input.ctx.SessionKey })?.prependContext);
            assert.equal(beforePrompt({}, { sessionKey: 'unrelated-session' }), undefined);
          },
        },
        session: {
          resolveStorePath() { return '/tmp/bcn-direct-session-test.json'; },
          async recordInboundSession(input: any) { recorded.push(input); },
        },
      },
    };
    registerBcsCore({
      runtime,
      registerChannel() {},
      registerTool() {},
      on(name: string, hook: typeof beforePrompt) {
        if (name === 'before_prompt_build') beforePrompt = hook;
      },
    } as any, { warnWhenMissingBcsUrl: false });
    const client = {
      botUuid: '谁是卧底主持人',
      sendResponse(...args: any[]) { responses.push(args); },
      sendEvent() {},
    };
    const body = '[GroupContext] participants: Alice, Worker\n[from:Alice] Please review this';
    const turns = [
      [ 'first', 'group-1', 'group-1:session-1', client.botUuid ],
      [ 'first', 'group-1', 'group-1:session-2', client.botUuid ],
      [ 'first', 'group-2', 'group-2:session-1', undefined ],
      [ 'second', 'group-1', 'group-1:session-1', 'bot-1' ],
    ] as const;
    await Promise.all(turns.map(([ accountId, groupId, sessionId, recipient ]) =>
      dispatchBcsChatSend({
        type: 'req', id: `${accountId}-${sessionId}`, method: 'chat.send',
        params: {
          bcs_group_id: groupId, bcs_session_id: sessionId, session_key: sessionId,
          message: { role: 'user', content: [{ type: 'text', text: body }] },
          session_context: { from: 'Alice', recipient, participants: [ 'Alice', 'Worker' ] },
        },
      } as any, client as any, { accountId, botId: 'bot-1' } as any)));
    assert.equal(responses.length, 4);
    assert.ok(responses.every(response => response[1] === true));
    assert.equal(dispatched.length, 4);
    assert.equal(new Set(contexts.map(ctx => ctx.SessionKey)).size, 4);
    for (const [ accountId, groupId, sessionId, recipient ] of turns) {
      const sessionKey = `agent:editor:bcs:${accountId}:direct:${sessionId}`;
      const ctx = contexts.find(context => context.SessionKey === sessionKey);
      assert.ok(ctx);
      assert.ok(routes.some(route => route.accountId === accountId && route.peer.id === sessionId));
      assert.equal(ctx.ChatType, 'direct');
      assert.equal(ctx.Body, body);
      assert.equal(ctx.RawBody, body);
      assert.equal(ctx.CommandBody, body);
      const prompt = prompts.get(sessionKey);
      if (recipient === client.botUuid) {
        assert.ok(prompt?.includes(`GroupContext.recipient: ${JSON.stringify(recipient)}`));
        assert.ok(prompt?.includes(`GroupContext.session_id: ${JSON.stringify(sessionId)}`));
        assert.ok(prompt?.includes('正式 Bot ID'));
      } else {
        assert.equal(prompt, undefined);
      }
      assert.equal(beforePrompt({}, { sessionKey }), undefined);
      assert.equal(ctx.SenderName, 'Alice');
      assert.equal(ctx.To, groupId);
      assert.equal(ctx.OriginatingTo, ctx.To);
      assert.equal(recorded.find(record => record.sessionKey === sessionKey)?.updateLastRoute.to, ctx.To);
      assert.ok(dispatched.some(dispatch => dispatch.ctx === ctx));
      assert.equal(resolveGroupIdFromSessionKey(ctx.SessionKey), ctx.To);
      assert.equal(resolveBcsSessionIdFromSessionKey(ctx.SessionKey), sessionId);
    }
    assert.equal(hostCfg.session.dmScope, 'main');
    assert.equal(hostCfg.bindings[0].session.dmScope, 'main');
  });
});
