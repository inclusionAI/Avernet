// @vitest-environment node
import { createHash } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { packOperationDdl } from '@avernet/clawweb-shared/server/schema-pack-operations';
import { PackOperationRepository } from '../../repositories/pack-operation-repository.js';
import { completePackOperation, type OperationPayload } from '../pack-operation-service.js';
import { recordWorkflowPublication } from '../workflow-publication-evidence.js';
import { WorkflowLaunchService } from '../workflow-launch.js';
import { resolveWorkflowLaunchCommit } from '../workflow-launch-commit.js';

const commit = 'b'.repeat(40);
const candidate = 'a'.repeat(40);
const content = 'id: invoice\ntitle: Private draft\nnodes: [{id: step, executor: {type: agent}}]\n';
const specJson = JSON.stringify({ id: 'invoice', title: 'Private draft', nodes: [{ id: 'step', executor: { type: 'agent' } }], content });
const release = { workflowId: 'invoice', releaseId: '9223372036854775806', packId: 'finance',
  version: 17, deployNumber: 5, tagName: 'deploy/invoice/#5', specJson };
const next = { ...release, releaseId: '9223372036854775807', version: 18, deployNumber: 6, tagName: 'deploy/invoice/#6' };
const operation = { requestId: 'publish-0001', actorId: 'editor', kind: 'deploy' as const,
  workflowId: release.workflowId, inputHash: 'd'.repeat(64) };
let template: Buffer;
let db: SqliteDatabase;
let raw: Database.Database;

beforeAll(async () => {
  const sqlite = new Database(':memory:');
  const seed = new SqliteDatabase(sqlite);
  try {
    await runMigrations(seed, 'sqlite');
    await seed.exec(`INSERT INTO workflow_specs (workflow_id, pack_id, version, spec_json)
      VALUES ('invoice', 'finance', 16, ?)`, [specJson]);
    await seed.exec(`INSERT INTO workflow_deploy_history (id, workflow_id, pack_id, deploy_number, version,
      action, tag_name, spec_json, is_active) VALUES (9223372036854775805, 'invoice', 'finance', 4, 16,
      'deploy', 'deploy/invoice/#4', ?, 1)`, [specJson]);
    template = sqlite.serialize();
  } finally { await seed.close(); }
});

beforeEach(() => { raw = new Database(template); db = new SqliteDatabase(raw); });
afterEach(async () => { vi.restoreAllMocks(); await db.close(); });

async function insertHistory(target = release) {
  await db.exec(`INSERT INTO workflow_deploy_history (id, workflow_id, pack_id, deploy_number, version,
    action, tag_name, spec_json, note, bot_id, owner_id) VALUES (?, ?, ?, ?, ?, 'deploy', ?, ?, ?, 'editor', 'editor')`,
  [target.releaseId, target.workflowId, target.packId, target.deployNumber, target.version, target.tagName,
    target.specJson, JSON.stringify({ ...target, commit, status: 'succeeded' })]);
}

async function publish(target = release, sha = commit) {
  await db.transaction(async tx => {
    await insertHistory(target);
    await recordWorkflowPublication(tx, { ...target, commit: sha });
  });
}

const resolve = (target = release) => resolveWorkflowLaunchCommit(db, target);

