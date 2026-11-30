import type {
  TodoProductInteraction,
  TodoProductInteractionPage,
} from "./models";

export const EMPTY_PRODUCT_INTERACTION_PAGE: TodoProductInteractionPage = {
  items: [],
  canSend: true,
  runtimeSession: {
    messages: [],
    bound: false,
    limit: 200,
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
    kind: "human_message",
    actorId: input.actorId,
    requestMessage: input.message,
    deliveryState: "sending",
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
          item.deliveryState === "failed" &&
          item.requestMessage === draft.requestMessage &&
          item.targetInteractionId === draft.targetInteractionId
        ),
    ),
    draft,
  ];
}
