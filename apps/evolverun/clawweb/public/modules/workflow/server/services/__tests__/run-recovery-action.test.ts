// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import type { FlowRunRow } from "../../repositories/flow-run-repository.js";
import { createRunRecoveryActions, RunRecoveryError } from "../run-recovery-action.js";

const RUN = {
  flow_id: "flow-1", workflow_id: "workflow-1", origin_bot_id: "source-bot:owner", status: "failed",
  origin_session_id: "origin-session", origin_session_key: "origin-session", input_json: '{"message":"a fixture task"}', params_json: null, credentials_json: null,
  state_json: JSON.stringify({ originBotId: "source-bot:owner", originSessionId: "origin-session" }),
} as FlowRunRow;
const RETRY = { mode: "retry", flowId: RUN.flow_id, nodeId: "node-1", expectedEpoch: 0, requestId: "request-1" } as const;
const RERUN = { mode: "rerun", flowId: RUN.flow_id, requestId: "request-1" } as const;

function fixture(row: FlowRunRow = RUN, supportsFencedRetry = () => true) {
  const read = vi.fn(async () => row);
  const nodes = vi.fn(async () => [ { id: 1, flow_id: row.flow_id, workflow_id: row.workflow_id, node_id: RETRY.nodeId,
    started_at: 10, status: "failed", attempt: 1 } as never ]);
  const send = vi.fn<Parameters<typeof createRunRecoveryActions>[0]["sendIntervention"]>()
    .mockImplementation(async input => ({ ok: true, messageId: input.messageId, sessionId: input.sessionId ?? "fresh-session" }));
  const actions = createRunRecoveryActions({ flowRunRepo: { findFullByFlowIdStrict: read },
    nodeExecRepo: { findExecutionRecordsByFlowIdStrict: nodes }, sendIntervention: send, supportsFencedRetry });
  return { actions, read, nodes, send };
}

describe("reusable recovery action", () => {
  it("exposes the validated choice, not the message, and dispatches one identical action only once", async () => {
    const { actions, send } = fixture();
    const prepared = await actions.prepare(RETRY);
    expect(prepared).toEqual({ mode: "retry", flowId: RETRY.flowId, nodeId: RETRY.nodeId, requestId: RETRY.requestId, workflowId: "workflow-1", botId: "source-bot:owner", sessionId: "origin-session", lifecycleStage: undefined });
    expect(send).not.toHaveBeenCalled();
    const dispatched = await Promise.all([actions.dispatch(prepared), actions.dispatch(prepared)]);
    expect(dispatched).toEqual(Array(2).fill({ outcome: "accepted", messageId: "request-1", sessionId: "origin-session" }));
    expect(send).toHaveBeenCalledOnce();
    expect(send.mock.calls[0][0].message)
      .toBe("/workflow retry --node node-1 --flowId flow-1 --recovery-epoch 0 --reason cortex-recovery:request-1");
  });

  it("never sends after an ownership change between ACL check and prepare", async () => {
    const { actions, read, send } = fixture();
    const authorized = await actions.getSource(RETRY.flowId);
    read.mockResolvedValueOnce({ ...RUN, origin_bot_id: "source-bot:another" });
    await expect(actions.prepare(RETRY, authorized)).rejects.toMatchObject({ code: "forbidden" });
    expect(send).not.toHaveBeenCalled();
  });

  it("does not dispatch a fabricated or modified prepared action", async () => {
    const { actions, send } = fixture();
    const prepared = await actions.prepare(RERUN);
    await expect(actions.dispatch({ ...prepared, botId: "override:owner" })).rejects.toMatchObject({ code: "bad_request" });
    expect(send).not.toHaveBeenCalled();
  });

  it.each([
    { ok: true, messageId: "request-1" }, { ok: true, messageId: "unrelated", sessionId: "origin-session" },
    { ok: true, messageId: "request-1", sessionId: "different-session" }, { ok: false },
    { ok: false, failureKind: "uncertain" as const },
  ])("keeps an ambiguous receipt uncertain and does not retry: %j", async receipt => {
    const { actions, send } = fixture();
    send.mockResolvedValue(receipt);
    const prepared = await actions.prepare(RETRY);
    for (let i = 0; i < 2; i++) {
      expect(await actions.dispatch(prepared)).toEqual({ outcome: "uncertain", code: "dispatch_uncertain" });
    }
    expect(send).toHaveBeenCalledOnce();
  });

  it("uses the latest failed execution when the admission checkpoint still shows a pending node", async () => {
    const { actions, send } = fixture({ ...RUN, retry_epoch: 1,
      state_json: JSON.stringify({ ...JSON.parse(RUN.state_json!), nodeStates: { "node-1": { status: "pending" } } }) });
    const prepared = await actions.prepare({ ...RETRY, expectedEpoch: 1 });
    expect(await actions.dispatch(prepared)).toMatchObject({ outcome: "accepted" });
    expect(send.mock.calls[0][0].message).toContain("--recovery-epoch 1");
  });

  it("requires independent launch evidence rather than trusting mutable origin columns", async () => {
    const { actions, read, send } = fixture({ ...RUN, state_json: null });
    await expect(actions.prepare(RETRY)).rejects.toMatchObject({ code: "invalid_source" });
    await expect(actions.prepare(RERUN)).rejects.toMatchObject({ code: "invalid_source" });
    read.mockResolvedValue({ ...RUN, state_json: null, credentials_json: JSON.stringify({ BOT_ID: "source-bot", OWNER_ID: "owner" }) });
    await expect(actions.prepare(RETRY)).rejects.toMatchObject({ code: "invalid_source" });
    await expect(actions.prepare(RERUN)).resolves.toMatchObject({ botId: "source-bot:owner" });
    expect(send).not.toHaveBeenCalled();
  });

  it("uses trusted embedded checkpoint evidence for legacy node retry", async () => {
    const { actions } = fixture({ ...RUN, state_json: null, params_json: JSON.stringify({ _clawmind_state: RUN.state_json }) });
    await expect(actions.prepare(RETRY)).resolves.toMatchObject({ botId: "source-bot:owner", sessionId: "origin-session" });
  });

  it("uses only a corroborated native OpenClaw key when the recorded ID was extracted by TaskGuard", async () => {
    const id = "74313981-7237-45c3-a949-a899b959afc2";
    const key = `agent:main:session:${id}:user:owner`;
    const launch = { originBotId: RUN.origin_bot_id, originSessionId: id, originSessionKey: key,
      nodeStates: { [RETRY.nodeId]: { status: "pending" } } };
    const row = { ...RUN, origin_session_id: id, origin_session_key: key, state_json: null,
      params_json: JSON.stringify({ _clawmind_state: JSON.stringify(launch) }) };
    const { actions, read, send } = fixture(row);
    const prepared = await actions.prepare(RETRY);
    expect(prepared.sessionId).toBe(key);
    expect(await actions.dispatch(prepared)).toEqual({ outcome: "accepted", messageId: RETRY.requestId, sessionId: key });
    expect(send.mock.calls[0][0].sessionId).toBe(key);
    read.mockResolvedValueOnce({ ...row, origin_session_key: `agent:main:session:${id}:user:another` });
    await expect(actions.prepare(RETRY)).rejects.toMatchObject({ code: "invalid_source" });
    read.mockResolvedValueOnce({ ...row, origin_session_id: key, params_json: JSON.stringify({ _clawmind_state: { ...launch, originSessionId: key } }) });
    await expect(actions.prepare(RETRY)).resolves.toMatchObject({ sessionId: key });
    expect(send).toHaveBeenCalledOnce();
  });

  it("never dispatches to a default Bot without a valid recorded Bot", async () => {
    const { actions, send } = fixture({ ...RUN, origin_bot_id: null });
    await expect(actions.prepare(RERUN)).rejects.toMatchObject({ code: "invalid_source" });
    await expect(actions.prepare(RETRY)).rejects.toMatchObject({ code: "invalid_source" });
    expect(send).not.toHaveBeenCalled();
  });
});


