// @vitest-environment node
import { createHash, generateKeyPairSync, sign } from 'node:crypto';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { rateLimit } from 'express-rate-limit';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { workflowBindingMigrations } from '@avernet/clawweb-shared/server/schema-workflow-binding';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import type { BoundRunAuthority, LaunchCandidate, WorkflowLaunchHost } from '../../../contracts/workflow-launch.js';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { WorkflowLaunchService, workflowSnapshotDigest } from '../../../services/workflow-launch.js';
import { createInternalWorkflowLaunchRouter } from '../workflow-launch.js';
import { createInternalRunsRouter } from '../runs.js';

const identity = { botId: 'bot', ownerId: 'owner', tenantId: 'tenant', env: 'prod' };
const input = { workflowId: 'wf', launchKey: 'native-invocation', requestHash: 'a'.repeat(64) };
const commit = 'e'.repeat(40);
const spec = { id: 'wf', nodes: [{ executor: { type: 'done' }, id: 'n' }], title: 'Immutable' };
const specJson = JSON.stringify(spec);
const workflowDigest = `sha256:${createHash('sha256').update(`${specJson}\n`).digest('hex')}`;
const packDigest = `sha256:${'f'.repeat(64)}`;
const keys = generateKeyPairSync('ed25519');
const requireSignature = createRequiredInternalEngineSignature(keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64'));
let template: Buffer;
let db: SqliteDatabase;
let host: WorkflowLaunchHost;
let authority: BoundRunAuthority | null;
let server: Server;
let base: string;
let transactions: IDatabase[];
let statements: string[];
let historicalJournal: boolean;

beforeAll(async () => {
  const raw = new Database(':memory:');
  const seed = new SqliteDatabase(raw);
  try {
    await runMigrations(seed, 'sqlite');
    await seed.exec(`INSERT INTO bot_workflow_permissions (id,bot_id,bot_owner_id,workflow_id,env,can_execute,
      binding_enabled,version_mode,binding_revision,primary_release_id,previous_release_id)
      VALUES (9007199254740993,'bot','owner','wf','prod',1,1,'lock',9007199254740995,101,NULL)`);
    await seed.exec(`INSERT INTO workflow_deploy_history (id,workflow_id,pack_id,action,deploy_number,version,tag_name,spec_json,is_active)
      VALUES (101,'wf','pack','deploy',3,7,'deploy/wf/#3',?,0),(102,'wf','pack','deploy',4,8,'deploy/wf/#4',?,1)`, [specJson, specJson]);
    // Intentionally absent, not just empty. Neither table may even be queried.
    await seed.exec('DROP TABLE workflow_launch_admissions; DROP TABLE workflow_instance_rollouts');
    template = raw.serialize();
  } finally { await seed.close(); }
});
beforeEach(async () => {
  db = new SqliteDatabase(new Database(template));
  transactions = []; statements = []; historicalJournal = false;
  authority = { permissionId: '9007199254740993', generation: 'generation-1', side: 'primary' };
  host = { ...identity,
    authorizeReceipt: vi.fn(async () => { throw new Error('historical receipt path'); }),
    authorizeNew: vi.fn(async () => { throw new Error('historical admission path'); }),
    authorizeBoundRun: vi.fn(async tx => {
      transactions.push(tx);
      const query = tx.query.bind(tx), exec = tx.exec.bind(tx);
      vi.spyOn(tx, 'query').mockImplementation((sql, params) => { statements.push(sql); return query(sql, params); });
      vi.spyOn(tx, 'exec').mockImplementation((sql, params) => { statements.push(sql); return exec(sql, params); });
      return authority;
    }),
    resolveCommit: vi.fn(async () => commit),
  };
  const resolveHost = async () => host;
  const app = express(); app.use(express.json());
  // Mirror the production shared quota before signature/launch authorization.
  const engineRateLimit = rateLimit({
    windowMs: 60_000, limit: 20, skipSuccessfulRequests: true,
    requestWasSuccessful: (_req, res) => res.statusCode !== 401 && res.statusCode !== 403,
  });
  app.use('/workflow-launch', engineRateLimit, requireSignature, createInternalWorkflowLaunchRouter(new WorkflowLaunchService(db), resolveHost));
  app.use('/runs', engineRateLimit, createInternalRunsRouter(new FlowRunRepository(db), undefined, undefined, {}, undefined,
    undefined, undefined, undefined, undefined, { resolveHost, requireSignature }));
  app.use('/ungated-runs', createInternalRunsRouter(new FlowRunRepository(db)));
  server = await new Promise<Server>(resolve => { const listener = app.listen(0, '127.0.0.1', () => resolve(listener)); });
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});
afterEach(async () => {
  server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve()));
  expect(host.authorizeNew).not.toHaveBeenCalled(); expect(host.authorizeReceipt).not.toHaveBeenCalled();
  expect(statements.join('\n')).not.toMatch(/workflow_instance_rollouts/i);
  if (!historicalJournal) expect(statements.join('\n')).not.toMatch(/workflow_launch_admissions/i);
  await db.close(); vi.restoreAllMocks();
});
afterAll(() => { template = Buffer.alloc(0); });

