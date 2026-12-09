export function completeTaskId(value: unknown): string | undefined {
  return typeof value === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(value) ? value.toLowerCase() : undefined;
}

export function completeIntentId(value: unknown): string | undefined {
  return typeof value === 'string' && /^bcs_intent_[a-f0-9]{32}$/i.test(value) ? value.toLowerCase() : undefined;
}
