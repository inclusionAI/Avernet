// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import type { FlowRunRow } from "../../repositories/flow-run-repository.js";
import { createRunRecoveryActions, RunRecoveryError, type RecoverySender } from "../run-recovery-action.js";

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

  it("checks corroborated BaaS-managed and unsupported session shapes without resolving a sender", async () => {
    const read = vi.fn(async () => RUN);
    const resolveSender = vi.fn();
    const actions = createRunRecoveryActions({ flowRunRepo: { findFullByFlowIdStrict: read }, nodeExecRepo: null,
      deliveryMode: "openclaw-message", resolveSender });
    const scope = await actions.getSource(RETRY.flowId);
    const sessionId = "74313981-7237-45c3-a949-a899b959afc2";
    const managedKey = `agent:main:session:${sessionId}:user:fixture`;
    const bcsKey = "agent:main:bcs_grp_fixture:0123abcd";
    function setSession(key: string) {
      read.mockResolvedValue({ ...RUN, origin_session_id: sessionId, origin_session_key: key,
        state_json: JSON.stringify({ originBotId: RUN.origin_bot_id, originSessionId: sessionId, originSessionKey: key }) });
    }
    setSession(managedKey);
    expect(await actions.inspectRetrySource?.(RETRY.flowId, scope)).toBeUndefined();
    setSession(bcsKey);
    expect(await actions.inspectRetrySource?.(RETRY.flowId, scope)).toBe("invalid_original_route");
    expect(resolveSender).not.toHaveBeenCalled();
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

describe("host-selected fresh OpenClaw conversation", () => {
  const row = { ...RUN, engine: "openclaw", root_flow_id: null, parent_flow_id: null,
    origin_session_key: null, origin_session_id: null, recovery_launch_origin_digest: null,
    credentials_json: JSON.stringify({ BOT_ID: "source-bot", OWNER_ID: "owner", CLIENT_ID: "fixture-device", BOT_TYPE: "service", STAGE: "verify" }) };
  const scope = { workflowId: row.workflow_id, originBotId: row.origin_bot_id };
  function host(overrides: Partial<FlowRunRow> = {}) {
    const { read, nodes } = fixture({ ...row, ...overrides });
    const send = vi.fn<RecoverySender>(async ({ messageId }) => ({ ok: true, messageId, sessionId: "new-session" }));
    const resolveSender = vi.fn(async () => send);
    const actions = createRunRecoveryActions({ deliveryMode: "openclaw-message", retryInNewSession: true, resolveSender,
      flowRunRepo: { findFullByFlowIdStrict: read }, nodeExecRepo: { findExecutionRecordsByFlowIdStrict: nodes },
      facadeRepo: { findByWorkflowId: vi.fn().mockResolvedValue([{ command: "fixture" }]) } });
    return { actions, read, resolveSender, send, nodes };
  }

  it("inspects persisted evidence without resolving a sender; strict evidence errors block the source", async () => {
    const { actions, resolveSender, read } = host();
    expect(actions.retryInNewSession).toBe(true);
    expect(await actions.inspectRetrySource!(RETRY.flowId, scope)).toBeUndefined();
    read.mockRejectedValueOnce(new RunRecoveryError("invalid_source"));
    expect(await actions.inspectRetrySource!(RETRY.flowId, scope)).toBe("invalid_original_route");
    expect(read.mock.calls).toEqual(Array(2).fill([RETRY.flowId, { forBotRecovery: true }]));
    expect(resolveSender).not.toHaveBeenCalled();
  });

  it.each([RETRY, RERUN])("dispatches $mode once with the proven Bot and without an old session", async input => {
    const { actions, read, resolveSender, send } = host({ input_json: '{"command":"/fixture run workflow-1 --city Paris"}', params_json: '{"city":"Paris"}' });
    const prepared = await actions.prepare(input, scope);
    expect(prepared).toMatchObject({ mode: input.mode, sessionId: null, retryInNewSession: true, botId: scope.originBotId, lifecycleStage: "verify" });
    expect(read).toHaveBeenCalledExactlyOnceWith(input.flowId, { forBotRecovery: true });
    expect(resolveSender).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ credentials_json: row.credentials_json }), prepared);
    const result = { outcome: "sent", messageId: input.requestId, sessionId: "new-session" };
    expect(await Promise.all([actions.dispatch(prepared), actions.dispatch(prepared)])).toEqual([result, result]);
    expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId: null, requireExplicitAcknowledgement: true,
      retryTransientErrors: false, message: input.mode === "retry" ? "/workflow retry --flowId flow-1 --node node-1" : "/workflow run workflow-1 --city Paris" }));
  });

  it.each([RETRY, RERUN])("never replays an unconfirmed $mode or accepts a known old session", async input => {
    const { actions, send } = host();
    for (const receipt of [{ ok: true, messageId: "another", sessionId: "new-session" }, { ok: true, messageId: input.requestId },
      { ok: true, messageId: input.requestId, sessionId: "agent:main:cron:job" },
      { ok: true, messageId: input.requestId, sessionId: "origin-session" }]) {
      send.mockClear().mockResolvedValueOnce(receipt);
      const prepared = await actions.prepare(input, scope);
      const uncertain = { outcome: "uncertain", code: "dispatch_uncertain" };
      expect(await Promise.all([actions.dispatch(prepared), actions.dispatch(prepared)])).toEqual([uncertain, uncertain]);
      expect(send).toHaveBeenCalledOnce();
    }
  });

  it("rejects a managed alias for the previous bare session ID", async () => {
    const id = "74313981-7237-45c3-a949-a899b959afc2";
    const { actions, send } = host({ origin_session_id: id });
    send.mockResolvedValueOnce({ ok: true, messageId: RETRY.requestId, sessionId: `agent:main:session:${id}:user:owner` });
    expect(await actions.dispatch(await actions.prepare(RETRY))).toEqual({ outcome: "uncertain", code: "dispatch_uncertain" });
  });

  it.each([RETRY, RERUN])("never resolves a sender for $mode on invalid journal, identity or scope", async input => {
    const { actions, read, resolveSender } = host();
    read.mockRejectedValueOnce(new RunRecoveryError("invalid_source"));
    await expect(actions.prepare(input, scope)).rejects.toMatchObject({ code: "invalid_source" });
    read.mockResolvedValueOnce({ ...row, origin_bot_id: "else:owner" });
    await expect(actions.prepare(input, scope)).rejects.toMatchObject({ code: "forbidden" });
    read.mockResolvedValueOnce({ ...row, credentials_json: "{}" });
    await expect(actions.prepare(input, scope)).rejects.toMatchObject({ code: "invalid_source" });
    expect(resolveSender).not.toHaveBeenCalled();
  });

  it("awaits the batch ticket check on the exact prepared row before resolving the sender", async () => {
    const { actions, resolveSender } = host();
    const changed = new Error("source changed");
    const checkSource = vi.fn(async () => { throw changed; });
    await expect(actions.prepare(RETRY, scope, checkSource)).rejects.toBe(changed);
    expect(checkSource).toHaveBeenCalledExactlyOnceWith(row);
    expect(resolveSender).not.toHaveBeenCalled();
  });

  it("still requires the displayed epoch and latest exact failed execution, not an older failure", async () => {
    const { actions, read, nodes, resolveSender } = host();
    for (const retry_epoch of [null, 1, -1, Number.MAX_SAFE_INTEGER]) {
      read.mockResolvedValueOnce({ ...row, retry_epoch });
      await expect(actions.prepare(RETRY, scope)).rejects.toMatchObject({ code: "not_eligible" });
    }
    const failed = { flow_id: row.flow_id, workflow_id: row.workflow_id, node_id: RETRY.nodeId, status: "failed" };
    for (const latest of [{ ...failed, status: "succeeded" }, { ...failed, workflow_id: "another-workflow" }]) {
      nodes.mockResolvedValueOnce([latest, failed] as never[]);
      await expect(actions.prepare(RETRY, scope)).rejects.toMatchObject({ code: "not_eligible" });
    }
    await expect(actions.prepare({ ...RETRY, nodeId: "__proto__" })).rejects.toMatchObject({ code: "bad_request" });
    read.mockResolvedValueOnce({ ...row, state_json: JSON.stringify({ runtimeNodeMeta: { [RETRY.nodeId]: {} } }) });
    await expect(actions.prepare(RETRY, scope)).rejects.toMatchObject({ code: "not_eligible" });
    expect(resolveSender).not.toHaveBeenCalled();
  });

  it.each([{ input_json: null, params_json: null }, { input_json: '{"fileCount":1,"message":"missing file"}' },
    { input_json: '{"command":"/workflow run another-workflow"}' },
    { input_json: '{"command":"/workflow run workflow-1"}', params_json: '{"city":"Paris"}' }])(
    "does not rerun an incomplete or misdirected launch: %j", async overrides => {
      const { actions, resolveSender } = host(overrides);
      await expect(actions.prepare(RERUN, scope)).rejects.toMatchObject({ code: "invalid_source" });
      expect(resolveSender).not.toHaveBeenCalled();
    });

  it("rejects a misconfigured fresh host before any reads or sends", () => {
    const send = vi.fn();
    for (const transport of [{ sendIntervention: send }, { resolveSender: send }]) {
      // Untyped host configuration must obey the same rule as TypeScript callers.
      expect(() => createRunRecoveryActions({ flowRunRepo: null, nodeExecRepo: null,
        retryInNewSession: true, ...transport } as never)).toThrow("requires an OpenClaw message sender resolver");
    }
    expect(send).not.toHaveBeenCalled();
  });

  it("ignores client mode flags on a legacy host and keeps its repository calls unchanged", async () => {
    const { actions, read } = fixture();
    const input = { ...RETRY, retryInNewSession: true };
    const prepared = await actions.prepare(input);
    expect(prepared.sessionId).toBe(RUN.origin_session_id);
    expect(prepared).not.toHaveProperty("retryInNewSession");
    expect(actions).not.toHaveProperty("retryInNewSession");
    expect(read).toHaveBeenCalledExactlyOnceWith(RETRY.flowId);
  });
});