it("requires host opt-in for the source Bot/stage and rejects a stale batch generation without delivery", async () => {
  const supports = vi.fn(() => false);
  const { actions, send } = fixture({ ...RUN, retry_epoch: 2 }, supports);
  await expect(actions.prepare({ ...RETRY, expectedEpoch: 1 })).rejects.toMatchObject({ code: "not_eligible" });
  await expect(actions.prepare({ ...RETRY, expectedEpoch: 2 })).rejects.toMatchObject({ code: "retry_protocol_unavailable" });
  expect(supports).toHaveBeenCalledWith(RUN.origin_bot_id, undefined);
  expect(send).not.toHaveBeenCalled();
});

it("checks host transport per action without calling the returned sender", async () => {
  const { read, nodes, send } = fixture();
  const resolveSender = vi.fn(async (_run, prepared) => {
    if (prepared.mode === "retry") throw new RunRecoveryError("retry_protocol_unavailable");
    return send;
  });
  const actions = createRunRecoveryActions({ flowRunRepo: { findFullByFlowIdStrict: read },
    nodeExecRepo: { findExecutionRecordsByFlowIdStrict: nodes }, resolveSender });
  const scope = await actions.getSource(RUN.flow_id);
  expect(await actions.getCapabilities(RUN.flow_id, scope)).toEqual({ flowId: RUN.flow_id, rerun: { allowed: true },
    retry: { allowed: false, reason: "retry_protocol_unavailable" } });
  expect(resolveSender.mock.calls.map(([, target]) => target.mode).sort()).toEqual(["rerun", "retry"]);
  expect(send).not.toHaveBeenCalled();

  read.mockResolvedValueOnce({ ...RUN, recovery_launch_origin_digest: null });
  expect(await actions.getCapabilities(RUN.flow_id, scope)).toEqual({ flowId: RUN.flow_id,
    rerun: { allowed: false, reason: "launch_unverified" }, retry: { allowed: false, reason: "launch_unverified" } });
  read.mockResolvedValueOnce({ ...RUN, origin_bot_id: "other-bot:owner" });
  await expect(actions.getCapabilities(RUN.flow_id, scope)).rejects.toMatchObject({ code: "forbidden" });
  expect(resolveSender).toHaveBeenCalledTimes(2);
});
