// @vitest-environment node
import { createHash } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { WorkflowLaunchError, type LaunchInput, type LaunchReceipt, type WorkflowLaunchHost } from '../../contracts/workflow-launch.js';
import { WorkflowLaunchService } from '../workflow-launch.js';

const input = { workflowId: 'invoice', launchKey: 'private-launch-key', requestHash: '1'.repeat(64) };
const identity = { tenantId: 'tenant-a', botId: 'bot-a', ownerId: 'owner-a', env: 'prod' };
const authority = { permissionId: '9007199254740993', generation: 'process-1' };
const bindingRevision = '9007199254740995';
const releaseId = '9223372036854775807';
const commit = 'e'.repeat(40);
const specJson = '{ "id": "invoice", "title": "private snapshot", "nodes": [{"id":"n","executor":{"type":"agent"}}],'
  + ' "config": {"labels":["z","a"],"10":"ten","2":"two"} }';
// Golden bytes from ClawMind stableStringify(JSON.parse(specJson)), independent of the service serializer.
const stableSnapshot = '{"config":{"2":"two","10":"ten","labels":["z","a"]},"id":"invoice",'
  + '"nodes":[{"executor":{"type":"agent"},"id":"n"}],"title":"private snapshot"}\n';
const digests = { packDigest: `sha256:${'a'.repeat(64)}`,
  workflowDigest: `sha256:${createHash('sha256').update(stableSnapshot).digest('hex')}` };
const release = { workflowId: 'invoice', releaseId, packId: 'finance', deployNumber: 5, version: 17,
  tagName: 'deploy/invoice/#5', specJson };
const flowId = 'engine-run-17';
let template: Buffer;
let db: SqliteDatabase;
let service: WorkflowLaunchService;
let host: WorkflowLaunchHost;

// Use the real migrated constraints, with adjacent BIGINTs and a newer active
// release to distinguish a physical lock from default/latest discovery.
beforeAll(async () => {
  const sqlite = new Database(':memory:');
  const seed = new SqliteDatabase(sqlite);
  try {
    await runMigrations(seed, 'sqlite');
    await seed.exec(`INSERT INTO bot_workflow_permissions
      (id, bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode,
       primary_release_id, previous_release_id, binding_revision) VALUES
      (9007199254740992, 'bot-a', 'owner-a', 'invoice', 'pre', 1, 1, 'lock', 9223372036854775806, NULL, 1),
      (9007199254740993, 'bot-a', 'owner-a', 'invoice', 'prod', 1, 1, 'lock', 9223372036854775807, NULL, 9007199254740995)`);
    await seed.exec(`INSERT INTO workflow_deploy_history
      (id, workflow_id, action, pack_id, deploy_number, version, tag_name, spec_json, is_active) VALUES
      (9223372036854775806, 'invoice', 'deploy', 'finance', 6, 18, 'deploy/invoice/#6', ?, 1),
      (9223372036854775807, 'invoice', 'deploy', 'finance', 5, 17, 'deploy/invoice/#5', ?, 0)`, [specJson, specJson]);
    template = sqlite.serialize();
  } finally { await seed.close(); }
});

beforeEach(() => {
  db = new SqliteDatabase(new Database(template));
  service = new WorkflowLaunchService(db);
  host = { ...identity, authorizeReceipt: vi.fn(async () => true), authorizeNew: vi.fn(async () => authority),
    resolveCommit: vi.fn(async () => commit) };
});
afterEach(() => db.close());

async function prepared(request: LaunchInput = input) {
  const candidate = await service.prepare(host, request);
  if (candidate.kind !== 'candidate') throw new Error('Expected an unadmitted candidate');
  return { ...request, ...digests, candidateHash: candidate.candidateHash };
}
const admit = async (request: LaunchInput = input) => service.admit(host, await prepared(request));
const stored = () => db.query<{ descriptor_json: string; flow_id: string | null; admission_id: string }>(
  'SELECT descriptor_json, flow_id, admission_id FROM workflow_launch_admissions');
const grantUpdate = (set: string) => db.exec(`UPDATE bot_workflow_permissions SET ${set} WHERE id = 9007199254740993`);
const historyUpdate = (set: string) => db.exec(`UPDATE workflow_deploy_history SET ${set} WHERE id = 9223372036854775807`);