function post(path: string, body: unknown, signed = true) {
  const timestamp = String(Date.now()), json = JSON.stringify(body);
  return fetch(base + path, { method: 'POST', body: json, headers: {
    'Content-Type': 'application/json', ...(signed ? { 'X-Timestamp': timestamp,
      'X-Signature': sign(null, Buffer.from(`${timestamp}.${json}`), keys.privateKey).toString('base64') } : {}),
  } });
}
async function resolve(request = input): Promise<LaunchCandidate> {
  const response = await post('/workflow-launch/resolve', request);
  expect(response.status).toBe(200);
  return response.json();
}
function body(candidate: LaunchCandidate, request = input) {
  const { release } = candidate;
  return { flow_id: 'native-run', workflow_id: input.workflowId, workflow_version: release.version,
    workflow_deploy_number: release.deployNumber, status: 'pending', started_at: 1, origin_bot_id: 'bot:owner',
    workflowLaunch: { ...request, candidateHash: candidate.candidateHash, packDigest, workflowDigest },
    state_json: JSON.stringify({ workflowId: input.workflowId, workflowVersion: release.version, runRegistration: 'pending',
      workflowSnapshot: spec, workflowPin: { workflowId: input.workflowId, publishedWorkflowId: input.workflowId,
        releaseId: release.releaseId, source: 'deploy-history', packId: release.packId, workflowVersion: release.version,
        deployNumber: release.deployNumber, tagName: release.tagName, publishedCommit: release.commit, packDigest, workflowDigest } }),
  };
}
const rows = () => db.query<{ flow_id: string; state_json: string }>('SELECT flow_id,state_json FROM flow_runs');

it('resolves exact stable release, fences registration in one transaction and deduplicates the same Run', async () => {
  const candidate = await resolve();
  expect(candidate).toEqual({ kind: 'candidate', bindingRevision: '9007199254740995', candidateHash: expect.stringMatching(/^[a-f0-9]{64}$/),
    release: { workflowId: 'wf', releaseId: '101', packId: 'pack', deployNumber: 3, version: 7, tagName: 'deploy/wf/#3', specJson, commit } });
  const request = body(candidate);
  expect(await rows()).toEqual([]);
  const [first, duplicate] = await Promise.all([post('/runs', request), post('/runs', request)]);
  expect([first.status, duplicate.status].sort()).toEqual([200, 201]);
  const winner = first.status === 201 ? first : duplicate;
  expect((await winner.json()).data).toMatchObject({ flow_id: 'native-run', status: 'pending', workflow_version: 7, workflow_deploy_number: 3,
    workflowLaunch: request.workflowLaunch });
  expect(transactions).toHaveLength(3);
  expect(host.resolveCommit).toHaveBeenCalledTimes(3);
  transactions.forEach((tx, i) => {
    expect(tx).not.toBe(db);
    expect(vi.mocked(host.resolveCommit).mock.calls[i][0]).toBe(tx);
    expect(tx.query).toHaveBeenCalledWith(expect.stringContaining('FROM bot_workflow_permissions'), [authority!.permissionId]);
  });
  expect(transactions.slice(1).filter(tx => vi.mocked(tx.exec).mock.calls.some(([sql]) => sql.includes('INSERT INTO flow_runs')))).toHaveLength(1);
  expect(await rows()).toHaveLength(1);
  expect(JSON.parse((await rows())[0].state_json).workflowLaunch).toEqual(request.workflowLaunch);
  const other = { ...input, launchKey: 'another-event' };
  expect((await post('/runs', body(await resolve(other), other))).status).toBe(409);
  expect(await rows()).toHaveLength(1);
});

