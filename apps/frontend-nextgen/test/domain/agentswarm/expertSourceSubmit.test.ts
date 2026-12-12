/**
 * The expert-source roster: a run whose agents are described by experts.
 *
 * The gateway exports each expert at submit and snapshots the result, so the
 * roster holds addressing (expert id) and never a document. These cases pin
 * what reaches the wire, and the two ways this differs from a Bot source: no
 * owner to pair with the id, and no per-agent identity to send.
 */
import {
  createExpertSourceRef,
  createNewAgentRef,
  toSubmitDTO,
  type AgentRefDraft,
  type ComputeDraft,
} from '@/domain/agentswarm/draft';

const expertSourceRef = (key: string, over: Partial<AgentRefDraft> = {}): AgentRefDraft => ({
  ...createNewAgentRef({ key, name: `executor-${key}`, role: 'works', kind: 'bot' }),
  origin: 'expert',
  sourceExpertId: `expert_${key}`,
  alias: `executor-${key}`,
  ...over,
});

const draft = (partial: Partial<ComputeDraft> = {}): ComputeDraft => ({
  goal: 'ship it',
  refs: [],
  identityBotId: 'identity-bot',
  ...partial,
});

describe('expert-source roster entries', () => {
  test('the entry is addressed by the expert id alone', () => {
    const ref = createExpertSourceRef({ expert_id: 'code-reviewer', name: '代码审阅专家' });

    expect(ref.origin).toBe('expert');
    expect(ref.sourceExpertId).toBe('code-reviewer');
    // No owner: the collaboration-square catalogue is tenant-scoped, so there is
    // no second addressing field to carry.
    expect(ref.sourceBotOwnerId).toBeUndefined();
    expect(ref.alias).toBe('代码审阅专家');
  });

  test('the role is seeded so the entry does not open invalid', () => {
    const ref = createExpertSourceRef({
      expert_id: 'reviewer',
      name: '审阅者',
      description: '专门审阅代码',
    });

    expect(ref.body.role).toBe('专门审阅代码');
    expect(ref.body.kind).toBe('bot');
  });

  test('the export taken at selection rides the entry', () => {
    const ref = createExpertSourceRef(
      { expert_id: 'reviewer', name: '审阅者' },
      { document: 'manifest: x', warnings: ['w'] },
    );

    expect(ref.sourceDocument).toBe('manifest: x');
    expect(ref.sourceDocumentWarnings).toEqual(['w']);
  });

  test('a pure expert roster submits expert_refs and no bot_refs', () => {
    const dto = toSubmitDTO(draft({ refs: [expertSourceRef('a'), expertSourceRef('b')] }), 't');

    expect(dto.expert_refs).toEqual([
      { expert_id: 'expert_a', alias: 'executor-a', role: 'works' },
      { expert_id: 'expert_b', alias: 'executor-b', role: 'works' },
    ]);
    expect(dto.bot_refs).toBeUndefined();
    expect(dto.agent_refs).toBeUndefined();
  });

  test('no per-agent identity is sent for an expert', () => {
    // Unlike a Bot source, there is no source Bot to default from, so each
    // entry falls through to the run-level source below.
    const dto = toSubmitDTO(
      draft({ refs: [expertSourceRef('a', { identityBotId: 'some-other-bot' })] }),
      't',
    );

    expect(dto.expert_refs?.[0]).not.toHaveProperty('identity_bot_id');
  });

  test('the run-level identity IS sent, because every expert agent needs one', () => {
    const dto = toSubmitDTO(draft({ refs: [expertSourceRef('a')] }), 't');

    expect(dto.identity_bot_id).toBe('identity-bot');
  });

  test('a mixed roster keeps the expert and sends both sources', () => {
    const mixed = draft({
      refs: [expertSourceRef('a'), createNewAgentRef({ key: 'b', name: 'plain', role: 'r' })],
    });
    const dto = toSubmitDTO(mixed, 't', { b: 'def-b' });

    expect(dto.expert_refs).toHaveLength(1);
    // No alias given, so the definition's own name applies.
    expect(dto.agent_refs).toEqual([{ definition_id: 'def-b' }]);
  });

  test('an entry with no expert selected is refused with its name', () => {
    const unaddressed = draft({
      refs: [expertSourceRef('a', { sourceExpertId: '', alias: '未命名' })],
    });

    expect(() => toSubmitDTO(unaddressed, 't')).toThrow(/还没有选择来源专家/);
  });

  test('an expert and a Bot reference are refused together', () => {
    const mixed = draft({
      refs: [
        expertSourceRef('a'),
        { ...expertSourceRef('b'), origin: 'bot', sourceBotOwnerId: 'u1' },
      ],
    });

    // The bot branch fires first and sees a mixed roster.
    expect(() => toSubmitDTO(mixed, 't')).toThrow();
  });
});
test('an expert entry is never labelled as coming from the Agent library', () => {
  // The nav column had a three-way branch that fell through to "来自 Agent 库"
  // for any origin it did not know — so an expert entry, the newest origin,
  // was described as a library reference.
  const ref = createExpertSourceRef({ expert_id: 'backend-api-design-expert', name: '后端与 API 设计专家' });

  expect(ref.origin).toBe('expert');
  // The card labels by origin; an expert is not 'library', which is what the
  // fallback used to claim.
  expect(ref.origin).not.toBe('library');
});