function mirrorState({ admissionId }: LaunchReceipt) {
  return { workflowId: 'invoice', workflowVersion: 17, runRegistration: 'pending', workflowSnapshot: JSON.parse(specJson),
    workflowAdmission: { admissionId, releaseId, bindingRevision },
    workflowPin: { workflowId: 'invoice', publishedWorkflowId: 'invoice', releaseId, source: 'deploy-history',
      publishedCommit: commit, packId: 'finance', deployNumber: 5, workflowVersion: 17, tagName: 'deploy/invoice/#5',
      ...digests, capturedAt: '2026-12-16T00:00:00Z' } };
}
async function mirror(receipt: LaunchReceipt, id = flowId) {
  await db.exec(`INSERT INTO flow_runs (flow_id, status, workflow_id, workflow_version, workflow_deploy_number,
    state_json, origin_bot_id, started_at) VALUES (?, 'pending', 'invoice', 17, 5, ?, 'different-legacy-origin', 1)`,
  [id, JSON.stringify(mirrorState(receipt))]);
}

describe('stable launch candidate and admission', () => {
  it('rechecks the exact grant, deployment bytes and serving process in the admission transaction', async () => {
    const candidate = await service.prepare(host, input);
    expect(candidate).toEqual({ kind: 'candidate', candidateHash: expect.stringMatching(/^[0-9a-f]{64}$/),
      bindingRevision, release: { ...release, commit } });
    if (candidate.kind !== 'candidate') throw new Error('Expected candidate');
    expect(await stored()).toEqual([]);
    const request = { ...input, candidateHash: candidate.candidateHash, ...digests,
      params: { private: 'sensitive-param' }, credentials: 'sensitive-credential', ownerId: 'untrusted-owner' };
    const result = await service.admit(host, request);
    expect(result).toEqual({ kind: 'admitted', created: true, admissionId: expect.stringMatching(/^[a-f0-9]{64}$/),
      releaseId, bindingRevision, flowId: null });
    const calls = vi.mocked(host.authorizeReceipt).mock.calls;
    expect(calls).toHaveLength(2);
    expect(calls[0][0]).not.toBe(calls[1][0]);
    for (const [i, [tx, workflowId]] of calls.entries()) {
      expect(tx).not.toBe(db);
      expect(workflowId).toBe(input.workflowId);
      expect(vi.mocked(host.authorizeNew).mock.calls[i][0]).toBe(tx);
      expect(vi.mocked(host.resolveCommit).mock.calls[i][0]).toBe(tx);
      expect(vi.mocked(host.resolveCommit).mock.calls[i][1]).toEqual(release);
    }
    const [row] = await stored();
    expect(JSON.parse(row.descriptor_json)).toMatchObject({ ...identity, ...authority, bindingRevision, releaseId,
      packId: 'finance', tagName: release.tagName, commit, ...digests, specHash: expect.stringMatching(/^[a-f0-9]{64}$/) });
    expect(row.descriptor_json).not.toMatch(/private-launch-key|private snapshot|specJson|sensitive-|untrusted-owner/);
  });

  it('grants one execution right, with immutable replay despite a removed grant, release and generation', async () => {
    const request = await prepared();
    const results = await Promise.all([service.admit(host, request), new WorkflowLaunchService(db).admit(host, request)]);
    expect(results.filter(r => r.created)).toHaveLength(1);
    const replay = { ...results[0], created: false };
    expect(results.find(r => !r.created)).toEqual(replay);
    const rows = await stored();
    expect(rows).toHaveLength(1);
    await db.exec('DELETE FROM bot_workflow_permissions; DELETE FROM workflow_deploy_history');
    host.authorizeNew = vi.fn(async () => null);
    host.resolveCommit = vi.fn(async () => null);
    expect(await service.prepare(host, input)).toEqual(replay);
    expect(await service.admit(host, { ...request, candidateHash: '0'.repeat(64), packDigest: digests.workflowDigest })).toEqual(replay);
    const other = { ...request, requestHash: '2'.repeat(64) };
    await expect(service.prepare(host, other)).rejects.toMatchObject({ status: 409 });
    await expect(service.admit(host, other)).rejects.toMatchObject({ status: 409 });
    expect(host.authorizeNew).not.toHaveBeenCalled();
    expect(host.resolveCommit).not.toHaveBeenCalled();
    expect(await stored()).toEqual(rows);
  });

  it('uses the winning receipt when the first read missed a concurrent admission', async () => {
    const request = await prepared();
    const winner = await service.admit(host, request);
    const expected = { ...winner, created: false };
    // Simulate only the initial stale snapshot. All subsequent reads, duplicate
    // insert errors and receipt checks use the real SQLite database.
    host.authorizeReceipt = async tx => {
      vi.spyOn(tx, 'query').mockResolvedValueOnce([]);
      return true;
    };
    expect(await service.admit(host, request)).toEqual(expected);
    await grantUpdate('binding_revision = 42');
    expect(await service.admit(host, request)).toEqual(expected);
    host.authorizeNew = async () => null;
    expect(await service.admit(host, request)).toEqual(expected);
    await expect(service.admit(host, { ...request, requestHash: '2'.repeat(64) }))
      .rejects.toMatchObject({ status: 409, code: 'LAUNCH_INTENT_CONFLICT' });
    expect(await stored()).toHaveLength(1);
  });

  it('checks receipt authority before any lookup, including conflicts and bind replays', async () => {
    const request = await prepared();
    const receipt = await service.admit(host, request);
    await mirror(receipt);
    const binding = { ...input, admissionId: receipt.admissionId, flowId };
    await service.bind(host, binding);
    await db.exec('DROP TABLE workflow_launch_admissions');
    host.authorizeReceipt = vi.fn(async () => false);
    await expect(service.prepare(host, input)).rejects.toMatchObject({ status: 403 });
    await expect(service.admit(host, { ...request, requestHash: '2'.repeat(64) })).rejects.toMatchObject({ status: 403 });
    await expect(service.bind(host, binding)).rejects.toMatchObject({ status: 403 });
    expect(host.authorizeReceipt).toHaveBeenCalledTimes(3);
  });

  it('does not reuse a key across tenant, environment, Bot, owner or workflow, or take identity from input', async () => {
    const request = await prepared();
    const first = await service.admit(host, request);
    const otherTenant = { ...host, tenantId: 'tenant-b' };
    await expect(service.admit(otherTenant, request)).rejects.toMatchObject({ status: 409 });
    expect(await service.prepare(otherTenant, input)).toMatchObject({ kind: 'candidate' });
    const forged = { ...input, ...identity, permissionId: authority.permissionId };
    for (const change of [{ env: 'pre' }, { ownerId: 'Owner-a' }, { botId: 'BOT-A' }]) {
      await expect(service.prepare({ ...host, ...change }, forged)).rejects.toMatchObject({ status: 403 });
    }
    await expect(service.prepare(host, { ...input, workflowId: 'Invoice' })).rejects.toMatchObject({ status: 403 });
    const next = await admit({ ...input, launchKey: 'different-key' });
    expect(next.admissionId).not.toBe(first.admissionId);
    expect(await stored()).toHaveLength(2);
  });

  it('rejects malformed or missing host authority and never resolves a fallback', async () => {
    for (const change of [{ tenantId: '' }, { env: '*' }, { ownerId: ' owner-a' }, { botId: 'bot-a\n' }]) {
      await expect(service.prepare({ ...host, ...change }, input)).rejects.toMatchObject({ status: 403 });
    }
    expect(host.authorizeReceipt).not.toHaveBeenCalled();
    for (const grant of [null, { ...authority, generation: '*' }, { ...authority, generation: '' },
      { ...authority, permissionId: '9007199254740992' }, { ...authority, permissionId: '09007199254740993' },
      { ...authority, permissionId: '9223372036854775808' }]) {
      await expect(service.prepare({ ...host, authorizeNew: async () => grant }, input)).rejects.toMatchObject({ status: 403 });
    }
    expect(host.resolveCommit).not.toHaveBeenCalled();
  });

  it.each([
    'bot_id = NULL', "bot_id = 'BOT-A'", "bot_owner_id = 'owner-a '", "env = 'PROD'", "workflow_id = 'Invoice'",
    'can_execute = 0', 'can_execute = 2', 'binding_enabled = 0', 'binding_enabled = NULL', 'binding_enabled = 2',
    "version_mode = 'follow'", "version_mode = 'LOCK'", 'version_mode = NULL', 'previous_release_id = 1',
    'binding_revision = NULL', 'binding_revision = 0', 'primary_release_id = -1', 'primary_release_id = NULL',
    'primary_release_id = 123',
  ])('fails closed on grant change at admission: %s', async set => {
    const request = await prepared();
    await grantUpdate(set);
    await expect(service.admit(host, request)).rejects.toBeInstanceOf(WorkflowLaunchError);
    await expect(service.prepare(host, input)).rejects.toBeInstanceOf(WorkflowLaunchError);
    expect(host.resolveCommit).toHaveBeenCalledOnce();
    expect(await stored()).toEqual([]);
  });

  it.each([
    "workflow_id = 'Invoice'", "action = 'Deploy'", "action = 'edit'", "action = 'rollback'", "pack_id = '../bad'",
    'deploy_number = 0', 'version = 1.5', 'tag_name = NULL', "tag_name = 'deploy/invoice/#05'", "spec_json = '{'",
    "spec_json = json_set(spec_json, '$.packId', 'Finance')",
    "spec_json = replace(spec_json, 'invoice', 'Invoice')", "spec_json = replace(spec_json, '{ ', '{\"id\":\"other\", ')",
  ])('rejects an invalid deployment before calling the commit resolver: %s', async set => {
    await historyUpdate(set);
    await expect(service.prepare(host, input)).rejects.toMatchObject({ status: 409 });
    expect(host.resolveCommit).not.toHaveBeenCalled();
  });

  it('rejects missing or noncanonical SHA-1 provenance and hides host diagnostics', async () => {
    for (const value of [null, 'main', 'A'.repeat(40), 'a'.repeat(64)]) {
      await expect(service.prepare({ ...host, resolveCommit: async () => value }, input)).rejects.toMatchObject({ status: 503 });
    }
    host.resolveCommit = async () => { throw new Error('private resolver diagnostic'); };
    await expect(service.prepare(host, input)).rejects.toMatchObject({ status: 503, message: 'LAUNCH_UNAVAILABLE' });
  });

  it('binds candidate to key, intent, authority, revision, exact release bytes and immutable commit', async () => {
    const request = await prepared();
    const stale = { status: 409, code: 'LAUNCH_CANDIDATE_CHANGED' };
    await expect(service.admit(host, { ...request, launchKey: 'new' })).rejects.toMatchObject(stale);
    await expect(service.admit(host, { ...request, requestHash: '2'.repeat(64) })).rejects.toMatchObject(stale);
    await expect(service.admit({ ...host, authorizeNew: async () => null }, request)).rejects.toMatchObject({ status: 403 });
    const newProcess = { ...host, authorizeNew: async () => ({ ...authority, generation: 'process-2' }) };
    await expect(service.admit(newProcess, request)).rejects.toMatchObject(stale);
    await expect(service.admit({ ...host, resolveCommit: async () => 'f'.repeat(40) }, request)).rejects.toMatchObject(stale);
    await historyUpdate("spec_json = spec_json || ' '");
    await expect(service.admit(host, request)).rejects.toMatchObject(stale);
    await historyUpdate('spec_json = rtrim(spec_json)');
    await grantUpdate('binding_revision = 9007199254740996');
    await expect(service.admit(host, request)).rejects.toMatchObject(stale);
    await grantUpdate(`binding_revision = ${bindingRevision}, primary_release_id = 9223372036854775806`);
    await expect(service.admit(host, request)).rejects.toMatchObject(stale);
    await grantUpdate(`primary_release_id = ${releaseId}, id = 43`);
    const newGrant = { ...host, authorizeNew: async () => ({ ...authority, permissionId: '43' }) };
    await expect(service.admit(newGrant, request)).rejects.toMatchObject(stale);
    expect(await stored()).toEqual([]);
  });

  it('does not grant execution when the database rejects or ignores the write', async () => {
    const request = await prepared();
    for (const error of ['IGNORE', "ABORT, 'write failed'"]) {
      await db.exec(`CREATE TRIGGER reject_admission BEFORE INSERT ON workflow_launch_admissions BEGIN SELECT RAISE(${error}); END`);
      await expect(service.admit(host, request)).rejects.toMatchObject({ status: 503 });
      expect(await stored()).toEqual([]);
      await db.exec('DROP TRIGGER reject_admission');
    }
  });
});

