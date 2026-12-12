import assert from "node:assert/strict";
import test from "node:test";
import { createActionRegistry } from "../src/actions/registry.js";
import { approvalCardWaitId } from "../src/card/approval-card-binding.js";
import { insertApprovalCard } from "../src/card/approval-card-persistence.js";
import { clearCachedConfig, getCachedConfig, setCachedConfig } from "../src/config/config-cache.js";
import { defaults } from "../src/config/types.js";
import { executeWorkflowForTest, handleBcsCallback, setDatabase, setEventRepository, setFlowRunRepository, type ControllerDeps } from "../src/controller.js";
import { SchemaMigrator } from "../src/db/migrator.js";
import { executeAction } from "../src/dispatch.js";
import { FlowEventRepository } from "../src/db/repositories/event-repository.js";
import { SqliteDatabase } from "../src/db/sqlite-database.js";
import type { FlowState, WorkflowSpec } from "../src/types.js";

let cardSequence = 100_000;

async function fixture(t: test.TestContext, decision = "approved") {
  const previous = getCachedConfig();
  setCachedConfig({ database: { type: "sqlite", sqlitePath: ":memory:" },
    app: { ...defaults, api: { ...defaults.api, baseUrl: "" }, execution: { ...defaults.execution, asyncRun: false } } });
  setFlowRunRepository(null);
  setEventRepository(null);
  setDatabase(null);
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(async () => {
    setDatabase(null); setEventRepository(null); setFlowRunRepository(null);
    if (previous) setCachedConfig(previous); else clearCachedConfig();
    await db.close();
  });
  await new SchemaMigrator(db, "sqlite").migrate();
  setEventRepository(new FlowEventRepository(db));
  // Poller legacy projection expects this column; unrelated to replay binding.
  const columns = await db.query<{ name: string }>("PRAGMA table_info(approval_cards)");
  if (!columns.some(c => c.name === "comment")) await db.exec("ALTER TABLE approval_cards ADD COLUMN comment TEXT");
  await db.exec("CREATE TABLE test_flows (flow_id TEXT PRIMARY KEY, revision INTEGER, status TEXT, state_json TEXT, wait_json TEXT)");
  const flowId = `binding-${t.name.replace(/\W/g, "-")}`;
  const workflow: WorkflowSpec = { id: "card-binding", version: 1, title: "Binding", nodes: [
    { id: "review", title: "Review", phase: "P1", dependsOn: [], executor: { type: "approval", skillName: "review", message: "Review" },
      onSuccess: [{ id: "record", action: "test.record", required: true }] },
    { id: "next", title: "Next", phase: "P2", dependsOn: ["review"], executor: { type: "cli-script", command: "unused" } },
  ] };
  await db.exec("INSERT INTO sqlite_sequence (name, seq) VALUES ('approval_cards', ?)", [cardSequence += 10]);
  const createCard = () => insertApprovalCard({ flowId, nodeId: "review", workflowId: workflow.id, approverIds: ["reviewer"] }, { mode: "direct", db });
  const oldId = await createCard();
  const resolvedAt = Math.floor(Date.now() / 1000) - 120;
  await db.exec("UPDATE approval_cards SET status = ?, approved_by = 'prior-reviewer', rejected_by = 'prior-reviewer', resolved_at = ? WHERE id = ?", [decision, resolvedAt, oldId]);
  const [oldCard] = await db.query("SELECT * FROM approval_cards WHERE id = ?", [oldId]);
  const pendingId = await createCard();
  assert.notEqual(oldId, pendingId);
  assert.equal(await createCard(), pendingId, "pending retry retains the same round");
  const state: FlowState = { workflowId: workflow.id, workflowVersion: 1, workflowSnapshot: workflow, params: {}, executionMode: "private",
    businessStatus: "APPROVAL", currentPhase: "P1", activeNodes: ["review"],
    nodeStates: { review: { status: "waiting", phase: "P1", executor: "bcs-route", attempts: 2, startedAt: Date.now(), waitKind: "card-web", approvalCardId: pendingId },
      next: { status: "pending", phase: "P2", executor: "cli-script" } },
    workflowData: {}, actionOutputs: {}, flowHooks: {}, auditLog: [], flowEvents: [] } as FlowState;
  await db.exec("INSERT INTO test_flows VALUES (?, 1, 'waiting', ?, NULL)", [flowId, JSON.stringify(state)]);
  const read = async () => ({ ...(await db.query("SELECT * FROM test_flows WHERE flow_id = ?", [flowId]))[0] });
  const readState = async () => JSON.parse(String((await read()).state_json)) as FlowState;
  const writes: string[] = [];
  // Query the real SQLite event table: a native CAS rejection must not leak a
  // business failure event into the archived run/timeline projection.
  const contractEvents = () => db.query<{ event_id: string; data_json: string }>(
    "SELECT event_id, data_json FROM flow_events WHERE flow_id = ? AND event_type = 'node_output_contract_failed'", [flowId]);
  let hooks = 0, executions = 0;
  let beforeClaim: (() => Promise<void>) | undefined;
  const write = async (kind: string, input: Record<string, unknown>, status: string) => {
    if (kind === "resume" && beforeClaim) { const f = beforeClaim; beforeClaim = undefined; await f(); }
    const row = await read();
    const changed = await db.exec("UPDATE test_flows SET revision = revision + 1, status = ?, state_json = ?, wait_json = ? WHERE flow_id = ? AND revision = ?",
      [status, input.stateJson ?? row.state_json, input.waitJson ?? null, flowId, input.expectedRevision]);
    if (changed.affectedRows) writes.push(kind);
    return { applied: changed.affectedRows === 1, flow: await read() };
  };
  const registry = createActionRegistry();
  registry.register({ name: "test.record", execute: async () => { hooks++; return {}; } });
  const deps: ControllerDeps = { boundTaskFlow: {
    get: async () => read(), findLatest: async () => read(), list: async () => ({ flows: [await read()] }),
    resume: p => write("resume", p, String(p.status ?? "running")), setWaiting: p => write("waiting", p, "waiting"),
    finish: p => write("finish", p, "succeeded"), fail: p => write("fail", p, "failed"),
    createManaged: async () => assert.fail("must not create a flow"), runTask: async () => assert.fail("must not reissue tasks"),
  }, sessionKey: flowId, skillRoot: ".", actionRegistry: registry, workflowRegistry: { [workflow.id]: workflow }, chatInject: async () => {},
  executeNode: async node => { assert.equal(node.id, "next"); executions++; return { status: "succeeded", result: { continued: true } }; } };
  const result = { approved: decision === "approved", reviewer: "prior-reviewer", source: "card-web" };
  return { db, flowId, workflow, state, deps, oldId, pendingId, oldCard, resolvedAt, result, read, readState, writes, contractEvents,
    hooks: () => hooks, executions: () => executions,
    race: (f: () => Promise<void>) => { beforeClaim = f; },
    callback: (id?: number) => handleBcsCallback(deps, flowId, "review", result, { approvalCardId: id, resolvedAt }),
    assertUntouched: async () => {
      assert.equal((await read()).status, "waiting"); assert.equal((await readState()).nodeStates.review.approvalCardId, pendingId);
      assert.equal((await readState()).nodeStates.review.status, "waiting"); assert.deepEqual(writes, []); assert.equal(hooks, 0); assert.equal(executions, 0);
      assert.deepEqual({ ...(await db.query("SELECT * FROM approval_cards WHERE id = ?", [oldId]))[0] }, { ...oldCard });
      assert.equal((await db.query("SELECT status FROM approval_cards WHERE id = ?", [pendingId]))[0].status, "pending");
    } };
}

