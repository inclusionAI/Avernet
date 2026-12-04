/**
 * Saving a definition, and reading the gateway's refusal.
 *
 * Extracted from the library because the interesting part is not the two calls
 * but the mapping from a failure to something the user can act on: several
 * distinct refusals share a status code, and one of them ("a live definition
 * named 'x' already exists") arrived as prose long before it arrived as a code.
 */
import { summarizeIssues, validateManifest } from '@/domain/agentswarm/manifest';
import { synthesizeManifest } from '@/domain/agentswarm/synthManifest';
import { normalizeModel } from './ModelSelector';
import type { DefinitionForm } from './definitionForm';
import { createDefinition, updateDefinition } from '@/services/agentswarm/service';
import type { DefinitionDTO } from '@/services/agentswarm/types';

/** The library creates bot agents only; `llm` is API- and test-only. */
export const LIBRARY_AGENT_KIND = 'bot' as const;

/**
 * The YAML to submit.
 *
 * Always a real document: a definition without one has to synthesize it on
 * every read just to show what its persona is. When the user has not touched
 * the editor, the current 指令 still decides the persona, so the document is
 * regenerated from it — the same text the platform would have produced.
 */
export function submittedManifest(current: DefinitionForm): string {
  const text = current.manifestDocument.trim();
  const pristine = text === current.manifestPristine.trim();
  if (!pristine) return text;
  return synthesizeManifest(current.instructions);
}

/** What to put in front of the user when a save is refused. */
export function describeSaveFailure(reason: unknown, name: string): string {
  const message = reason instanceof Error ? reason.message : '保存失败';
  // Match on the reason, not only a code: the gateway names a taken name in
  // prose, and older deployments send only that.
  if (/definition_name_conflict|already exists|已被占用|已被使用/i.test(message)) {
    return `名称「${name}」已被占用，请换一个名称。`;
  }
  if (/definition_version_conflict|superseded/i.test(message)) {
    return '该定义已被修改，请刷新后再试。';
  }
  if (/409|conflict|冲突/i.test(message)) {
    // A 409 with no reason we recognise: the version moved on is the likelier
    // cause, and re-reading a definition is harmless.
    return '该定义已被修改，请刷新后再试。';
  }
  if (/manifest|identity/i.test(message)) {
    // The gateway's own validator is authoritative and names the offending path.
    return `能力配置 YAML 被拒绝：${message}`;
  }
  return message;
}

export interface SaveOutcome {
  ok: boolean;
  /** Set when the form should stay open with this message. */
  error?: string;
}

/**
 * Writes the definition behind `form`.
 *
 * The YAML is checked here before the request: the gateway validates the same
 * document and answers 422, but that reply lands after the user has lost their
 * place in a long edit.
 */
export async function saveDefinition(
  tenant: string,
  form: DefinitionForm,
  editing: DefinitionDTO | 'new',
): Promise<SaveOutcome> {
  if (!form.name.trim()) return { ok: false, error: '请填写定义名称' };

  const manifestText = submittedManifest(form);
  if (manifestText) {
    const validation = validateManifest(manifestText);
    if (!validation.ok) {
      return { ok: false, error: `能力配置 YAML 有误：${summarizeIssues(validation.issues)}` };
    }
  }

  const body = {
    name: form.name.trim(),
    role: form.role,
    instructions: form.instructions,
    kind: LIBRARY_AGENT_KIND,
    model: normalizeModel(form.model),
    manifest_document: manifestText,
  };
  try {
    if (editing === 'new') {
      await createDefinition(tenant, body);
    } else {
      await updateDefinition(tenant, {
        ...body,
        definition_id: editing.definition_id,
        definition_row_id: editing.definition_row_id,
      });
    }
    return { ok: true };
  } catch (reason) {
    return { ok: false, error: describeSaveFailure(reason, form.name.trim()) };
  }
}