it('serializes different native flow IDs for the same key and refuses changed intent or a fresh serving generation', async () => {
  const request = body(await resolve());
  const alternate = { ...request, flow_id: 'second-native-run' };
  const [a, b] = await Promise.all([post('/runs', request), post('/runs', alternate)]);
  expect([a.status, b.status].sort()).toEqual([201, 409]);
  const winner = a.status === 201 ? request : alternate;
  const loser = a.status === 201 ? alternate : request;
  expect(await rows()).toHaveLength(1);
  const saved = JSON.parse((await rows())[0].state_json);
  const repo = new FlowRunRepository(db);
  const advanced = { ...saved, runRegistration: 'registered', currentNode: 'n' };
  expect(await repo.updateStateJson(winner.flow_id, JSON.stringify(advanced))).toBe(true);
  const { workflowLaunch: _attempt, ...missing } = advanced;
  await expect(repo.updateStateJson(winner.flow_id, JSON.stringify(missing))).rejects.toThrow('Workflow launch identity is immutable');
  expect(await repo.updateSessionInfo(winner.flow_id, { originBotId: 'other:owner' })).toBe(false);
  expect((await post('/runs', winner)).status).toBe(200);
  expect((await post('/runs', loser)).status).toBe(409);
  const changed = { ...input, requestHash: 'b'.repeat(64) };
  expect((await post('/runs', { ...body(await resolve(changed), changed), flow_id: 'changed-intent' })).status).toBe(409);
  authority = { ...authority!, generation: 'other-serving-generation' };
  expect((await post('/runs', { ...body(await resolve()), flow_id: 'other-generation' })).status).toBe(409);
  const differentKey = { ...input, launchKey: 'Native-invocation' };
  expect((await post('/runs', { ...body(await resolve(differentKey), differentKey), flow_id: 'distinct-key' })).status).toBe(201);
  expect(await rows()).toHaveLength(2);
});

it('refuses both bound and unbound historical receipts with the same launch key when the old journal exists', async () => {
  historicalJournal = true;
  for (const sql of workflowBindingMigrations.find(migration => migration.version === 174)!.sql) await db.exec(sql);
  const launchHash = createHash('sha256').update(JSON.stringify(['workflow-launch-v1', identity.tenantId,
    identity.env, identity.botId, identity.ownerId, input.workflowId, input.launchKey])).digest('hex');
  await db.exec(`INSERT INTO workflow_launch_admissions (launch_hash,request_hash,admission_id,descriptor_json)
    VALUES (?,?,?,'{}')`, [launchHash, input.requestHash, '1'.repeat(64)]);
  const request = body(await resolve());
  expect((await post('/runs', request)).status).toBe(409);
  await db.exec("UPDATE workflow_launch_admissions SET flow_id='old-native-run'");
  expect((await post('/runs', request)).status).toBe(409);
  const differentKey = { ...input, launchKey: 'new-delivery' };
  expect((await post('/runs', body(await resolve(differentKey), differentKey))).status).toBe(201);
  expect(await rows()).toHaveLength(1);
});

