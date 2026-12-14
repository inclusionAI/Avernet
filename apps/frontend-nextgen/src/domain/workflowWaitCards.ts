/** Versioned, transport-independent payload carried by workflowWait.WaitCard. */
export interface WaitCardBase {
  version: 1;
  flowId: string;
  nodeId: string;
  title: string;
}

export interface ApprovalWaitCard extends WaitCardBase {
  kind: 'approval';
  approvalCardId: number;
}

export type HumanFieldValue = string | number | boolean;
export interface HumanWaitField {
  name: string;
  label: string;
  type: 'string' | 'number' | 'boolean';
  required?: boolean;
  placeholder?: string;
  description?: string;
  options?: HumanFieldValue[];
}

export interface HumanWaitAction {
  action: 'confirm' | 'reject';
  label: string;
  inputKeys?: string[];
  validateInputs?: boolean;
}

export interface HumanWaitCard extends WaitCardBase {
  kind: 'human';
  markdown: string;
  sessionKey: string;
  waitId: string;
  fields: HumanWaitField[];
  actions: HumanWaitAction[];
  copy?: { notePlaceholder?: string };
  attempt?: number;
  startedAt?: string;
}

export type WorkflowWaitCardData = ApprovalWaitCard | HumanWaitCard;

const MAX_PAYLOAD_LENGTH = 32000;
const unsafeNames = new Set(['__proto__', 'constructor', 'prototype']);

function invalid(): never {
  throw new Error('工作流卡片数据无效，请使用卡片下方的原始命令');
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid();
  return value as Record<string, unknown>;
}

function text(value: unknown, max: number, allowEmpty = false): string {
  if (typeof value !== 'string' || value.length > max || (!allowEmpty && !value.trim())) return invalid();
  return value;
}

function optionalBoolean(data: Record<string, unknown>, key: string): boolean | undefined {
  if (data[key] === undefined) return undefined;
  if (typeof data[key] !== 'boolean') return invalid();
  return data[key] as boolean;
}

function optionalText(data: Record<string, unknown>, key: string, max: number): string | undefined {
  return data[key] === undefined ? undefined : text(data[key], max, true);
}

function parseField(value: unknown): HumanWaitField {
  const data = object(value);
  const name = text(data.name, 128);
  if (unsafeNames.has(name)) return invalid();
  if (data.type !== 'string' && data.type !== 'number' && data.type !== 'boolean') return invalid();
  const field: HumanWaitField = { name, label: text(data.label, 512), type: data.type };
  const required = optionalBoolean(data, 'required');
  const placeholder = optionalText(data, 'placeholder', 2048);
  const description = optionalText(data, 'description', 4096);
  if (required !== undefined) field.required = required;
  if (placeholder !== undefined) field.placeholder = placeholder;
  if (description !== undefined) field.description = description;
  if (data.options !== undefined) {
    if (!Array.isArray(data.options) || !data.options.length || data.options.length > 100) return invalid();
    field.options = data.options.map((option: unknown) => {
      if (typeof option !== field.type) return invalid();
      if (typeof option === 'string') return text(option, 2048, true);
      if (typeof option === 'number' && Number.isFinite(option)) return option;
      if (typeof option === 'boolean') return option;
      return invalid();
    });
  }
  return field;
}

function parseAction(value: unknown, names: Set<string>): HumanWaitAction {
  const data = object(value);
  if (data.action !== 'confirm' && data.action !== 'reject') return invalid();
  const action: HumanWaitAction = { action: data.action, label: text(data.label, 512) };
  const validateInputs = optionalBoolean(data, 'validateInputs');
  if (validateInputs !== undefined) action.validateInputs = validateInputs;
  if (data.inputKeys !== undefined) {
    if (!Array.isArray(data.inputKeys) || data.inputKeys.length > names.size) return invalid();
    action.inputKeys = data.inputKeys.map((key: unknown) => {
      if (typeof key !== 'string' || !names.has(key)) return invalid();
      return key;
    });
    if (new Set(action.inputKeys).size !== action.inputKeys.length) return invalid();
  }
  return action;
}

/** Accept SDK-parsed JSON or raw JSON; never interpret strings as commands/code. */
export function parseWorkflowWaitCard(value: unknown): WorkflowWaitCardData {
  let decoded: unknown = value;
  try {
    const serialized = typeof value === 'string' ? value : JSON.stringify(value);
    if (typeof serialized !== 'string' || serialized.length > MAX_PAYLOAD_LENGTH) return invalid();
    decoded = typeof value === 'string' ? JSON.parse(value) : value;
  } catch {
    return invalid();
  }
  const data = object(decoded);
  if (data.version !== 1) return invalid();
  const base: WaitCardBase = {
    version: 1,
    flowId: text(data.flowId, 512),
    nodeId: text(data.nodeId, 512),
    title: text(data.title, 1024),
  };
  if (data.kind === 'approval') {
    if (
      typeof data.approvalCardId !== 'number' ||
      !Number.isSafeInteger(data.approvalCardId) ||
      data.approvalCardId <= 0
    )
      return invalid();
    return { ...base, kind: 'approval', approvalCardId: data.approvalCardId };
  }
  if (data.kind !== 'human') return invalid();
  if (!Array.isArray(data.fields) || data.fields.length > 32) return invalid();
  const fields = data.fields.map(parseField);
  const names = new Set(fields.map((field) => field.name));
  if (names.size !== fields.length) return invalid();
  if (!Array.isArray(data.actions) || !data.actions.length || data.actions.length > 2) return invalid();
  const actions = data.actions.map((action) => parseAction(action, names));
  if (new Set(actions.map((action) => action.action)).size !== actions.length) return invalid();
  const card: HumanWaitCard = {
    ...base,
    kind: 'human',
    markdown: text(data.markdown, 16000, true),
    sessionKey: text(data.sessionKey, 1024),
    waitId: text(data.waitId, 512),
    fields,
    actions,
  };
  if (data.copy !== undefined) {
    const copy = object(data.copy);
    const notePlaceholder = optionalText(copy, 'notePlaceholder', 2048);
    card.copy = notePlaceholder === undefined ? {} : { notePlaceholder };
  }
  if (data.attempt !== undefined) {
    if (typeof data.attempt !== 'number' || !Number.isSafeInteger(data.attempt) || data.attempt < 0) return invalid();
    card.attempt = data.attempt;
  }
  if (data.startedAt !== undefined) card.startedAt = text(data.startedAt, 128);
  return card;
}
