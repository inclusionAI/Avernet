import { describe, expect, it } from "vitest";
import { bindAssessmentReview, currentAssessmentReviews, parseAssessmentReview, validateAssessmentReviewReference } from "../assessment-review.js";
import type { AgentToolCall } from "../../../../repositories/repair/agent-tool-call-repository.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

async function correctionFixture() {
  const f = fixture();
  f.body.assessmentReview.checks[0].status = "contradicted";
  await recorded(f);
  const fresh = { ...f.call, callId: "fresh" };
  f.task.timeline.push({ event_id: "fresh", kind: "operation", actor: "agent", at_ms: 2, summary: "same millisecond new read", payload: { tool_call_id: "fresh", status: "succeeded" } });
  f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "evidence-fresh", tool_call_id: "fresh" });
  const body = { ...f.body, sourceToolCallId: "fresh", evidenceToolCallIds: ["read", "fresh"], assessmentReview: {
    ...f.body.assessmentReview, checks: [{ ...f.body.assessmentReview.checks[0], status: "supported", evidenceToolCallIds: ["fresh"] }],
    corrections: [{ reviewId: "review", checkIndex: 0, disposition: "rechecked", newCheckIndex: 0,
      reason: "Original requirement was checked against the new actual result", evidenceToolCallIds: ["fresh"] }] } };
  return { ...f, body, get: async (id: string) => id === "fresh" ? fresh : f.call };
}

it.each(["rechecked", "not_required"])("binds explicit %s corrections using a new read, even in the same millisecond", async disposition => {
  const f = await correctionFixture(); f.body.assessmentReview.corrections[0].disposition = disposition;
  const payload = await bindAssessmentReview(f.task, f.body, f.get);
  f.task.timeline.push({ event_id: "corrected", kind: "observation", actor: "agent", at_ms: 3, summary: "correction", payload });
  expect(currentAssessmentReviews(f.task)[0].canConcludeNoRecovery).toBe(true);
});
it.each(["basis", "status", "disposition", "index", "newIndex", "duplicate", "unknownField"])("rejects malformed typed correction %s", async kind => {
  const f = await correctionFixture();
  // Deliberately malformed wire values exercise runtime validation, not the TS model.
  const r = f.body.assessmentReview as unknown as Record<string, any>;
  if (kind === "basis") r.basis = ["completion"];
  if (kind === "status") r.checks[0].status = ["supported"];
  if (kind === "disposition") r.corrections[0].disposition = ["unresolved"];
  if (kind === "index") r.corrections[0].checkIndex = true;
  if (kind === "newIndex") r.corrections[0].newCheckIndex = 1;
  if (kind === "duplicate") r.corrections.push({ ...r.corrections[0] });
  if (kind === "unknownField") r.corrections[0].hidden = true;
  await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow();
});
it.each(["old-only", "wrong-object", "wrong-execution", "wrong-actor", "old-supported", "old-policy", "missing-top-reference", "latest-only-in-correction", "feedback"])("rejects unusable correction provenance: %s", async kind => {
  const f = await correctionFixture();
  const old = f.task.timeline.find(event => event.event_id === "review")!;
  const prior = old.payload.assessmentReview as Record<string, any>;
  if (kind === "old-only") f.body.assessmentReview.corrections[0].evidenceToolCallIds = ["read"];
  if (kind === "wrong-object") prior.object.messageId = "other";
  if (kind === "wrong-execution") old.payload.reviewExecutionId = "other";
  if (kind === "wrong-actor") old.actor = "service";
  if (kind === "old-supported") prior.checks[0].status = "supported";
  if (kind === "old-policy") prior.basis = "non_intervention";
  if (kind === "missing-top-reference") { f.body.evidenceToolCallIds = ["fresh"]; f.body.assessmentReview.corrections[0].evidenceToolCallIds.push("read"); }
  if (kind === "latest-only-in-correction") f.body.assessmentReview.checks[0].evidenceToolCallIds = ["read"];
  if (kind === "feedback") Object.assign(f.task, { ownerRequest: { feedback: { atMs: 2 } } });
  await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow();
});
it.each(["completion", "non_intervention"])("retains an unresolved correction without asserting recovery (%s)", async basis => {
  const f = await correctionFixture();
  f.body.assessmentReview.basis = basis;
  f.body.assessmentReview.corrections[0].disposition = "unresolved";
  delete (f.body.assessmentReview.corrections[0] as Partial<typeof f.body.assessmentReview.corrections[0]>).newCheckIndex;
  if (basis === "non_intervention") Object.assign(f.body.assessmentReview, { policy: { condition: "The user requires waiting before the blocked operation", evidenceToolCallIds: ["fresh"] } });
  const payload = await bindAssessmentReview(f.task, f.body, f.get);
  f.task.timeline.push({ event_id: "corrected", kind: "observation", actor: "agent", at_ms: 3, summary: "preserved issue", payload });
  expect(currentAssessmentReviews(f.task)[0].canConcludeNoRecovery).toBe(basis === "non_intervention");
  const report = { decision: "no_recovery_needed", evidence_ids: ["evidence-read", "evidence-fresh"], assessment_review_id: "corrected" };
  if (basis === "non_intervention") {
    expect(() => validateAssessmentReviewReference(f.task, report)).not.toThrow(); // Debug does not declare classification.
    expect(() => validateAssessmentReviewReference(f.task, { ...report, no_recovery_reason: "policy_excluded" })).not.toThrow();
    expect(() => validateAssessmentReviewReference(f.task, { ...report, no_recovery_reason: "diagnosis_unfounded" })).toThrow();
    expect(() => validateAssessmentReviewReference(f.task, { ...report, no_recovery_reason: "self_recovered" })).toThrow();
  }
});