it('requires the new signed gate, not the old admission path or a missing envelope', async () => {
  expect((await post('/workflow-launch/resolve', input, false)).status).toBe(401);
  for (const bad of [{ ...input, ownerId: 'owner' }, { ...input, launchKey: 'bad\n' }, { ...input, requestHash: 'bad' }]) {
    expect((await post('/workflow-launch/resolve', bad)).status).toBe(400);
  }
  const request = body(await resolve());
  expect((await post('/runs', request, false)).status).toBe(401);
  expect((await post('/ungated-runs', request)).status).toBe(503);
  expect((await post('/runs', { ...request, workflowLaunch: null })).status).toBe(400);
  const { workflowLaunch: _gate, ...missing } = request;
  expect((await post('/runs', missing)).status).toBe(409);
  host.authorizeBoundRun = undefined;
  expect((await post('/workflow-launch/resolve', input)).status).toBe(503);
  expect((await post('/runs', request)).status).toBe(503);
  expect(await rows()).toEqual([]);
  expect((await post('/runs', { flow_id: 'legacy', workflow_id: 'wf', status: 'running', state_json: '{}' })).status).toBe(201);
});

it('shares a failed authorization quota between resolve and run registration', async () => {
  const request = body(await resolve());
  for (let index = 0; index < 20; index++) {
    const response = index % 2 === 0
      ? await post('/workflow-launch/resolve', input, false)
      : await post('/runs', request, false);
    expect(response.status).toBe(401);
  }
  expect((await post('/workflow-launch/resolve', input, false)).status).toBe(429);
  expect((await post('/runs', request)).status).toBe(429);
  expect(await rows()).toEqual([]);
});

it.each(['revision', 'grant', 'generation', 'commit', 'process stopped'] as const)('rejects stale candidate after %s changes', async change => {
  const request = body(await resolve());
  if (change === 'revision') await db.exec('UPDATE bot_workflow_permissions SET binding_revision=binding_revision+1');
  if (change === 'grant') await db.exec('UPDATE bot_workflow_permissions SET can_execute=0');
  if (change === 'generation') authority = { ...authority!, generation: 'generation-2' };
  if (change === 'commit') host.resolveCommit = async () => 'd'.repeat(40);
  if (change === 'process stopped') authority = null;
  expect([403, 409]).toContain((await post('/runs', request)).status);
  expect(await rows()).toEqual([]);
});

it('selects previous only for the host-authorized old side and denies stopped old traffic', async () => {
  await db.exec('UPDATE bot_workflow_permissions SET primary_release_id=102,previous_release_id=101');
  authority = { ...authority!, side: 'previous' };
  const previous = await resolve();
  expect(previous.release.releaseId).toBe('101');
  const request = body(previous);
  authority = { ...authority, side: 'primary' };
  expect((await resolve()).release.releaseId).toBe('102');
  expect((await post('/runs', request)).status).toBe(409);
  await db.exec('UPDATE bot_workflow_permissions SET previous_release_id=NULL');
  authority = { ...authority, side: 'previous' };
  expect((await post('/workflow-launch/resolve', input)).status).toBe(409);
  authority = null;
  expect((await post('/runs', request)).status).toBe(403);
  expect(await rows()).toEqual([]);
});

