/**
 * The bot-source roster: a run whose agents are described by existing Bots.
 *
 * The gateway exports each Bot at submit and snapshots the result, so the
 * roster holds addressing (bot id + owner), never a document. These cases pin
 * what reaches the wire, and the two refusals the client owns because the
 * gateway would answer them less clearly.
 */
import {
  canSubmit,
  createBotSourceRef,
  createNewAgentRef,
  toSubmitDTO,
  validateDraft,
  type AgentRefDraft,
  type ComputeDraft,
} from '@/domain/agentswarm/draft';
import { exportBotManifest, validateIdentitySource } from '@/services/agentswarm/service';
import * as botController from '@/services/backendApi/bots/botController';

const botSourceRef = (key: string, over: Partial<AgentRefDraft> = {}): AgentRefDraft => ({
  ...createNewAgentRef({ key, name: `executor-${key}`, role: 'works', kind: 'bot' }),
  origin: 'bot',
  sourceBotId: `bot_${key}`,
  sourceBotOwnerId: 'u1',
  alias: `executor-${key}`,
  ...over,
});

const draft = (partial: Partial<ComputeDraft> = {}): ComputeDraft => ({
  goal: '批量处理',
  refs: [botSourceRef('1')],
  identityBotId: 'identity_bot',
  ...partial,
});

test('a bot-sourced roster submits bot_refs and no agent_refs', () => {
  const dto = toSubmitDTO(draft(), 'acme');
  expect(dto.bot_refs).toEqual([
    { bot_id: 'bot_1', owner_id: 'u1', alias: 'executor-1', role: 'works' },
  ]);
  // The three roster forms are exclusive; a bot roster must not also carry refs.
  expect(dto.agent_refs).toBeUndefined();
  expect(dto.agents).toBeUndefined();
});

test('a bot roster does not send a run-level identity source', () => {
  // Each entry runs as its own Bot, so a run-level value would only be
  // consulted for an agent with no source — which this form never produces.
  const dto = toSubmitDTO(draft(), 'acme');
  expect(dto.identity_bot_id).toBeUndefined();
  // Omitting the per-agent field is what makes the gateway use the source Bot.
  expect(dto.bot_refs?.[0]).not.toHaveProperty('identity_bot_id');
});

test('an identity equal to the source Bot is omitted, not restated', () => {
  // Saying it explicitly is the same thing said longer; the default is the
  // contract, and restating it would freeze the default into the request.
  const dto = toSubmitDTO(
    draft({ refs: [botSourceRef('1', { identityBotId: 'bot_1' })] }),
    'acme',
  );
  expect(dto.bot_refs?.[0]).not.toHaveProperty('identity_bot_id');
});

test('an explicit per-agent identity is sent on that entry', () => {
  const dto = toSubmitDTO(
    draft({ refs: [botSourceRef('1', { identityBotId: 'other_bot' })] }),
    'acme',
  );
  expect(dto.bot_refs?.[0].identity_bot_id).toBe('other_bot');
});

test('an alias is omitted rather than sent empty', () => {
  const dto = toSubmitDTO(draft({ refs: [botSourceRef('1', { alias: '' })] }), 'acme');
  expect(dto.bot_refs?.[0]).not.toHaveProperty('alias');
});

test('several bot sources keep their own addressing', () => {
  const dto = toSubmitDTO(
    draft({ refs: [botSourceRef('a'), botSourceRef('b', { sourceBotOwnerId: 'u2' })] }),
    'acme',
  );
  expect(dto.bot_refs?.map((ref) => [ref.bot_id, ref.owner_id])).toEqual([
    ['bot_a', 'u1'],
    ['bot_b', 'u2'],
  ]);
});

test('a bot source without a chosen Bot is refused before the request', () => {
  const ref = botSourceRef('1', { sourceBotId: undefined });
  expect(() => toSubmitDTO(draft({ refs: [ref] }), 'acme')).toThrow(/选择来源 Bot/);
});

test('a mixed roster submits every source in one payload', () => {
  // The roster forms are independent sources. A Bot entry and a stored
  // definition share one submit; the gateway merges them into one catalog.
  const mixed = draft({
    refs: [botSourceRef('1'), createNewAgentRef({ key: 'l', name: 'planner', role: 'plans', kind: 'llm' })],
  });
  const dto = toSubmitDTO(mixed, 'acme', { l: 'd1' });

  expect(dto.bot_refs).toHaveLength(1);
  // No alias given, so the definition's own name applies.
  expect(dto.agent_refs).toEqual([{ definition_id: 'd1' }]);
});

