import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { parse as parseYaml } from 'yaml';
import { validateSpec } from '../validators/workflow-validator.js';
import { normalizeWorkflowSpec, validateWorkflowSemantics, type WorkflowSpec } from '../workflow.js';
import { editorDraftToken } from './editor-draft-token.js';
import { assertNoUnresolvedLegacyPackOperation } from './legacy-pack-operation-guard.js';

export class WorkflowDefinitionRestoreError extends Error {
  constructor(readonly status: 403 | 404 | 409, readonly code: string) { super(code); }
}

type Draft = Parameters<typeof editorDraftToken>[0];
type Selection = { workflow_id: string; deploy_number: number; spec_json: string; is_active: number };

function savedDefinition(raw: string, workflowId: string): WorkflowSpec {
  try {
    const parsed = JSON.parse(raw);
    const spec = parsed && typeof parsed.content === 'string' && !Array.isArray(parsed.nodes)
      ? normalizeWorkflowSpec(parseYaml(parsed.content)) : parsed;
    const result = validateSpec(spec);
    if (spec?.id === workflowId && result.valid && result.normalizedSpec?.id === workflowId) {
      validateWorkflowSemantics(result.normalizedSpec);
      return spec;
    }
  } catch { /* An invalid legacy snapshot cannot be restored as an Editor definition. */ }
  throw new WorkflowDefinitionRestoreError(409, 'SNAPSHOT_NOT_RESTORABLE');
}

type Input = { workflowId: string; deployNumber: number; actorId: string };

async function inspect(db: IDatabase, permissions: BotWorkflowPermissionRepository, input: Input, lock = '') {
  const { workflowId, deployNumber, actorId } = input;
  const drafts = await db.query<Draft>(`SELECT id, workflow_id, pack_id, spec_json, version, title, owner_id, gmt_create, gmt_modified
    FROM workflow_specs WHERE workflow_id = ?${lock}`, [workflowId]);
  if (!await permissions.withDatabase(db).hasExactEditPermission(workflowId, actorId)) {
    throw new WorkflowDefinitionRestoreError(403, 'FORBIDDEN');
  }
  if (drafts.length !== 1 || drafts[0].workflow_id !== workflowId) {
    throw new WorkflowDefinitionRestoreError(404, 'WORKFLOW_NOT_FOUND');
  }
  const [selected, ...duplicates] = await db.query<Selection>(`SELECT workflow_id, deploy_number, spec_json, is_active
    FROM workflow_deploy_history WHERE workflow_id = ? AND deploy_number = ?${lock}`, [workflowId, deployNumber]);
  if (!selected || selected.workflow_id !== workflowId || Number(selected.deploy_number) !== deployNumber) {
    throw new WorkflowDefinitionRestoreError(404, 'SNAPSHOT_NOT_FOUND');
  }
  if (duplicates.length) throw new WorkflowDefinitionRestoreError(409, 'SNAPSHOT_AMBIGUOUS');
  if (Number(selected.is_active) === 1) throw new WorkflowDefinitionRestoreError(409, 'SNAPSHOT_ALREADY_ACTIVE');
  const active = await db.query<{ workflow_id: string }>(`SELECT workflow_id FROM workflow_deploy_history
    WHERE workflow_id = ? AND is_active = 1${lock}`, [workflowId]);
  if (active.length !== 1 || active[0].workflow_id !== workflowId) {
    // An unversioned launch may otherwise resolve the database draft itself.
    throw new WorkflowDefinitionRestoreError(409, 'ACTIVE_DEPLOYMENT_REQUIRED');
  }
  return { draft: drafts[0], spec: savedDefinition(selected.spec_json, workflowId) };
}

export async function readWorkflowDefinitionRestoreToken(db: IDatabase, permissions: BotWorkflowPermissionRepository, input: Input) {
  const { draft } = await inspect(db, permissions, input);
  return { workflowId: input.workflowId, restoredFromDeployNumber: input.deployNumber, draftToken: editorDraftToken(draft) };
}

export async function restoreWorkflowDefinition(db: IDatabase, permissions: BotWorkflowPermissionRepository, input: Input & {
  expectedDraftToken: string;
}) {
  const { workflowId, deployNumber, actorId, expectedDraftToken } = input;
  return db.transaction(async (tx) => {
    const lock = tx.dbType === 'mysql' || tx.dbType === 'zdas' ? ' FOR UPDATE' : '';
    const { draft, spec } = await inspect(tx, permissions, input, lock);
    if (editorDraftToken(draft) !== expectedDraftToken) throw new WorkflowDefinitionRestoreError(409, 'DRAFT_CONFLICT');
    await assertNoUnresolvedLegacyPackOperation(tx, workflowId);
    // An inactive row in deploy history is still selectable by explicit
    // runtime version. Restore only the editor draft; do not mint a release.
    const specJson = JSON.stringify(spec);
    if (specJson !== draft.spec_json) {
      const result = await tx.exec(`UPDATE workflow_specs SET spec_json = ?, title = ?, owner_id = ?, gmt_modified = ?
        WHERE id = ? AND workflow_id = ?`, [specJson, spec.title || workflowId, actorId, tx.dialect.now(), draft.id, workflowId]);
      if (result.affectedRows !== 1) throw new Error('Workflow definition restore failed');
    }
    return { workflowId, restoredFromDeployNumber: deployNumber, restored: true as const };
  });
}
