import assert from "node:assert/strict";
import { test } from "node:test";
import { parseCommand, parseWorkflowCommandWithFacade } from "../src/command-parser.js";
import { setCachedConfig } from "../src/config/config-cache.js";
import { defaults } from "../src/config/types.js";
import type { ControllerDeps } from "../src/controller.js";
import type { IFlowRunRepository } from "../src/db/repositories/types.js";

const options = "--node _node.1:detail~2 --flowId Flow-1 --reason cortex-recovery:Request_1";
const strict = `retry ${options} --recovery-epoch 0`;

// Paired with the ClawWeb rerun/retry emitter contract tests.
test("parses ClawWeb recovery commands without coercing or losing recorded launch values", () => {
  const command = String.raw`run workflow-1 --identifier 00001234 --enabled false --count 1.2 --message "hello \"中文\" \\ a${"\t"}b" --notes "{\"array\":[2,true]}" --apostrophe 'literal' --dash-option -one --schema.name text "first  line --not-a-flag and 'quotes'"`;
  assert.deepEqual(parseCommand(command), { action: "run", workflowId: "workflow-1", params: {
    identifier: "00001234", enabled: "false", count: "1.2", message: 'hello "中文" \\ a\tb',
    notes: '{"array":[2,true]}', apostrophe: "'literal'", "dash-option": "-one", "schema.name": "text",
  }, message: "first  line --not-a-flag and 'quotes'", files: [] });
  assert.deepEqual(parseCommand("retry --node node-1 --flowId flow-1 --recovery-epoch 0 --reason cortex-recovery:request-1"), {
    action: "retry", nodeId: "node-1", flowId: "flow-1", recoveryEpoch: 0, reason: "cortex-recovery:request-1",
  });
  const facade = 'run workflow-1 --tag release-2 --file "one path" --chat-inject-level=perf --debug';
  const result = parseWorkflowCommandWithFacade(facade, {
    commandName: "workflow-alias", facade: { command: "workflow-alias", defaultWorkflow: "workflow-1", packId: "fixture" },
  });
  assert.equal(result.action, "run");
  assert.equal(result.workflowId, "workflow-1");
  assert.equal(result.debug, true);
  assert.equal(result.chatInjectLevel, "perf");
  assert.deepEqual(result.files, ["one path"]);
  assert.deepEqual(result.params, { tag: "release-2" });
});

test("only the new flag selects the strict retry protocol; plain retry parsing is unchanged", () => {
  assert.deepEqual(parseCommand(strict), {
    action: "retry", flowId: "Flow-1", nodeId: "_node.1:detail~2", reason: "cortex-recovery:Request_1", recoveryEpoch: 0,
  });
  assert.equal(parseCommand(`retry --recovery-epoch ${Number.MAX_SAFE_INTEGER - 1} ${options}`).action, "retry");
  assert.deepEqual(parseCommand("retry --reason an ordinary retry --use-current-def --debug --set a=b --set c=d"), {
    action: "retry", reason: "an ordinary retry", useCurrentDef: true, debug: true, inputOverrides: { a: "b", c: "d" },
  });
  assert.deepEqual(parseCommand(`retry ${options}`), {
    action: "retry", flowId: "Flow-1", nodeId: "_node.1:detail~2", reason: "cortex-recovery:Request_1",
  });
});

test("strict retry rejects malformed, ambiguous and overflow inputs instead of degrading to plain retry", () => {
  for (const epoch of ["", "-1", "+1", "0.5", "1e0", `${Number.MAX_SAFE_INTEGER}`, "9007199254740992"]) {
    assert.throws(() => parseCommand(`retry ${options} --recovery-epoch ${epoch}`), /recovery-epoch/);
  }
  for (const command of [
    ...["--debug", "--use-current-def", "--set k=v", "--node Other", "--recovery-epoch 0", "stray"].map(arg => `${strict} ${arg}`),
    strict.replace("--flowId Flow-1 ", ""), strict.replace("--node _node.1:detail~2 ", ""),
    strict.replace("--reason cortex-recovery:Request_1 ", ""),
    strict.replace("Flow-1", "flow/1"), strict.replace("Flow-1", "f".repeat(256)),
    strict.replace("Request_1", "Request.1"), strict.replace("Request_1", "_Request"),
    strict.replace("Request_1", "R".repeat(129)), strict.replace("cortex-recovery", "ordinary"),
  ]) assert.throws(() => parseCommand(command), /recovery-epoch/, command);
});

setCachedConfig({ database: { type: "sqlite", sqlitePath: ":memory:" }, app: structuredClone(defaults) });
const controller = await import("../src/controller.js");
const nodeId = "_node.1:detail~2";
const workflow = { id: "wf", title: "Test", version: 1, nodes: [{ id: nodeId, phase: "P1", executor: { type: "done" } }] };

