import type { WorkflowApprovalSection, WorkflowApprovalSectionAction, WorkflowApprovalSectionField } from './types';
import { boolean, enumeration, identifier, invalid, list, record, text, uniqueIds } from './validation';

function sectionAction(value: unknown, path: string): WorkflowApprovalSectionAction {
  const raw = record(value, path);
  return {
    key: identifier(raw.key, `${path}.key`),
    label: text(raw.label, `${path}.label`),
    ...(raw.type === undefined
      ? {}
      : {
          type: enumeration(raw.type, ['primary', 'default', 'danger'] as const, `${path}.type`),
        }),
    ...(raw.autoFill === undefined ? {} : { autoFill: text(raw.autoFill, `${path}.autoFill`) }),
  };
}

function sectionField(value: unknown, path: string): WorkflowApprovalSectionField {
  const raw = record(value, path);
  const result: WorkflowApprovalSectionField = {
    id: identifier(raw.id, `${path}.id`),
    label: text(raw.label, `${path}.label`),
  };
  for (const key of ['expected', 'expectedLabel', 'actual', 'actualLabel', 'placeholder'] as const) {
    if (raw[key] !== undefined) result[key] = text(raw[key], `${path}.${key}`);
  }
  if (raw.customizable !== undefined) result.customizable = boolean(raw.customizable, `${path}.customizable`);
  if (raw.actions !== undefined) {
    result.actions = uniqueIds(
      list(raw.actions, `${path}.actions`, sectionAction),
      (action) => action.key,
      `${path}.actions`,
    );
  }
  return result;
}

export function section(value: unknown, path: string): WorkflowApprovalSection {
  const raw = record(value, path);
  // The producer/page uses fields; public route conformance also covers legacy items.
  if (raw.fields === undefined && raw.items === undefined) return invalid(`${path}.fields`);
  const fields =
    raw.fields === undefined
      ? undefined
      : uniqueIds(list(raw.fields, `${path}.fields`, sectionField), (item) => item.id, `${path}.fields`);
  const items =
    raw.items === undefined
      ? undefined
      : uniqueIds(list(raw.items, `${path}.items`, sectionField), (item) => item.id, `${path}.items`);
  const result: WorkflowApprovalSection = {
    id: identifier(raw.id, `${path}.id`),
    title: text(raw.title, `${path}.title`),
    fields: fields ?? items ?? invalid(`${path}.fields`),
    ...(items === undefined ? {} : { items }),
  };
  for (const key of ['description', 'icon'] as const) {
    if (raw[key] !== undefined) result[key] = text(raw[key], `${path}.${key}`);
  }
  if (raw.style !== undefined) {
    result.style = enumeration(
      raw.style,
      ['default', 'warning', 'info', 'danger', 'success'] as const,
      `${path}.style`,
    );
  }
  return result;
}