describe('binding an admitted launch to a real mirror', () => {
  it('binds once against frozen evidence after configuration change; exact replay survives completion', async () => {
    const request = await prepared();
    const receipt = await service.admit(host, request);
    const binding = { ...input, admissionId: receipt.admissionId, flowId };
    const [before] = await stored();
    await grantUpdate('binding_revision = 9, primary_release_id = 9223372036854775806');
    host.authorizeNew = vi.fn(async () => null);
    host.resolveCommit = vi.fn(async () => null);
    await mirror(receipt);
    await mirror(receipt, 'other-run');
    const expected = { ...receipt, created: false, flowId };
    expect(await service.bind(host, binding)).toEqual(expected);
    await db.exec("UPDATE flow_runs SET status = 'completed', state_json = NULL WHERE flow_id = ?", [flowId]);
    expect(await service.bind(host, binding)).toEqual(expected);
    expect(await service.prepare(host, input)).toEqual(expected);
    expect(await service.admit(host, request)).toEqual(expected);
    await expect(service.bind(host, { ...binding, flowId: 'other-run' })).rejects.toMatchObject({ status: 409 });
    await expect(service.bind(host, { ...binding, admissionId: '9'.repeat(64) })).rejects.toMatchObject({ status: 409 });
    expect(await stored()).toEqual([{ ...before, flow_id: flowId }]);
    expect(host.authorizeNew).not.toHaveBeenCalled();
    expect(host.resolveCommit).not.toHaveBeenCalled();
  });

  it('requires a matching scoped receipt and an existing, exact pending flow', async () => {
    const receipt = await admit();
    const binding = { ...input, admissionId: receipt.admissionId, flowId };
    await expect(service.bind(host, binding)).rejects.toMatchObject({ status: 409 });
    await mirror(receipt);
    for (const change of [{ admissionId: '9'.repeat(64) }, { launchKey: 'different' },
      { requestHash: '2'.repeat(64) }, { flowId: flowId.toUpperCase() }]) {
      await expect(service.bind(host, { ...binding, ...change })).rejects.toMatchObject({ status: 409 });
    }
    await expect(service.bind({ ...host, tenantId: 'tenant-b' }, binding)).rejects.toMatchObject({ status: 409 });
    expect((await stored())[0].flow_id).toBeNull();
  });

  it.each(["status = 'running'", "status = 'Pending'", "workflow_id = 'Invoice'", 'workflow_version = 18',
    'workflow_deploy_number = 6', 'state_json = NULL', "state_json = 'null'", "state_json = '{'",
    `state_json = replace(state_json, '{"workflowId"', '{"workflowId":"other","workflowId"')`,
  ])('rejects a mismatched or unreadable mirror: %s', async set => {
    const receipt = await admit();
    await mirror(receipt);
    await db.exec(`UPDATE flow_runs SET ${set}`);
    await expect(service.bind(host, { ...input, admissionId: receipt.admissionId, flowId })).rejects.toMatchObject({ status: 409 });
    expect((await stored())[0].flow_id).toBeNull();
  });

  it.each([
    'workflowId', 'workflowVersion', 'runRegistration', 'workflowSnapshot.id',
    'workflowAdmission.admissionId', 'workflowAdmission.releaseId', 'workflowAdmission.bindingRevision',
    'workflowPin.workflowId', 'workflowPin.publishedWorkflowId', 'workflowPin.releaseId', 'workflowPin.source',
    'workflowPin.publishedCommit', 'workflowPin.packId', 'workflowPin.deployNumber', 'workflowPin.workflowVersion',
    'workflowPin.tagName', 'workflowPin.packDigest', 'workflowPin.workflowDigest',
  ])('refuses to bind if state_json.%s differs from the admission', async field => {
    const receipt = await admit();
    await mirror(receipt);
    await db.exec('UPDATE flow_runs SET state_json = json_set(state_json, ?, ?)', [`$.${field}`, 'mismatch']);
    await expect(service.bind(host, { ...input, admissionId: receipt.admissionId, flowId })).rejects.toMatchObject({ status: 409 });
    expect((await stored())[0].flow_id).toBeNull();
  });

  it('rejects a mutated snapshot even when the pin and admission still agree on the digest', async () => {
    const receipt = await admit();
    await mirror(receipt);
    await db.exec(`UPDATE flow_runs SET state_json = json_set(state_json,
      '$.workflowSnapshot.config.labels', json_array('a', 'z')) WHERE flow_id = ?`, [flowId]);
    await expect(service.bind(host, { ...input, admissionId: receipt.admissionId, flowId }))
      .rejects.toMatchObject({ status: 409, code: 'LAUNCH_BIND_CONFLICT' });
    expect((await stored())[0].flow_id).toBeNull();
  });

  it('prevents reuse of a bound flow even if its mutable state now matches another admission', async () => {
    const first = await admit();
    const nextInput = { ...input, launchKey: 'second' };
    const second = await admit(nextInput);
    await mirror(first);
    await service.bind(host, { ...input, admissionId: first.admissionId, flowId });
    await db.exec('UPDATE flow_runs SET state_json = ?', [JSON.stringify(mirrorState(second))]);
    await expect(service.bind(host, { ...nextInput, admissionId: second.admissionId, flowId })).rejects.toMatchObject({ status: 409 });
    expect(await service.prepare(host, input)).toMatchObject({ created: false, flowId });
    expect(await service.prepare(host, nextInput)).toMatchObject({ created: false, flowId: null });
  });

  it('never acknowledges an ignored bind or reconstructs a damaged descriptor from live config', async () => {
    const receipt = await admit();
    await mirror(receipt);
    const binding = { ...input, admissionId: receipt.admissionId, flowId };
    await db.exec('CREATE TRIGGER skip_bind BEFORE UPDATE OF flow_id ON workflow_launch_admissions BEGIN SELECT RAISE(IGNORE); END');
    await expect(service.bind(host, binding)).rejects.toMatchObject({ status: 409 });
    await db.exec('DROP TRIGGER skip_bind');
    await db.exec(`UPDATE workflow_launch_admissions SET descriptor_json = json_set(descriptor_json, '$.releaseId', '1')`);
    await expect(service.bind(host, binding)).rejects.toMatchObject({ status: 503 });
    await expect(service.prepare(host, input)).rejects.toMatchObject({ status: 503 });
    expect((await stored())[0].flow_id).toBeNull();
  });
});