for (const decision of ["approved", "rejected"]) {
  test(`persisted B rejects old ${decision} A after JSON reload, late callback and empty caches`, async t => {
    const f = await fixture(t, decision);
    // Every callback reads fresh JSON from SQLite; no in-memory processed cache exists here.
    await assert.rejects(f.callback(f.oldId), /APPROVAL_CARD_BINDING_MISMATCH/);
    await assert.rejects(f.callback(f.oldId), /APPROVAL_CARD_BINDING_MISMATCH/);
    await f.assertUntouched();
    await assert.rejects(f.callback(), /APPROVAL_CARD_BINDING_REQUIRED/);
    await dbResolveCurrent(f);
    await f.callback(f.pendingId);
    assert.equal((await f.readState()).nodeStates.review.result?.approved, decision === "approved");
    assert.equal((await f.readState()).nodeStates.review.approvalCardId, f.pendingId);
    assert.equal(f.hooks(), 1); assert.equal(f.executions(), 1);
    await assert.rejects(f.callback(f.oldId), /APPROVAL_CARD_BINDING_MISMATCH/);
    assert.equal(f.hooks(), 1); assert.equal(f.executions(), 1);
  });
}
async function dbResolveCurrent(f: Awaited<ReturnType<typeof fixture>>) {
  await f.db.exec("UPDATE approval_cards SET status = ?, resolved_at = ? WHERE id = ?", [f.result.approved ? "approved" : "rejected", f.resolvedAt, f.pendingId]);
}