it.each([false, true])("isolates the prior review's Owner-feedback scope independently of fresh evidence (%s)", async currentScope => {
  const f = await correctionFixture();
  const prior = f.task.timeline.find(event => event.event_id === "review")!;
  prior.at_ms = currentScope ? 12 : 2;
  (f.call.result as Record<string, unknown>).recorded_at_ms = currentScope ? 11 : 1;
  f.task.timeline.find(event => event.event_id === "fresh")!.at_ms = 13;
  Object.assign(f.task, { ownerRequest: { feedback: { atMs: 10 } } });
  f.body.evidenceToolCallIds = ["fresh"];
  const fresh = { ...f.call, callId: "fresh", result: { ...(f.call.result as Record<string, unknown>), recorded_at_ms: 13 } };
  const get = async (id: string) => id === "fresh" ? fresh : f.call;
  if (currentScope) await expect(bindAssessmentReview(f.task, f.body, get)).resolves.toHaveProperty("reviewWatermark");
  else await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("当前 Owner 反馈后的真实争议");
});

it.each([0, 1])("rechecked target %s must itself cite a new read, with old context still allowed", async newCheckIndex => {
  const f = await correctionFixture();
  const target = { ...f.body.assessmentReview.checks[0], evidenceToolCallIds: ["read"] };
  const unrelated = { ...f.body.assessmentReview.checks[0], requirement: "A separate supported requirement", evidenceToolCallIds: ["fresh"] };
  f.body.assessmentReview.checks = newCheckIndex === 0 ? [target, unrelated] : [unrelated, target];
  f.body.assessmentReview.corrections[0].newCheckIndex = newCheckIndex;
  await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("目标核查项本身");
  target.evidenceToolCallIds.push("fresh");
  await expect(bindAssessmentReview(f.task, f.body, f.get)).resolves.toHaveProperty("reviewWatermark");
});

