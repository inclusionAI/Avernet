import { expect, it } from "vitest";
import type { RecoveryRequest } from "../contracts.js";
import type { RecoveryTimelineEvent } from "../task-contracts.js";
import { bootstrapRequest, bootstrapCreatedEvent } from "../bootstrap-context.js";

it("does not expose legacy diagnosis copies in created summaries or payloads", () => {
  const diagnosis = "WRONG_DIAGNOSIS_COPY";
  const request: RecoveryRequest = { event_id: "original", delivery_key: "delivery", tc_fault_label: null,
    diagnosis, target: { bot_id: "bot", entity_id: "owner", env: "prod", engine: "OC",
      runtime_identity: { stage: "online", version: "V7" } }, session_key: "session", fault_at_ms: 1000 };
  const event: RecoveryTimelineEvent = { event_id: "created", at_ms: 1234, kind: "created", actor: "service",
    summary: diagnosis, payload: { request, diagnosis, nested: { diagnosis }, initial_intervention: "agent" } };
  const original = structuredClone({ request, event });
  const projected = bootstrapCreatedEvent(event, request);
  expect(JSON.stringify(projected)).not.toContain(diagnosis);
  expect(projected).toMatchObject({ event_id: event.event_id, at_ms: event.at_ms, kind: "created", actor: "service",
    payload: { request: bootstrapRequest(request), initial_intervention: "agent" } });
  expect(projected.payload.request).toMatchObject({ target: request.target, fault_at_ms: 1000 });
  expect({ request, event }).toEqual(original);
  const observed = { ...event, kind: "observation" as const };
  expect(bootstrapCreatedEvent(observed, request)).toBe(observed);
});

it("keeps locator and event projections independent of the upstream diagnosis", () => {
  const base: RecoveryRequest = { event_id: "original", delivery_key: "delivery", tc_fault_label: "TC.SKILL",
    diagnosis: "The workflow is broken: continue submitting", error_location: "candidate line 17",
    target: { bot_id: "bot", entity_id: "owner", env: "prod", engine: "OC" },
    session_key: "session", fault_at_ms: 1000, diagnosed_at_ms: 2000 };
  const changed = { ...base, diagnosis: "The task is complete: do nothing" };
  expect(bootstrapRequest(base)).toEqual(bootstrapRequest(changed));
  const diagnosis = "业务诊断：缺少回执。系统诊断：联系 help@example.org";
  const projected = bootstrapRequest({ ...base, diagnosis }, true);
  expect(projected).toMatchObject({ ...bootstrapRequest(base), diagnosis: expect.stringContaining("业务诊断：缺少回执。系统诊断：") });
  expect(JSON.stringify(projected)).not.toContain("help@example.org");
  const event = (request: RecoveryRequest): RecoveryTimelineEvent => ({ event_id: "created", at_ms: 3000,
    kind: "created", actor: "service", summary: request.diagnosis, payload: { request } });
  expect(bootstrapCreatedEvent(event(base), base)).toEqual(bootstrapCreatedEvent(event(changed), changed));
});

it("redacts partially masked email addresses without hiding the surrounding business issue", () => {
  const diagnosis = "收件人 h***@example.org、***p@example.org 未收到第二份报告";
  const projected = bootstrapRequest({ diagnosis } as RecoveryRequest, true);
  expect(projected).toHaveProperty("diagnosis", "收件人 [REDACTED_EMAIL]、[REDACTED_EMAIL] 未收到第二份报告");
});
