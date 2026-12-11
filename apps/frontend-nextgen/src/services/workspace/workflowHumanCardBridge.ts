import type { HumanWaitCard } from '@/domain/workflowWaitCards';

// ClawMind parseHumanResponse bounds the base64url payload, not the command prefix.
const MAX_ENCODED_LENGTH = 16 * 1024;
export const HUMAN_TEXT_MAX_LENGTH = 12000;
export type HumanInputValues = Record<string, string | number | boolean | undefined>;
type HumanAction = HumanWaitCard['actions'][number]['action'];

/** Encode only the declared action's input keys using ClawMind's strict respond protocol. */
export function buildWorkflowHumanCommand(
  card: HumanWaitCard,
  action: HumanAction,
  values: HumanInputValues,
  note: string,
): string {
  if (
    !card.sessionKey.trim() ||
    [card.flowId, card.nodeId, card.waitId].some((id) => typeof id !== 'string' || !id.trim() || id.length > 512)
  )
    throw new Error('缺少有效的等待标识，无法生成命令');
  const definition = card.actions.find((item) => item.action === action);
  if (!definition) throw new Error('卡片未声明此操作');
  const validate = definition.validateInputs ?? true;
  const entries: Array<[string, string | number | boolean]> = [];
  for (const field of card.fields) {
    if (definition.inputKeys && !definition.inputKeys.includes(field.name)) continue;
    const raw = values[field.name];
    if (raw === undefined || raw === '' || (typeof raw === 'string' && !raw.trim())) {
      if (validate && field.required) throw new Error(`请填写${field.label}`);
      continue;
    }
    const value = field.type === 'number' && typeof raw === 'string' ? Number(raw) : raw;
    const valid =
      typeof value === field.type &&
      (field.type !== 'number' || Number.isFinite(value)) &&
      (!field.options || field.options.includes(value));
    if (!valid) {
      if (validate) throw new Error(`请输入有效的${field.label}`);
      continue;
    }
    entries.push([field.name, value]);
  }
  const response = {
    version: 1,
    flowId: card.flowId,
    nodeId: card.nodeId,
    waitId: card.waitId,
    action,
    input: Object.fromEntries(entries),
    ...(note ? { note } : {}),
  };
  const bytes = new TextEncoder().encode(JSON.stringify(response));
  // Reject before allocating a large binary string. 12KiB encodes to 16KiB.
  if (bytes.length > (MAX_ENCODED_LENGTH * 3) / 4) throw new Error('确认内容过长，请缩短字段或备注后重试');
  const encoded = btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join(''))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
  if (encoded.length > MAX_ENCODED_LENGTH) throw new Error('确认内容过长，请缩短后重试');
  return `/workflow respond ${encoded}`;
}

type InputBridge = {
  getInputRef?: () => { getValue?: () => unknown; insert?: (text: string) => void; focus?: () => void } | null;
};
type ClipboardWriter = { writeText?: (text: string) => Promise<void> };
export type HumanCommandPreparation = 'filled' | 'copied' | 'manual';

/** Deliberately does not submit: the SDK cannot attest which session owns its input. */
export async function prepareWorkflowHumanCommand(
  command: string,
  bridge: InputBridge = typeof window === 'undefined'
    ? {}
    : (window as unknown as { aixBridge?: InputBridge }).aixBridge ?? {},
  clipboard: ClipboardWriter = typeof navigator === 'undefined' ? {} : navigator.clipboard ?? {},
): Promise<HumanCommandPreparation> {
  try {
    const input = bridge.getInputRef?.();
    // Even whitespace is a draft. Unknown input state must never be overwritten.
    if (typeof input?.getValue === 'function' && input.getValue() === '' && typeof input.insert === 'function') {
      input.insert(command);
      try {
        input.focus?.();
      } catch {
        /* Focus failure does not undo successful insertion. */
      }
      return 'filled';
    }
  } catch {
    /* Fall back to copying without touching the input. */
  }
  try {
    if (typeof clipboard.writeText === 'function') {
      await clipboard.writeText(command);
      return 'copied';
    }
  } catch {
    /* Show the command for manual copying instead of claiming success. */
  }
  return 'manual';
}