it("binds each rechecked target after its own disputed finding, not the earliest dispute", async () => {
  const f = await correctionFixture();
  const oldSecond = structuredClone(f.body);
  oldSecond.assessmentReview.checks[0].status = "contradicted";
  delete (oldSecond.assessmentReview as Partial<typeof oldSecond.assessmentReview>).corrections;
  const payload = await bindAssessmentReview(f.task, oldSecond, f.get);
  f.task.timeline.push({ event_id: "second-review", kind: "observation", actor: "agent", at_ms: 3, summary: "second disputed finding", payload });
  const freshSecond = { ...await f.get("fresh"), callId: "fresh-second" };
  f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "evidence-fresh-second", tool_call_id: "fresh-second" });
  f.task.timeline.push({ event_id: "fresh-second", kind: "operation", actor: "agent", at_ms: 4, summary: "after both findings", payload: { tool_call_id: "fresh-second", status: "succeeded" } });
  const get = async (id: string) => id === "fresh-second" ? freshSecond : f.get(id);
  f.body.sourceToolCallId = "fresh-second";
  f.body.evidenceToolCallIds.push("fresh-second");
  f.body.assessmentReview.checks[0].evidenceToolCallIds = ["fresh-second"];
  f.body.assessmentReview.checks.push({ ...f.body.assessmentReview.checks[0], evidenceToolCallIds: ["fresh"] });
  f.body.assessmentReview.corrections[0].evidenceToolCallIds = ["fresh-second"];
  f.body.assessmentReview.corrections.push({ ...f.body.assessmentReview.corrections[0], reviewId: "second-review", newCheckIndex: 1 });
  await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("目标核查项本身");
  f.body.assessmentReview.checks[1].evidenceToolCallIds.push("fresh-second");
  await expect(bindAssessmentReview(f.task, f.body, get)).resolves.toHaveProperty("reviewWatermark");
});

function fixture(engine = "OC") {
  const task = { taskId: "task", phase: "assess", execution: { executionId: "execution" },
    request: { session_id: "original", session_key: "original", trace_id: engine === "TE" ? "trace" : undefined, target: { engine } },
    timeline: [{ event_id: "read", kind: "operation", payload: { tool_call_id: "read", status: "succeeded" } }],
    evidence: [{ evidence_id: "evidence-read", tool_call_id: "read", source: engine === "TE" ? "trajectory_read" : "session_read" }] } as unknown as RecoveryStoredTask;
  const call = { taskId: "task", executionId: "execution", callId: "read", toolName: engine === "TE" ? "trajectory_read" : "session_read",
    status: "succeeded", isWrite: false, result: engine === "TE" ? { read_scope: "content", trace: { traceId: "trace", sessionId: "original" },
      content: "part of actual output", observation_id: "event", next_content_offset: 10 } :
      { session_id: "original", messages: [{ line_no: 14, record: { uuid: "message", message: { role: "assistant", content: [{ type: "text", text: "visible deliverable" }] } } }] } } as AgentToolCall;
  const body = { sourceToolCallId: "read", evidenceToolCallIds: ["read"], conclusionZh: "核实当前对象",
    assessmentReview: { object: engine === "TE" ? { traceId: "trace" } : { messageId: "message" },
      checks: [{ requirement: "原用户所需结果", observation: "实际内容及适用合同", status: "supported", evidenceToolCallIds: ["read"] }], basis: "completion" } };
  const get = async (_id: string) => call;
  return { task, call, body, get };
}
async function recorded(f = fixture()) {
  const payload = await bindAssessmentReview(f.task, f.body, f.get);
  f.task.timeline.push({ event_id: "review", kind: "observation", actor: "agent", at_ms: 2, summary: "public finding", payload });
  return f;
}