describe('default workflow YAML policy', () => {
  const unset = 'binding_enabled = NULL, version_mode = NULL, binding_revision = NULL, primary_release_id = NULL';
  it('follows the active YAML for an untouched legacy grant without editing it or creating a lock', async () => {
    await grantUpdate(unset);
    expect(await service.prepare(host, input)).toEqual({ kind: 'follow', source: 'unconfigured' });
    expect(host.resolveCommit).not.toHaveBeenCalled();
    expect(await stored()).toEqual([]);
    expect(await db.query('SELECT version_mode,binding_revision FROM bot_workflow_permissions WHERE env = ?', ['prod']))
      .toEqual([{ version_mode: null, binding_revision: null }]);
    await grantUpdate('can_execute = 0');
    await expect(service.prepare(host, input)).rejects.toMatchObject({ status: 403 });
  });
  it('honors explicit follow but does not submit a stale fixed-version candidate after a switch', async () => {
    const request = await prepared();
    await grantUpdate("version_mode = 'follow', primary_release_id = NULL, binding_revision = 8");
    expect(await service.prepare(host, input)).toEqual({ kind: 'follow', source: 'configured' });
    await expect(service.admit(host, request)).rejects.toMatchObject({ status: 409 });
    expect(await stored()).toEqual([]);
  });
  it('looks up an admitted attempt before interpreting an empty binding as follow', async () => {
    const accepted = await admit();
    await grantUpdate(unset);
    expect(await service.prepare(host, input)).toEqual({ ...accepted, created: false });
    expect(await service.prepare(host, { ...input, launchKey: 'fresh' })).toEqual({ kind: 'follow', source: 'unconfigured' });
  });
});
