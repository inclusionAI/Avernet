import type { ApprovalDetailPayload, ApprovalSection, ApprovalSectionField, ApprovalSelection } from './types';
import {
  ApprovalValidationError, approvalArray, approvalBoolean, approvalEnum, approvalExactKeys,
  approvalRecord, approvalString, approvalUnique, invalidApproval,
} from './validation';

function optionalTexts(record: Record<string, unknown>, keys: readonly string[], path: string): Record<string, string> {
  return Object.fromEntries(keys.filter(key => record[key] !== undefined).map(key => [key, approvalString(record[key], `${path}.${key}`)]));
}

/** Exact interactive-card shape shared with ApprovalSlidePanel; no invented required/value fields. */
export function parseApprovalSections(value: unknown): ApprovalSection[] {
  const sections = approvalArray(value, 'sections', (raw, path): ApprovalSection => {
    const section = approvalRecord(raw, path);
    approvalExactKeys(section, ['id', 'title', 'description', 'style', 'icon', 'fields'], path);
    const fields = approvalArray(section.fields, `${path}.fields`, (item, fieldPath): ApprovalSectionField => {
      const field = approvalRecord(item, fieldPath);
      approvalExactKeys(field, ['id', 'label', 'expected', 'expectedLabel', 'actual', 'actualLabel', 'actions', 'customizable', 'placeholder'], fieldPath);
      const result: ApprovalSectionField = {
        id: approvalString(field.id, `${fieldPath}.id`, true),
        label: approvalString(field.label, `${fieldPath}.label`),
        ...optionalTexts(field, ['expected', 'expectedLabel', 'actual', 'actualLabel', 'placeholder'], fieldPath),
      };
      if (field.customizable !== undefined) result.customizable = approvalBoolean(field.customizable, `${fieldPath}.customizable`);
      if (field.actions !== undefined) {
        result.actions = approvalArray(field.actions, `${fieldPath}.actions`, (entry, actionPath) => {
          const action = approvalRecord(entry, actionPath);
          approvalExactKeys(action, ['key', 'label', 'type', 'autoFill'], actionPath);
          return {
            key: approvalString(action.key, `${actionPath}.key`, true),
            label: approvalString(action.label, `${actionPath}.label`),
            ...(action.type === undefined ? {} : { type: approvalEnum(action.type, ['primary', 'default', 'danger'], `${actionPath}.type`) }),
            ...optionalTexts(action, ['autoFill'], actionPath),
          };
        });
        approvalUnique(result.actions.map(action => action.key), `${fieldPath}.actions`);
      }
      return result;
    });
    approvalUnique(fields.map(field => field.id), `${path}.fields`);
    return {
      id: approvalString(section.id, `${path}.id`, true), title: approvalString(section.title, `${path}.title`), fields,
      ...optionalTexts(section, ['description', 'icon'], path),
      ...(section.style === undefined ? {} : { style: approvalEnum(section.style, ['default', 'warning', 'info', 'danger', 'success'], `${path}.style`) }),
    };
  });
  approvalUnique(sections.map(section => section.id), 'sections');
  return sections;
}

function checkSelection(sections: ApprovalSection[], selection: ApprovalSelection): void {
  const record = approvalRecord(selection, 'selection');
  approvalExactKeys(record, sections.map(section => section.id), 'selection');
  for (const section of sections) {
    if (!Object.prototype.hasOwnProperty.call(record, section.id)) {
      if (section.fields.some(field => field.actions?.length || field.customizable)) invalidApproval('selection', `「${section.title}」请选择处理意见`);
      continue;
    }
    const fields = approvalRecord(record[section.id], `selection.${section.id}`);
    approvalExactKeys(fields, section.fields.map(field => field.id), `selection.${section.id}`);
    for (const field of section.fields) {
      const path = `selection.${section.id}.${field.id}`;
      const interactive = Boolean(field.actions?.length || field.customizable);
      if (!Object.prototype.hasOwnProperty.call(fields, field.id)) {
        if (interactive) invalidApproval(path, `「${section.title}」中「${field.label}」请选择处理意见`);
        continue;
      }
      const item = approvalRecord(fields[field.id], path);
      approvalExactKeys(item, ['action', 'value'], path);
      const action = approvalString(item.action, `${path}.action`, true);
      if (!interactive || !(field.actions?.some(candidate => candidate.key === action) || (action === 'customize' && field.customizable))) {
        invalidApproval(path, `「${field.label}」无效处理意见`);
      }
      if (item.value !== undefined) approvalString(item.value, `${path}.value`);
      if (action === 'customize' && (typeof item.value !== 'string' || !item.value.trim())) {
        invalidApproval(path, `「${section.title}」中「${field.label}」请填写自定义内容`);
      }
    }
  }
}

/** UI validation uses a message; payload construction still rejects invalid/stale selections. */
export function validateApprovalSections(sections: ApprovalSection[], selection: ApprovalSelection): string | null {
  try {
    checkSelection(parseApprovalSections(sections), selection);
    return null;
  } catch (error) {
    if (error instanceof ApprovalValidationError) return error.message;
    throw error;
  }
}

export function buildApprovalDetailPayload(sections: ApprovalSection[], selection: ApprovalSelection): ApprovalDetailPayload {
  const validated = parseApprovalSections(sections);
  checkSelection(validated, selection);
  // fromEntries preserves even special keys as own data properties, without prototype mutation.
  return Object.fromEntries(validated.flatMap(section => {
    if (!Object.prototype.hasOwnProperty.call(selection, section.id)) return [];
    const fields = section.fields.flatMap(field => {
      if (!Object.prototype.hasOwnProperty.call(selection[section.id], field.id)) return [];
      const selected = selection[section.id][field.id];
      const action = field.actions?.find(candidate => candidate.key === selected.action);
      const value = selected.value ?? action?.autoFill ?? (
        selected.action === 'accept' ? field.expected : selected.action === 'keep' ? field.actual : null
      );
      return [[field.id, {
        action: selected.action, actionLabel: action?.label ?? selected.action,
        value: value ?? null, expected: field.expected ?? null, actual: field.actual ?? null,
      }]];
    });
    return fields.length ? [[section.id, Object.fromEntries(fields)]] : [];
  }));
}