test("concurrent new generation defeats callback claim CAS before hooks or events", async t => {
  const f = await fixture(t);
  f.race(async () => {
    const next = await f.readState(); next.nodeStates.review.approvalCardId = f.pendingId + 1;
    await f.db.exec("UPDATE test_flows SET revision = revision + 1, state_json = ?", [JSON.stringify(next)]);
  });
  await assert.rejects(f.callback(f.pendingId), /revision/);
  assert.deepEqual(f.writes, []); assert.equal(f.hooks(), 0); assert.equal(f.executions(), 0);
  assert.equal((await f.readState()).nodeStates.review.approvalCardId, f.pendingId + 1);
});

test("legacy unbound card-web wait fails closed without changing persisted state", async t => {
  const f = await fixture(t); const state = await f.readState(); delete state.nodeStates.review.approvalCardId;
  await f.db.exec("UPDATE test_flows SET state_json = ?", [JSON.stringify(state)]);
  await assert.rejects(f.callback(f.pendingId), /APPROVAL_CARD_BINDING_REQUIRED/);
  assert.deepEqual(f.writes, []); assert.equal(f.hooks(), 0);
});

test("executor wait result persists the exact new card ID and clears the previous round", async t => {
  const f = await fixture(t); const state = await f.readState();
  state.nodeStates.review.status = "pending"; state.nodeStates.review.approvalCardId = f.oldId;
  await f.db.exec("UPDATE test_flows SET status = 'running', state_json = ?", [JSON.stringify(state)]);
  f.deps.executeNode = async () => ({ status: "waiting", waitConfig: { prompt: "Review", waitKind: "card-web", approvalCardId: f.pendingId } });
  await executeWorkflowForTest({ deps: f.deps, workflow: f.workflow, state, flowId: f.flowId, revision: 1, runStartHooks: false });
  assert.equal((await f.readState()).nodeStates.review.approvalCardId, f.pendingId);
  assert.equal((await f.readState()).nodeStates.review.status, "waiting");
});

test("wait binding rejects missing/imprecise card IDs and never inherits IDs for other wait kinds", () => {
  for (const approvalCardId of [undefined, 0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => approvalCardWaitId({ waitKind: "card-web", approvalCardId }), /APPROVAL_CARD_BINDING_REQUIRED/);
  }
  assert.equal(approvalCardWaitId({ waitKind: "bcs-route-responses", approvalCardId: 42 }), undefined);
});


test("trusted dispatch action carries the bound card ID to the production callback bridge", async t => {
  const f = await fixture(t);
  await dbResolveCurrent(f);
  const message = await executeAction({
    action: "bcs-callback", flowId: f.flowId, nodeId: "review", result: f.result, approvalCardId: f.pendingId,
  }, f.deps);
  assert.match(message, /BCS 回调处理完成/);
  assert.equal((await f.readState()).nodeStates.review.status, "succeeded");
  assert.equal((await f.readState()).nodeStates.review.approvalCardId, f.pendingId);
  assert.equal(f.hooks(), 1); assert.equal(f.executions(), 1);
});