function controllerFixture() {
  const calls: string[] = [];
  const state = {
    workflowId: "wf", workflowSnapshot: workflow, retryEpoch: 0, originSessionKey: "session:origin",
    nodeStates: { [nodeId]: { status: "failed" } }, currentPhase: "P1", businessStatus: "INIT", activeNodes: [],
    params: {}, workflowData: {}, actionOutputs: {}, auditLog: [], runtimeNodeMeta: {},
  };
  const flow = { flowId: "Flow-1", status: "failed", revision: 3, stateJson: state };
  const deps = {
    sessionKey: "session:origin",
    boundTaskFlow: {
      get: async (id: string) => { calls.push(`get:${id}`); return flow; },
      findLatest: async () => { throw new Error("must not infer flow"); },
      resume: async (params: Record<string, unknown>) => {
        calls.push("native-resume");
        assert.equal(params.expectedRevision, 3);
        assert.equal(JSON.parse(String(params.stateJson)).retryEpoch, 1);
        throw new Error("test stops at native resume");
      },
    },
    chatInject: async () => { throw new Error("must not deliver messages in this test"); },
    executeNode: async () => { throw new Error("must not execute nodes in this test"); },
  } satisfies Pick<ControllerDeps, "sessionKey" | "chatInject" | "executeNode"> & { boundTaskFlow: Partial<ControllerDeps["boundTaskFlow"]> };
  const repo = {
    resumeForRetry: async () => { throw new Error("must not use legacy admission"); },
    resumeRecoveryRetry: async (id, epoch, checkpoint, recovery) => {
      calls.push("admit");
      assert.equal(id, "Flow-1");
      assert.equal(epoch, 1);
      assert.deepEqual(recovery, { nodeId, requestId: "Request_1" });
      assert.equal(JSON.parse(checkpoint).nodeStates[nodeId].status, "pending");
      return "resumed";
    },
  } satisfies Pick<IFlowRunRepository, "resumeForRetry" | "resumeRecoveryRetry">;
  const params = parseCommand(strict);
  assert.equal(params.action, "retry");
  return { calls, flow, state, deps: deps as unknown as ControllerDeps, repo: repo as unknown as IFlowRunRepository, params };
}

test("controller sends the strict correlation and checkpoints the attempt before native resume", async t => {
  const f = controllerFixture();
  controller.setFlowRunRepository(f.repo);
  t.after(() => controller.setFlowRunRepository(null));
  await assert.rejects(controller.handleRetry(f.deps, f.params), /test stops at native resume/);
  assert.deepEqual(f.calls, ["get:Flow-1", "admit", "native-resume"]);
  assert.equal(f.state.retryEpoch, 0, "object-valued runtime checkpoints are not modified in place");
  assert.equal(f.state.nodeStates[nodeId].status, "failed");
});

test("strict controller rejects stale, unbound, aliased, nonfailed, and overridden retries before admission", async t => {
  t.after(() => controller.setFlowRunRepository(null));
  type Fixture = ReturnType<typeof controllerFixture>;
  const cases: [string, (f: Fixture) => void, RegExp][] = [
    ["missing bound run", f => { f.deps.boundTaskFlow.get = async () => null; }, /bound session/],
    ["wrong flow", f => { f.flow.flowId = "flow-1"; }, /original flow/],
    ["wrong session", f => { f.state.originSessionKey = "session:other"; }, /original flow and session/],
    ["missing origin", f => { f.state.originSessionKey = ""; }, /original flow and session/],
    ["stale epoch", f => { f.state.retryEpoch = 1; }, /epoch does not match/],
    ["unsafe next epoch", f => { f.params.recoveryEpoch = Number.MAX_SAFE_INTEGER; }, /recovery-epoch/],
    ["active flow", f => { f.flow.status = "running"; }, /failed flow and failed node/],
    ["active node", f => { f.state.nodeStates[nodeId].status = "running"; }, /failed flow and failed node/],
    ["loop runtime alias", f => { Object.assign(f.state.runtimeNodeMeta, { [nodeId]: { loopId: "loop" } }); }, /aliases/],
    ["fanout origin", f => { Object.assign(f.state, { fanoutOrigin: {} }); }, /managed fanout/],
    ["legacy fanout identity", f => { Object.assign(f.state, { _fanoutIdentity: null }); }, /managed fanout/],
    ["legacy fanout revision", f => { Object.assign(f.state, { _fanoutRevision: 0 }); }, /managed fanout/],
    ["current definition", f => { f.params.useCurrentDef = true; }, /recovery-epoch/],
    ["debug definition", f => { f.params.debug = true; }, /recovery-epoch/],
    ["overrides", f => { f.params.inputOverrides = { x: "y" }; }, /recovery-epoch/],
    ["unbound definition", f => { Reflect.deleteProperty(f.state, "workflowSnapshot"); }, /original workflow definition/],
    ["no repository", () => { controller.setFlowRunRepository(null); }, /recovery-capable flow run repository/],
  ];
  for (const [name, change, expected] of cases) {
    const f = controllerFixture();
    controller.setFlowRunRepository(f.repo);
    change(f);
    await assert.rejects(controller.handleRetry(f.deps, f.params), expected, name);
    assert.ok(f.calls.every(call => call === "get:Flow-1"), name);
  }
});

test("a persistence conflict cannot mutate or resume the runtime flow", async t => {
  const f = controllerFixture();
  f.repo.resumeRecoveryRetry = async () => "conflict";
  controller.setFlowRunRepository(f.repo);
  t.after(() => controller.setFlowRunRepository(null));
  await assert.rejects(controller.handleRetry(f.deps, f.params), /was not admitted/);
  assert.deepEqual(f.calls, ["get:Flow-1"]);
  assert.equal(f.state.retryEpoch, 0);
  assert.equal(f.state.nodeStates[nodeId].status, "failed");
});
