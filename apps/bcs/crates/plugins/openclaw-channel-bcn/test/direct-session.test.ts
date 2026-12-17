import { strict as assert } from 'node:assert';
import { setBcsRuntime } from '../src/runtime.js';
import { createBcsPlugin } from '../src/channel.js';
import {
  abortAllStreams,
  handleChatSend,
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

  it('limits Undercover identity and format hints to verified manager deliveries', async () => {
    const seen: any[] = [];
    setBcsRuntime({
      config: { async loadConfig() { return {}; } },
      channel: {
        routing: { resolveAgentRoute() { return { agentId: 'main', sessionKey: 'agent:main:bcs:test:direct:g:s' }; } },
        session: { resolveStorePath() { return '/tmp/bcn-test.json'; }, async recordInboundSession() { return; } },
        reply: {
          finalizeInboundContext(ctx: any) { return ctx; },
          async dispatchReplyWithBufferedBlockDispatcher({ ctx }: any) { seen.push(ctx); },
        },
      },
    } as any);
    const client = { botUuid: 'judge', sendResponse() {}, sendEvent() {} };
    const message = (node: string) => '[State Machine Task]\nnode_id: ' + node + '\ndisplay_name: test\n\n[Input]\n' +
      '{"game":"谁是卧底"}\n\n[Upstream Outputs]\n' +
      (node === 'collect' ? '[speak_2]\n说话带回声。' : '[vote_2]\n我投3号') + '\n\n[Instruction]\n' +
      (node === 'collect' ? '【裁判节点 · 本轮发言汇总】' : '【裁判节点 · 计票】');
    async function send(node: string, override = {}, text = message(node), body = '[from:BCS]' + text, key = 'g:s') {
      const id = 'smnode-sm-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa-' + node + '-0';
      await handleChatSend({
        type: 'req', method: 'chat.send', id,
        params: {
          bcs_group_id: 'g', bcs_session_id: 'g:s', session_key: key, idempotency_key: id,
          message: { role: 'user', content: [{ type: 'text', text: body }] },
          session_context: { from_bot_id: 'bcs_state_machine', recipient_role: 'manager', recipient: 'judge',
            session_id: 'g:s', message: text, ...override },
        },
      } as any, client as any, { accountId: 'test', botId: 'judge' } as any);
    }
    await Promise.all([ send('collect'), send('tally'), send('speak_1') ]);
    await send('collect', { from_bot_id: 'human' });
    await send('collect', { recipient_role: 'worker' });
    await send('collect', { recipient: 'other' });
    await send('collect', { session_id: 'g:other' });
    await send('collect', {}, message('tally'));
    await send('collect', {}, message('collect'), 'mismatched body');
    for (const invalid of [ '{}', '{bad}', '{"game":"其他"}' ]) {
      await send('collect', {}, message('collect').replace('{"game":"谁是卧底"}', invalid));
    }
    for (const section of [ 'Input', 'Upstream Outputs', 'Instruction' ]) {
      await send('collect', {}, message('collect').replace('[Input]', '[Input]\n[' + section + ']'));
    }
    assert.equal(seen.length, 15);
    assert.deepEqual(seen.filter(ctx => ctx.BodyForAgent).map(ctx => ctx.Body).sort(),
      [ '[from:BCS]' + message('collect'), '[from:BCS]' + message('tally') ]);
    for (const ctx of seen) {
      assert.equal(ctx.Body, ctx.RawBody);
      assert.equal(ctx.CommandBody, ctx.RawBody);
      if (!ctx.BodyForAgent) continue;
      assert.ok(ctx.BodyForAgent.endsWith(ctx.Body));
      const hint = ctx.BodyForAgent.slice(0, -ctx.Body.length);
      assert.ok(hint.includes(ctx.Body === '[from:BCS]' + message('collect') ? 'speeches-set' : 'votes-set'));
      assert.ok(hint.includes('字符串'));
      assert.doesNotMatch(hint, /说话带回声|我投3号/);
    }

    const system = { from_bot_id: 'bcs-system-message', session_id: 'g' };
    const opening = '<GroupContext>\n当前你在 bcn 群聊中，群聊相关信息如下\n\n## 群聊信息\n' +
      '* 群组ID: g\n* 会话ID: g:s\n* 群聊名称: 谁是卧底\n* 目标: 其他群名或身份不是投递依据\n</GroupContext>';
    seen.length = 0;
    await send('open', system, opening, '[from:bcs-system-message]' + opening);
    const ctx = seen.shift();
    assert.equal(ctx.Body, '[from:bcs-system-message]' + opening);
    assert.equal(ctx.RawBody, ctx.Body);
    assert.equal(ctx.CommandBody, ctx.Body);
    assert.ok(ctx.BodyForAgent.endsWith(ctx.Body));
    const prefix = ctx.BodyForAgent.slice(0, -ctx.Body.length);
    assert.ok(prefix.includes('GroupContext.recipient: "judge"'));
    assert.ok(prefix.includes('GroupContext.session_id: "g:s"'));
    assert.doesNotMatch(prefix, /其他群名|bcs-system-message/);
    await send('open', { ...system, from_bot_id: 'human' }, opening);
    await send('open', { ...system, session_id: 'other' }, opening);
    await send('open', system, opening, '[from:bcs-system-message]' + opening, 'g:other');
    await send('collect', { session_id: 'g' });
    await send('open', { ...system, recipient_role: 'worker' }, opening);
    await send('open', { ...system, recipient: 'other' }, opening);
    await send('open', system, opening.replace('g:s', 'g:old'));
    await send('open', system, opening.replace('谁是卧底', '读书会') + '\n* 群聊名称: 谁是卧底\n');
    client.botUuid = 'judge\nuntrusted';
    await send('open', { ...system, recipient: client.botUuid }, opening);
    assert.equal(seen.length, 9);
    assert.ok(seen.every(item => !item.BodyForAgent));
  });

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
    setBcsRuntime({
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
          async dispatchReplyWithBufferedBlockDispatcher(input: any) { dispatched.push(input); },
        },
        session: {
          resolveStorePath() { return '/tmp/bcn-direct-session-test.json'; },
          async recordInboundSession(input: any) { recorded.push(input); },
        },
      },
    } as any);
    const client = {
      sendResponse(...args: any[]) { responses.push(args); },
      sendEvent() {},
    };
    const body = '[GroupContext] participants: Alice, Worker\n[from:Alice] Please review this';
    for (const [ accountId, groupId, sessionId ] of [
      [ 'first', 'group-1', 'group-1:session-1' ],
      [ 'first', 'group-1', 'group-1:session-2' ],
      [ 'first', 'group-2', 'group-2:session-1' ],
      [ 'second', 'group-1', 'group-1:session-1' ],
    ]) {
      await handleChatSend({
        type: 'req', id: `${accountId}-${sessionId}`, method: 'chat.send',
        params: {
          bcs_group_id: groupId, bcs_session_id: sessionId, session_key: sessionId,
          message: { role: 'user', content: [{ type: 'text', text: body }] },
          session_context: { from: 'Alice', participants: [ 'Alice', 'Worker' ] },
        },
      } as any, client as any, { accountId, botId: 'bot-1' } as any);
    }
    assert.equal(responses.length, 4);
    assert.ok(responses.every(response => response[1] === true));
    assert.equal(dispatched.length, 4);
    assert.equal(new Set(contexts.map(ctx => ctx.SessionKey)).size, 4);
    for (let index = 0; index < contexts.length; index++) {
      const ctx = contexts[index];
      assert.equal(ctx.ChatType, 'direct');
      assert.equal(ctx.Body, body);
      assert.equal(ctx.BodyForAgent, undefined);
      assert.equal(ctx.RawBody, body);
      assert.equal(ctx.SenderName, 'Alice');
      assert.equal(ctx.To, index === 2 ? 'group-2' : 'group-1');
      assert.equal(ctx.OriginatingTo, ctx.To);
      assert.equal(recorded[index].updateLastRoute.to, ctx.To);
      assert.equal(dispatched[index].ctx, ctx);
      assert.equal(resolveGroupIdFromSessionKey(ctx.SessionKey), ctx.To);
      assert.equal(resolveBcsSessionIdFromSessionKey(ctx.SessionKey), routes[index].peer.id);
    }
    assert.equal(hostCfg.session.dmScope, 'main');
    assert.equal(hostCfg.bindings[0].session.dmScope, 'main');
  });
});