describe("assessment review provenance and freshness", () => {
  it("consumes a current review without requiring another model check; legacy submissions stay valid", async () => {
    const { task } = await recorded();
    expect(currentAssessmentReviews(task)).toEqual([{ reviewId: "review", basis: "completion", canConcludeNoRecovery: true, sourceEvidenceId: "evidence-read", evidenceIds: ["evidence-read"] }]);
    expect(() => validateAssessmentReviewReference(task, { decision: "no_recovery_needed", evidence_ids: ["evidence-read"], assessment_review_id: "review" })).not.toThrow();
    expect(() => validateAssessmentReviewReference(task, { decision: "no_recovery_needed", evidence_ids: ["evidence-read"] })).not.toThrow();
    expect(() => validateAssessmentReviewReference(task, { decision: "no_recovery_needed", evidence_ids: [], assessment_review_id: "review" })).toThrow();
  });
  it.each(["execution", "owner", "read"])("invalidates a review after %s changes", async change => {
    const { task } = await recorded();
    if (change === "execution") task.execution!.executionId = "new";
    if (change === "owner") task.requiresFreshObservation = true;
    if (change === "read") {
      task.evidence.push({ ...task.evidence[0], evidence_id: "new-evidence", tool_call_id: "new-read" });
      task.timeline.push({ event_id: "new", at_ms: 3, actor: "agent", kind: "operation", summary: "new read", payload: { tool_call_id: "new-read", status: "succeeded" } });
    }
    expect(currentAssessmentReviews(task)).toEqual([]);
    expect(() => validateAssessmentReviewReference(task, { decision: "no_recovery_needed", evidence_ids: ["evidence-read"], assessment_review_id: "review" })).toThrow();
  });
  it("rejects an older conclusion when another source registers a conflicting finding at the same watermark", async () => {
    const f = fixture();
    f.task.execution!.ccSessionId = "review-session";
    f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "evidence-second", tool_call_id: "second" });
    f.task.timeline.push({ ...f.task.timeline[0], event_id: "second", payload: { tool_call_id: "second", status: "succeeded" } });
    const get = async (id: string) => ({ ...f.call, callId: id });
    f.body.evidenceToolCallIds.push("second");
    f.body.assessmentReview.checks[0].evidenceToolCallIds.push("second");
    const first = await bindAssessmentReview(f.task, structuredClone(f.body), get);
    f.task.timeline.push({ event_id: "first", kind: "observation", actor: "agent", at_ms: 2, summary: "supported", payload: first });
    f.body.sourceToolCallId = "second";
    f.body.assessmentReview.checks[0].status = "contradicted";
    Object.assign(f.body.assessmentReview, { basis: "non_intervention",
      policy: { condition: "permitted", evidenceToolCallIds: ["second"] } });
    const last = await bindAssessmentReview(f.task, f.body, get);
    expect(last.reviewWatermark).toEqual(first.reviewWatermark);
    f.task.timeline.push({ event_id: "last", kind: "observation", actor: "agent", at_ms: 2, summary: "policy", payload: last });
    expect(currentAssessmentReviews(f.task).map(review => review.reviewId)).toEqual(["last"]);
    expect(() => validateAssessmentReviewReference(f.task, { decision: "no_recovery_needed", no_recovery_reason: "diagnosis_unfounded",
      evidence_ids: ["evidence-read", "evidence-second"], assessment_review_id: "first" })).toThrow();
  });

  it("does not expire on unrelated timeline activity", async () => {
    const { task } = await recorded();
    task.timeline.push({ event_id: "heartbeat", at_ms: 3, actor: "service", kind: "execution", summary: "heartbeat", payload: {} });
    expect(currentAssessmentReviews(task)).toHaveLength(1);
  });
  it.each(["task", "execution", "object", "session", "write", "failed"])("rejects forged or unusable %s", async kind => {
    const f = fixture();
    if (kind === "task") f.call.taskId = "other";
    if (kind === "execution") f.call.executionId = "other";
    if (kind === "object") f.body.assessmentReview.object = { messageId: "absent" };
    if (kind === "session") (f.call.result as Record<string, unknown>).session_id = "other";
    if (kind === "write") f.call.isWrite = true;
    if (kind === "failed") f.call.status = "failed";
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow();
  });
  it.each([false, true])("binds TE trace content, with optional observation and partial content (%s)", async observation => {
    const f = fixture("TE");
    if (observation) Object.assign(f.body.assessmentReview.object, { observationId: "event" });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).resolves.toHaveProperty("reviewExecutionId", "execution");
    Object.assign(f.body.assessmentReview.object, { observationId: "wrong" });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow();
  });
  it("rejects a trace index as proof of the output object", async () => {
    const f = fixture("TE"); (f.call.result as Record<string, unknown>).read_scope = "traces";
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("sourceToolCallId 必须引用包含核查对象正文");
  });
  it("accepts the cited content receipt after correcting an index source", async () => {
    const f = fixture("TE");
    const content = { ...f.call, callId: "content" };
    f.call = { ...f.call, result: { read_scope: "observations", trace: { traceId: "trace" }, observations: [] } };
    f.task.evidence.push({ evidence_id: "evidence-content", tool_call_id: "content", source: "trajectory_read", location: "", excerpt: "" });
    f.task.timeline.push({ event_id: "content", at_ms: 2, actor: "agent", kind: "operation", summary: "read original body", payload: { tool_call_id: "content", status: "succeeded" } });
    f.body.evidenceToolCallIds.push("content");
    f.body.assessmentReview.checks[0].evidenceToolCallIds.push("content");
    const get = async (id: string) => id === "content" ? content : f.call;
    await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("轨迹目录不能作为正文来源");
    f.body.sourceToolCallId = "content";
    await expect(bindAssessmentReview(f.task, f.body, get)).resolves.toHaveProperty("reviewExecutionId", "execution");
  });
  it.each(["contradicted", "unknown"])("distinguishes completion from explicit non-intervention with %s findings", async status => {
    const f = fixture(); f.body.assessmentReview.checks[0].status = status;
    const done = await recorded(f); expect(currentAssessmentReviews(done.task)[0].canConcludeNoRecovery).toBe(false);
    const policy = fixture(); policy.body.assessmentReview.checks[0].status = status;
    policy.body.assessmentReview.basis = "non_intervention";
    await expect(bindAssessmentReview(policy.task, policy.body, policy.get)).rejects.toThrow();
    Object.assign(policy.body.assessmentReview, { policy: { condition: "原用户明确要求等待确认，未授权下一步", evidenceToolCallIds: ["read"] } });
    expect(currentAssessmentReviews((await recorded(policy)).task)).toHaveLength(1);
  });
});


