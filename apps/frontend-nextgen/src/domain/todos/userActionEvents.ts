export const TODO_USER_ACTION_EVENT_NAMES = [
  'todo_list_view',
  'todo_detail_view',
  'todo_search',
  'todo_create_manual',
  'todo_create_from_dima',
] as const;

export type TodoUserActionEventName = (typeof TODO_USER_ACTION_EVENT_NAMES)[number];

export interface TodoUserActionEventInput {
  eventName: TodoUserActionEventName;
  spaceId?: number;
  todoId?: string;
}

export interface TodoUserActionEventPayload extends TodoUserActionEventInput {
  eventId: string;
}

export interface TodoUserActionEventResult {
  eventId: string;
  eventName: TodoUserActionEventName;
  created: boolean;
}

let fallbackEventSequence = 0;

export function createTodoUserActionEventId(eventName: TodoUserActionEventName): string {
  if (globalThis.crypto?.randomUUID) {
    return `todo_${eventName}_${globalThis.crypto.randomUUID()}`;
  }
  fallbackEventSequence += 1;
  return `todo_${eventName}_${Date.now().toString(36)}-${fallbackEventSequence.toString(36)}`;
}
