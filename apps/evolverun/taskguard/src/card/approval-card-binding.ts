/** Trusted callback metadata, kept outside the workflow output contract. */
export type ApprovalCallbackContext = { resolvedAt?: number; approvalCardId?: number };

type CardWait = { waitKind?: string; approvalCardId?: number; status?: string };
const validId = (id: unknown): id is number => typeof id === "number" && Number.isSafeInteger(id) && id > 0;

/** Never inherit a previous round's ID when entering a new wait. */
export function approvalCardWaitId(wait: CardWait | undefined): number | undefined {
  if (wait?.waitKind !== "card-web") return undefined;
  if (!validId(wait.approvalCardId)) throw new Error("APPROVAL_CARD_BINDING_REQUIRED: card-web wait needs a positive safe integer card ID");
  return wait.approvalCardId;
}

/** The persisted wait, not delivery order or an in-memory cache, is authority.
 * Unbound legacy card-web waits require reconciliation; guessing the latest ID
 * could turn an old decision into consent for a new round. */
export function assertApprovalCardBinding(
  wait: CardWait | undefined,
  result: Record<string, unknown>,
  context?: ApprovalCallbackContext,
): boolean {
  const cardWeb = wait?.waitKind === "card-web" || wait?.approvalCardId !== undefined
    || result.source === "card-web" || context?.approvalCardId !== undefined;
  if (!cardWeb) return false;
  if (!validId(wait?.approvalCardId) || !validId(context?.approvalCardId)) {
    throw new Error("APPROVAL_CARD_BINDING_REQUIRED: cannot consume an unbound card-web callback");
  }
  if (wait.approvalCardId !== context.approvalCardId) {
    throw new Error("APPROVAL_CARD_BINDING_MISMATCH: callback does not belong to the persisted wait");
  }
  if (!["waiting", "succeeded", "failed"].includes(wait.status ?? "")) {
    throw new Error("APPROVAL_CARD_NOT_WAITING: callback cannot consume this node state");
  }
  return true;
}