test("sibling reconciliation cannot turn a prior-round result into card-web consent", async t => {
  const f = await fixture(t); const state = await f.readState();
  f.workflow.nodes.push({ id: "other", title: "Other review", phase: "P1", dependsOn: [], executor: { type: "approval", skillName: "review", message: "Other" } });
  f.workflow.nodes.find(n => n.id === "next")!.dependsOn.push("other");
  state.workflowSnapshot = f.workflow;
  state.nodeStates.other = { status: "waiting", phase: "P1", executor: "bcs-route", waitKind: "card-web", approvalCardId: f.pendingId + 1,
    result: { approved: true, reviewer: "old-round" } };
  await f.db.exec("UPDATE test_flows SET state_json = ?", [JSON.stringify(state)]);
  await f.callback(f.pendingId);
  assert.equal((await f.readState()).nodeStates.other.status, "waiting");
  assert.equal(f.executions(), 0);
});

test("ordinary BCS callbacks without card-web binding retain their existing contract", async t => {
  const f = await fixture(t); const state = await f.readState();
  delete state.nodeStates.review.approvalCardId; state.nodeStates.review.waitKind = "bcs-route-responses";
  await f.db.exec("UPDATE test_flows SET state_json = ?", [JSON.stringify(state)]);
  await handleBcsCallback(f.deps, f.flowId, "review", { approved: true, source: "bcs" });
  assert.equal((await f.readState()).nodeStates.review.status, "succeeded");
  assert.equal(f.hooks(), 1);
});


async function requireDetail(f: Awaited<ReturnType<typeof fixture>>) {
  f.workflow.nodes[0].outputContract = { schema: { type: "object", required: ["detail"], properties: { detail: { type: "string" } } } };
  const state = await f.readState(); state.workflowSnapshot = f.workflow;
  await f.db.exec("UPDATE test_flows SET state_json = ?", [JSON.stringify(state)]);
  await dbResolveCurrent(f);
}

test("contract-failure callback never rebases old A failure onto a concurrent new B wait", async t => {
  const f = await fixture(t); await requireDetail(f);
  const oldA = { ...(await f.db.query("SELECT * FROM approval_cards WHERE id = ?", [f.pendingId]))[0] };
  const fail = f.deps.boundTaskFlow.fail;
  const calls: Array<{ expectedRevision: unknown; applied: boolean }> = [];
  let replacement: Record<string, unknown> | undefined;
  let newId = 0;
  f.deps.boundTaskFlow.fail = async input => {
    if (!replacement) {
      newId = await insertApprovalCard({ flowId: f.flowId, nodeId: "review", workflowId: f.workflow.id, approverIds: ["new-reviewer"] }, { mode: "direct", db: f.db });
      const state = await f.readState();
      state.nodeStates.review = { ...state.nodeStates.review, status: "waiting", approvalCardId: newId, attempts: 3,
        approvalCallbackClaim: undefined, result: undefined, error: null };
      state.workflowData = { newRound: "must survive unchanged" };
      await f.db.exec("UPDATE test_flows SET revision = revision + 1, status = 'waiting', state_json = ?, wait_json = ?",
        [JSON.stringify(state), JSON.stringify({ waitingFor: "card-web", cardId: newId })]);
      replacement = await f.read();
    }
    const result = await fail(input); calls.push({ expectedRevision: input.expectedRevision, applied: result.applied }); return result;
  };
  await assert.rejects(f.callback(f.pendingId), /revision|冲突|conflict/i);
  assert.notEqual(newId, f.pendingId);
  assert.equal(calls.length, 1, "the old failure must not retry against a replacement revision");
  assert.equal(calls[0].applied, false);
  assert.deepEqual(await f.contractEvents(), [], "CAS-rejected A must not publish a false failure for waiting B");
  assert.deepEqual(await f.read(), replacement, "B's revision, binding, wait metadata and data remain byte-for-byte unchanged");
  assert.equal((await f.readState()).nodeStates.review.status, "waiting");
  assert.equal((await f.readState()).nodeStates.review.approvalCardId, newId);
  assert.equal((await f.db.query("SELECT status FROM approval_cards WHERE id = ?", [newId]))[0].status, "pending");
  assert.deepEqual({ ...(await f.db.query("SELECT * FROM approval_cards WHERE id = ?", [f.pendingId]))[0] }, oldA);
  assert.equal(f.writes.filter(kind => kind === "resume").length, 1, "contract failure is durably claimed before its fail CAS");
  assert.equal(f.hooks(), 0); assert.equal(f.executions(), 0);
});