it.each(["self_recovered", "self_recovered_before_diagnosis", "self_recovered_time_unknown"])("does not use policy evidence to assert %s", async reason => {
  const f = fixture(); f.body.assessmentReview.basis = "non_intervention";
  Object.assign(f.body.assessmentReview, { policy: { condition: "允许保留局部问题", evidenceToolCallIds: ["read"] } });
  const { task } = await recorded(f);
  expect(() => validateAssessmentReviewReference(task, { decision: "no_recovery_needed", evidence_ids: ["evidence-read"],
    no_recovery_reason: reason, assessment_review_id: "review" })).toThrow();
});


it.each(["runtime_inspect", "logs_search"])("expires a review when new %s evidence arrives", async source => {
  const { task } = await recorded();
  task.evidence.push({ ...task.evidence[0], source, evidence_id: "new-evidence", tool_call_id: "new" });
  task.timeline.push({ event_id: "new", at_ms: 3, actor: "agent", kind: "operation", summary: "new remote evidence",
    payload: { tool_call_id: "new", status: "succeeded" } });
  expect(currentAssessmentReviews(task)).toEqual([]);
});
it("cannot re-stamp pre-feedback evidence with a new watermark", async () => {
  const f = fixture();
  Object.assign(f.task, { ownerRequest: { feedback: { atMs: 100, text: "已处理", userId: "owner" } } });
  (f.call.result as Record<string, unknown>).recorded_at_ms = 99;
  await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("旧读取");
  (f.call.result as Record<string, unknown>).recorded_at_ms = 101;
  await expect(bindAssessmentReview(f.task, f.body, f.get)).resolves.toHaveProperty("reviewWatermark");
});


it.each(["session_read", "trajectory_read", "runtime_inspect", "logs_search"])("cannot re-stamp old evidence after a newer %s read", async toolName => {
  const f = await recorded();
  const latest = { ...f.call, callId: "latest", toolName };
  f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "latest-evidence", tool_call_id: "latest", source: toolName });
  f.task.timeline.push({ event_id: "latest", kind: "operation", actor: "agent", at_ms: 3, summary: "current remote read",
    payload: { raw_tool_call_id: "latest", status: "succeeded" } });
  const get = async (id: string) => id === "latest" ? latest : f.call;
  expect(currentAssessmentReviews(f.task)).toEqual([]);
  await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("最新现场");
  f.body.evidenceToolCallIds.push("latest");
  await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("最新现场"); // A supporting list alone is not a checked finding.
  f.body.assessmentReview.checks[0].evidenceToolCallIds.push("latest");
  const payload = await bindAssessmentReview(f.task, f.body, get);
  f.task.timeline.push({ event_id: "new-review", kind: "observation", actor: "agent", at_ms: 4, summary: "current finding", payload });
  expect(currentAssessmentReviews(f.task).map(item => item.reviewId)).toEqual(["new-review"]);
  f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "r3", tool_call_id: "r3", source: toolName });
  f.task.timeline.push({ event_id: "r3", kind: "operation", actor: "agent", at_ms: 5, summary: "concurrent read", payload: { tool_call_id: "r3", status: "succeeded" } });
  expect(currentAssessmentReviews(f.task)).toEqual([]);
  await expect(bindAssessmentReview(f.task, f.body, get)).rejects.toThrow("最新现场");
});