describe('immutable publication records', () => {
  it('rechecks a stable lock through the launch host and denies admission if evidence disappears', async () => {
    await publish();
    await db.exec(`INSERT INTO bot_workflow_permissions (id, bot_id, bot_owner_id, workflow_id, env, can_execute,
      binding_enabled, version_mode, primary_release_id, binding_revision) VALUES (7, 'bot', 'owner', 'invoice', 'pre', 1,
      1, 'lock', ?, 1)`, [release.releaseId]);
    const host = { tenantId: 'tenant', botId: 'bot', ownerId: 'owner', env: 'pre', authorizeReceipt: async () => true,
      authorizeNew: async () => ({ permissionId: '7', generation: 'process' }), resolveCommit: resolveWorkflowLaunchCommit };
    const request = { workflowId: 'invoice', launchKey: 'stable', requestHash: 'a'.repeat(64) };
    const service = new WorkflowLaunchService(db);
    const prepared = await service.prepare(host, request);
    if (prepared.kind !== 'candidate') throw new Error('Expected an unadmitted candidate');
    expect(prepared.release).toEqual({ ...release, commit });
    raw.exec("DELETE FROM workflow_repair_release_records WHERE record_kind = 'pack_publication'");
    await expect(service.admit(host, { ...request, candidateHash: prepared.candidateHash,
      packDigest: `sha256:${'1'.repeat(64)}`, workflowDigest: `sha256:${'2'.repeat(64)}` }))
      .rejects.toMatchObject({ status: 503, code: 'RELEASE_COMMIT_UNAVAILABLE' });
    expect(await db.query('SELECT * FROM workflow_launch_admissions')).toEqual([]);
  });

  it('resolves either side of a rolling pair with identical spec bytes and adjacent BIGINT ids, with SELECTs only', async () => {
    await publish(); await publish(next, candidate);
    raw.exec('DELETE FROM workflow_specs; PRAGMA query_only = ON');
    const query = vi.spyOn(db, 'query');
    const transaction = vi.spyOn(db, 'transaction');
    const exec = vi.spyOn(db, 'exec');
    expect(await resolve()).toBe(commit);
    expect(await resolve(next)).toBe(candidate);
    expect(transaction).not.toHaveBeenCalled();
    expect(exec).not.toHaveBeenCalled();
    for (const [sql] of query.mock.calls) {
      expect(sql).toMatch(/^SELECT /i);
      expect(sql).not.toMatch(/is_active|FOR UPDATE|workflow_specs|workflow_launch_admissions/i);
    }
    const records = raw.prepare('SELECT record_kind, body_json FROM workflow_repair_release_records ORDER BY revision').all();
    expect(records).toHaveLength(2);
    const row = records[0] as { record_kind: string; body_json: string };
    expect(row.record_kind).toBe('pack_publication');
    expect(JSON.parse(row.body_json)).toEqual({ schemaVersion: 'clawweb-pack-publication/v1', status: 'succeeded',
      workflowId: 'invoice', releaseId: release.releaseId, packId: 'finance', deployNumber: 5, version: 17,
      tagName: release.tagName, commit, specHash: createHash('sha256').update(specJson).digest('hex') });
  });

  it('does not infer publication from notes, authored JSON, activation, a claimed candidate or a missing journal', async () => {
    const target = { ...release, specJson: JSON.stringify({ ...JSON.parse(specJson), publishedCommit: commit, commit }) };
    await insertHistory(target);
    raw.exec(`UPDATE workflow_deploy_history SET is_active = 1;
      INSERT INTO workflow_repair_publication_claims (deployment_id, ticket_hash, recipe_json, expires_at_ms, reported_status, receipt_json)
      VALUES ('ticket','hash','{}',1,'succeeded','{"candidateCommit":"${commit}"}');`);
    expect(await resolve(target)).toBeNull();
    expect(raw.prepare("SELECT name FROM sqlite_master WHERE name = 'clawweb_pack_operations'").all()).toEqual([]);
  });

  it('requires the exact release tuple, including lossless ID, casing and raw history bytes', async () => {
    await publish();
    for (const patch of [{ releaseId: next.releaseId }, { releaseId: '0' }, { releaseId: '9223372036854775808' },
      { releaseId: `0${release.releaseId}` }, { workflowId: 'Invoice' }, { packId: 'Finance' }, { version: 18 },
      { deployNumber: 6 }, { tagName: 'deploy/invoice/#05' }, { specJson: `${specJson}\n` }]) {
      expect(await resolve({ ...release, ...patch })).toBeNull();
    }
    // A matching caller and DB after a history rewrite still disagree with the publication.
    await db.exec('UPDATE workflow_deploy_history SET spec_json = ? WHERE deploy_number = 5', [`${specJson}\n`]);
    expect(await resolve({ ...release, specJson: `${specJson}\n` })).toBeNull();
  });

  it.each(["action = 'rollback'", "action = 'Deploy'", 'from_deploy_number = 4', "pack_id = 'elsewhere'",
    "workflow_id = 'other'", 'version = 18', "tag_name = 'deploy/other/#5'", "spec_json = '{}'", 'id = 200'])
  ('rejects changed history: %s', async set => {
    await publish();
    raw.exec(`UPDATE workflow_deploy_history SET ${set} WHERE deploy_number = 5`);
    expect(await resolve()).toBeNull();
  });

  it.each(["body_json = '{'", "workflow_id = 'Invoice'", "record_kind = 'deployment'", 'revision = 18',
    "request_digest = 'wrong'", "task_id = 'other'", 'state_version = 1',
    `body_json = replace(body_json, 'succeeded', 'uncertain')`, `body_json = replace(body_json, '${commit}', '${candidate}')`])
  ('rejects corrupt or inconsistent records: %s', async set => {
    await publish();
    raw.exec(`UPDATE workflow_repair_release_records SET ${set}`);
    expect(await resolve()).toBeNull();
  });

  it.each(['a'.repeat(39), 'b'.repeat(64), 'B'.repeat(40), '0'.repeat(40), 'refs/tags/deploy/invoice/#5'])
  ('does not convert unsupported object names to launch commits: %s', async value => {
    await publish(release, value);
    expect(await resolve()).toBeNull();
  });

  it('rejects ambiguity in either history or publication records even for matching commits', async () => {
    await publish();
    await insertHistory({ ...release, releaseId: next.releaseId, packId: 'other' });
    expect(await resolve()).toBeNull();
    raw.exec(`DELETE FROM workflow_deploy_history WHERE pack_id = 'other';
      INSERT INTO workflow_repair_release_records (record_id, workflow_id, task_id, revision, record_kind, state_version,
        request_key, request_digest, body_json, created_at_ms, updated_at_ms)
      SELECT 'duplicate', workflow_id, task_id, revision, record_kind, state_version, 'other', request_digest,
        body_json, created_at_ms, updated_at_ms FROM workflow_repair_release_records;`);
    expect(await resolve()).toBeNull();
  });

  it('does not reinterpret an unknown read failure as no conflicting evidence', async () => {
    await publish();
    raw.exec('CREATE TABLE clawweb_pack_operations (request_id TEXT)');
    await expect(resolve()).rejects.toThrow(/no such column/);
  });

  it('preserves deployments without the v142 store but does not invent or backfill their launch proof', async () => {
    raw.exec('DROP TABLE workflow_repair_release_records');
    await publish();
    expect(await resolve()).toBeNull();
    expect(raw.prepare('SELECT COUNT(*) AS n FROM workflow_deploy_history WHERE deploy_number = 5').get()).toEqual({ n: 1 });
  });
});