test("current bound card contract failure is claimed and committed at its exact revision", async t => {
  const f = await fixture(t); await requireDetail(f);
  const before = await f.read();
  const fail = f.deps.boundTaskFlow.fail;
  f.deps.boundTaskFlow.fail = async input => {
    assert.deepEqual(await f.contractEvents(), [], "strict failure is unpublished before its CAS commits");
    const staged = JSON.parse(String(input.stateJson)) as FlowState;
    assert.equal(staged.flowEvents?.filter(e => e.type === "node_output_contract_failed").length, 1,
      "the CAS must include the staged business event in durable state");
    return fail(input);
  };
  const response = await f.callback(f.pendingId);
  assert.match(response, /输出不符合契约/);
  const row = await f.read(); const state = await f.readState();
  assert.equal(row.status, "failed");
  assert.equal(Number(row.revision), Number(before.revision) + 2, "one claim CAS followed by one strict failure CAS");
  assert.deepEqual(f.writes, ["resume", "fail"]);
  assert.equal(state.nodeStates.review.status, "failed");
  assert.equal(state.nodeStates.review.approvalCardId, f.pendingId);
  assert.equal(state.nodeStates.review.approvalCallbackClaim, undefined, "a committed terminal outcome is not an uncertain claim");
  assert.match(String(state.nodeStates.review.error), /detail/);
  const events = await f.contractEvents();
  assert.equal(events.length, 1, "accepted strict failure publishes exactly once to the real repository");
  const staged = state.flowEvents?.filter(e => e.type === "node_output_contract_failed");
  assert.equal(staged?.length, 1);
  assert.equal(events[0].event_id, staged?.[0].id);
  assert.equal(JSON.parse(events[0].data_json).resultPath, "nodeStates.review.result");
  assert.equal(f.hooks(), 0); assert.equal(f.executions(), 0);
});


test("strict contract-failure persistence error publishes no business failure event", async t => {
  const f = await fixture(t); await requireDetail(f);
  f.deps.boundTaskFlow.fail = async () => { throw new Error("failure persistence unavailable"); };
  await assert.rejects(f.callback(f.pendingId), /failure persistence unavailable/);
  assert.deepEqual(await f.contractEvents(), []);
  assert.deepEqual(f.writes, ["resume"], "only the durable claim committed");
  assert.equal(f.hooks(), 0); assert.equal(f.executions(), 0);
});

test("ordinary non-strict executor contract failure retains publication before native persistence", async t => {
  const f = await fixture(t); await requireDetail(f);
  const state = await f.readState();
  f.workflow.nodes[0].executor = { type: "cli-script", command: "unused" };
  state.nodeStates.review = { status: "pending", phase: "P1", executor: "cli-script" };
  state.workflowSnapshot = f.workflow;
  await f.db.exec("UPDATE test_flows SET status = 'running', state_json = ?", [JSON.stringify(state)]);
  f.deps.executeNode = async node => {
    assert.equal(node.id, "review", "contract failure stops downstream execution");
    return { status: "succeeded", result: { approved: true } };
  };
  const fail = f.deps.boundTaskFlow.fail;
  let checked = false;
  f.deps.boundTaskFlow.fail = async input => {
    assert.equal((await f.contractEvents()).length, 1, "legacy non-strict publication timing is unchanged");
    checked = true;
    return fail(input);
  };
  await executeWorkflowForTest({ deps: f.deps, workflow: f.workflow, state, flowId: f.flowId, revision: 1, runStartHooks: false });
  assert.equal(checked, true);
  assert.equal((await f.contractEvents()).length, 1);
  assert.equal((await f.readState()).nodeStates.review.status, "failed");
  assert.equal(f.hooks(), 0); assert.equal(f.executions(), 0);
});
