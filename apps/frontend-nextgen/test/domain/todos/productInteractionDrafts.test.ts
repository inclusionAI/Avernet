import type { TodoProductInteraction } from '@/domain/todos/models';
import {
  buildSendingInteraction,
  findServerCounterpartInteraction,
  isAmbiguousInteractionSubmissionFailure,
  removeReconciledDraftInteractions,
} from '@/domain/todos/productInteractionDrafts';

function draft(createdAt: string): TodoProductInteraction {
  return buildSendingInteraction({
    draftId: 'local-interaction-1',
    todoId: 'todo-1',
    actorId: 'human-1',
    message: '请继续执行',
    createdAt,
  });
}

function serverInteraction(overrides: Partial<TodoProductInteraction> = {}): TodoProductInteraction {
  return {
    interactionId: 'tpi-server-1',
    todoId: 'todo-1',
    kind: 'human_message',
    actorId: 'human-1',
    requestMessage: '请继续执行',
    deliveryState: 'succeeded',
    productColletId: 22,
    createdAt: '2026-12-01T10:00:00Z',
    updatedAt: '2026-12-01T10:00:01Z',
    ...overrides,
  };
}

describe('Todo Product interaction drafts', () => {
  it('treats transport or server failures as ambiguous but respects definite HTTP failures', () => {
    expect(isAmbiguousInteractionSubmissionFailure(new Error('Failed to fetch'))).toBe(true);
    expect(isAmbiguousInteractionSubmissionFailure({ status: 500 })).toBe(true);
    expect(isAmbiguousInteractionSubmissionFailure({ status: 400 })).toBe(false);
  });

  it('replaces the local unknown draft with a matching server record created for this submission', () => {
    const local = draft('2026-12-01T10:00:00Z');
    const current = findServerCounterpartInteraction(local, [
      serverInteraction({ interactionId: 'old-message', requestMessage: '历史消息', updatedAt: '2026-11-01T10:00:01Z' }),
      serverInteraction({ targetInteractionId: 'other', updatedAt: '2026-12-01T10:00:01Z' }),
      serverInteraction({ updatedAt: '2026-12-01T09:58:00Z' }),
    ]);

    expect(current?.interactionId).toBeUndefined();
    expect(
      removeReconciledDraftInteractions([local], [
        serverInteraction({ targetInteractionId: undefined, updatedAt: '2026-12-01T10:00:01Z' }),
      ]),
    ).toEqual([]);
  });
});