it('selects exact active release for authorized follow and rechecks activation, including rollback', async () => {
  await db.exec("UPDATE bot_workflow_permissions SET version_mode='follow',primary_release_id=NULL");
  expect((await post('/workflow-launch/resolve', input)).status).toBe(409);
  host.canFollowPublished = vi.fn(async () => true);
  const active = await resolve(); expect(active.release.releaseId).toBe('102');
  await db.exec('UPDATE workflow_deploy_history SET is_active=0');
  await db.exec(`INSERT INTO workflow_deploy_history (id,workflow_id,pack_id,action,deploy_number,version,tag_name,spec_json,is_active,from_deploy_number)
    VALUES (103,'wf','pack','rollback',5,7,'deploy/wf/#3',?,1,4)`, [specJson]);
  expect((await post('/runs', body(active))).status).toBe(409);
  const rollback = await resolve(); expect(rollback.release).toMatchObject({ releaseId: '101', deployNumber: 3, version: 7 });
  expect((await post('/runs', body(rollback))).status).toBe(201);
  expect(host.canFollowPublished).toHaveBeenCalledTimes(4);
});

it('resolves untouched follow to a candidate, not an unbound follow response', async () => {
  await db.exec('UPDATE bot_workflow_permissions SET binding_enabled=NULL,version_mode=NULL,binding_revision=NULL,primary_release_id=NULL');
  const candidate = await resolve();
  expect(candidate).toMatchObject({ kind: 'candidate', bindingRevision: 'unconfigured', release: { releaseId: '102' } });
  expect((await post('/runs', body(candidate))).status).toBe(201);
});

it('rejects mismatched pin, executable snapshot, run scope and conflicting request identities', async () => {
  const request = body(await resolve());
  const state = JSON.parse(request.state_json);
  for (const bad of [
    { ...request, workflow_version: 8 }, { ...request, origin_bot_id: 'other:owner' }, { ...request, status: 'running' },
    { ...request, parent_relation: {} }, { ...request, run_request_id: 'trial' },
    { ...request, state_json: JSON.stringify({ ...state, workflowAdmission: {} }) },
    { ...request, state_json: JSON.stringify({ ...state, workflowPin: { ...state.workflowPin, releaseId: '102' } }) },
    { ...request, state_json: JSON.stringify({ ...state, workflowPin: { ...state.workflowPin, packDigest: workflowDigest } }) },
    { ...request, state_json: JSON.stringify({ ...state, workflowSnapshot: { ...spec, title: 'changed' } }) },
  ]) expect([400, 409]).toContain((await post('/runs', bad)).status);
  expect(await rows()).toEqual([]);
});

it('rejects a changed graph with a self-consistent digest and allows runtime normalization defaults', async () => {
  const request = body(await resolve());
  const original = JSON.parse(request.state_json);
  const withSnapshot = (snapshot: unknown) => {
    const workflowDigest = workflowSnapshotDigest(snapshot);
    return { ...request, workflowLaunch: { ...request.workflowLaunch, workflowDigest },
      state_json: JSON.stringify({ ...original, workflowSnapshot: snapshot, workflowPin: { ...original.workflowPin, workflowDigest } }) };
  };
  expect((await post('/runs', withSnapshot({ ...spec, nodes: [{ id: 'replacement', executor: { type: 'done' } }] }))).status).toBe(409);
  expect((await post('/runs', withSnapshot({ ...spec, nodes: [{ id: 'n', executor: { type: 'cli-script' } }] }))).status).toBe(409);
  expect((await post('/runs', withSnapshot({ ...spec, nodes: [{ ...spec.nodes[0], title: 'n', phase: 'p1', dependsOn: [], triggerRule: 'all_success' }] }))).status).toBe(201);
});

it('rolls back Run insertion if snapshot association fails, and never returns success for a failed transaction', async () => {
  const request = body(await resolve());
  await db.exec("CREATE TRIGGER reject_snapshot BEFORE UPDATE OF workflow_snapshot_json ON flow_runs BEGIN SELECT RAISE(FAIL,'private fixture'); END");
  const response = await post('/runs', request);
  expect(response.status).toBe(503); expect(await response.json()).toEqual({ success: false, error: 'LAUNCH_UNAVAILABLE' });
  expect(await rows()).toEqual([]);
  await db.exec('DROP TRIGGER reject_snapshot');
  expect((await post('/runs', request)).status).toBe(201);
});