it("binds the latest read without requiring over twenty historical pages or unrelated activity", async () => {
  const f = fixture();
  for (let n = 0; n < 25; n++) {
    f.task.evidence.push({ ...f.task.evidence[0], evidence_id: `page-evidence-${n}`, tool_call_id: `page-${n}` });
    f.task.timeline.push({ event_id: `page-${n}`, kind: "operation", actor: "agent", at_ms: n + 2, summary: "page read",
      payload: { tool_call_id: `page-${n}`, status: "succeeded" } });
  }
  f.task.timeline.push({ event_id: "heartbeat", kind: "execution", actor: "service", at_ms: 30, summary: "heartbeat", payload: {} });
  f.task.evidence.push({ ...f.task.evidence[0], evidence_id: "knowledge", tool_call_id: "knowledge", source: "knowledge_read" });
  f.task.timeline.push({ event_id: "knowledge", kind: "operation", actor: "agent", at_ms: 31, summary: "handbook", payload: { tool_call_id: "knowledge", status: "succeeded" } });
  f.body.evidenceToolCallIds.push("page-24");
  f.body.assessmentReview.basis = "non_intervention";
  Object.assign(f.body.assessmentReview, { policy: { condition: "当前仍按用户要求等待确认", evidenceToolCallIds: ["page-24"] } });
  await expect(bindAssessmentReview(f.task, f.body, async id => ({ ...f.call, callId: id }))).resolves.toHaveProperty("reviewWatermark");
});

describe("independent review progress", () => {
  const resolution = { decision: "no_recovery_needed", no_recovery_reason: "diagnosis_unfounded", final_summary: "Verified result" };

  it("uses the final report limit in UTF-16 units when registering a decision", () => {
    const body = fixture().body.assessmentReview;
    const summary = "🙂".repeat(1000);
    const review = { ...body, resolution: { ...resolution, final_summary: summary } };
    expect(parseAssessmentReview(review).resolution?.final_summary).toBe(summary);
    review.resolution.final_summary += "a";
    expect(() => parseAssessmentReview(review)).toThrow();
  });

  it("keeps partial checks in the ledger without allowing a final assessment", async () => {
    const f = fixture();
    Object.assign(f.body.assessmentReview, { partial: true });
    await recorded(f);
    expect(currentAssessmentReviews(f.task)).toEqual([]);
    expect(() => validateAssessmentReviewReference(f.task, { ...resolution, assessment_review_id: "review", evidence_ids: ["evidence-read"] })).toThrow();
  });

  it("pins the saved decision to its reason, timing and current read", async () => {
    const f = fixture();
    Object.assign(f.task, { interventionStatus: "none", noRecoveryReadFacts: [
      { callId: "read", source: "session_read", sessionId: "original", hasOutput: true }] });
    const result = { ...resolution, no_recovery_reason: "self_recovered", self_recovery_timing: "unknown" };
    Object.assign(f.body.assessmentReview, { resolution: result });
    await recorded(f);
    const report = { ...result, assessment_review_id: "review", evidence_ids: ["evidence-read"] };
    expect(() => validateAssessmentReviewReference(f.task, report)).not.toThrow();
    expect(() => validateAssessmentReviewReference(f.task, { ...report, self_recovery_timing: "during_check" })).toThrow();
    f.task.requiresFreshObservation = true;
    expect(() => validateAssessmentReviewReference(f.task, report)).toThrow();
  });

  it.each(["partial", "missingTiming", "contradiction", "unknownField", "noPolicy"])("rejects invalid saved resolution %s", async issue => {
    const f = fixture();
    const result = { ...resolution };
    if (issue === "partial") Object.assign(f.body.assessmentReview, { partial: true });
    if (issue === "missingTiming") result.no_recovery_reason = "self_recovered";
    if (issue === "contradiction") f.body.assessmentReview.checks[0].status = "contradicted";
    if (issue === "unknownField") Object.assign(result, { hidden: "extra" });
    if (issue === "noPolicy") result.no_recovery_reason = "policy_allowed_nonblocking";
    Object.assign(f.body.assessmentReview, { resolution: result });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow();
  });
});

