// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  readBotRecoveryProvenance, recoveryLaunchOriginDigest, readRecoveryProvenance, requireOriginalBot, requireOriginalSession, type RecoveryProvenanceRow,
} from "../run-recovery-provenance.js";

const UUID = "74313981-7237-45c3-a949-a899b959afc2";
const TECLAW = `agent:main:default:${UUID}:user:owner`;
const BOT = "fixture-bot:owner";
const launch = { workflowId: "fixture-workflow", originBotId: BOT, originSessionId: UUID, originSessionKey: TECLAW };
const ROW: RecoveryProvenanceRow = {
  workflow_id: launch.workflowId, parent_flow_id: null, origin_bot_id: BOT, origin_session_id: UUID, origin_session_key: TECLAW,
  credentials_json: '{"BOT_ID":"fixture-bot","OWNER_ID":"owner","BOT_TYPE":"service","STAGE":"verify"}',
  state_json: null, params_json: JSON.stringify({ _clawmind_state: JSON.stringify(launch) }),
};

describe("independent recovery launch provenance", () => {
  it("returns the corroborated native TeClaw key, not the UUID extracted by TaskGuard", () => {
    const provenance = readRecoveryProvenance(ROW);
    expect(provenance.lifecycleStage).toBe("verify");
    expect(requireOriginalBot(ROW, provenance)).toBe(BOT);
    expect(requireOriginalSession(ROW, provenance)).toBe(TECLAW);
  });

  it.each([
    { origin_session_key: `agent:main:default:${UUID}:user:another` },
    { origin_session_id: TECLAW },
    { params_json: JSON.stringify({ _clawmind_state: { ...launch, originSessionKey: undefined } }) },
  ])("does not let a mutable or uncorroborated session column select a native key: %j", (overrides: Partial<RecoveryProvenanceRow>) => {
    const row = { ...ROW, ...overrides };
    expect(() => requireOriginalSession(row, readRecoveryProvenance(row))).toThrow("Recorded run cannot be recovered");
  });

  it.each([`agent:main:default:${UUID.toUpperCase()}:user:owner`, `agent:other:default:${UUID}:user:owner`, `agent:main:custom:${UUID}:user:owner`])(
    "does not generalize UUID alias matching to a different native key: %s", key => {
      const row = { ...ROW, origin_session_key: key,
        params_json: JSON.stringify({ _clawmind_state: { ...launch, originSessionKey: key } }) };
      expect(() => requireOriginalSession(row, readRecoveryProvenance(row))).toThrow("Recorded run cannot be recovered");
    },
  );

  it("rejects disagreement between the launch checkpoint and the current execution mirror", () => {
    const row = { ...ROW, state_json: JSON.stringify({ ...launch, originBotId: "another-bot:owner", originSessionId: "different" }) };
    const provenance = readRecoveryProvenance(row);
    expect(() => requireOriginalBot(row, provenance)).toThrow("Recorded run cannot be recovered");
    expect(() => requireOriginalSession(row, provenance)).toThrow("Recorded run cannot be recovered");
  });

  it("does not treat a child or a fanout checkpoint as independent launch provenance", () => {
    expect(() => readRecoveryProvenance({ ...ROW, parent_flow_id: "parent-flow" })).toThrow("Run or node is no longer eligible for retry");
    expect(() => readRecoveryProvenance({ ...ROW, state_json: JSON.stringify({ ...launch, _fanoutRevision: 1 }) }))
      .toThrow("Run or node is no longer eligible for retry");
  });
});

describe("Bot-scoped recovery provenance", () => {
  const run = { ...ROW, flow_id: "fixture-run", engine: "openclaw", root_flow_id: null,
    recovery_launch_origin_digest: null, origin_session_id: null, origin_session_key: null };
  const origin = JSON.stringify({ botId: BOT, sessionId: UUID, sessionKey: TECLAW });

  it("derives the original Bot/stage without a launch journal or usable session", () => {
    const provenance = readBotRecoveryProvenance(run);
    expect(provenance).toMatchObject({ launchOrigin: null, lifecycleStage: "verify", snapshots: [launch],
      credentials: { BOT_ID: "fixture-bot", OWNER_ID: "owner" } });
    expect(readBotRecoveryProvenance({ ...run, origin_session_key: 'agent:main:dashboard:legacy' })).toEqual(provenance);
  });

  it("checks immutable launch evidence when present but does not route to its session", () => {
    expect(readBotRecoveryProvenance({ ...run, launch_origin_json: origin }).launchOrigin?.botId).toBe(BOT);
    const journal = { ...run, origin_session_id: UUID, origin_session_key: TECLAW, recovery_launch_origin_digest: recoveryLaunchOriginDigest(origin) };
    expect(readBotRecoveryProvenance(journal).launchOrigin?.botId).toBe(BOT);
    for (const row of [ { ...journal, origin_session_id: "patched-session" }, { ...run, recovery_launch_origin_digest: "" },
      { ...run, launch_origin_json: origin, origin_session_id: "different" },
      { ...run, launch_origin_json: origin, origin_session_key: "different" },
      { ...journal, launch_origin_json: JSON.stringify({ botId: BOT, sessionId: "different", sessionKey: "different" }) },
      { ...journal, launch_origin_json: origin.replace(BOT, "another:owner") }, { ...run, launch_origin_json: "{}" } ]) {
      expect(() => readBotRecoveryProvenance(row)).toThrow(expect.objectContaining({ code: "invalid_source" }));
    }
  });

  it.each([
    { engine: null }, { engine: "other" }, { flow_id: "../run" }, { workflow_id: "" }, { credentials_json: "[]" },
    { credentials_json: null }, { credentials_json: '{"BOT_ID":"fixture-bot"}' }, { origin_bot_id: "fixture-bot:another" },
    { params_json: '{"_clawmind_state":[]}' }, { state_json: "{}!" }, { state_json: '{"originBotId":"other:owner"}' },
    { state_json: '{"workflowSnapshot":{"id":"wrong"}}' }, { state_json: '{"workflowSnapshot":[]}' },
    { state_json: '{"workflowId":"wrong"}' }, { params_json: '{"_clawmind_state":{"flowId":"other"}}' },
    { state_json: JSON.stringify({ originCredentials: JSON.stringify({ OWNER_ID: "other" }) }) },
    { state_json: JSON.stringify({ originCredentials: JSON.stringify({ CLIENT_ID: "different-device" }) }) },
  ])("rejects malformed or conflicting source data: %j", overrides => {
    expect(() => readBotRecoveryProvenance({ ...run, ...overrides })).toThrow(expect.objectContaining({ code: "invalid_source" }));
  });

  it.each([{ parent_flow_id: "parent" }, { root_flow_id: "root" }, { state_json: '{"subworkflowMeta":null}' },
    { params_json: '{"_clawmind_state":{"subworkflowFanouts":{}}}' }, { state_json: '{"fanoutOrigin":{}}' },
    { state_json: '{"_fanoutIdentity":{}}' }, { params_json: '{"_clawmind_state":{"_fanoutRevision":1}}' }])(
    "rejects child and fanout evidence from either checkpoint: %j", overrides => {
      expect(() => readBotRecoveryProvenance({ ...run, ...overrides })).toThrow(expect.objectContaining({ code: "not_eligible" }));
    });
});