it('holds both bound and parent authority for a child registration, including atomic link failure', async () => {
  const parent = { flowId: 'parent', workflowId: 'parent-wf', status: 'running', startedAt: 1, workflowVersion: -1,
    originBotId: 'bot:owner', userId: 'owner', originSessionKey: 'parent-session', originSessionId: 'session-id',
    stateJson: JSON.stringify({ workflowId: 'parent-wf', workflowPin: { source: 'remote-snapshot', workflowId: 'parent-wf',
      workflowDigest: `remote-snapshot:${'a'.repeat(40)}` }, workflowSnapshot: { id: 'parent-wf', nodes: [{ id: 'call',
      executor: { type: 'subworkflow', workflowId: 'wf' } }] } }) };
  expect(await new FlowRunRepository(db).insert(parent)).toBe(true);
  await db.exec(`INSERT INTO node_executions (flow_id,workflow_id,node_id,status,attempt,started_at)
    VALUES ('parent','parent-wf','call','running',2,1)`);
  const relation = { kind: 'subworkflow.v1', parent_flow_id: 'parent', parent_node_id: 'call', parent_attempt: 2 };
  const request = { ...body(await resolve()), parent_relation: relation, parent_flow_id: 'parent', root_flow_id: 'parent',
    user_id: 'owner', origin_session_key: 'parent-session', origin_session_id: 'session-id' };
  expect((await post('/runs', { ...request, parent_relation: { ...relation, parent_attempt: 3 } })).status).toBe(409);
  await db.exec("CREATE TRIGGER refuse_link BEFORE INSERT ON flow_run_links BEGIN SELECT RAISE(ABORT, 'private failure'); END");
  expect((await post('/runs', request)).status).toBe(503);
  expect((await rows()).map(row => row.flow_id)).toEqual(['parent']);
  expect(await db.query('SELECT * FROM flow_run_links')).toEqual([]);
  await db.exec('DROP TRIGGER refuse_link');
  const response = await post('/runs', request);
  expect(response.status).toBe(201);
  expect((await response.json()).data).toMatchObject({ flow_id: 'native-run', parent_relation: relation });
  expect((await post('/runs', request)).status).toBe(200);
  expect(await db.query('SELECT child_flow_id, parent_flow_id FROM flow_run_links')).toEqual([{ child_flow_id: 'native-run', parent_flow_id: 'parent' }]);
  authority = null;
  expect((await post('/runs', request)).status).toBe(403);
});

it('rechecks optional process evidence and does not silently accept a stopped or mismatched process', async () => {
  const process = { deviceId: 'device', generation: authority!.generation, stage: 'online' as const, eligibility: 'admitted' as const,
    botPublicationId: 'publication-1', baasOnlinePublishId: 'online-1' };
  authority = { ...authority!, process };
  const request = body(await resolve());
  authority = { ...authority, process: { ...process, baasOnlinePublishId: 'online-2' } };
  expect((await post('/runs', request)).status).toBe(409);
  authority = { ...authority, process: { ...process, generation: 'other' } };
  expect((await post('/runs', request)).status).toBe(403);
  expect(await rows()).toEqual([]);
});


it('acknowledges only a validated gate, preserving the exact engine checkpoint bytes', async () => {
  const request = body(await resolve());
  request.state_json = JSON.stringify({ ...JSON.parse(request.state_json), workflowLaunch: request.workflowLaunch }, null, 2);
  const response = await post('/runs', request);
  expect(response.status).toBe(201);
  expect((await response.json()).data).toMatchObject({ workflowLaunch: request.workflowLaunch, state_json: request.state_json });
  expect((await rows())[0].state_json).toBe(request.state_json);
  await db.exec("UPDATE flow_runs SET status='running' WHERE flow_id='native-run'");
  const replay = await post('/runs', request);
  expect(replay.status).toBe(200);
  expect((await replay.json()).data).toMatchObject({ workflowLaunch: request.workflowLaunch, status: 'running' });
});
