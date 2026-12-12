import type {
  TodoProductInteraction,
  TodoProductInteractionPage,
} from "./models";

let fallbackClientRequestSequence = 0;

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
  clientRequestId: string;
  todoId: string;
  actorId: string;
  message: string;
  replyToInteractionId?: string;
  createdAt: string;
}): TodoProductInteraction {
  const now = input.createdAt;
  return {
    interactionId: input.draftId,
    clientRequestId: input.clientRequestId,
    todoId: input.todoId,
    kind: "human_message",
    actorId: input.actorId,
    requestMessage: input.message,
    deliveryState: "sending",
    targetInteractionId: input.replyToInteractionId,
    createdAt: now,
    updatedAt: now,
  };
}

export function createProductInteractionClientRequestId(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  fallbackClientRequestSequence += 1;
  return `todo-interaction-${Date.now().toString(36)}-${fallbackClientRequestSequence.toString(36)}`;
}

export function replaceFailedDraftWithSending(
  current: TodoProductInteraction[],
  draft: TodoProductInteraction,
): TodoProductInteraction[] {
  return [
    ...current.filter(
      (item) =>
        !(
          item.deliveryState === "failed" &&
          item.requestMessage === draft.requestMessage &&
          item.targetInteractionId === draft.targetInteractionId
        ),
    ),
    draft,
  ];
}