// Exercise the actual repository transition and completion callback. The legacy
// Git writer made a separate release commit; a prepared candidate was not it.
async function journalPublication() {
  for (const ddl of packOperationDdl) raw.exec(ddl);
  const repo = new PackOperationRepository(db);
  const payload: OperationPayload = {
    git: { workflowId: 'invoice', packId: 'finance', packPath: '', workflowFile: 'workflows/invoice.yaml',
      manifestContent: 'id: finance\nworkflows: [invoice]\n', content, branch: 'wf/invoice', tagName: release.tagName,
      candidateCommit: candidate, commit, releaseCommit: commit, previousCommit: '', deployNumber: 5, version: 17,
      tagObject: 'c'.repeat(40), bundleBase64: 'Zml4dHVyZQ==' },
    packId: 'finance', specJson, version: 17, remoteHash: 'e'.repeat(64), title: 'Private draft',
    preserveDraft: true, note: 'published',
  };
  await repo.begin(operation);
  await repo.prepare(operation.requestId, JSON.stringify(payload), 1);
  const pushing = await repo.markPushing(operation.requestId, 1);
  await completePackOperation(db, pushing.operation);
}

describe('legacy Pack publication evidence', () => {
  beforeEach(journalPublication);

  it('uses the completed release commit, not its candidate, baseline or a newer saved draft', async () => {
    raw.exec(`UPDATE workflow_specs SET spec_json = '{}', version = 23;
      UPDATE workflow_deploy_history SET is_active = 0; PRAGMA query_only = ON;`);
    expect(await resolve()).toBe(commit);
    expect(await resolve({ ...release, releaseId: next.releaseId })).toBeNull();
  });

  it('does not confuse another deployment, save, or workflow with this release', async () => {
    await publish(next, candidate);
    expect(await resolve(next)).toBe(candidate);
    expect(await resolve()).toBe(commit);
    raw.exec("UPDATE clawweb_pack_operations SET kind = 'save'");
    expect(await resolve()).toBeNull();
    raw.exec("UPDATE clawweb_pack_operations SET kind = 'deploy', workflow_id = 'other'");
    expect(await resolve()).toBeNull();
  });

  it('does not transfer legacy evidence to a recreated workflow or resolve an oversized payload', async () => {
    raw.exec('UPDATE workflow_specs SET id = 2');
    expect(await resolve()).toBeNull();
    raw.exec(`UPDATE workflow_specs SET id = 1;
      UPDATE clawweb_pack_operations SET payload_json = json_set(payload_json, '$.git.bundleBase64', hex(zeroblob(4194304)))`);
    expect(await resolve()).toBeNull();
  });

  it.each(["phase = 'prepared'", "phase = 'unknown'", "phase = 'failed'", 'lock_workflow_id = 1', "error_json = '{}'",
    "actor_id = 'other'", "result_json = '{'", 'result_json = NULL', 'payload_json = NULL', "payload_json = '{'",
    `result_json = replace(result_json, '"ok":true', '"ok":false,"ok":true')`,
    `result_json = replace(result_json, '"deployed":true', '"deployed":false')`,
    `result_json = replace(result_json, '${operation.requestId}', 'another-request')`,
    `result_json = replace(result_json, 'finance', 'Finance')`,
    `result_json = replace(result_json, 'invoice', 'other')`,
    `result_json = replace(result_json, '${commit}', '${candidate}')`,
    `payload_json = json_set(payload_json, '$.git.releaseCommit', '${candidate}')`,
    `payload_json = json_set(payload_json, '$.git.candidateCommit', '${commit}')`,
    `payload_json = json_set(payload_json, '$.git.workflowId', 'other')`,
    `payload_json = json_set(payload_json, '$.git.packId', 'other')`,
    `payload_json = json_set(payload_json, '$.git.version', 18)`,
    `payload_json = json_set(payload_json, '$.git.tagName', 'deploy/invoice/#6')`,
    `payload_json = json_set(payload_json, '$.git.deployNumber', 6)`,
    `payload_json = json_set(payload_json, '$.specJson', '{}')`,
    `baseline_json = json_set(baseline_json, '$.workflow.id', 2)`])
  ('rejects incomplete, malformed or mis-scoped proof: %s', async set => {
    raw.exec(`UPDATE clawweb_pack_operations SET ${set}`);
    expect(await resolve()).toBeNull();
  });

  it('rejects duplicated receipts and cross-store conflicts without choosing by recency', async () => {
    raw.exec(`INSERT INTO clawweb_pack_operations (request_id, workflow_id, actor_id, kind, input_hash, phase,
      baseline_json, payload_json, result_json, created_at_ms, updated_at_ms)
      SELECT 'second-request', workflow_id, actor_id, kind, input_hash, phase, baseline_json, payload_json,
        json_set(result_json, '$.requestId', 'second-request'), created_at_ms, updated_at_ms + 1 FROM clawweb_pack_operations`);
    expect(await resolve()).toBeNull();
    raw.exec("DELETE FROM clawweb_pack_operations WHERE request_id = 'second-request'");
    await db.transaction(tx => recordWorkflowPublication(tx, { ...release, commit: candidate }));
    expect(await resolve()).toBeNull();
  });
});