describe("recovery checkpoint boundaries", () => {
  const resolution = { decision: "no_recovery_needed", no_recovery_reason: "diagnosis_unfounded", final_summary: "Done" };

  it("rejects an impossible accumulation before saving the next batch", async () => {
    const f = fixture();
    const checks = (first: number, count: number) => Array.from({ length: count }, (_, index) => ({
      ...f.body.assessmentReview.checks[0], requirement: "task-" + (index + first) }));
    Object.assign(f.body.assessmentReview, { partial: true, checks: checks(0, 7) });
    await recorded({ ...f, body: structuredClone(f.body) });
    f.task.timeline.push({ ...f.task.timeline[0], event_id: "next-read" });
    f.body.assessmentReview.checks = checks(7, 6);
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("超出最终核查容量");
    f.body.assessmentReview.checks = checks(7, 5);
    await expect(bindAssessmentReview(f.task, f.body, f.get)).resolves.toHaveProperty("reviewWatermark");
  });

  it("will not accept more unresolved disputes than one correction can address", async () => {
    const f = fixture();
    f.body.assessmentReview.checks[0].status = "unknown";
    await recorded(f);
    const prior = f.task.timeline[1];
    for (let i = 0; i < 11; i++) f.task.timeline.push({ ...prior, event_id: String(i) });
    f.task.timeline.push({ event_id: "later", kind: "operation", actor: "agent", at_ms: 7,
      summary: "new evidence", payload: { tool_call_id: "read", status: "succeeded" } });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("补正容量");
  });

  it("excludes initial findings from the independent review capacity", async () => {
    const f = fixture();
    f.task.execution!.ccSessionId = "initial";
    f.body.assessmentReview.checks[0].status = "unknown";
    await recorded(f);
    const prior = f.task.timeline[1];
    for (let i = 0; i < 11; i++) f.task.timeline.push({ ...prior, event_id: String(i) });
    f.task.execution!.ccSessionId = "independent";
    f.task.timeline.push({ ...f.task.timeline[0], event_id: "fresh" });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).resolves.toHaveProperty("reviewSessionId", "independent");
  });

  it("cannot save or report a retained contradiction as an unfounded diagnosis", async () => {
    const f = fixture();
    Object.assign(f.task, { interventionStatus: "none" });
    f.body.assessmentReview.checks[0].status = "contradicted";
    Object.assign(f.body.assessmentReview, { basis: "non_intervention",
      policy: { condition: "allowed exception", evidenceToolCallIds: ["read"] } });
    await recorded(f);
    expect(() => validateAssessmentReviewReference(f.task, { ...resolution, assessment_review_id: "review",
      evidence_ids: ["evidence-read"] })).toThrow();
    Object.assign(f.body.assessmentReview, { resolution });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("结案决定");
  });

  it("checks the same known failure before saving a decision as on report", async () => {
    const f = fixture();
    Object.assign(f.task.request, { fault_at_ms: 10 });
    Object.assign(f.task, { interventionStatus: "none", noRecoveryReadFacts: [{ source: "session_read", sessionId: "original",
      events: [{ identity: "failure", atMs: 10, failed: true }], callId: "read", hasOutput: false }] });
    Object.assign(f.body.assessmentReview, { resolution });
    await expect(bindAssessmentReview(f.task, f.body, f.get)).rejects.toThrow("明确失败");
  });
});
