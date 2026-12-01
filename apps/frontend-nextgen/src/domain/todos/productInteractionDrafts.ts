import type {
  TodoProductInteraction,
  TodoProductInteractionPage,
} from './models';

export const EMPTY_PRODUCT_INTERACTION_PAGE: TodoProductInteractionPage = {
  items: [],
  canSend: true,
  timeline: {
    events: [],
    sessions: [],
  },
};

export function buildSendingInteraction(input: {
  draftId: string;
  todoId: string;
  actorId: string;
  message: string;
  replyToInteractionId?: string;
  createdAt: string;
}): TodoProductInteraction {
  const now = input.createdAt;
  return {
    interactionId: input.draftId,
    todoId: input.todoId,
    kind: 'human_message',
    actorId: input.actorId,
    requestMessage: input.message,
    deliveryState: 'sending',
    targetInteractionId: input.replyToInteractionId,
    createdAt: now,
    updatedAt: now,
  };
}

export function replaceFailedDraftWithSending(
  current: TodoProductInteraction[],
  draft: TodoProductInteraction,

): TodoProductInteraction[] {
  return [
    ...current.filter(
      (item) =>
        !(
          item.deliveryState === 'failed' &&
          item.requestMessage === draft.requestMessage &&
          item.targetInteractionId === draft.targetInteractionId
        ),
    ),
    draft,
  ];
}

/** 允许前后端时钟存在有界偏差，但不会把历史同文案请求误判为本次本地 unknown 草稿。 */
const SERVER_RECONCILE_CLOCK_TOLERANCE_MS = 5_000;

export function isAmbiguousInteractionSubmissionFailure(cause: unknown): boolean {
  const error = (cause ?? {}) as {
    name?: unknown;
    status?: unknown;
  };

  if (error.name === 'AceLoginRedirectError') return false;
  if (typeof error.status !== 'number') return true;
  return error.status >= 500;
}

function isServerCounterpart(
  draft: TodoProductInteraction,
  interaction: TodoProductInteraction,
): boolean {
  const serverUpdatedTime = Date.parse(interaction.updatedAt);
  const draftStartedTime = Date.parse(draft.createdAt);
  if (Number.isNaN(serverUpdatedTime) || Number.isNaN(draftStartedTime)) return false;

  return (
    interaction.kind === draft.kind &&
    interaction.requestMessage === draft.requestMessage &&
    interaction.targetInteractionId === draft.targetInteractionId &&
    serverUpdatedTime + SERVER_RECONCILE_CLOCK_TOLERANCE_MS >=
    draftStartedTime
  );
}

export function findServerCounterpartInteraction(
  draft: TodoProductInteraction,
  serverInteractions: readonly TodoProductInteraction[],
): TodoProductInteraction | undefined {
  return serverInteractions.find(
    (interaction) =>
      interaction.interactionId !== draft.interactionId &&
      isServerCounterpart(draft, interaction),
  );
}

export function removeReconciledDraftInteractions(
  drafts: TodoProductInteraction[],
  serverInteractions: readonly TodoProductInteraction[],
): TodoProductInteraction[] {
  return drafts.filter(
    (draft) => findServerCounterpartInteraction(draft, serverInteractions) === undefined,
  );
}