test('a bot roster needs no run-level identity source', () => {
  // Every entry runs as the Bot it was exported from, so the run-level picker
  // is not consulted and its absence must not block the submit.
  expect(validateIdentitySource({ bot_refs: [{ bot_id: 'b', owner_id: 'u' }] })).toBeNull();
  const withoutIdentity = draft({ identityBotId: null });
  expect(toSubmitDTO(withoutIdentity, 'acme').bot_refs).toHaveLength(1);
  expect(canSubmit(withoutIdentity)).toBe(true);
});

test('an inline bot agent still requires a run-level identity source', () => {
  // Inline agents have no source of their own, so they still need the picker.
  expect(validateIdentitySource({ agents: [{ name: 'a', role: 'r', kind: 'bot' }] })).toMatch(/执行权限 Bot/);
});
test('an unresolved bot source blocks submit with a reason naming the agent', () => {
  const ref = botSourceRef('1', { sourceBotId: undefined });
  const issues = validateDraft(draft({ refs: [ref] }));
  expect(issues.map((issue) => issue.message).join(' ')).toMatch(/选择来源 Bot/);
  expect(canSubmit(draft({ refs: [ref] }))).toBe(false);
});

test('a mixed roster is submittable', () => {
  const mixed = draft({
    refs: [botSourceRef('1'), createNewAgentRef({ key: 'l', name: 'planner', role: 'plans', kind: 'llm' })],
  });
  expect(validateDraft(mixed)).toEqual([]);
  expect(canSubmit(mixed)).toBe(true);
});

test('a mixed roster still blocks on a Bot entry with no source', () => {
  const mixed = draft({
    refs: [botSourceRef('1', { sourceBotId: undefined }), createNewAgentRef({ key: 'l', name: 'planner', role: 'plans', kind: 'llm' })],
  });
  expect(validateDraft(mixed).map((issue) => issue.message).join(' ')).toMatch(/选择来源 Bot/);
  expect(canSubmit(mixed)).toBe(false);
});

test('a complete bot roster is submittable', () => {
  expect(canSubmit(draft())).toBe(true);
});

test('a bot entry with no role blocks submit', () => {
  // Role is what the orchestrator advertises and targets this agent by; the
  // Bot's own configuration says nothing about the role this run gives it.
  const ref = botSourceRef('1', { body: { ...botSourceRef('1').body, role: '' } });
  const issues = validateDraft(draft({ refs: [ref] }));
  expect(issues.map((issue) => issue.message).join(' ')).toMatch(/需要填写角色说明/);
  expect(canSubmit(draft({ refs: [ref] }))).toBe(false);
});

test('the picker seeds a usable role, so a fresh entry is submittable', () => {
  const seeded = createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '空间助手',
    ownerId: 'u1',
  });
  expect(seeded.body.role.trim()).not.toBe('');
  expect(canSubmit(draft({ refs: [seeded] }))).toBe(true);
});

test('a library entry whose definition lacks a role blocks submit', () => {
  // The definition's `role` defaults to "" when it is written, so this is real
  // data, not a hypothetical: an empty role reaches the orchestrator as `name ()`.
  const library: AgentRefDraft = {
    ...createNewAgentRef({ name: 'reviewer', role: '', kind: 'llm' }),
    origin: 'library',
    definitionId: 'def_1',
  };
  const issues = validateDraft(draft({ refs: [library] }));
  expect(issues.map((issue) => issue.message).join(' ')).toMatch(/定义缺少角色说明/);
  expect(canSubmit(draft({ refs: [library] }))).toBe(false);
});

test('a library entry with a role is submittable', () => {
  const library: AgentRefDraft = {
    ...createNewAgentRef({ name: 'reviewer', role: 'checks things', kind: 'llm' }),
    origin: 'library',
    definitionId: 'def_1',
  };
  expect(canSubmit(draft({ refs: [library] }))).toBe(true);
});

test('exportBotManifest reads the envelope the gateway actually returns', async () => {
  // The card mocks `exportBotManifest`, so this is the layer those tests cannot
  // see. `backendRequest` returns the WHOLE envelope, not the inner `data`.
  const spy = jest
    .spyOn(botController, 'exportBotManifest')
    .mockResolvedValue({
      code: 200000,
      message: 'OK',
      data: { bot_id: 'b', document: 'YAML', warnings: [] },
    } as never);

  const result = await exportBotManifest('teamclaw', 'b');
  expect(result.document).toBe('YAML');
  spy.mockRestore();
});

test('a gateway envelope with no data is an error, not a silent wait', async () => {
  const spy = jest
    .spyOn(botController, 'exportBotManifest')
    .mockResolvedValue({ code: 200000, message: 'OK', data: null } as never);

  await expect(exportBotManifest('teamclaw', 'b')).rejects.toThrow(/未返回文档/);
  spy.mockRestore();
});
