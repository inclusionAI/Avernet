import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createHash } from "node:crypto";
import express from "express";
import Database from "better-sqlite3";
import JSZip from "jszip";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "../../repositories/evolve-repository.js";
import { BenchDomainRepository } from "../../repositories/bench-domain-repository.js";
import { BenchTemplateRepository } from "../../repositories/bench-template-repository.js";
import { BenchRunRepository } from "../../repositories/bench-run-repository.js";
import { SkillAssetRepository } from "../../repositories/skill-asset-repository.js";
import { StageSkillRepository } from "../../repositories/stage-skill-repository.js";
import { InsightImprovementRepository } from "@avernet/clawinsight/server/repositories/insight-improvement-repository";
import { createEvolveRouter } from "../evolve.js";

let db: SqliteDatabase;
let repo: EvolveRepository;
let improvementRepo: InsightImprovementRepository;
let benchDomainRepo: BenchDomainRepository;
let benchTemplateRepo: BenchTemplateRepository;
let benchRunRepo: BenchRunRepository;
let skillAssetRepo: SkillAssetRepository;
let stageSkillRepo: StageSkillRepository;
let server: ReturnType<express.Application["listen"]> | null;
let baseUrl: string;
let delegatedTaskId: string | undefined;
let seededImprovementId: number | null;
const dispatch = vi.fn();
const dispatchTaskLogArchive = vi.fn();
const cancelExecution = vi.fn();
const createSignedUrl = vi.fn();
const getObject = vi.fn();
const putObject = vi.fn();
const hostLocalSkills = {
  listLocalSkills: vi.fn(),
  exportLocalSkill: vi.fn(),
  replaceLocalSkill: vi.fn(),
};

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  repo = new EvolveRepository(db);
  vi.spyOn(repo, "canApplySkillToBot").mockResolvedValue(true);
  improvementRepo = new InsightImprovementRepository(db);
  benchDomainRepo = new BenchDomainRepository(db);
  benchTemplateRepo = new BenchTemplateRepository(db);
  benchRunRepo = new BenchRunRepository(db);
  skillAssetRepo = new SkillAssetRepository(db);
  stageSkillRepo = new StageSkillRepository(db);
  seededImprovementId = null;
  dispatch.mockReset();
  dispatch.mockResolvedValue({ runId: "run-1", sessionId: "session-1" });
  dispatchTaskLogArchive.mockReset();
  dispatchTaskLogArchive.mockResolvedValue({
    runId: "log-run-1", sessionId: null,
    platformResponse: { evolve_dispatch: { provider: "baas", transport: "baas_execute_command" } },
  });
  cancelExecution.mockReset();
  cancelExecution.mockResolvedValue({ transport: "message" });
  createSignedUrl.mockReset();
  createSignedUrl.mockResolvedValue("https://oss.example.test/signed");
  getObject.mockReset();
  putObject.mockReset();
  putObject.mockResolvedValue({ etag: "etag" });
  hostLocalSkills.listLocalSkills.mockReset();
  hostLocalSkills.exportLocalSkill.mockReset();
  hostLocalSkills.exportLocalSkill.mockResolvedValue({
    packageBytes: Buffer.from("local-skill-package"),
    sha256: `sha256:${"a".repeat(64)}`,
    displayName: "local-skill",
  });
  hostLocalSkills.replaceLocalSkill.mockReset();
  hostLocalSkills.replaceLocalSkill.mockResolvedValue({ sha256: `sha256:${"b".repeat(64)}` });
  const app = express();
  app.use(express.json());
  delegatedTaskId = undefined;
  app.use((_req, res, next) => {
    res.locals.rsiTaskId = delegatedTaskId;
    next();
  });
  app.use("/api/evolve", createEvolveRouter(repo, {
    dispatch, dispatchTaskLogArchive, cancelExecution, improvementRepo, benchDomainRepo, benchTemplateRepo, benchRunRepo,
    artifactStore: { getObject, putObject, createSignedUrl },
    artifactUrlStore: { createSignedUrl },
    skillAssetRepo, stageSkillRepo, hostLocalSkills,
    modelConfig: { defaultModel: "GLM-5.1", models: ["GLM-5.1"] },
  }));
  const startedServer = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  server = startedServer;
  baseUrl = `http://127.0.0.1:${(startedServer.address() as { port: number }).port}`;
});

afterEach(async () => {
  const activeServer = server;
  server = null;
  if (activeServer) await new Promise<void>((resolve) => activeServer.close(() => resolve()));
  await db.close();
});

async function createDiagnosis(model = "GLM-5.1") {
  const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
    body: JSON.stringify({
      taskName: "诊断任务示例",
      remark: "验证任务名称和备注",
      userId: "user-1", botId: "bot-1", apiKey: "test-token",
      model, diagnoseIntent: "扫描最近3天的历史 session；抽取4个 bad case 和1个 good case；重点关注影响任务完成率的主要问题。",
    }),
  });
  return { response, body: await response.json() as Record<string, unknown> };
}

async function seedArcaBot(userId = "user-1", botId = "bot-arca", env = "pre") {
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_entity_device_binding (
    id INTEGER PRIMARY KEY, device_provider TEXT, device_id TEXT, device_props TEXT, status TEXT, env TEXT
  )`);
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_bots (
    id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, bot_name TEXT, owner_id TEXT, entity_id TEXT, entity_type TEXT DEFAULT 'staff',
    is_delete INTEGER NOT NULL DEFAULT 0, active_engine TEXT, bot_type TEXT, status TEXT,
    binding_id INTEGER, env TEXT
  )`);
  await db.exec(
    "INSERT INTO ac_entity_device_binding (id, device_provider, device_id, status, env) VALUES (?, 'arca', ?, 'active', ?)",
    [91, `ARCA-${botId}`, env],
  );
  await db.exec(
    `INSERT INTO ac_bots
      (id, bot_id, bot_name, owner_id, entity_id, is_delete, active_engine, bot_type, status, binding_id, env)
     VALUES (?, ?, ?, ?, ?, 0, 'openclaw', 'personal', 'active', ?, ?)`,
    [92, botId, botId, userId, userId, 91, env],
  );
}

async function seedBaasDraftBotWithService(userId = "user-1", botId = "bot-service-source", env = "prod") {
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_entity_device_binding (
    id INTEGER PRIMARY KEY, device_provider TEXT, device_id TEXT, device_props TEXT, status TEXT, env TEXT
  )`);
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_bots (
    id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, bot_name TEXT, owner_id TEXT, entity_id TEXT, entity_type TEXT DEFAULT 'staff',
    is_delete INTEGER NOT NULL DEFAULT 0, active_engine TEXT, bot_type TEXT, status TEXT,
    binding_id INTEGER, env TEXT
  )`);
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_bot_publish (
    id INTEGER PRIMARY KEY, source_bot_pk INTEGER, env TEXT, status TEXT
  )`);
  await db.exec(
    "INSERT INTO ac_entity_device_binding (id, device_provider, device_id, status, env) VALUES (?, 'baas', ?, 'active', ?)",
    [191, `BAAS-${botId}`, env],
  );
  await db.exec(
    `INSERT INTO ac_bots
      (id, bot_id, bot_name, owner_id, entity_id, is_delete, active_engine, bot_type, status, binding_id, env)
     VALUES (?, ?, ?, ?, ?, 0, 'openclaw', 'personal', 'active', ?, ?)`,
    [192, botId, botId, userId, userId, 191, env],
  );
  await db.exec(
    "INSERT INTO ac_bot_publish (id, source_bot_pk, env, status) VALUES (?, ?, ?, 'success')",
    [193, 192, env],
  );
}

async function seedServiceBotWithBaasDraftBinding(userId = "user-1", botId = "bot-service-runtime", env = "prod") {
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_entity_device_binding (
    id INTEGER PRIMARY KEY, device_provider TEXT, device_id TEXT, device_props TEXT, status TEXT, env TEXT
  )`);
  await db.exec(`CREATE TABLE IF NOT EXISTS ac_bots (
    id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, bot_name TEXT, owner_id TEXT, entity_id TEXT, entity_type TEXT DEFAULT 'staff',
    is_delete INTEGER NOT NULL DEFAULT 0, active_engine TEXT, bot_type TEXT, status TEXT,
    binding_id INTEGER, env TEXT
  )`);
  await db.exec(
    "INSERT INTO ac_entity_device_binding (id, device_provider, device_id, status, env) VALUES (?, 'baas', ?, 'active', ?)",
    [291, `BAAS-${botId}`, env],
  );
  await db.exec(
    `INSERT INTO ac_bots
      (id, bot_id, bot_name, owner_id, entity_id, is_delete, active_engine, bot_type, status, binding_id, env)
     VALUES (?, ?, ?, ?, ?, 0, 'openclaw', 'service', 'active', ?, ?)`,
    [292, botId, botId, userId, userId, 291, env],
  );
}

async function callback(taskId: string, stepId: string, body: Record<string, unknown>) {
  const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/report`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return { response, body: await response.json() as Record<string, unknown> };
}

async function seedStageImplementation(
  mode: "preprocess" | "postprocess" | "replace" = "preprocess",
  stage: "diagnose" | "plan" | "optimize" = "diagnose",
  flow?: "skill_evolution" | "bot_evolution",
  executionContract?: string,
) {
  const implementationId = `IMPL-${stage}-${mode}`;
  let stageSkillId = `STAGESKILL-${stage}-${mode}`;
  if (flow) {
    const development = await stageSkillRepo.createDevelopment({
      ownerUserId: "user-1",
      displayName: "与流程选择无关的任意名称", flow, stage, mode,
    });
    stageSkillId = String(development.id);
  }
  await stageSkillRepo.createImplementation({
    stageSkillId,
    implementationId,
    ownerUserId: "user-1",
    displayName: `${stage} ${mode}`,
    stage,
    mode,
    versionNo: 1,
    packageRef: `oss://clawevolve-artifacts/evolve/stage-implementations/${implementationId}/v1/package.zip`,
    packageSha256: "c".repeat(64),
    staticValidation: { status: "passed", ...(executionContract ? { executionContract } : {}) },
  });
  await stageSkillRepo.registerImplementation(implementationId);
  return implementationId;
}

async function seedPlannedDiagnosis(taskId = "EV-PLANNED-SOURCE") {
  await repo.createTask({
    taskId, taskType: "diagnose", userId: "user-1", botId: "bot-1",
    taskName: "已完成规划", remark: null, configJson: "{}", createdBy: "owner-1",
  });
  await repo.createStep({ stepId: `${taskId}-DIAG`, taskId, stepType: "diagnose", stepNo: 1, command: "/clawevolve-diagnose" });
  await repo.updateStepStatus(`${taskId}-DIAG`, { status: "succeeded", output: diagnoseOutput() });
  await repo.createStep({ stepId: `${taskId}-PLAN`, taskId, stepType: "plan", stepNo: 2, command: "/clawevolve-plan" });
  await repo.updateStepStatus(`${taskId}-PLAN`, { status: "succeeded", output: {
    benchDomains: { trainBenchDomainId: "TRAIN-001", testBenchDomainId: "TEST-001" },
  } });
  return taskId;
}

function diagnoseOutput(summary = "issue", total = 1) {
  return {
    diagnosis: { summary, issues: [] },
    cases: {
      total, goodCount: 0, badCount: total,
      items: Array.from({ length: total }, (_, index) => ({
        caseId: `diagnose-case-${index + 1}`, type: "bad", summary: `case ${index + 1}`,
      })),
    },
  };
}

function planOutput() {
  return {
    goal: { summary: "提升任务完成率", metrics: [] },
    spec: { version: "v0", content_type: "text", content: "诊断后的优化规格" },
    benchCases: { trainCount: 0, testCount: 0, items: [] },
    benchDomains: { trainBenchDomainId: "TRAIN-001", testBenchDomainId: "TEST-001" },
  };
}

function optimizeOutput(producerStepId: string) {
  return {
    diff: { summary: "完成一轮候选优化", files: [{ path: "skills/example/SKILL.md", change: "modified" }] },
    metrics: [],
    baseline: {
      train: {
        role: "train", producerStepId, source: "generated", ownerUserId: "user-1",
        domainId: "TRAIN-001", benchRunId: "BENCH-BASELINE-TRAIN", metrics: {},
      },
      test: {
        role: "test", producerStepId, source: "generated", ownerUserId: "user-1",
        domainId: "TEST-001", benchRunId: "BENCH-BASELINE-TEST", metrics: {},
      },
    },
    roundDecision: { stop: true, reason: "集成测试完成" },
  };
}

async function runSkillEvolutionToWaitingAcceptance(input: {
  assetId: string;
  externalSkillId: string;
  candidateBytes?: Buffer;
  scoreComparison?: { name: string; baseline: number; candidate: number; delta: number };
}) {
  await seedArcaBot();
  await skillAssetRepo.createAsset({
    assetId: input.assetId,
    versionId: `${input.assetId}-BASE`,
    ownerUserId: "user-1",
    botId: "bot-arca",
    botEnv: "pre",
    externalSkillId: input.externalSkillId,
    displayName: "待优化 Skill",
    packageRef: `oss://clawevolve-artifacts/evolve/skills/${input.assetId}/versions/v1/package.zip`,
    packageSha256: `sha256:${"0".repeat(64)}`,
  });
  const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
    body: JSON.stringify({
      taskType: "full",
      taskName: "Skill 自进化主链",
      userId: "user-1",
      botId: "bot-arca",
      botEnv: "pre",
      judgeBackend: "subagent",
      model: "GLM-5.2",
      diagnoseIntent: "检查真实效果。",
      goal: "提升真实任务完成率。",
      maxSessions: 5,
      maxRounds: 1,
      targetSkillAssetId: input.assetId,
    }),
  });
  const task = await created.json() as Record<string, unknown>;
  expect(created.status).toBe(201);
  expect(hostLocalSkills.exportLocalSkill).toHaveBeenCalledWith(expect.objectContaining({
    botId: "bot-arca",
    botEnv: "pre",
    skillId: input.externalSkillId,
  }));
  expect(putObject).toHaveBeenCalledWith(
    expect.stringMatching(new RegExp(`skills/tasks/${task.task_id}/baseline/package\\.zip$`)),
    Buffer.from("local-skill-package"),
    "application/zip",
  );

  const prepare = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
  expect(prepare.stepType).toBe("skill_prepare");
  const prepared = await callback(String(task.task_id), prepare.stepId, {
    status: "succeeded",
    output: {
      prepared: true,
      workspace: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`,
      targetSkillPath: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill`,
    },
  });
  expect(prepared.body.nextStep).toEqual(expect.objectContaining({ stepType: "diagnose" }));

  const diagnosed = await callback(
    String(task.task_id),
    String((prepared.body.nextStep as Record<string, unknown>).stepId),
    { status: "succeeded", output: diagnoseOutput("发现可优化问题", 1) },
  );
  expect(diagnosed.body.nextStep).toEqual(expect.objectContaining({ stepType: "plan" }));
  const planStep = await repo.findStep(String((diagnosed.body.nextStep as Record<string, unknown>).stepId));
  expect(planStep?.command).toContain(`--workspace '/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace'`);
  expect(planStep?.command).toContain(`--target '/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill'`);

  const planned = await callback(
    String(task.task_id),
    String((diagnosed.body.nextStep as Record<string, unknown>).stepId),
    { status: "succeeded", output: planOutput() },
  );
  expect(planned.body.nextStep).toEqual(expect.objectContaining({ stepType: "optimize", roundNo: 1 }));

  const optimizeStepId = String((planned.body.nextStep as Record<string, unknown>).stepId);
  const optimizeStep = await repo.findStep(optimizeStepId);
  expect(optimizeStep?.command).toContain(`--workspace '/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace'`);
  const optimized = await callback(String(task.task_id), optimizeStepId, {
    status: "succeeded",
    output: { ...optimizeOutput(optimizeStepId), ...(input.scoreComparison ? { scoreComparison: input.scoreComparison } : {}) },
  });
  expect(optimized.body.nextStep).toEqual(expect.objectContaining({ stepType: "skill_finalize" }));

  const savedAfterOptimize = JSON.parse((await repo.findTask(String(task.task_id)))!.config_json);
  const candidateRef = String(savedAfterOptimize.targetSkill.candidate.ref);
  const candidate = input.candidateBytes ?? Buffer.from(`candidate-${input.assetId}`);
  const candidateSha = createHash("sha256").update(candidate).digest("hex");
  const finalizeStepId = String((optimized.body.nextStep as Record<string, unknown>).stepId);
  const finalizeInputResponse = await fetch(
    `${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${finalizeStepId}/input`,
  );
  expect(finalizeInputResponse.status).toBe(200);
  expect(await finalizeInputResponse.json()).toEqual(expect.objectContaining({
    action: "finalize",
    candidateWorkspace: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`,
    targetSkill: expect.objectContaining({
      skillId: input.externalSkillId,
      path: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill`,
    }),
    candidatePackage: expect.objectContaining({ ref: candidateRef, method: "PUT" }),
  }));
  const finalized = await callback(
    String(task.task_id),
    finalizeStepId,
    {
      status: "succeeded",
      output: {
        artifact: {
          ref: candidateRef,
          size: candidate.byteLength,
          sha256: candidateSha,
          contentType: "application/zip",
        },
      },
    },
  );
  expect(finalized.body).toEqual(expect.objectContaining({
    taskStatus: "waiting_acceptance",
    nextStep: null,
  }));
  expect((await repo.findTask(String(task.task_id)))?.status).toBe("waiting_acceptance");
  getObject.mockResolvedValue({ content: candidate, etag: null, contentType: "application/zip" });
  return { taskId: String(task.task_id), candidate, candidateSha };
}

async function seedImprovement(
  identity: { ownerUserId?: string; botOwnerUserId?: string; createdBy?: string } = {},
) {
  const ownerUserId = identity.ownerUserId ?? "owner-1";
  const botOwnerUserId = identity.botOwnerUserId ?? ownerUserId;
  const result = await improvementRepo.create({
    ownerUserId,
    botOwnerUserId,
    botId: "bot-1",
    title: "修复工具环境缺失",
    userGuidance: "优先补齐必需环境变量。",
    sourceType: "USER_SELECTED",
    sourceRuleId: null,
    dataStartTime: "2026-07-25T00:00:00.000Z",
    dataEndTime: "2026-07-26T00:00:00.000Z",
    dataAsOf: "2026-07-26T03:00:00.000Z",
    batchId: "insight-20260726",
    contentFingerprint: `fingerprint-${ownerUserId}-${botOwnerUserId}`,
    idempotencyKey: `create-${ownerUserId}-${botOwnerUserId}`,
    createdBy: identity.createdBy ?? ownerUserId,
    evidence: [{
      sessionId: "session-insight-1",
      taskIndex: 0,
      ordinal: 0,
      taskDescription: "验证工具执行环境",
      failureClass: "TOOL_FAILURE",
      reasoningSummary: "缺少必需环境变量",
      messageRange: [0, 10],
      payloadRef: "oss://clawevolve-artifacts/evolution/pre/evidence/owner-1/bot-1/20260726/session-insight-1.json",
      payloadEtag: "etag-1",
      payloadVersionId: null,
      sourceDt: "20260726",
      batchId: "insight-20260726",
    }],
  });
  seededImprovementId = result.item.id;
  return result.item.id;
}

async function createDiagnosisFromImprovement(input: Partial<Record<string, unknown>> = {}, owner = "owner-1") {
  const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-Id": owner },
    body: JSON.stringify({
      taskName: "效果中心改进项诊断",
      remark: "来自效果中心",
      userId: owner,
      botId: "bot-1",
      apiKey: "test-token",
      model: "GLM-5.1",
      diagnoseIntent: "扫描最近3天的历史 session；抽取4个 bad case 和1个 good case；重点关注影响任务完成率的主要问题。",
      improvementId: seededImprovementId,
      improvementRequestId: "insight-evolve-request-1",
      ...input,
    }),
  });
  return { response, body: await response.json() as Record<string, unknown> };
}

describe("ClawEvolve exact Session ID scope", () => {
  const sessionIds = ["e7169ab4-e3f5-467c-9b4c-343e48eacc85", "agent:main:session:acceptance-0911-日报-范围:user:evolve-local-user"];
  const headers = { "Content-Type": "application/json", "X-User-Id": "user-1" };
  const create = (extra: Record<string, unknown> = {}) => fetch(`${baseUrl}/api/evolve/tasks`, {
    method: "POST", headers,
    body: JSON.stringify({ taskType: "diagnose", taskName: "精确来源", userId: "user-1", botId: "bot-1",
      judgeBackend: "subagent", diagnoseIntent: "只分析平台指定来源", ...extra }),
  });
  const expectScope = (command: string) => {
    for (const value of sessionIds) expect(command).toContain(`--session-id '${value}'`);
    expect(command.match(/--session-id(?:\s|=)/g)).toHaveLength(2);
  };

  it("freezes IDs for ordinary Diagnose creation and template retry, ignoring retry overrides", async () => {
    const response = await create({ sessionIds: [...sessionIds, sessionIds[0]], sessionSource: "local" });
    expect(response.status).toBe(201);
    const task = await response.json();
    expect(task.config.sessionSource).toEqual({ mode: "local", session_ids: sessionIds });
    expectScope(task.steps[0].command);
    expectScope(dispatch.mock.calls.at(-1)![0].command);
    const frozen = (await repo.findTask(task.task_id))!.config_json;
    await callback(task.task_id, task.steps[0].stepId, { status: "failed", error: { code: "TEST", message: "retry" } });
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${task.steps[0].stepId}/retry`, {
      method: "POST", headers, body: JSON.stringify({ sessionIds: ["other"], sessionSource: "service_export" }),
    });
    expect(retry.status).toBe(201);
    expectScope((await retry.json()).step.command);
    expectScope(dispatch.mock.calls.at(-1)![0].command);
    expect((await repo.findTask(task.task_id))!.config_json).toBe(frozen);
  });

  it("carries Stage-test frozen IDs through preprocess callback and built-in retry", async () => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers, body: JSON.stringify({ botId: "bot-1", caseInput: {
        diagnose_goal: "只分析指定日报", session_source: { mode: "local", session_ids: [...sessionIds, sessionIds[0]] },
      } }),
    });
    expect(response.status).toBe(201);
    const task = await response.json();
    const config = JSON.parse((await repo.findTask(task.taskId))!.config_json!);
    expect(config.sessionSource).toEqual({ mode: "local", session_ids: sessionIds });
    expect(config.caseInput.session_source).toEqual(config.sessionSource);
    const report = { status: "succeeded", output: { hitl: false, result: { summary: "已检查", changed: false } } };
    expect((await callback(task.taskId, task.stepId, report)).response.status).toBe(200);
    const diagnosed = (await repo.listSteps(task.taskId)).find((step) => step.step_type === "diagnose")!;
    expectScope(diagnosed.command);
    const calls = dispatch.mock.calls.length;
    await callback(task.taskId, task.stepId, report);
    expect(dispatch).toHaveBeenCalledTimes(calls);
    await callback(task.taskId, diagnosed.step_id, { status: "failed", error: { code: "TEST", message: "retry" } });
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${task.taskId}/steps/${diagnosed.step_id}/retry`, {
      method: "POST", headers, body: "{}",
    });
    expect(retry.status).toBe(201);
    expectScope((await retry.json()).step.command);
    expect(putObject).toHaveBeenCalledTimes(1);
  });

  it.each([undefined, []])("keeps unscoped creation compatible: %j", async (ids) => {
    const response = await create({ sessionIds: ids });
    expect(response.status).toBe(201);
    const task = await response.json();
    expect(task.steps[0].command).not.toContain("--session-id");
    expect(task.config.sessionSource.mode).toBe("local");
  });

  it.each([
    { sessionIds: ["../meeting"] }, { sessionIds: "id" }, { sessionIds: null },
    { sessionIds: ["id;touch"] }, { sessionIds: ["id"], sessionSource: "service_export" },
    { sessionIds: ["id"], taskType: "full", inputMode: "direct_goal", goal: "改进目标",
      stageSelection: { diagnose: false, plan: true, optimize: true } },
  ])("rejects invalid ordinary scope before side effects: %j", async (extra) => {
    const response = await create(extra);
    expect(response.status).toBe(400);
    expect((await response.json()).error).toMatch(/session|Session/);
    expect(dispatch).not.toHaveBeenCalled();
    expect(putObject).not.toHaveBeenCalled();
    expect(await repo.listTasks()).toEqual([]);
  });

  it.each([
    ["diagnose", "preprocess", { mode: "local", session_ids: ["../meeting"] }],
    ["diagnose", "preprocess", { mode: "local", session_ids: null }],
    ["diagnose", "preprocess", { mode: "service_export", session_ids: ["id"] }],
    ["plan", "replace", { mode: "local", session_ids: ["id"] }],
  ] as const)("rejects invalid Stage scope before fixture/task/dispatch: %s/%s/%j", async (stage, mode, source) => {
    const implementationId = await seedStageImplementation(mode, stage, "skill_evolution");
    const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers, body: JSON.stringify({ botId: "bot-1", caseInput: {
        ...(stage === "diagnose" ? { diagnose_goal: "检查" } : { goal: "改进", diagnose_result: diagnoseOutput() }),
        session_source: source,
      } }),
    });
    expect(response.status).toBe(400);
    expect(putObject).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
    expect(await repo.listTasks()).toEqual([]);
  });
});

describe("ClawEvolve exact Session ID retry boundaries", () => {
  it.each([
    { mode: "local", session_ids: ["../unsafe"] },
    { mode: "service_export", session_ids: ["id"] },
  ])("rejects invalid frozen scope without creating a retry: %j", async (source) => {
    const taskId = "EV-BAD-SCOPE";
    const stepId = "STEP-BAD-SCOPE";
    const configJson = JSON.stringify({ sessionSource: source });
    await repo.createTask({ taskId, taskType: "diagnose", userId: "user-1", botId: "bot-1", taskName: "冻结错误范围",
      remark: null, configJson, createdBy: "user-1" });
    await repo.createStep({ taskId, stepId, stepType: "diagnose", stepNo: 1,
      command: `/clawevolve-diagnose --judge-backend subagent --task-id ${taskId} --step-id ${stepId}` });
    await repo.updateStepStatus(stepId, { status: "failed", errorMessage: "retry" });
    const response = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/retry`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" }, body: "{}",
    });
    expect(response.status).toBe(409);
    expect((await repo.listSteps(taskId))).toHaveLength(1);
    expect((await repo.findTask(taskId))!.config_json).toBe(configJson);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("rebuilds scope from frozen config without modifying an old command or quoted intent", async () => {
    const taskId = "EV-SCOPED-RETRY";
    const stepId = "STEP-SCOPED-OLD";
    const command = `/clawevolve-diagnose --judge-backend subagent --intent '提及 --session-id 并非修改来源' --session-id old --session-id='extra' --task-id ${taskId} --step-id ${stepId}`;
    const config = { sessionSource: { mode: "local", session_ids: ["frozen-id"] }, runtimeMaintenance: false };
    await repo.createTask({ taskId, taskType: "diagnose", userId: "user-1", botId: "bot-1", taskName: "历史命令重试",
      remark: null, configJson: JSON.stringify(config), createdBy: "user-1" });
    await repo.createStep({ taskId, stepId, stepType: "diagnose", stepNo: 1, command });
    await repo.updateStepStatus(stepId, { status: "failed", errorMessage: "retry" });
    const response = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/retry`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" }, body: "{}",
    });
    expect(response.status).toBe(201);
    const retried = await response.json();
    expect(retried.step.command).toContain(`--intent '提及 --session-id 并非修改来源'`);
    expect(retried.step.command).toContain("--session-id 'frozen-id'");
    expect(retried.step.command).not.toContain("--session-id old");
    expect(retried.step.command).not.toContain("extra");
    expect((await repo.findStep(stepId))!.command).toBe(command);
    expect(JSON.parse((await repo.findTask(taskId))!.config_json!)).toEqual(config);
  });

  it("rejects nonempty scope if runtime selection requires service export", async () => {
    await seedServiceBotWithBaasDraftBinding();
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ taskName: "服务态范围", userId: "user-1", botId: "bot-service-runtime", botEnv: "prod",
        judgeBackend: "subagent", diagnoseIntent: "指定来源", sessionSource: "local", sessionIds: ["id"] }),
    });
    expect(response.status).toBe(400);
    expect((await response.json()).error).toContain("sessionIds");
    expect(await repo.listTasks()).toEqual([]);
    expect(dispatch).not.toHaveBeenCalled();
    expect(putObject).not.toHaveBeenCalled();
  });
});

describe("ClawEvolve frozen Diagnose Plan Source", () => {
  it.each(["valid", "future", "failed", "foreign-owner", "wrong-task", "wrong-stage", "preprocess", "no-run"] as const)(
    "bounds the full logical Plan producer by owner/task/run/precedence: %s", async (kind) => {
      await repo.createTask({ taskId: "EV-LOGICAL", taskType: "full", userId: "user-1", botId: "bot-1",
        taskName: "来源边界", configJson: "{}", createdBy: "user-1" });
      await repo.createTask({ taskId: "EV-OTHER", taskType: "full", userId: "user-1", botId: "bot-1",
        taskName: "其他来源", configJson: "{}", createdBy: "user-1" });
      await stageSkillRepo.createImplementation({ stageSkillId: "STAGESKILL-BOUNDARY", implementationId: "IMPL-BOUNDARY",
        ownerUserId: kind === "foreign-owner" ? "other" : "user-1", displayName: "来源边界", stage: "plan", mode: "replace",
        versionNo: 1, packageRef: "oss://clawevolve-artifacts/test.zip", packageSha256: "a".repeat(64), staticValidation: { status: "passed" } });
      await repo.createStep({ taskId: "EV-LOGICAL", stepId: "STEP-LOGICAL-PLAN", stepType: "stage_extension",
        stepNo: kind === "future" ? 3 : 1, command: "/clawevolve-stage" });
      await repo.updateStepStatus("STEP-LOGICAL-PLAN", { status: kind === "failed" ? "failed" : "succeeded", output: planOutput() });
      if (kind !== "no-run") await stageSkillRepo.createExtensionRun({ stepId: "STEP-LOGICAL-PLAN",
        taskId: kind === "wrong-task" ? "EV-OTHER" : "EV-LOGICAL", stage: kind === "wrong-stage" ? "diagnose" : "plan",
        mode: kind === "preprocess" ? "preprocess" : "replace", implementationId: "IMPL-BOUNDARY" });
      await repo.createStep({ taskId: "EV-LOGICAL", stepId: "STEP-LOGICAL-OPT", stepType: "optimize", stepNo: 2, roundNo: 1, command: "/clawevolve-workflow" });
      const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/EV-LOGICAL/steps/STEP-LOGICAL-OPT/input`);
      expect(response.status).toBe(200);
      const input = await response.json();
      expect(input.inputs.diagnoses[0].plan).toEqual(kind === "valid" ? { stepId: "STEP-LOGICAL-PLAN", output: planOutput() } : null);
      expect(dispatch).not.toHaveBeenCalled();
    });

  it("delivers the real Plan replacement producer across the full three-extension chain", async () => {
    await seedArcaBot();
    await skillAssetRepo.createAsset({ assetId: "SKILL-FULL-EXT", versionId: "SKVER-FULL-EXT",
      ownerUserId: "user-1", botId: "bot-arca", externalSkillId: "daily-report-zh", displayName: "日报",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-FULL-EXT/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}` });
    const pre = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    const replace = await seedStageImplementation("replace", "plan", "skill_evolution", "clawevolve.plan-business/v1");
    const post = await seedStageImplementation("postprocess", "optimize", "skill_evolution");
    for (const impl of [pre, replace, post]) await stageSkillRepo.updateIntegrationTest(impl, `TEST-${impl}`, "test_passed");
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ taskType: "full", taskName: "三扩展真实编排", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.2", diagnoseIntent: "检查日报", goal: "只加固目标 Skill", maxRounds: 1,
        targetSkillAssetId: "SKILL-FULL-EXT", stageExtensions: {
          diagnose: { preprocess: { enabled: true, implementationId: pre } },
          plan: { replace: { enabled: true, implementationId: replace } },
          optimize: { postprocess: { enabled: true, implementationId: post } },
        } }),
    });
    const created = await response.json();
    expect(response.status, JSON.stringify(created)).toBe(201);
    const taskId = created.task_id;
    const workspace = `/home/admin/.openclaw/clawevolve_workspaces/${taskId}/workspace`;
    const prepared = await callback(taskId, created.steps[0].stepId, { status: "succeeded",
      output: { prepared: true, workspace, targetSkillPath: `${workspace}/skills/skills-local/local-skill` } });
    expect(prepared.response.status).toBe(200);
    const preId = (prepared.body.nextStep as { stepId: string }).stepId;
    const inputFor = async (id: string) => {
      const result = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${id}/input`);
      const body = await result.json(); expect(result.status, JSON.stringify(body)).toBe(200); return body;
    };
    const preInput = await inputFor(preId);
    expect(preInput.input.target_skill.workspace).toBe(workspace);
    const preReport = await callback(taskId, preId, { status: "succeeded", output: { hitl: false,
      result: { changed: false, summary: "协议测试前置结果；不是模型成功证据" } } });
    const diagId = (preReport.body.nextStep as { stepId: string }).stepId;
    const diagnosed = await callback(taskId, diagId, { status: "succeeded", output: diagnoseOutput() });
    expect(diagnosed.response.status).toBe(200);
    const planId = (diagnosed.body.nextStep as { stepId: string }).stepId;
    const planInput = await inputFor(planId);
    expect(planInput.implementation.executionContract).toBe("clawevolve.plan-business/v1");
    expect(planInput.inputs).toBeUndefined();
    expect(planInput.input.diagnose_result).toMatchObject(diagnoseOutput());
    expect(planInput.input.target_skill).toEqual(preInput.input.target_skill);
    const output = planOutput();
    const planned = await callback(taskId, planId, { status: "succeeded", output: { hitl: false, result: output } });
    expect(planned.response.status).toBe(200);
    const optimizeId = (planned.body.nextStep as { stepId: string }).stepId;
    const optimizeInput = await inputFor(optimizeId);
    expect(optimizeInput.inputs.diagnoses[0].plan).toEqual({ stepId: planId, output });
    expect(optimizeInput.task.config.targetSkill.candidate.prepared.workspacePath).toBe(workspace);
    expect((await repo.findStep(optimizeId))!.command).toContain(`--workspace '${workspace}'`);
    const nativePlanSteps = (await repo.listSteps(taskId)).filter((step) => step.step_type === "plan");
    expect(nativePlanSteps).toHaveLength(1);
    expect(nativePlanSteps[0]).toMatchObject({ step_id: planId });
    expect(nativePlanSteps[0].command).toMatch(/^\/clawevolve-plan(?:\s|$)/);
    expect(await stageSkillRepo.findExtensionRun(planId)).toBeNull();
    const optimized = await callback(taskId, optimizeId, { status: "succeeded", output: optimizeOutput(optimizeId) });
    expect(optimized.response.status).toBe(200);
    const postId = (optimized.body.nextStep as { stepId: string }).stepId;
    const postInput = await inputFor(postId);
    expect(postInput.input.plan_result).toEqual(output);
    const optimizeReadback = await (await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${optimizeId}/output`)).json();
    // Compare the accepted result, including platform warnings for this protocol-only Bench fixture.
    expect(postInput.input.builtin_result).toEqual(optimizeReadback.output);
    expect(postInput.input.builtin_result).toMatchObject(optimizeOutput(optimizeId));
    expect(postInput.input.target_skill).toEqual(preInput.input.target_skill);
    const postReport = { status: "succeeded", output: { hitl: false,
      result: { result_patch: { roundDecision: { stop: true, reason: "后置协议测试结束" } } } } };
    const postprocessed = await callback(taskId, postId, postReport);
    expect(postprocessed.response.status, JSON.stringify(postprocessed.body)).toBe(200);
    expect(postprocessed.body.nextStep).toMatchObject({ stepType: "skill_finalize" });
    const finalId = (postprocessed.body.nextStep as { stepId: string }).stepId;
    expect((await inputFor(finalId)).candidateWorkspace).toBe(workspace);
    const dispatched = dispatch.mock.calls.length;
    expect((await callback(taskId, postId, postReport)).body.duplicate).toBe(true);
    expect(dispatch).toHaveBeenCalledTimes(dispatched);
    expect((await repo.listSteps(taskId)).filter((step) => step.step_type === "skill_finalize")).toHaveLength(1);
    // The postprocessor is not the Bench producer. Freeze the exact built-in
    // predecessor even when this protocol fixture has no reported score.
    const auditConfig = JSON.parse((await repo.findTask(taskId))!.config_json);
    expect(auditConfig.skillAuditTestBench).toEqual({ taskId, stepId: optimizeId, round: 1, scoreComparison: null });
    const finalized = await callback(taskId, finalId, { status: 'succeeded', output: { artifact: {
      ref: auditConfig.targetSkill.candidate.ref, size: 1, sha256: '7'.repeat(64), contentType: 'application/zip',
    } } });
    expect(finalized.response.status).toBe(200);
    const event = (await skillAssetRepo.listEvents('user-1')).find(item => item.task_id === taskId && item.event_type === 'optimization')!;
    expect(JSON.parse(event.detail_json!).testBench).toEqual(auditConfig.skillAuditTestBench);
  });

  it("runs standalone Plan from constructed input and preserves opaque HITL identifiers", async () => {
    const implementationId = await seedStageImplementation("replace", "plan", "skill_evolution", "clawevolve.plan-business/v1");
    const start = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { goal: "澄清摘要 Skill 中指代不明的处理要求" } }),
    });
    const started = await start.json();
    expect(start.status, JSON.stringify(started)).toBe(201);
    const input = await (await fetch(`${baseUrl}/api/evolve/internal/tasks/${started.taskId}/steps/${started.stepId}/input`)).json();
    expect(input.implementation.executionContract).toBe("clawevolve.plan-business/v1");
    expect(input.inputs).toBeUndefined();
    expect(input.resources.testSkillFixture).toMatchObject({ fixtureId: "skill-description-v2", version: 2 });
    expect(input.input.target_skill).toMatchObject({ name: "stage-test-text-summary", fixture_id: "skill-description-v2" });
    expect(input.task).toMatchObject({ ownerUserId: "user-1" });
    expect(input.input.model).toBe("GLM-5.1");
    expect(input.runtime).toBeUndefined();
    const tested = await (await fetch(`${baseUrl}/api/evolve/tasks/${started.taskId}`, { headers: { "X-User-Id": "user-1" } })).json();
    expect(tested.steps).toHaveLength(1);
    const question = { tag: "plan_scope", format: "html", content: '<form><input name="scope"></form>' };
    const invalidPause = await callback(started.taskId, started.stepId, { status: "succeeded", output: { hitl: true, question } });
    expect(invalidPause.response.status).toBe(422);
    expect(await stageSkillRepo.listInteractions(started.taskId)).toHaveLength(0);
    const pause = await callback(started.taskId, started.stepId, { status: "succeeded", output: { hitl: true, question },
      progress: { business_resume: { request_id: "1".repeat(64), question_sha256: "2".repeat(64),
        phase: "discovery", call_id: "initial", state_path: "/platform-only/state.json" } } });
    expect(pause.response.status).toBe(200);
    const interactionId = (pause.body.interaction as { interactionId: string }).interactionId;
    const answer = { scope: "只改目标说明", request_id: "不能用这个表单字段替换平台标识" };
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${started.taskId}/steps/${started.stepId}/interactions/${interactionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" }, body: JSON.stringify({ answer }),
    });
    expect(answered.status).toBe(200);
    const resumed = await (await fetch(`${baseUrl}/api/evolve/internal/tasks/${started.taskId}/steps/${started.stepId}/input`)).json();
    expect(resumed.input.human_input.history).toEqual([{
      question: { ...question, business_resume: { request_id: "1".repeat(64), question_sha256: "2".repeat(64) } }, answer,
    }]);
    expect(resumed.inputs).toBeUndefined();
    const secondPause = await callback(started.taskId, started.stepId, { status: "succeeded", output: { hitl: true, question },
      progress: { business_resume: { request_id: "3".repeat(64), question_sha256: "2".repeat(64) } } });
    expect(secondPause.response.status).toBe(200);
    const secondId = (secondPause.body.interaction as { interactionId: string }).interactionId;
    expect(secondId).not.toBe(interactionId);
    const secondAnswer = await fetch(`${baseUrl}/api/evolve/tasks/${started.taskId}/steps/${started.stepId}/interactions/${secondId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" }, body: JSON.stringify({ answer: "保留默认行为" }),
    });
    expect(secondAnswer.status).toBe(200);
    const resumedAgain = await (await fetch(`${baseUrl}/api/evolve/internal/tasks/${started.taskId}/steps/${started.stepId}/input`)).json();
    expect(resumedAgain.input.human_input.history).toHaveLength(2);
    expect(resumedAgain.input.human_input.history.at(-1)).toEqual({
      question: { ...question, business_resume: { request_id: "3".repeat(64), question_sha256: "2".repeat(64) } }, answer: "保留默认行为",
    });
    expect(resumedAgain.inputs).toBeUndefined();
  });
});

describe("ClawEvolve Stage extensions and Skill candidates", () => {
  it("reuses one delegated Task across concurrent creates and rejects a changed goal", async () => {
    delegatedTaskId = "EV-RSI-test";
    const create = (goal: string) => fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ taskType: "full", taskName: "RSI run_test", userId: "user-1",
        botId: "bot-1", goal, maxRounds: 1, inputMode: "direct_goal" }),
    });
    const results = await Promise.all([create("improve"), create("improve")]);
    expect(results.map(response => response.status).sort()).toEqual([200, 201]);
    for (const response of results) expect((await response.json()).task_id).toBe(delegatedTaskId);
    expect((await create("changed")).status).toBe(409);
    expect(await repo.listSteps(delegatedTaskId)).toHaveLength(1);
  });

  it("freezes the fixed Bot flow and permits direct-goal mode to skip Diagnose", async () => {
    const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "按目标直接进化", userId: "user-1", botId: "bot-1",
        goal: "生成本次改进方案。", maxRounds: 3,
        inputMode: "direct_goal",
        stageSelection: { diagnose: false, plan: true, optimize: true },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);
    expect(task.config).toEqual(expect.objectContaining({
      flow: {
        key: "bot_evolution",
        version: "v1",
        stages: { diagnose: false, hardening: false, plan: true, optimize: true },
      },
    }));
    const plan = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    expect(plan.stepType).toBe("plan");
  });

  it("keeps the existing Diagnose task able to stop after Diagnose", async () => {
    const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "diagnose", taskName: "只执行诊断", userId: "user-1", botId: "bot-1",
        model: "GLM-5.1", judgeBackend: "subagent", maxSessions: 10,
        diagnoseIntent: "检查最近的失败 Session。",
        stageSelection: { diagnose: true, plan: false, optimize: false },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);
    expect(task.config).toEqual(expect.objectContaining({
      flow: {
        key: "bot_evolution",
        version: "v1",
        stages: { diagnose: true, hardening: false, plan: false, optimize: false },
      },
    }));
    const diagnose = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    expect(diagnose.stepType).toBe("diagnose");

    const diagnosed = await callback(String(task.task_id), diagnose.stepId, {
      status: "succeeded", output: diagnoseOutput(),
    });
    expect(diagnosed.response.status).toBe(200);
    expect(diagnosed.body.nextStep).toBeNull();
    expect((await repo.findTask(String(task.task_id)))?.status).toBe("completed");
    expect((await repo.listSteps(String(task.task_id))).some((step) => step.step_type === "plan")).toBe(false);
  });

  it("rejects invalid Stage switch dependencies and extensions on disabled Stages", async () => {
    const invalidDependency = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "无规划优化", userId: "user-1", botId: "bot-1",
        goal: "提升完成率。", maxRounds: 3,
        stageSelection: { diagnose: true, plan: false, optimize: true },
      }),
    });
    expect(invalidDependency.status).toBe(400);
    expect((await invalidDependency.json()).error).toContain("必须执行规划和优化");

    const implementationId = await seedStageImplementation("preprocess", "diagnose");
    const disabledExtension = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "关闭诊断", userId: "user-1", botId: "bot-1",
        goal: "提升完成率。", inputMode: "direct_goal", maxRounds: 3,
        stageSelection: { diagnose: false, plan: true, optimize: true },
        stageExtensions: { diagnose: { preprocess: { enabled: true, implementationId } } },
      }),
    });
    expect(disabledExtension.status).toBe(422);
    expect((await disabledExtension.json()).error).toContain("已关闭");

    const replaceImplementationId = await seedStageImplementation("replace", "diagnose");
    const conflictingExtensions = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "冲突的自定义实现", userId: "user-1", botId: "bot-1",
        goal: "提升完成率。", maxRounds: 3,
        diagnoseIntent: "检查最近的失败 Session。",
        stageExtensions: { diagnose: {
          preprocess: { enabled: true, implementationId },
          replace: { enabled: true, implementationId: replaceImplementationId },
        } },
      }),
    });
    expect(conflictingExtensions.status).toBe(422);
    expect((await conflictingExtensions.json()).error).toContain("整体替换不能与前置处理或后置处理同时启用");
  });

  it("runs preprocess, the real built-in Stage, and only then passes integration testing", async () => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        botId: "bot-1",
        caseInput: { diagnose_goal: "检查真实 Session 中的失败原因" },
      }),
    });
    const startedText = await started.text();
    expect(started.status, startedText).toBe(201);
    const task = JSON.parse(startedText) as { taskId: string; stepId: string };
    expect((await repo.findStep(task.stepId))?.step_type).toBe("stage_extension");
    const testConfig = JSON.parse((await repo.findTask(task.taskId))!.config_json!);
    expect(testConfig.targetSkill).toBeUndefined();
    expect(testConfig.flow).toBeUndefined();
    expect(testConfig.sessionSource).toEqual({ mode: "local" });
    expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();

    const preprocessed = await callback(task.taskId, task.stepId, {
      status: "succeeded",
      output: { hitl: false, result: { summary: "测试输入已准备", changed: false } },
    });
    expect(preprocessed.response.status).toBe(200);
    const diagnoseStep = (await repo.listSteps(task.taskId)).find((step) => step.step_type === "diagnose");
    expect(diagnoseStep).toBeTruthy();
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status).toBe("testing");

    const diagnosed = await callback(task.taskId, diagnoseStep!.step_id, {
      status: "succeeded", output: diagnoseOutput(),
    });
    expect(diagnosed.response.status).toBe(200);
    expect((await repo.findTask(task.taskId))?.status).toBe("completed");
    const verified = await stageSkillRepo.findImplementation(implementationId);
    expect(verified?.status).toBe("registered");
    expect(verified?.integration_test_status).toBe("test_passed");
    expect((await repo.listSteps(task.taskId)).map((step) => step.step_type)).toEqual(["stage_extension", "diagnose"]);
  });

  it.each([
    ["diagnose", "preprocess"], ["plan", "replace"],
  ] as const)("freezes a real isolated fixture for Skill development %s/%s tests", async (stage, mode) => {
    const implementationId = await seedStageImplementation(mode, stage, "skill_evolution");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: stage === "diagnose"
        ? { diagnose_goal: "检查真实目标" }
        : { goal: "明确目标说明", diagnose_result: diagnoseOutput() } }),
    });
    expect(started.status).toBe(201);
    const { taskId, stepId } = await started.json();
    expect(putObject).toHaveBeenCalledTimes(1);
    const [key, bytes, contentType] = putObject.mock.calls[0];
    expect(key).toBe(`stage-tests/${taskId}/fixtures/skill-description-v2/package.zip`);
    expect(contentType).toBe("application/zip");
    const zip = await JSZip.loadAsync(bytes);
    expect(Object.keys(zip.files)).toEqual(["SKILL.md"]);
    expect(await zip.file("SKILL.md")!.async("string")).toContain("name: stage-test-text-summary");
    const sha256 = createHash("sha256").update(bytes).digest("hex");
    const config = JSON.parse((await repo.findTask(taskId))!.config_json!);
    expect(config.targetSkill).toBeUndefined();
    expect(config.flow).toBeUndefined();
    expect(config.caseInput.target_skill).toBeUndefined();
    expect(config.stageTest.fixture).toEqual({
      kind: "stage_test_fixture", fixtureId: "skill-description-v2", version: 2,
      taskId, sha256, ref: `oss://clawevolve-artifacts/${key}`,
    });
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/input`);
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.task).toEqual({ taskId, taskType: "stage_test", targetBotId: "bot-1" });
    expect(payload.input.task).toEqual({ task_id: taskId, task_type: "stage_test", target_bot_id: "bot-1" });
    expect(payload.resources).toEqual({ testSkillFixture: {
      kind: "stage_test_fixture", fixtureId: "skill-description-v2", version: 2,
      taskId, sha256, package: { method: "GET", url: "https://oss.example.test/signed" },
    } });
    const workspace = `/home/admin/.openclaw/clawevolve_workspaces/${taskId}/workspace`;
    expect(payload.input.target_skill).toEqual({
      kind: "stage_test_fixture", fixture_id: "skill-description-v2",
      asset_id: `fixture:${taskId}:skill-description-v2`, skill_id: "fixture:skill-description-v2",
      name: "stage-test-text-summary", workspace,
      path: `${workspace}/skills/skills-local/stage-test-text-summary`, baseline_sha256: sha256,
    });
    expect(createSignedUrl).toHaveBeenCalledWith(key, "GET", expect.any(Number));
    expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
    expect((await repo.listSteps(taskId)).some((s) => ["skill_prepare", "skill_finalize"].includes(s.step_type))).toBe(false);
    expect((await repo.findTask(taskId))?.status).not.toBe("completed");
    // These are protocol reports, not evidence of a model executing the fixture.
    const completed = { status: "succeeded", output: { hitl: false, result: stage === "diagnose"
      ? { summary: "已检查测试副本", changed: false } : planOutput() } };
    expect((await callback(taskId, stepId, completed)).response.status).toBe(200);
    const dispatchCount = dispatch.mock.calls.length;
    expect((await callback(taskId, stepId, completed)).response.status).toBe(200);
    expect(dispatch.mock.calls.length).toBe(dispatchCount);
    if (stage === "diagnose") {
      expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status).toBe("testing");
      const builtin = (await repo.listSteps(taskId)).find((s) => s.step_type === "diagnose")!;
      expect((await callback(taskId, builtin.step_id, { status: "succeeded", output: diagnoseOutput() })).response.status).toBe(200);
    }
    expect((await repo.findTask(taskId))?.status).toBe("completed");
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status).toBe("test_passed");
    expect((await repo.listSteps(taskId)).some((s) => ["skill_prepare", "skill_finalize", "optimize"].includes(s.step_type))).toBe(false);
    for (const decision of ["accept", "reject"]) {
      const response = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/skill-decision`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ decision }),
      });
      expect(response.status).toBe(409);
    }
    expect(await skillAssetRepo.listAssets("user-1")).toEqual([]);
    expect(await db.query("SELECT id FROM ce_skill_events")).toEqual([]);
    expect(await db.query("SELECT version_id FROM ce_skill_versions")).toEqual([]);
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
  });

  it.each(["targetSkillAssetId", "target_skill"])("rejects obsolete Stage test target binding %s before dispatch", async (field) => {
    const implementationId = await seedStageImplementation("replace", "diagnose");
    const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: {
        diagnose_goal: "检查 Session",
        ...(field === "target_skill" ? { target_skill: { path: "/original-skill" } } : {}),
      }, ...(field === "targetSkillAssetId" ? { targetSkillAssetId: "SKILL-TARGET" } : {}) }),
    });
    expect(response.status).toBe(400);
    expect((await response.json()).error).toContain("不绑定待进化 Skill");
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_task_id).toBeNull();
    expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();
  });

  it.each([
    ["bot_evolution", "diagnose", "preprocess"],
    ["bot_evolution", "plan", "replace"],
    [undefined, "diagnose", "preprocess"],
    [undefined, "plan", "replace"],
    ["skill_evolution", "diagnose", "replace"],
    ["skill_evolution", "plan", "preprocess"],
  ] as const)("does not inject a fixture for %s development %s/%s", async (flow, stage, mode) => {
    const implementationId = await seedStageImplementation(mode, stage, flow);
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", flow: "skill_evolution", caseInput: {
        diagnose_goal: "Skill 说明加固", goal: "Skill 说明加固", diagnose_result: diagnoseOutput(),
      } }),
    });
    expect(started.status).toBe(201);
    const { taskId, stepId } = await started.json();
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/input`);
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.resources).toBeUndefined();
    expect(payload.input.target_skill).toBeUndefined();
    expect(putObject).not.toHaveBeenCalled();
    expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();
  });

  it.each(["resources", "testSkillFixture", "stageTest"])("rejects user-supplied fixture control field %s before creating a test", async (field) => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    for (const inCase of [false, true]) {
      const forged = { testSkillFixture: { package: { method: "GET", url: "https://attacker.invalid/package.zip" } } };
      const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ botId: "bot-1", ...(!inCase ? { [field]: forged } : {}),
          caseInput: { diagnose_goal: "目标", ...(inCase ? { [field]: forged } : {}) } }),
      });
      expect(response.status).toBe(400);
    }
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_task_id).toBeNull();
    expect(putObject).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("keeps the same fixture and answered HITL through dispatch recovery and an unstarted canceled retry", async () => {
    const implementationId = await seedStageImplementation("replace", "plan", "skill_evolution");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { goal: "明确目标", diagnose_result: diagnoseOutput() } }),
    });
    const { taskId, stepId } = await started.json();
    let signature = 0;
    createSignedUrl.mockImplementation(async (key: string) => `https://oss.example.test/${key}?sig=${++signature}`);
    const readInput = async (id: string) => {
      const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${id}/input?fixtureId=evil&url=https://attacker.invalid`);
      expect(response.status).toBe(200);
      return response.json();
    };
    const original = await readInput(stepId);
    const renewed = await readInput(stepId);
    expect(renewed.resources.testSkillFixture.package.url).not.toBe(original.resources.testSkillFixture.package.url);
    expect(renewed.input.target_skill).toEqual(original.input.target_skill);
    const waiting = await callback(taskId, stepId, { status: "succeeded", output: {
      hitl: true, question: { tag: "scope", format: "text", content: "范围？" },
    } });
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/interactions/${interactionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer: "只检查说明" }),
    });
    expect(answered.status).toBe(200);
    const resumed = await readInput(stepId);
    expect(resumed.input.target_skill).toEqual(original.input.target_skill);
    expect(resumed.input.human_input).toBeTruthy();
    await repo.markDispatchFailed(stepId, "恢复投递时设备已失效");
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/retry`, {
      method: "POST", headers: { "X-User-Id": "user-1" },
    });
    expect(retry.status).toBe(201);
    const newStepId = (await retry.json()).step.stepId;
    expect(newStepId).not.toBe(stepId);
    const retried = await readInput(newStepId);
    expect(retried.input.target_skill).toEqual(original.input.target_skill);
    expect(retried.resources.testSkillFixture.sha256).toBe(original.resources.testSkillFixture.sha256);
    expect(retried.input.human_input).toEqual(resumed.input.human_input);
    const canceled = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${newStepId}/cancel`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ reason: "发现旧服务未携带已答表单，取消未开始的无效重试" }),
    });
    expect(canceled.status).toBe(200);
    const secondRetry = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${newStepId}/retry`, {
      method: "POST", headers: { "X-User-Id": "user-1" },
    });
    expect(secondRetry.status).toBe(201);
    const secondRetryStepId = (await secondRetry.json()).step.stepId;
    const secondRetried = await readInput(secondRetryStepId);
    expect(secondRetried.input.human_input).toEqual(resumed.input.human_input);
    expect(putObject).toHaveBeenCalledTimes(1);
  });

  it("keeps answered HITL when retrying a custom core protocol failure", async () => {
    const implementationId = await seedStageImplementation("replace", "plan", "skill_evolution");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { goal: "明确目标", diagnose_result: diagnoseOutput() } }),
    });
    const { taskId, stepId } = await started.json();
    const waiting = await callback(taskId, stepId, { status: "succeeded", output: {
      hitl: true, question: { tag: "scope", format: "text", content: "范围？" },
    } });
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/interactions/${interactionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer: "只检查说明" }),
    });
    expect(answered.status).toBe(200);
    const resumedResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/input`);
    const resumed = await resumedResponse.json();
    expect(resumed.input.human_input).toBeTruthy();
    const failed = await callback(taskId, stepId, {
      status: "failed",
      error: { code: "STAGE_CORE_EXECUTION_FAILED", message: "result.json missing", retryable: true },
    });
    expect(failed.response.status).toBe(200);
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/retry`, {
      method: "POST", headers: { "X-User-Id": "user-1" },
    });
    expect(retry.status).toBe(201);
    const retryStepId = (await retry.json()).step.stepId;
    const retriedResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${retryStepId}/input`);
    const retried = await retriedResponse.json();
    expect(retried.input.human_input).toEqual(resumed.input.human_input);
  });

  it("does not create or dispatch a fixture test when package persistence fails", async () => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    putObject.mockRejectedValueOnce(new Error("fixture storage unavailable"));
    const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "目标" } }),
    });
    expect(response.status).toBe(500);
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_task_id).toBeNull();
    expect(await db.query("SELECT task_id FROM ce_tasks")).toEqual([]);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("does not grant fixture resources through another owner's development or implementation", async () => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    const create = (owner: string) => fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": owner },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "目标" } }),
    });
    expect((await create("user-2")).status).toBe(404);
    await db.exec("UPDATE ce_stage_developments SET owner_user_id = 'user-2'");
    expect((await create("user-1")).status).toBe(409);
    expect(putObject).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("refuses to sign a fixture ref that escaped its frozen task boundary", async () => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", "skill_evolution");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "目标" } }),
    });
    const { taskId, stepId } = await started.json();
    const config = JSON.parse((await repo.findTask(taskId))!.config_json!);
    config.stageTest.fixture.ref = "oss://clawevolve-artifacts/evolve/stage-tests/OTHER/fixtures/skill-description-v1/package.zip";
    await repo.updateTaskConfig(taskId, config);
    createSignedUrl.mockClear();
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/input`);
    expect(response.status).toBe(409);
    expect(createSignedUrl).not.toHaveBeenCalled();
    expect((await fetch(`${baseUrl}/api/evolve/internal/tasks/OTHER/steps/${stepId}/input`)).status).toBe(404);
  });

  it.each(["skill_evolution", "bot_evolution"] as const)("does not deliver saved business resource impersonation for %s", async (flow) => {
    const implementationId = await seedStageImplementation("preprocess", "diagnose", flow);
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "目标" } }),
    });
    expect(started.status).toBe(201);
    const { taskId, stepId } = await started.json();
    // Simulate an old saved/retried business input; never migrate or overwrite it.
    const savedInput = JSON.stringify({
      diagnose_goal: "保留业务目标", session_source: { mode: "local" },
      task: { task_id: "OTHER", task_type: "full", target_bot_id: "OTHER" },
      resources: { testSkillFixture: { package: { method: "GET", url: "https://attacker.invalid/fixture.zip" } } },
      testSkillFixture: { ref: "oss://other/fixture.zip" }, stageTest: { fixture: { taskId: "OTHER" } },
      target_skill: { kind: "stage_test_fixture", path: "/original", workspace: "/" },
    });
    await db.exec("UPDATE ce_stage_extension_runs SET initial_input_json = ? WHERE step_id = ?", [savedInput, stepId]);
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/input`);
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.input.diagnose_goal).toBe("保留业务目标");
    expect(payload.input.task).toEqual({ task_id: taskId, task_type: "stage_test", target_bot_id: "bot-1" });
    expect(payload.input.resources).toBeUndefined();
    expect(payload.input.testSkillFixture).toBeUndefined();
    expect(payload.input.stageTest).toBeUndefined();
    if (flow === "skill_evolution") {
      const frozen = JSON.parse((await repo.findTask(taskId))!.config_json!).stageTest.fixture;
      expect(payload.resources.testSkillFixture.sha256).toBe(frozen.sha256);
      expect(payload.resources.testSkillFixture.package.url).toBe("https://oss.example.test/signed");
      expect(payload.input.target_skill.asset_id).toBe(`fixture:${taskId}:skill-description-v2`);
      expect(payload.input.target_skill.path).toBe(`/home/admin/.openclaw/clawevolve_workspaces/${taskId}/workspace/skills/skills-local/stage-test-text-summary`);
    } else {
      expect(payload.resources).toBeUndefined();
      expect(payload.input.target_skill).toBeUndefined();
    }
    expect((await stageSkillRepo.findExtensionRun(stepId))!.initial_input_json).toBe(savedInput);
    expect(createSignedUrl.mock.calls.every(([key]) => !String(key).includes("other"))).toBe(true);
  });

  it("does not allow Stage tests to apply a Skill version", async () => {
    const implementationId = await seedStageImplementation("replace", "diagnose");
    const response = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查 Session" } }),
    });
    expect(response.status).toBe(201);
    const { taskId } = await response.json();
    for (const decision of ["accept", "reject"]) {
      const attempt = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/skill-decision`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ decision }),
      });
      expect(attempt.status).toBe(409);
      expect((await attempt.json()).error).toContain("Stage 集成测试不能");
    }
  });

  it("runs the real built-in Stage before a postprocess patch", async () => {
    const implementationId = await seedStageImplementation("postprocess", "diagnose");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        botId: "bot-1",
        caseInput: { diagnose_goal: "检查真实 Session 中的失败原因" },
      }),
    });
    const startedText = await started.text();
    expect(started.status, startedText).toBe(201);
    const task = JSON.parse(startedText) as { taskId: string; stepId: string };
    expect((await repo.findStep(task.stepId))?.step_type).toBe("diagnose");

    const diagnosed = await callback(task.taskId, task.stepId, {
      status: "succeeded", output: diagnoseOutput("平台诊断"),
    });
    expect(diagnosed.response.status).toBe(200);
    const extensionStep = (await repo.listSteps(task.taskId)).find((step) => step.step_type === "stage_extension");
    expect(extensionStep).toBeTruthy();

    const postprocessed = await callback(task.taskId, extensionStep!.step_id, {
      status: "succeeded",
      output: {
        hitl: false,
        result: { result_patch: { diagnosis: { summary: "已补充业务判断", issues: [] } } },
      },
    });
    expect(postprocessed.response.status).toBe(200);
    expect((await repo.findTask(task.taskId))?.status).toBe("completed");
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status)
      .toBe("test_passed");
  });

  it("uses a supplied Diagnose result and runs the real built-in Plan during integration testing", async () => {
    const implementationId = await seedStageImplementation("preprocess", "plan");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        botId: "bot-1",
        caseInput: {
          goal: "基于诊断结果形成可执行的优化方案",
          diagnose_result: diagnoseOutput(),
        },
      }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    expect(started.status).toBe(201);
    expect((await repo.findStep(task.stepId))?.step_type).toBe("stage_extension");
    expect((await repo.listSteps(task.taskId)).some((step) => step.step_type === "diagnose")).toBe(true);

    const preprocessed = await callback(task.taskId, task.stepId, {
      status: "succeeded",
      output: { hitl: false, result: { summary: "规划前业务信息已补充", changed: false } },
    });
    expect(preprocessed.response.status).toBe(200);
    const planStep = (await repo.listSteps(task.taskId)).find((step) => step.step_type === "plan");
    expect(planStep?.command).toContain("/clawevolve-plan");

    const planned = await callback(task.taskId, planStep!.step_id, {
      status: "succeeded", output: planOutput(),
    });
    expect(planned.response.status).toBe(200);
    expect((await repo.findTask(task.taskId))?.status).toBe("completed");
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status)
      .toBe("test_passed");
  });

  it("uses a supplied Plan result and runs the real built-in Optimize during integration testing", async () => {
    const implementationId = await seedStageImplementation("preprocess", "optimize");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        botId: "bot-1",
        caseInput: { round: 1, plan_result: planOutput() },
      }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    expect(started.status).toBe(201);
    expect((await repo.findStep(task.stepId))?.step_type).toBe("stage_extension");
    expect((await repo.listSteps(task.taskId)).some((step) => step.step_type === "plan")).toBe(true);

    const preprocessed = await callback(task.taskId, task.stepId, {
      status: "succeeded",
      output: { hitl: false, result: { summary: "优化前业务约束已补充", changed: false } },
    });
    expect(preprocessed.response.status).toBe(200);
    const optimizeStep = (await repo.listSteps(task.taskId)).find((step) => step.step_type === "optimize");
    expect(optimizeStep?.command).toContain("/clawevolve-workflow --stage optimize");
    expect(optimizeStep?.command).toContain("--model GLM-5.1");
    expect(JSON.parse((await repo.findTask(task.taskId))!.config_json).model).toBe("GLM-5.1");

    const optimized = await callback(task.taskId, optimizeStep!.step_id, {
      status: "succeeded", output: optimizeOutput(optimizeStep!.step_id),
    });
    expect(optimized.response.status).toBe(200);
    expect((await repo.findTask(task.taskId))?.status).toBe("completed");
    expect((await stageSkillRepo.findImplementation(implementationId))?.integration_test_status)
      .toBe("test_passed");
  });

  it("runs a registered preprocess before the ordinary Diagnose and preserves the fixed flow", async () => {
    const implementationId = await seedStageImplementation("preprocess");
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "带预处理的诊断", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1",
        diagnoseIntent: "检查最近的失败 Session。",
        stageExtensions: { diagnose: { preprocess: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);
    const extension = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    expect(extension.stepType).toBe("stage_extension");

    const preprocessed = await callback(String(task.task_id), extension.stepId, {
      status: "succeeded",
      output: { hitl: false, result: { summary: "输入检查完成", changed: false } },
    });
    expect(preprocessed.response.status).toBe(200);
    expect(preprocessed.body.nextStep).toEqual(expect.objectContaining({ stepType: "diagnose" }));
    const diagnose = (await repo.listSteps(String(task.task_id))).find((step) => step.step_type === "diagnose");
    expect(diagnose?.command).toContain("/clawevolve-diagnose");

    const diagnosed = await callback(String(task.task_id), diagnose!.step_id, {
      status: "succeeded", output: diagnoseOutput(),
    });
    expect(diagnosed.response.status).toBe(200);
    expect(diagnosed.body.nextStep).toEqual(expect.objectContaining({ stepType: "plan" }));
    const plan = (await repo.listSteps(String(task.task_id))).find((step) => step.step_type === "plan");
    const planned = await callback(String(task.task_id), plan!.step_id, {
      status: "succeeded",
      output: planOutput(),
    });
    expect(planned.response.status).toBe(200);
    expect((await repo.findTask(String(task.task_id)))?.status).toBe("completed");
  });

  it("pauses a replacement Stage for HITL and resumes the same Step with the answer", async () => {
    const implementationId = await seedStageImplementation("replace");
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "需要确认的诊断", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "确认业务规则。",
        stageExtensions: { diagnose: { replace: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    const step = (task.steps as Array<{ stepId: string }>)[0];
    const waiting = await callback(String(task.task_id), step.stepId, {
      status: "succeeded",
      output: {
        hitl: true,
        question: { tag: "confirm-rule", format: "text", content: "是否允许重试？" },
      },
    });
    expect(waiting.response.status).toBe(200);
    expect(waiting.body.status).toBe("waiting_context");
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    const resumedMessageId = `${step.stepId}:hitl:${interactionId}`;
    dispatch.mockResolvedValueOnce({
      runId: resumedMessageId, sessionId: "resumed-stage-session",
      platformResponse: { data: { message_id: resumedMessageId, session_id: "resumed-stage-session" } },
    });
    const answered = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${step.stepId}/interactions/${interactionId}/answer`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ answer: "不允许" }),
      },
    );
    expect(answered.status).toBe(200);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepId: step.stepId,
      messageId: `${step.stepId}:hitl:${interactionId}`,
      callbackUrl: expect.stringContaining(`/steps/${step.stepId}/`),
    }));
    expect(await repo.findStep(step.stepId)).toEqual(expect.objectContaining({
      bot_run_id: resumedMessageId, bot_session_id: "resumed-stage-session",
    }));
    const callsAfterAnswer = dispatch.mock.calls.length;
    const duplicateAnswer = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${step.stepId}/interactions/${interactionId}/answer`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ answer: "不允许" }),
      },
    );
    expect(duplicateAnswer.status).toBe(409);
    expect(dispatch.mock.calls.length).toBe(callsAfterAnswer);

    const inputResponse = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${step.stepId}/input`,
    );
    const input = await inputResponse.json() as { input: Record<string, unknown> };
    expect(input.input.human_input).toEqual({
      tag: "confirm-rule",
      content: "不允许",
      history: [{
        question: { tag: "confirm-rule", format: "text", content: "是否允许重试？" },
        answer: "不允许",
      }],
    });

    const completed = await callback(String(task.task_id), step.stepId, {
      status: "succeeded", output: { hitl: false, result: diagnoseOutput("规则已确认") },
    });
    expect(completed.response.status).toBe(200);
    expect(completed.body.nextStep).toEqual(expect.objectContaining({ stepType: "plan" }));
    const plan = (await repo.listSteps(String(task.task_id))).find((item) => item.step_type === "plan");
    const planned = await callback(String(task.task_id), plan!.step_id, {
      status: "succeeded",
      output: planOutput(),
    });
    expect(planned.response.status).toBe(200);
    expect((await repo.findTask(String(task.task_id)))?.status).toBe("completed");
    expect((await repo.listSteps(String(task.task_id))).filter((item) => item.step_type === "diagnose")).toHaveLength(1);
  });

  it("continues only the current custom Stage in a new Step with the prior result and user feedback", async () => {
    const implementationId = await seedStageImplementation("replace");
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "诊断反馈循环", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "检查业务规则。",
        stageExtensions: { diagnose: { replace: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status, JSON.stringify(task)).toBe(201);
    expect(task.status, JSON.stringify(task)).not.toBe("failed");
    const first = (await repo.listSteps(String(task.task_id)))[0];
    expect(first).toBeDefined();
    const firstResult = diagnoseOutput("第一轮诊断结果");
    const waiting = await callback(String(task.task_id), first.step_id, {
      status: "succeeded",
      output: {
        hitl: false,
        result: firstResult,
        loop: {
          action: "request_feedback",
          prompt: "接受当前诊断，或补充意见后再诊断一轮。",
          accepts: { text: true, files: [".txt"] },
        },
      },
    });
    expect(waiting.response.status, JSON.stringify(waiting.body)).toBe(200);
    expect(waiting.body).toMatchObject({ status: "waiting_context", nextStep: null });
    const interaction = waiting.body.interaction as { interactionId: string; question: Record<string, unknown> };
    expect(interaction.question).toEqual({
      kind: "loop_feedback",
      action: "request_feedback",
      prompt: "接受当前诊断，或补充意见后再诊断一轮。",
      accepts: { text: true, files: [".txt"] },
    });

    const uploadResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${first.step_id}/interactions/${interaction.interactionId}/files/upload-url`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ name: "rules.txt", size: 3, sha256: "a".repeat(64), contentType: "text/plain" }),
      },
    );
    const upload = await uploadResponse.json() as { artifact: Record<string, unknown> };
    expect(uploadResponse.status, JSON.stringify(upload)).toBe(200);
    expect(upload.artifact).toMatchObject({ name: "rules.txt", size: 3, sha256: "a".repeat(64) });
    expect(String(upload.artifact.ref)).toContain(`/evolution/${task.task_id}/stage-feedback/${interaction.interactionId}/`);

    const answered = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${first.step_id}/interactions/${interaction.interactionId}/answer`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ answer: { action: "continue", feedback: {
          text: "重点复核边界情况", files: [upload.artifact],
        } } }),
      },
    );
    const continued = await answered.json();
    expect(answered.status, JSON.stringify(continued)).toBe(201);
    expect(continued.nextStep).toMatchObject({ stepType: "diagnose" });

    const feedbackDownloadResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${first.step_id}/interactions/${interaction.interactionId}/files/0/download-url`,
      { headers: { "X-User-Id": "user-1" } },
    );
    const feedbackDownload = await feedbackDownloadResponse.json();
    expect(feedbackDownloadResponse.status, JSON.stringify(feedbackDownload)).toBe(200);
    expect(feedbackDownload).toMatchObject({ filename: "rules.txt", size: 3 });
    expect(String(feedbackDownload.url)).toContain("https://oss.example.test/signed");

    const secondStepId = String(continued.nextStep.stepId);
    expect(secondStepId).not.toBe(first.step_id);
    expect((await repo.findStep(secondStepId))?.round_no).toBe((await repo.findStep(first.step_id))?.round_no);

    const inputResponse = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${secondStepId}/input`,
    );
    const input = await inputResponse.json();
    expect(inputResponse.status, JSON.stringify(input)).toBe(200);
    expect(input.input.loop).toEqual({
      round: 2,
      previous_result: firstResult,
      user_feedback: { text: "重点复核边界情况", files: [{
        ...upload.artifact,
        download: { method: "GET", url: "https://oss.example.test/signed" },
      }] },
    });

    const completed = await callback(String(task.task_id), secondStepId, {
      status: "succeeded", output: { hitl: false, result: diagnoseOutput("第二轮诊断结果") },
    });
    expect(completed.response.status, JSON.stringify(completed.body)).toBe(200);
    expect(completed.body.nextStep).toMatchObject({ stepType: "plan" });
    expect((await repo.listSteps(String(task.task_id))).filter((item) => item.step_type === "diagnose")).toHaveLength(2);
  });

  it("accepts the current custom Stage result without creating another loop Step", async () => {
    const implementationId = await seedStageImplementation("replace");
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "接受诊断结果", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "检查业务规则。",
        stageExtensions: { diagnose: { replace: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    const first = (await repo.listSteps(String(task.task_id)))[0];
    const firstResult = diagnoseOutput("可直接接受");
    const waiting = await callback(String(task.task_id), first.step_id, {
      status: "succeeded",
      output: { hitl: false, result: firstResult, loop: {
        action: "request_feedback", prompt: "是否接受？", accepts: { text: true, files: [] },
      } },
    });
    const interaction = waiting.body.interaction as { interactionId: string };
    const answered = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${first.step_id}/interactions/${interaction.interactionId}/answer`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ answer: { action: "accept" } }),
      },
    );
    const accepted = await answered.json();
    expect(answered.status, JSON.stringify(accepted)).toBe(200);
    expect(accepted.nextStep).toMatchObject({ stepType: "plan" });
    expect(await repo.findStep(first.step_id)).toMatchObject({ status: "succeeded" });
    expect(JSON.parse((await repo.findStep(first.step_id))!.output_json!)).toEqual(firstResult);
    expect((await repo.listSteps(String(task.task_id))).filter((item) => item.step_type === "diagnose")).toHaveLength(1);
  });

  it("validates a server-stored structured form and resumes with normalized answers only", async () => {
    const implementationId = await seedStageImplementation("replace");
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "结构化表单诊断", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "确认业务规则。",
        stageExtensions: { diagnose: { replace: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    const step = (task.steps as Array<{ stepId: string }>)[0];
    const question = {
      format: "form", title: "确认加固方案",
      contents: [{ id: "inventory", title: "升级问题清单", format: "markdown", content: "## P0\n\n确认业务边界。" }],
      questions: [
        { id: "tier", type: "single_choice", title: "加固等级", required: true,
          options: [{ value: "tier1", label: "基础加固" }, { value: "tier2", label: "深度加固" }] },
        { id: "notes", type: "long_text", title: "业务补充", required: false,
          validation: { maxLength: 100 } },
      ],
    };
    const waiting = await callback(String(task.task_id), step.stepId, {
      status: "succeeded", output: { hitl: true, question },
    });
    expect(waiting.response.status).toBe(200);
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    const forged = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${step.stepId}/interactions/${interactionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer: { answers: { tier: { value: "tier99" }, injected: { value: "x" } } } }),
    });
    expect(forged.status).toBe(400);
    expect(await repo.findStep(step.stepId)).toMatchObject({ status: "waiting_context" });
    const answer = { answers: { tier: { value: "tier1", comment: "保留业务语义" }, notes: { value: "重点检查异常分支" } } };
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${step.stepId}/interactions/${interactionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer }),
    });
    expect(answered.status).toBe(200);
    const inputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${step.stepId}/input`);
    const input = await inputResponse.json();
    expect(inputResponse.status, JSON.stringify(input)).toBe(200);
    expect(input.input.human_input).toEqual({
      ...answer,
      history: [{ question, answer }],
    });

    const tierQuestion = {
      format: "form", title: "确认 Tier 推荐",
      contents: [{ id: "tier-score", title: "六维评分与 Tier 推荐", format: "markdown", content: "推荐 **Tier 1**。" }],
      questions: [{ id: "tier_confirm", type: "single_choice", title: "确认加固等级", required: true,
        options: [{ value: "tier1", label: "Tier 1" }, { value: "tier2", label: "Tier 2" }] }],
    };
    const secondWaiting = await callback(String(task.task_id), step.stepId, {
      status: "succeeded", output: { hitl: true, question: tierQuestion },
    });
    expect(secondWaiting.response.status).toBe(200);
    const secondInteractionId = String((secondWaiting.body.interaction as Record<string, unknown>).interactionId);
    const tierAnswer = { answers: { tier_confirm: { value: "tier1", comment: "按推荐等级执行" } } };
    const secondAnswered = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${step.stepId}/interactions/${secondInteractionId}/answer`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer: tierAnswer }),
    });
    expect(secondAnswered.status).toBe(200);
    const resumedInputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${step.stepId}/input`);
    const resumedInput = await resumedInputResponse.json();
    expect(resumedInput.input.human_input).toEqual({
      ...tierAnswer,
      history: [{ question, answer }, { question: tierQuestion, answer: tierAnswer }],
    });
  });

  it('updates one Skill optimization event when a Stage waits for and receives user input', async () => {
    await skillAssetRepo.createAsset({ assetId: 'SKILL-HITL-EVENT', versionId: 'SKVER-HITL-EVENT',
      ownerUserId: 'user-1', botId: 'bot-1', externalSkillId: 'hitl-event', displayName: 'HITL Skill',
      packageRef: 'baseline', packageSha256: 'baseline-sha' });
    const implementationId = await seedStageImplementation('preprocess');
    const taskId = 'EV-SKILL-HITL-EVENT';
    const stepId = 'STEP-SKILL-HITL-EVENT';
    await repo.createTask({ taskId, taskType: 'full', userId: 'user-1', botId: 'bot-1',
      taskName: '等待加固表单', createdBy: 'user-1', configJson: JSON.stringify({ targetSkill: {
        assetId: 'SKILL-HITL-EVENT', baseline: { versionId: 'SKVER-HITL-EVENT', versionNo: 1 },
      } }) });
    await repo.createStep({ taskId, stepId, stepType: 'stage_extension', stepNo: 1, command: 'fixture' });
    await stageSkillRepo.createExtensionRun({ taskId, stepId, stage: 'diagnose', mode: 'preprocess', implementationId });
    const waiting = await callback(taskId, stepId, { status: 'succeeded', output: { hitl: true,
      question: { tag: 'hardening', format: 'text', content: '请选择加固等级' } } });
    expect(waiting.response.status).toBe(200);
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    const waitingEvent = (await skillAssetRepo.listEvents('user-1')).find(event => event.task_id === taskId)!;
    expect(waitingEvent).toMatchObject({ event_type: 'optimization', status: 'waiting_user_input',
      waiting_interaction_id: interactionId });
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/interactions/${interactionId}/answer`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' },
      body: JSON.stringify({ answer: '基础加固' }),
    });
    expect(answered.status).toBe(200);
    const resumedEvent = (await skillAssetRepo.listEvents('user-1')).find(event => event.task_id === taskId)!;
    expect(resumedEvent).toMatchObject({ id: waitingEvent.id, status: 'running', waiting_interaction_id: null });
    expect((await skillAssetRepo.listEvents('user-1')).filter(event => event.task_id === taskId)).toHaveLength(1);
  });

  it.each(["failed", "canceled", "succeeded"])("does not reopen a %s Stage after a late HITL report", async (terminalStatus) => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查本次会话" } }),
    });
    expect(started.status).toBe(201);
    const task = await started.json() as { taskId: string; stepId: string };
    const terminal = await callback(task.taskId, task.stepId, {
      status: terminalStatus,
      ...(terminalStatus === "succeeded" ? { output: { hitl: false, result: diagnoseOutput() } } : {}),
    });
    expect(terminal.response.status).toBe(200);
    const beforeTask = await repo.findTask(task.taskId);
    const beforeStep = await repo.findStep(task.stepId);
    const callsBefore = dispatch.mock.calls.length;
    const late = await callback(task.taskId, task.stepId, {
      status: "succeeded",
      output: { hitl: true, question: { tag: "late", format: "text", content: "晚到的问题" } },
    });
    expect(late.response.status).toBe(409);
    expect(await repo.findTask(task.taskId)).toEqual(beforeTask);
    expect(await repo.findStep(task.stepId)).toEqual(beforeStep);
    expect(await stageSkillRepo.findWaitingInteraction(task.taskId, task.stepId)).toBeNull();
    expect(dispatch.mock.calls.length).toBe(callsBefore);
  });

  it("retries a Stage with its frozen implementation and input but without old HITL or output", async () => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "原始测试目标" } }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    const originalInputResponse = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${task.taskId}/steps/${task.stepId}/input`,
    );
    expect(originalInputResponse.status).toBe(200);
    const originalInput = await originalInputResponse.json() as { input: Record<string, unknown> };
    const waiting = await callback(task.taskId, task.stepId, {
      status: "succeeded", output: { hitl: true, question: { tag: "old", format: "text", content: "旧问题" } },
    });
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    await stageSkillRepo.answerInteraction(interactionId, "旧答案不得复制");
    expect((await callback(task.taskId, task.stepId, { status: "failed" })).response.status).toBe(200);
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${task.taskId}/steps/${task.stepId}/retry`, {
      method: "POST", headers: { "X-User-Id": "user-1" },
    });
    expect(retry.status).toBe(201);
    const retried = await retry.json() as { step: { stepId: string } };
    expect(retried.step.stepId).not.toBe(task.stepId);
    const inputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.taskId}/steps/${retried.step.stepId}/input`);
    expect(inputResponse.status).toBe(200);
    const input = await inputResponse.json() as { implementation: Record<string, unknown>; input: Record<string, unknown>; stage: Record<string, unknown> };
    expect(input.implementation).toEqual(expect.objectContaining({ implementationId, version: "v1", packageSha256: "c".repeat(64) }));
    expect(input.stage).toEqual(expect.objectContaining({ key: "diagnose", mode: "replace" }));
    expect(input.input).toEqual({
      ...originalInput.input,
      command: expect.stringContaining(`--step-id ${retried.step.stepId}`),
    });
    expect(input.input.human_input).toBeUndefined();
    expect((await repo.findStep(retried.step.stepId))?.output_json).toBeNull();
    expect(await stageSkillRepo.findExtensionRun(retried.step.stepId)).toBeNull();
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepId: retried.step.stepId,
      stepType: "diagnose",
      agentMessageOnly: false,
    }));
    expect((await repo.findStep(task.stepId))?.status).toBe("failed");
  });

  it.each(["failed", "canceled", "completed"])("does not answer a waiting Stage after its Task is %s", async (taskStatus) => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查本次会话" } }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    const waiting = await callback(task.taskId, task.stepId, {
      status: "succeeded",
      output: { hitl: true, question: { tag: "scope", format: "text", content: "范围？" } },
    });
    const interactionId = String((waiting.body.interaction as Record<string, unknown>).interactionId);
    await repo.updateTaskState({ taskId: task.taskId, status: taskStatus });
    const callsBefore = dispatch.mock.calls.length;
    const answered = await fetch(`${baseUrl}/api/evolve/tasks/${task.taskId}/steps/${task.stepId}/interactions/${interactionId}/answer`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ answer: "不应再推进" }),
    });
    expect(answered.status).toBe(409);
    expect((await stageSkillRepo.findInteraction(interactionId))?.status).toBe("waiting");
    expect((await repo.findStep(task.stepId))?.status).toBe("waiting_context");
    expect(dispatch.mock.calls.length).toBe(callsBefore);
    expect(await repo.resumeWaitingStep(task.stepId)).toBe(false);
  });

  it("keeps failed Stage reports idempotent and rejects late success", async () => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查本次会话" } }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    expect((await callback(task.taskId, task.stepId, { status: "failed" })).response.status).toBe(200);
    const duplicate = await callback(task.taskId, task.stepId, { status: "failed" });
    expect(duplicate.response.status).toBe(200);
    expect(duplicate.body.duplicate).toBe(true);
    const late = await callback(task.taskId, task.stepId, {
      status: "succeeded", output: { hitl: false, result: diagnoseOutput() },
    });
    expect(late.response.status).toBe(409);
    expect((await repo.findTask(task.taskId))?.status).toBe("failed");
    expect((await repo.findStep(task.stepId))?.status).toBe("failed");
  });

  it.each(["running", "succeeded", "waiting_context"])("rejects a late %s Stage report when its Task has failed", async (status) => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查本次会话" } }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    await repo.updateTaskState({ taskId: task.taskId, status: "failed" });
    const beforeStep = await repo.findStep(task.stepId);
    const callsBefore = dispatch.mock.calls.length;
    const late = await callback(task.taskId, task.stepId, {
      status,
      output: status === "waiting_context"
        ? { hitl: true, question: { tag: "late", format: "text", content: "晚到的问题" } }
        : { hitl: false, result: diagnoseOutput() },
    });
    expect(late.response.status).toBe(409);
    expect((await repo.findTask(task.taskId))?.status).toBe("failed");
    expect(await repo.findStep(task.stepId)).toEqual(beforeStep);
    expect(await stageSkillRepo.findWaitingInteraction(task.taskId, task.stepId)).toBeNull();
    expect(dispatch.mock.calls.length).toBe(callsBefore);
  });

  it("allows a succeeded Stage to revise its result without advancing again", async () => {
    const implementationId = await seedStageImplementation("replace");
    const started = await fetch(`${baseUrl}/api/evolve/stage-skills/${implementationId}/integration-tests`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ botId: "bot-1", caseInput: { diagnose_goal: "检查本次会话" } }),
    });
    const task = await started.json() as { taskId: string; stepId: string };
    const report = { status: "succeeded", output: { hitl: false, result: diagnoseOutput() } };
    expect((await callback(task.taskId, task.stepId, report)).response.status).toBe(200);
    const callsBefore = dispatch.mock.calls.length;
    expect((await callback(task.taskId, task.stepId, report)).body.duplicate).toBe(true);
    const revised = await callback(task.taskId, task.stepId, {
      status: "succeeded", summary: "修订摘要",
      output: { hitl: false, result: diagnoseOutput("基于原有证据澄清诊断摘要") },
    });
    expect(revised.response.status).toBe(200);
    expect(revised.body.revised).toBe(true);
    expect((await repo.findStep(task.stepId))?.summary).toBe("修订摘要");
    expect(dispatch.mock.calls.length).toBe(callsBefore);
  });

  it.each([
    { preprocess: false, plan: undefined }, { preprocess: true, plan: undefined },
    { preprocess: false, plan: true }, { preprocess: true, plan: true },
    { preprocess: false, plan: false }, { preprocess: true, plan: false },
  ])("binds a real Skill to the existing Diagnose flow without Optimize or finalize (preprocess=$preprocess, plan=$plan)", async ({ preprocess, plan }) => {
    const runsPlan = plan !== false;
    await seedArcaBot();
    await skillAssetRepo.createAsset({
      assetId: "SKILL-DIAGNOSE", versionId: "SKVER-DIAGNOSE", ownerUserId: "user-1",
      botId: "bot-arca", externalSkillId: "daily-report-zh", displayName: "日报",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-DIAGNOSE/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const implementationId = preprocess ? await seedStageImplementation("preprocess") : undefined;
    if (implementationId) await stageSkillRepo.updateIntegrationTest(implementationId, "TEST-DIAGNOSE", "test_passed");
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ taskType: "diagnose", taskName: "Skill 诊断任务", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.2", diagnoseIntent: "检查日报真实执行", targetSkillAssetId: "SKILL-DIAGNOSE",
        startDate: "2026-09-11", endDate: "2026-09-14",
        stageSelection: { diagnose: true, hardening: false, plan: plan ?? true, optimize: false },
        ...(implementationId ? { stageExtensions: { diagnose: { preprocess: { enabled: true, implementationId } } } } : {}) }),
    });
    expect(response.status, await response.clone().text()).toBe(201);
    const task = await response.json();
    expect(task.task_type).toBe("diagnose");
    expect(task.config.flow).toEqual({ key: "skill_evolution", version: "v1", stages: { diagnose: true, hardening: false, plan: runsPlan, optimize: false } });
    expect(task.config.targetSkill).toMatchObject({ assetId: "SKILL-DIAGNOSE", skillId: "daily-report-zh", ownerUserId: "user-1",
      baseline: { sha256: `sha256:${"a".repeat(64)}` } });
    expect(hostLocalSkills.exportLocalSkill).toHaveBeenCalledWith(expect.objectContaining({ botId: "bot-arca", skillId: "daily-report-zh" }));
    expect(task.steps[0].stepType).toBe("skill_prepare");
    const workspace = `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`;
    const prepared = await callback(task.task_id, task.steps[0].stepId, { status: "succeeded", output: {
      prepared: true, workspace, targetSkillPath: `${workspace}/skills/skills-local/local-skill`,
    } });
    expect(prepared.response.status).toBe(200);
    let next = prepared.body.nextStep as { stepId: string; stepType: string };
    if (preprocess) {
      expect(next.stepType).toBe("stage_extension");
      const inputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${next.stepId}/input`);
      expect(inputResponse.status).toBe(200);
      expect((await inputResponse.json()).input.target_skill).toMatchObject({ workspace, path: `${workspace}/skills/skills-local/local-skill` });
      const processed = await callback(task.task_id, next.stepId, { status: "succeeded", output: {
        hitl: false, result: { summary: "只读准备完成", changed: false },
      } });
      expect(processed.response.status).toBe(200);
      next = processed.body.nextStep as typeof next;
    }
    expect(next.stepType).toBe("diagnose");
    const detailResponse = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}`);
    expect(detailResponse.status).toBe(200);
    const detail = await detailResponse.json() as { steps: Array<{ stepId: string; command: string }> };
    expect(detail.steps.find((step) => step.stepId === next.stepId)?.command)
      .toContain("--intent '时间范围：2026-09-11 至 2026-09-14。检查日报真实执行'");
    const diagnoseInput = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${next.stepId}/input`);
    expect(diagnoseInput.status).toBe(200);
    expect((await diagnoseInput.json()).task.config.targetSkill.candidate.prepared).toMatchObject({
      workspacePath: workspace, skillPath: `${workspace}/skills/skills-local/local-skill`,
    });
    const diagnosed = await callback(task.task_id, next.stepId, { status: "succeeded", output: diagnoseOutput("存在待诊断问题", 1) });
    expect(diagnosed.response.status).toBe(200);
    if (runsPlan) {
      expect(diagnosed.body.nextStep).toMatchObject({ stepType: "plan" });
      const planStep = diagnosed.body.nextStep as { stepId: string };
      const planInput = await fetch(`${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${planStep.stepId}/input`);
      expect(planInput.status).toBe(200);
      expect((await planInput.json()).task.config.targetSkill.candidate.prepared).toMatchObject({
        workspacePath: workspace, skillPath: `${workspace}/skills/skills-local/local-skill`,
      });
      const planned = await callback(task.task_id, planStep.stepId, { status: "succeeded", output: planOutput() });
      expect(planned.response.status, JSON.stringify(planned.body)).toBe(200);
      expect(planned.body.nextStep).toBeNull();
    } else {
      expect(diagnosed.body.nextStep).toBeNull();
    }
    expect((await repo.findTask(task.task_id))?.status).toBe("completed");
    expect((await repo.listSteps(task.task_id)).map((step) => step.step_type)).toEqual([
      "skill_prepare", ...(preprocess ? ["stage_extension"] : []), "diagnose", ...(runsPlan ? ["plan"] : []),
    ]);
    expect(await skillAssetRepo.listVersions("SKILL-DIAGNOSE")).toHaveLength(1);
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
  });

  it.each(["foreign-owner", "wrong-bot", "missing-asset", "invalid-plan", "enable-optimize", "disable-diagnose"])(
    "rejects invalid Skill diagnosis binding or scope before export/task/dispatch: %s", async (reason) => {
      if (reason !== "missing-asset") await skillAssetRepo.createAsset({
        assetId: "SKILL-DIAG-DENIED", versionId: "SKVER-DIAG-DENIED", ownerUserId: reason === "foreign-owner" ? "other" : "user-1",
        botId: reason === "wrong-bot" ? "other-bot" : "bot-1", externalSkillId: "daily-report-zh", displayName: "日报",
        packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-DIAG-DENIED/versions/v1/package.zip",
        packageSha256: `sha256:${"0".repeat(64)}`,
      });
      const selection = reason === "invalid-plan" ? { plan: "true" }
        : reason === "enable-optimize" ? { optimize: true }
          : reason === "disable-diagnose" ? { diagnose: false } : undefined;
      const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
        body: JSON.stringify({ taskType: "diagnose", taskName: "禁止越界诊断", userId: "user-1", botId: "bot-1",
          judgeBackend: "subagent", model: "GLM-5.2", diagnoseIntent: "检查真实执行", targetSkillAssetId: "SKILL-DIAG-DENIED",
          stageSelection: selection, targetSkill: { ownerUserId: "user-1", spaceId: "forged-team", spaceType: "TEAM" } }),
      });
      expect(response.status, await response.clone().text()).toBe(selection ? 400 : 404);
      expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();
      expect(putObject).not.toHaveBeenCalled();
      expect(dispatch).not.toHaveBeenCalled();
      expect(await repo.listTasks()).toEqual([]);
    });

  it("freezes the latest 宿主 Skill and ends without a candidate version when Diagnose finds no cases", async () => {
    await seedArcaBot();
    await skillAssetRepo.createAsset({
      assetId: "SKILL-TARGET", versionId: "SKVER-1", ownerUserId: "user-1",
      botId: "bot-arca", externalSkillId: "ocb-skill-1", displayName: "目标 Skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-TARGET/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const implementationId = await seedStageImplementation("preprocess");
    await stageSkillRepo.updateIntegrationTest(implementationId, "EV-STAGE-TEST-SEED", "test_passed");
    const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "Skill 自进化", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "检查真实效果。",
        goal: "提升真实任务完成率。", maxSessions: 5, maxRounds: 2,
        targetSkillAssetId: "SKILL-TARGET",
        stageExtensions: { diagnose: { preprocess: { enabled: true, implementationId } } },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);
    expect(hostLocalSkills.exportLocalSkill).toHaveBeenCalledWith(expect.objectContaining({
      botId: "bot-arca", skillId: "ocb-skill-1",
    }));
    expect(putObject).toHaveBeenCalledWith(
      expect.stringMatching(/^skills\/tasks\/EV-.*\/baseline\/package\.zip$/),
      Buffer.from("local-skill-package"),
      "application/zip",
    );
    const prepare = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    expect(prepare.stepType).toBe("skill_prepare");

    const prepared = await callback(String(task.task_id), prepare.stepId, {
      status: "succeeded",
      output: {
        prepared: true,
        workspace: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`,
        targetSkillPath: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill`,
      },
    });
    expect(prepared.response.status).toBe(200);
    expect(prepared.body.nextStep).toEqual(expect.objectContaining({ stepType: "stage_extension" }));

    const extensionStepId = String((prepared.body.nextStep as Record<string, unknown>).stepId);
    const preprocessed = await callback(String(task.task_id), extensionStepId, {
      status: "succeeded",
      output: { hitl: false, result: { summary: "候选 Skill 前置处理完成", changed: false } },
    });
    expect(preprocessed.body.nextStep).toEqual(expect.objectContaining({ stepType: "diagnose" }));
    const diagnoseStepId = String((preprocessed.body.nextStep as Record<string, unknown>).stepId);
    const diagnosed = await callback(String(task.task_id), diagnoseStepId, {
      status: "succeeded",
      output: diagnoseOutput("没有发现需要继续优化的问题", 0),
    });
    expect(diagnosed.body.nextStep).toBeNull();
    expect((await repo.findTask(String(task.task_id)))?.status).toBe("completed");
    expect((await repo.listSteps(String(task.task_id))).some((item) => item.step_type === "skill_finalize"))
      .toBe(false);
    expect((await skillAssetRepo.listEvents('user-1'))[0]).toMatchObject({
      event_type: 'optimization', task_id: task.task_id, status: 'completed', outcome: 'no_cases', version_to_id: null,
    });
  });

  it("skips Diagnose for a Skill evolution task only when a direct goal is frozen", async () => {
    await seedArcaBot();
    await skillAssetRepo.createAsset({
      assetId: "SKILL-DIRECT-GOAL",
      versionId: "SKILL-DIRECT-GOAL-BASE",
      ownerUserId: "user-1",
      botId: "bot-arca",
      externalSkillId: "ocb-skill-direct-goal",
      displayName: "待优化 Skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-DIRECT-GOAL/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full",
        taskName: "按目标直接进化 Skill",
        userId: "user-1",
        botId: "bot-arca",
        botEnv: "pre",
        inputMode: "direct_goal",
        goal: "直接修复已知的 Skill 问题。",
        maxRounds: 1,
        targetSkillAssetId: "SKILL-DIRECT-GOAL",
        stageSelection: { diagnose: false, plan: true, optimize: true },
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);
    expect(task.config).toEqual(expect.objectContaining({
      flow: {
        key: "skill_evolution",
        version: "v1",
        stages: { diagnose: false, hardening: false, plan: true, optimize: true },
      },
    }));

    const prepare = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    const prepared = await callback(String(task.task_id), prepare.stepId, {
      status: "succeeded",
      output: {
        prepared: true,
        workspace: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`,
        targetSkillPath: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill`,
      },
    });

    expect(prepared.body.nextStep).toEqual(expect.objectContaining({ stepType: "plan" }));
    expect((await repo.listSteps(String(task.task_id))).some((step) => step.step_type === "diagnose"))
      .toBe(false);
  });

  it("runs the independent Skill hardening flow through candidate acceptance and a new version", async () => {
    await seedArcaBot();
    await skillAssetRepo.createAsset({
      assetId: "SKILL-HARDENING", versionId: "SKILL-HARDENING-V1", ownerUserId: "user-1",
      botId: "bot-arca", externalSkillId: "hardening-target", displayName: "待加固 Skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-HARDENING/versions/v1/package.zip",
      packageSha256: `sha256:${"a".repeat(64)}`,
    });
    const createdResponse = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "hardening", taskName: "Skill 加固", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        targetSkillAssetId: "SKILL-HARDENING", goal: "补齐输入输出与失败处理。", model: "hardening-model",
        stageSelection: { diagnose: false, hardening: true, plan: false, optimize: false },
        runtimeMaintenance: false,
      }),
    });
    expect(createdResponse.status, await createdResponse.clone().text()).toBe(201);
    const task = await createdResponse.json();
    expect(task.config.flow).toEqual({ key: "skill_hardening", version: "v1", stages: {
      diagnose: false, hardening: true, plan: false, optimize: false,
    } });
    expect(task.config.model).toBe("hardening-model");
    expect(task.steps.map((step: { stepType: string }) => step.stepType)).toEqual(["skill_prepare"]);

    const workspace = `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`;
    const prepared = await callback(task.task_id, task.steps[0].stepId, { status: "succeeded", output: {
      prepared: true,
      workspace,
      targetSkillPath: `${workspace}/skills/skills-local/local-skill`,
    } });
    expect(prepared.response.status, JSON.stringify(prepared.body)).toBe(200);
    expect(prepared.body.nextStep).toMatchObject({ stepType: "hardening" });
    const hardeningStepId = String(prepared.body.nextStep.stepId);
    const hardeningStep = await repo.findStep(hardeningStepId);
    expect(hardeningStep?.command).toContain("/clawevolve-hardening");
    expect(hardeningStep?.command).toContain("--model hardening-model");
    expect(hardeningStep?.command).toContain(`--target '${workspace}/skills/skills-local/local-skill'`);

    const hardened = await callback(task.task_id, hardeningStepId, { status: "succeeded", output: {
      summary: "补齐输入契约和失败处理。", changed: true, changed_files: ["SKILL.md"],
    } });
    expect(hardened.response.status).toBe(200);
    expect(hardened.body.nextStep).toMatchObject({ stepType: "skill_finalize" });

    const saved = JSON.parse((await repo.findTask(task.task_id))!.config_json);
    const candidate = Buffer.from("hardened-candidate");
    const candidateSha = createHash("sha256").update(candidate).digest("hex");
    const finalized = await callback(task.task_id, hardened.body.nextStep.stepId, { status: "succeeded", output: {
      artifact: {
        ref: saved.targetSkill.candidate.ref,
        size: candidate.byteLength,
        sha256: candidateSha,
        contentType: "application/zip",
      },
    } });
    expect(finalized.body).toMatchObject({ taskStatus: "waiting_acceptance", nextStep: null });
    expect((await skillAssetRepo.listEvents("user-1"))[0]).toMatchObject({
      event_type: "hardening", task_id: task.task_id, status: "waiting_acceptance", version_from_no: 1,
    });

    getObject.mockResolvedValue({ content: candidate, etag: null, contentType: "application/zip" });
    const accepted = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1", "Idempotency-Key": "hardening-accept" },
      body: JSON.stringify({ decision: "accept" }),
    });
    expect(accepted.status, await accepted.clone().text()).toBe(200);
    expect(await accepted.json()).toMatchObject({ status: "completed", decision: "accept", version: { version: "v2" } });
    expect((await skillAssetRepo.listEvents("user-1"))[0]).toMatchObject({
      event_type: "hardening", status: "completed", outcome: "applied", version_to_no: 2,
    });
  });

  it("does not freeze or offer a rejected Skill candidate after the final Optimize round", async () => {
    await seedArcaBot();
    await skillAssetRepo.createAsset({
      assetId: "SKILL-REJECTED", versionId: "SKVER-REJECTED-BASE", ownerUserId: "user-1",
      botId: "bot-arca", externalSkillId: "ocb-skill-rejected", displayName: "待优化 Skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-REJECTED/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const created = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "Skill 候选未提升", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.2", diagnoseIntent: "检查真实效果。",
        goal: "提升真实任务完成率。", maxSessions: 5, maxRounds: 1,
        targetSkillAssetId: "SKILL-REJECTED",
      }),
    });
    const task = await created.json() as Record<string, unknown>;
    expect(created.status).toBe(201);

    const prepare = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    const prepared = await callback(String(task.task_id), prepare.stepId, {
      status: "succeeded",
      output: {
        prepared: true,
        workspace: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace`,
        targetSkillPath: `/home/admin/.openclaw/clawevolve_workspaces/${task.task_id}/workspace/skills/skills-local/local-skill`,
      },
    });
    const diagnosed = await callback(String(task.task_id), String((prepared.body.nextStep as Record<string, unknown>).stepId), {
      status: "succeeded", output: diagnoseOutput("发现可优化问题", 1),
    });
    const planned = await callback(String(task.task_id), String((diagnosed.body.nextStep as Record<string, unknown>).stepId), {
      status: "succeeded", output: planOutput(),
    });
    const optimizeStepId = String((planned.body.nextStep as Record<string, unknown>).stepId);
    const optimized = await callback(String(task.task_id), optimizeStepId, {
      status: "succeeded",
      output: {
        ...optimizeOutput(optimizeStepId),
        benchDecision: "not_improved",
        accepted: false,
        roundDecision: { stop: false, reason: "候选 Test Bench 未提升" },
      },
    });

    expect(optimized.response.status).toBe(200);
    expect(optimized.body.nextStep).toBeNull();
    expect((await repo.findTask(String(task.task_id)))?.status).toBe("completed");
    expect((await skillAssetRepo.listEvents('user-1'))[0]).toMatchObject({
      event_type: 'optimization', task_id: task.task_id, status: 'completed', outcome: 'not_improved', version_to_id: null,
    });
    expect((await repo.listSteps(String(task.task_id))).some((item) => item.step_type === "skill_finalize"))
      .toBe(false);
  });

  it("freezes the terminal Optimize producer Test Bench at the real Skill finalization boundary", async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-BENCH-AUDIT', externalSkillId: 'ocb-bench-audit',
      scoreComparison: { name: 'test_score', baseline: .5, candidate: .75, delta: .25 } });
    const step = (await repo.listSteps(result.taskId)).find(item => item.step_type === 'optimize')!;
    const event = (await skillAssetRepo.listEvents('user-1')).find(item => item.event_type === 'optimization')!;
    expect(JSON.parse(event.detail_json!).testBench).toEqual({ taskId: result.taskId, stepId: step.step_id, round: 1,
      scoreComparison: { name: 'test_score', baseline: .5, candidate: .75, delta: .25 } });
  });

  it("runs the successful Skill evolution control chain through finalization and acceptance", async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({
      assetId: "SKILL-FULL-ACCEPT",
      externalSkillId: "ocb-skill-full-accept",
    });
    const before = await skillAssetRepo.listEvents('user-1');
    expect(before.map(e => [e.event_type, e.status, e.outcome])).toEqual([
      ['optimization', 'waiting_acceptance', null], ['registered', 'completed', 'registered'],
    ]);
    const finalStep = (await repo.listSteps(result.taskId)).find(step => step.step_type === 'skill_finalize')!;
    await callback(result.taskId, finalStep.step_id, { status: 'succeeded', output: JSON.parse(finalStep.output_json!) });
    expect(await skillAssetRepo.listEvents('user-1')).toEqual(before);

    const accepted = await fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ decision: "accept" }),
    });

    expect(accepted.status).toBe(200);
    expect(await accepted.json()).toEqual(expect.objectContaining({
      taskId: result.taskId,
      status: "completed",
      decision: "accept",
    }));
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledWith(expect.objectContaining({
      botId: "bot-arca",
      skillId: "ocb-skill-full-accept",
      packageBytes: result.candidate,
      expectedSha256: `sha256:${"a".repeat(64)}`,
    }));
    expect((await skillAssetRepo.listVersions("SKILL-FULL-ACCEPT"))[0]).toMatchObject({
      source_task_id: result.taskId,
      package_sha256: `sha256:${result.candidateSha}`,
    });
    const recorded = await skillAssetRepo.listEvents('user-1');
    expect(recorded.map(e => e.event_type)).toEqual(['optimization', 'registered']);
    expect(recorded[0]).toMatchObject({ task_id: result.taskId, asset_id: 'SKILL-FULL-ACCEPT', actor_id: 'user-1',
      status: 'completed', outcome: 'applied', version_to_no: 2 });
    const duplicate = await fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision: 'accept' }) });
    expect(await duplicate.json()).toMatchObject({ duplicate: true });
    expect(await skillAssetRepo.listEvents('user-1')).toEqual(recorded);
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(1);
  });

  it("keeps host unchanged when the finalized Skill candidate is rejected by the user", async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({
      assetId: "SKILL-FULL-REJECT",
      externalSkillId: "ocb-skill-full-reject",
    });

    const rejected = await fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ decision: "reject" }),
    });

    expect(rejected.status).toBe(200);
    expect(await rejected.json()).toEqual({
      taskId: result.taskId,
      status: "completed",
      decision: "reject",
    });
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
    expect(await skillAssetRepo.listVersions("SKILL-FULL-REJECT")).toHaveLength(1);
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events[0]).toMatchObject({ event_type: 'optimization', status: 'completed', outcome: 'rejected',
      actor_id: 'user-1', task_id: result.taskId, version_to_id: null });
    const repeat = await fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision: 'reject' }) });
    expect(await repeat.json()).toMatchObject({ duplicate: true });
    expect(await skillAssetRepo.listEvents('user-1')).toEqual(events);
  });

  it.each([409, 503])('audits actual host application failure %s without a version and deduplicates the logical retry', async (status) => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-FAIL-AUDIT', externalSkillId: 'fail-audit' });
    hostLocalSkills.replaceLocalSkill.mockRejectedValue(Object.assign(new Error('safe failure'), { status }));
    const decide = (userId: string, key = 'same-request') => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': userId, 'Idempotency-Key': key }, body: JSON.stringify({ decision: 'accept' }) });
    expect((await decide('other-user')).status).toBe(403);
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
    for (let retry = 0; retry < 2; retry++) expect((await decide('user-1')).status).toBe(status);
    expect(await skillAssetRepo.listVersions('SKILL-FAIL-AUDIT')).toHaveLength(1);
    expect((await repo.findTask(result.taskId))?.status).toBe('waiting_acceptance');
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events.map(e => e.event_type)).toEqual(['optimization', 'registered']);
    expect(events[0]).toMatchObject({ status: 'waiting_acceptance',
      outcome: status === 409 ? 'conflict' : 'version_apply_failed', task_id: result.taskId, version_to_id: null });
    expect(await skillAssetRepo.listEvents('other-user')).toEqual([]);
    expect((await decide('user-1', 'new-user-submission')).status).toBe(status);
    expect((await skillAssetRepo.listEvents('user-1')).filter(e => e.event_type === 'optimization')).toHaveLength(1);
  });

  it('does not call host if accepting the decision cannot be durably audited', async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-AUDIT-DOWN', externalSkillId: 'audit-down' });
    await db.exec("CREATE TRIGGER audit_down BEFORE UPDATE ON ce_skill_events WHEN NEW.outcome = 'accepted' BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END");
    const response = await fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision: 'accept' }) });
    expect(response.status).toBe(500);
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
    expect(await skillAssetRepo.listVersions('SKILL-AUDIT-DOWN')).toHaveLength(1);
  });

  it('repairs an interrupted task-state commit without duplicating an already applied version or audit event', async () => {
    const candidate = await new JSZip().file('SKILL.md', '# exact candidate\n').generateAsync({ type: 'nodebuffer' });
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-COMMIT-RETRY', externalSkillId: 'commit-retry', candidateBytes: candidate });
    await db.exec("CREATE TRIGGER task_commit_down BEFORE UPDATE ON ce_tasks WHEN NEW.status = 'completed' BEGIN SELECT RAISE(ABORT, 'task commit unavailable'); END");
    const decide = () => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1', 'Idempotency-Key': 'same-operation' }, body: JSON.stringify({ decision: 'accept' }) });
    expect((await decide()).status).toBe(500);
    expect((await repo.findTask(result.taskId))?.status).toBe('waiting_acceptance');
    expect(await skillAssetRepo.listVersions('SKILL-COMMIT-RETRY')).toHaveLength(2);
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events[0]).toMatchObject({ event_type: 'optimization', version_to_no: 2, task_id: result.taskId });
    await db.exec('DROP TRIGGER task_commit_down');
    hostLocalSkills.exportLocalSkill.mockResolvedValueOnce({ packageBytes: candidate, sha256: result.candidateSha, displayName: 'commit-retry' });
    const retried = await decide();
    expect(retried.status).toBe(200);
    expect(await retried.json()).toMatchObject({ duplicate: true, status: 'completed' });
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(1);
    const completedEvents = await skillAssetRepo.listEvents('user-1');
    expect(completedEvents).toHaveLength(events.length);
    expect(completedEvents[0]).toMatchObject({ id: events[0].id, status: 'completed',
      outcome: 'applied', version_to_no: 2 });
    expect(await skillAssetRepo.listVersions('SKILL-COMMIT-RETRY')).toHaveLength(2);
  });

  it('blocks rejection after a partial application and keeps drift retries auditable and idempotent', async () => {
    const candidate = await new JSZip().file('SKILL.md', '# exact candidate').generateAsync({ type: 'nodebuffer' });
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-PARTIAL-DECISION', externalSkillId: 'partial-decision', candidateBytes: candidate });
    const decide = (decision: string) => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1', 'Idempotency-Key': 'partial' },
      body: JSON.stringify({ decision }),
    });
    await db.exec("CREATE TRIGGER fail_task_commit BEFORE UPDATE ON ce_tasks WHEN NEW.status = 'completed' BEGIN SELECT RAISE(ABORT, 'task commit unavailable'); END");
    expect((await decide('accept')).status).toBe(500);
    await db.exec('DROP TRIGGER fail_task_commit');
    expect((await decide('reject')).status).toBe(409);
    const drift = await new JSZip().file('SKILL.md', '# externally changed').generateAsync({ type: 'nodebuffer' });
    hostLocalSkills.exportLocalSkill.mockResolvedValue({ packageBytes: drift, sha256: 'drift', displayName: 'partial' });
    expect((await decide('accept')).status).toBe(409);
    expect((await decide('accept')).status).toBe(409);
    expect((await repo.findTask(result.taskId))?.status).toBe('waiting_acceptance');
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(1);
    expect(await skillAssetRepo.listVersions('SKILL-PARTIAL-DECISION')).toHaveLength(2);
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events.filter(event => event.event_type === 'optimization')).toHaveLength(1);
    expect(events.find(event => event.event_type === 'optimization')).toMatchObject({
      status: 'waiting_acceptance', outcome: 'conflict', version_to_no: 2,
    });
    hostLocalSkills.exportLocalSkill.mockResolvedValue({ packageBytes: candidate, sha256: result.candidateSha, displayName: 'partial' });
    expect((await decide('accept')).status).toBe(200);
    const completedEvents = await skillAssetRepo.listEvents('user-1');
    expect(completedEvents).toHaveLength(events.length);
    expect(completedEvents[0]).toMatchObject({ id: events[0].id, status: 'completed',
      outcome: 'applied', version_to_no: 2 });
  });

  it.each(['accept', 'reject'] as const)('keeps concurrent accept/reject exclusive when %s commits first', async (winner) => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-CONCURRENT', externalSkillId: 'concurrent' });
    const decide = (decision: string) => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision }),
    });
    let release!: () => void;
    let entered!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const blocked = new Promise<void>(resolve => { entered = resolve; });
    if (winner === 'accept') {
      hostLocalSkills.replaceLocalSkill.mockImplementationOnce(async () => { entered(); await gate; return { sha256: 'applied' }; });
    } else {
      const read = getObject.getMockImplementation()!;
      getObject.mockImplementationOnce(async (...args) => { entered(); await gate; return read(...args); });
    }
    const accepting = decide('accept');
    await blocked;
    try { expect((await decide('reject')).status).toBe(winner === 'accept' ? 409 : 200); }
    finally { release(); }
    expect((await accepting).status).toBe(winner === 'accept' ? 200 : 409);
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(winner === 'accept' ? 1 : 0);
    expect(JSON.parse((await repo.findTask(result.taskId))!.config_json).skillDecision.decision).toBe(winner);
    const events = await skillAssetRepo.listEvents('user-1');
    const businessEvent = events.find(event => event.event_type === 'optimization')!;
    expect(JSON.parse(businessEvent.detail_json!).decision).toBe(winner);
    expect(businessEvent.outcome).toBe(winner === 'accept' ? 'applied' : 'rejected');
    const repeated = await decide(winner);
    expect(await repeated.json()).toMatchObject({ duplicate: true });
    expect(await skillAssetRepo.listEvents('user-1')).toEqual(events);
  });

  it('deduplicates concurrent acceptance completion without losing the applied audit', async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-DOUBLE-ACCEPT', externalSkillId: 'double-accept' });
    let release!: () => void;
    let entered!: () => void;
    let calls = 0;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const bothEntered = new Promise<void>(resolve => { entered = resolve; });
    hostLocalSkills.replaceLocalSkill.mockImplementation(async () => {
      if (++calls === 2) entered();
      await gate;
      return { sha256: 'same-applied-candidate' };
    });
    const decide = () => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision: 'accept' }),
    });
    const first = decide();
    const second = decide();
    await bothEntered;
    release();
    expect((await Promise.all([first, second])).map(response => response.status)).toEqual([200, 200]);
    expect((await repo.findTask(result.taskId))?.status).toBe('completed');
    expect(await skillAssetRepo.listVersions('SKILL-DOUBLE-ACCEPT')).toHaveLength(2);
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events.filter(event => event.event_type === 'optimization')).toHaveLength(1);
    expect(events.find(event => event.event_type === 'optimization')).toMatchObject({
      status: 'completed', outcome: 'applied', version_to_no: 2,
    });
  });

  it('keeps accepted intent exclusive if version audit persistence fails after host writes', async () => {
    const result = await runSkillEvolutionToWaitingAcceptance({ assetId: 'SKILL-PARTIAL-AUDIT', externalSkillId: 'partial-audit' });
    await db.exec("CREATE TRIGGER fail_version_audit BEFORE UPDATE ON ce_skill_events WHEN NEW.version_to_id IS NOT NULL AND OLD.version_to_id IS NULL BEGIN SELECT RAISE(ABORT, 'version audit unavailable'); END");
    const decide = (decision: string) => fetch(`${baseUrl}/api/evolve/tasks/${result.taskId}/skill-decision`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision }),
    });
    expect((await decide('accept')).status).toBe(500);
    expect((await decide('reject')).status).toBe(409);
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(1);
    expect(await skillAssetRepo.listVersions('SKILL-PARTIAL-AUDIT')).toHaveLength(1);
    expect((await repo.findTask(result.taskId))?.status).toBe('waiting_acceptance');
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events.filter(event => event.event_type === 'optimization')).toHaveLength(1);
    expect(events.find(event => event.event_type === 'optimization')).toMatchObject({
      status: 'waiting_acceptance', outcome: 'accepted', version_to_no: null,
    });
  });

  it.each(['builtin', 'replace', 'postprocess'] as const)('atomically terminates a no-cases %s report and safely replays after audit failure', async (mode) => {
    const taskId = 'EV-AUDIT-NO-CASES';
    const stepId = 'STEP-AUDIT-NO-CASES';
    await skillAssetRepo.createAsset({ assetId: 'AUDIT-NO-CASES', versionId: 'BASE-NO-CASES', ownerUserId: 'user-1',
      botId: 'bot-1', externalSkillId: 'no-cases', displayName: 'no cases', packageRef: 'base', packageSha256: 'base' });
    const implementationId = mode === 'builtin' ? null : await seedStageImplementation(mode);
    await repo.createTask({ taskId, taskType: 'full', userId: 'user-1', botId: 'bot-1', taskName: 'audit no cases', createdBy: 'user-1',
      configJson: JSON.stringify({ targetSkill: { assetId: 'AUDIT-NO-CASES' },
        ...(implementationId ? { stageExtensions: { diagnose: { [mode]: { enabled: true, implementationId } } } } : {}) }) });
    if (mode === 'postprocess') {
      await repo.createStep({ taskId, stepId: 'BUILTIN-DIAGNOSE', stepType: 'diagnose', stepNo: 1, command: 'fixture' });
      await repo.updateStepStatus('BUILTIN-DIAGNOSE', { status: 'succeeded', output: diagnoseOutput('empty', 0) });
    }
    await repo.createStep({ taskId, stepId, stepType: mode === 'builtin' ? 'diagnose' : 'stage_extension', stepNo: 2, command: 'fixture' });
    if (implementationId && mode !== 'builtin') {
      await stageSkillRepo.createExtensionRun({ taskId, stepId, stage: 'diagnose', mode, implementationId });
    }
    await repo.updateTaskState({ taskId, status: 'running' });
    const output = mode === 'builtin' ? diagnoseOutput('empty', 0)
      : { hitl: false, result: mode === 'replace' ? diagnoseOutput('empty', 0) : { result_patch: {} } };
    const report = { status: 'succeeded', output };
    await db.exec("CREATE TRIGGER fail_finish_audit BEFORE UPDATE ON ce_skill_events WHEN NEW.outcome = 'no_cases' BEGIN SELECT RAISE(ABORT, 'finish audit unavailable'); END");
    const failed = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${stepId}/report`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(report),
    });
    expect(failed.status, await failed.text()).toBe(500);
    expect((await repo.findStep(stepId))?.status).toBe('created');
    expect((await repo.findTask(taskId))?.status).toBe('running');
    await db.exec('DROP TRIGGER fail_finish_audit');
    expect((await callback(taskId, stepId, report)).response.status).toBe(200);
    expect((await repo.findTask(taskId))?.status).toBe('completed');
    const events = await skillAssetRepo.listEvents('user-1');
    expect(events.filter(event => event.event_type === 'optimization')).toMatchObject([{
      status: 'completed', outcome: 'no_cases',
    }]);
    expect((await callback(taskId, stepId, report)).response.status).toBe(200);
    expect(await skillAssetRepo.listEvents('user-1')).toEqual(events);
    expect(dispatch).not.toHaveBeenCalled();
    expect(hostLocalSkills.replaceLocalSkill).not.toHaveBeenCalled();
    expect(await repo.listSteps(taskId)).toHaveLength(mode === 'postprocess' ? 2 : 1);
  });

  it("records the exact ClawEvolve package digest separately from host's live digest", async () => {
    await skillAssetRepo.createAsset({
      assetId: "SKILL-ACCEPT", versionId: "SKVER-BASE", ownerUserId: "user-1",
      botId: "bot-1", externalSkillId: "ocb-skill-2", displayName: "待确认 Skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-ACCEPT/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const candidate = Buffer.from("candidate-package-bytes");
    const candidateSha = createHash("sha256").update(candidate).digest("hex");
    const candidateRef = "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-ACCEPT/candidate/package.zip";
    await repo.createTask({
      taskId: "EV-SKILL-ACCEPT", taskType: "full", userId: "user-1", botId: "bot-1",
      taskName: "确认 Skill", createdBy: "user-1", configJson: JSON.stringify({
        targetSkill: {
          assetId: "SKILL-ACCEPT", skillId: "ocb-skill-2", name: "待确认 Skill",
          baseline: {
            ref: "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-ACCEPT/baseline/package.zip",
            sha256: `sha256:${"a".repeat(64)}`,
          },
          workspacePath: "/home/admin/.openclaw/clawevolve_workspaces/EV-SKILL-ACCEPT/workspace",
          skillPath: "/home/admin/.openclaw/clawevolve_workspaces/EV-SKILL-ACCEPT/workspace/skills/skills-local/ocb-skill-2",
          candidate: {
            ref: candidateRef,
            artifact: { ref: candidateRef, size: candidate.byteLength, sha256: candidateSha, contentType: "application/zip" },
          },
        },
      }),
    });
    await repo.updateTaskState({ taskId: "EV-SKILL-ACCEPT", status: "waiting_acceptance" });
    getObject.mockResolvedValue({ content: candidate, etag: null, contentType: "application/zip" });

    const accepted = await fetch(`${baseUrl}/api/evolve/tasks/EV-SKILL-ACCEPT/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ decision: "accept" }),
    });
    expect(accepted.status).toBe(200);
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledWith(expect.objectContaining({
      expectedSha256: `sha256:${"a".repeat(64)}`,
      packageBytes: candidate,
    }));
    const versions = await skillAssetRepo.listVersions("SKILL-ACCEPT");
    expect(versions[0].package_sha256).toBe(`sha256:${candidateSha}`);
    const savedConfig = JSON.parse((await repo.findTask("EV-SKILL-ACCEPT"))!.config_json);
    expect(savedConfig.skillDecision.hostPackageSha256).toBe(`sha256:${"b".repeat(64)}`);
  });

  it("finishes acceptance when host already contains the exact candidate after a partial retry", async () => {
    await skillAssetRepo.createAsset({
      assetId: "SKILL-RETRY", versionId: "SKVER-RETRY-BASE", ownerUserId: "user-1",
      botId: "bot-1", externalSkillId: "ocb-skill-retry", displayName: "retry-skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-RETRY/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const sourceZip = new JSZip();
    sourceZip.file("SKILL.md", "# accepted candidate\n");
    sourceZip.file("assets/data.bin", Buffer.from([1, 2, 3]));
    const candidate = await sourceZip.generateAsync({ type: "nodebuffer" });
    const liveZip = new JSZip();
    liveZip.file("assets/data.bin", Buffer.from([1, 2, 3]));
    liveZip.file("SKILL.md", "# accepted candidate\n");
    const live = await liveZip.generateAsync({ type: "nodebuffer", compression: "DEFLATE" });
    const candidateSha = createHash("sha256").update(candidate).digest("hex");
    const candidateRef = "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-RETRY/candidate/package.zip";
    await repo.createTask({
      taskId: "EV-SKILL-RETRY", taskType: "full", userId: "user-1", botId: "bot-1",
      taskName: "重试确认 Skill", createdBy: "user-1", configJson: JSON.stringify({
        targetSkill: {
          assetId: "SKILL-RETRY", skillId: "ocb-skill-retry", name: "retry-skill",
          baseline: {
            ref: "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-RETRY/baseline/package.zip",
            sha256: `sha256:${"a".repeat(64)}`,
          },
          workspacePath: "/home/admin/.openclaw/clawevolve_workspaces/EV-SKILL-RETRY/workspace",
          skillPath: "/home/admin/.openclaw/clawevolve_workspaces/EV-SKILL-RETRY/workspace/skills/skills-local/retry-skill",
          candidate: {
            ref: candidateRef,
            artifact: { ref: candidateRef, size: candidate.byteLength, sha256: candidateSha, contentType: "application/zip" },
          },
        },
      }),
    });
    await repo.updateTaskState({ taskId: "EV-SKILL-RETRY", status: "waiting_acceptance" });
    getObject.mockResolvedValue({ content: candidate, etag: null, contentType: "application/zip" });
    await db.exec("CREATE TRIGGER audit_down BEFORE UPDATE ON ce_skill_events WHEN NEW.version_to_id IS NOT NULL AND OLD.version_to_id IS NULL BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END");
    const interrupted = await fetch(`${baseUrl}/api/evolve/tasks/EV-SKILL-RETRY/skill-decision`, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify({ decision: 'accept' }) });
    expect(interrupted.status).toBe(500);
    expect(hostLocalSkills.replaceLocalSkill).toHaveBeenCalledTimes(1);
    expect(await skillAssetRepo.listVersions('SKILL-RETRY')).toHaveLength(1);
    expect((await skillAssetRepo.findAsset('SKILL-RETRY'))?.current_version_no).toBe(1);
    expect((await skillAssetRepo.listEvents('user-1'))[0]).toMatchObject({
      event_type: 'optimization', status: 'waiting_acceptance', outcome: 'accepted', version_to_no: null,
    });
    await db.exec('DROP TRIGGER audit_down');
    hostLocalSkills.replaceLocalSkill.mockRejectedValueOnce(Object.assign(new Error("conflict"), { status: 409 }));
    hostLocalSkills.exportLocalSkill.mockResolvedValueOnce({
      packageBytes: live,
      sha256: `sha256:${"c".repeat(64)}`,
      displayName: "retry-skill",
    });

    const accepted = await fetch(`${baseUrl}/api/evolve/tasks/EV-SKILL-RETRY/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ decision: "accept" }),
    });

    expect(accepted.status).toBe(200);
    expect((await skillAssetRepo.listVersions("SKILL-RETRY"))[0]).toMatchObject({
      source_task_id: "EV-SKILL-RETRY",
      package_sha256: `sha256:${candidateSha}`,
    });
    const savedConfig = JSON.parse((await repo.findTask("EV-SKILL-RETRY"))!.config_json);
    expect(savedConfig.skillDecision.hostPackageSha256).toBe(`sha256:${"c".repeat(64)}`);
    expect((await skillAssetRepo.listEvents('user-1')).filter(e => e.event_type === 'optimization')).toHaveLength(1);
    expect((await skillAssetRepo.listEvents('user-1')).find(e => e.event_type === 'optimization')).toMatchObject({
      status: 'completed', outcome: 'applied', version_to_no: 2,
    });
  });

  it("does not complete a retried acceptance after the recorded version has drifted in host", async () => {
    await skillAssetRepo.createAsset({
      assetId: "SKILL-RECORDED-DRIFT", versionId: "SKVER-RECORDED-BASE", ownerUserId: "user-1",
      botId: "bot-1", externalSkillId: "ocb-skill-recorded", displayName: "recorded-skill",
      packageRef: "oss://clawevolve-artifacts/evolve/skills/SKILL-RECORDED-DRIFT/versions/v1/package.zip",
      packageSha256: `sha256:${"0".repeat(64)}`,
    });
    const candidateZip = new JSZip();
    candidateZip.file("SKILL.md", "# accepted candidate\n");
    const candidate = await candidateZip.generateAsync({ type: "nodebuffer" });
    const candidateSha = createHash("sha256").update(candidate).digest("hex");
    const candidateRef = "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-RECORDED-DRIFT/candidate/package.zip";
    const baselineRef = "oss://clawevolve-artifacts/evolve/skills/tasks/EV-SKILL-RECORDED-DRIFT/baseline/package.zip";
    await repo.createTask({
      taskId: "EV-SKILL-RECORDED-DRIFT", taskType: "full", userId: "user-1", botId: "bot-1",
      taskName: "确认后发生漂移", createdBy: "user-1", configJson: JSON.stringify({
        targetSkill: {
          assetId: "SKILL-RECORDED-DRIFT", skillId: "ocb-skill-recorded", name: "recorded-skill",
          baseline: { ref: baselineRef, sha256: `sha256:${"a".repeat(64)}` },
          candidate: {
            ref: candidateRef,
            artifact: { ref: candidateRef, size: candidate.byteLength, sha256: candidateSha, contentType: "application/zip" },
          },
        },
      }),
    });
    await skillAssetRepo.createAcceptedVersion({
      versionId: "SKVER-RECORDED-ACCEPTED",
      assetId: "SKILL-RECORDED-DRIFT",
      packageRef: candidateRef,
      packageSha256: `sha256:${candidateSha}`,
      sourceTaskId: "EV-SKILL-RECORDED-DRIFT",
      baselinePackageRef: baselineRef,
      baselinePackageSha256: `sha256:${"a".repeat(64)}`,
    });
    await repo.updateTaskState({ taskId: "EV-SKILL-RECORDED-DRIFT", status: "waiting_acceptance" });
    getObject.mockResolvedValue({ content: candidate, etag: null, contentType: "application/zip" });
    const driftedZip = new JSZip();
    driftedZip.file("SKILL.md", "# changed after acceptance\n");
    hostLocalSkills.exportLocalSkill.mockResolvedValueOnce({
      packageBytes: await driftedZip.generateAsync({ type: "nodebuffer" }),
      sha256: `sha256:${"d".repeat(64)}`,
      displayName: "recorded-skill",
    });

    const response = await fetch(`${baseUrl}/api/evolve/tasks/EV-SKILL-RECORDED-DRIFT/skill-decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ decision: "accept" }),
    });

    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ code: "SKILL_VERSION_CONFLICT" });
    expect((await repo.findTask("EV-SKILL-RECORDED-DRIFT"))?.status).toBe("waiting_acceptance");
  });
});

describe("ClawEvolve step protocol", () => {
  it("atomically claims a dispatched Step and rejects a late claim after cancellation", async () => {
    await repo.createTask({
      taskId: "EV-CLAIM", taskType: "full", userId: "user-1", botId: "bot-1",
      taskName: "claim", remark: null, configJson: "{}", createdBy: "user-1",
    });
    await repo.createStep({
      stepId: "STEP-CLAIM", taskId: "EV-CLAIM", stepType: "optimize",
      stepNo: 1, roundNo: 1, command: "/clawevolve-workflow --step-id STEP-CLAIM",
    });
    await repo.markExternalDispatched("STEP-CLAIM", "run-claim", {});

    const claimed = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/EV-CLAIM/steps/STEP-CLAIM/claim`,
      { method: "POST" },
    );
    expect(claimed.status).toBe(200);
    expect(await claimed.json()).toEqual({
      ok: true, taskId: "EV-CLAIM", stepId: "STEP-CLAIM", status: "running",
    });

    await repo.updateStepStatus("STEP-CLAIM", { status: "canceled" });
    const late = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/EV-CLAIM/steps/STEP-CLAIM/claim`,
      { method: "POST" },
    );
    expect(late.status).toBe(409);
    expect(await late.json()).toEqual(expect.objectContaining({
      code: "STEP_NOT_DISPATCHABLE", status: "canceled",
    }));
  });

  it("rejects API Judge for ARCA before creating or dispatching a task", async () => {
    await seedArcaBot();
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "ARCA API Judge", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "api", apiKey: "must-not-enter-message", model: "GLM-5.1",
        diagnoseIntent: "扫描最近3天，抽取1个 bad case。",
      }),
    });
    expect(response.status).toBe(422);
    expect(await response.json()).toEqual(expect.objectContaining({ code: "ARCA_API_JUDGE_UNSUPPORTED" }));
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("dispatches an ARCA business step directly without creating an initializer", async () => {
    await seedArcaBot();
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "ARCA Agent Judge", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.1",
        diagnoseIntent: "扫描最近3天，抽取1个 bad case。",
      }),
    });
    const body = await response.json() as Record<string, unknown>;
    expect(response.status).toBe(201);
    const steps = body.steps as Array<{ stepId: string; stepType: string; status: string; command: string }>;
    expect(steps.map((step) => step.stepType)).toEqual(["diagnose"]);
    expect(steps[0].command).not.toContain("api-key");
    expect(steps[0].status).toBe("dispatched");
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "diagnose",
      command: expect.stringContaining("--judge-backend subagent"),
    }));
  });

  it("retries a historical failed ARCA initializer by dispatching its pending business step", async () => {
    await seedArcaBot();
    await repo.createTask({
      taskId: "EV-ARCA-LEGACY", taskType: "diagnose", userId: "user-1", botId: "bot-arca",
      taskName: "ARCA Init Retry", configJson: JSON.stringify({ botEnv: "pre", dispatchMode: "message" }),
      createdBy: "user-1",
    });
    await repo.createStep({
      stepId: "STEP-ARCA-INIT", taskId: "EV-ARCA-LEGACY", stepType: "skill_init", stepNo: 0,
      command: "legacy initializer",
    });
    await repo.updateStepStatus("STEP-ARCA-INIT", {
      status: "failed", errorCode: "ARCA_SKILL_INIT_FAILED", errorMessage: "gateway restart failed", retryable: true,
    });
    await repo.createStep({
      stepId: "STEP-ARCA-DIAG", taskId: "EV-ARCA-LEGACY", stepType: "diagnose", stepNo: 1,
      command: "/clawevolve-diagnose --judge-backend subagent --task-id EV-ARCA-LEGACY --step-id STEP-ARCA-DIAG",
    });

    const retry = await fetch(`${baseUrl}/api/evolve/tasks/EV-ARCA-LEGACY/steps/STEP-ARCA-INIT/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: "{}",
    });
    const retryBody = await retry.json() as { step: { stepType: string; status: string; command: string } };
    expect(retry.status).toBe(201);
    expect(retryBody.step).toEqual(expect.objectContaining({ stepType: "diagnose", status: "dispatched" }));
    expect(retryBody.step.command).not.toContain("api-key");
    const savedSteps = await repo.listSteps("EV-ARCA-LEGACY");
    expect(savedSteps.filter((step) => step.step_type === "diagnose")).toHaveLength(1);
    expect(savedSteps.find((step) => step.step_type === "diagnose")?.status).toBe("dispatched");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({ stepType: "diagnose" }));
  });

  it("keeps an ARCA direct-runner Step alive when Gateway restart breaks the Bot Callback", async () => {
    await seedArcaBot();
    dispatch.mockResolvedValueOnce({
      runId: "run-arca-direct", sessionId: "session-arca-direct",
      platformResponse: { evolve_dispatch: { provider: "arca", transport: "message", runner_mode: "direct" } },
    });
    const createdResponse = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "ARCA Direct Callback Failure", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "扫描最近3天，抽取1个 bad case。",
      }),
    });
    const task = await createdResponse.json() as Record<string, unknown>;
    const businessStep = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    const transport = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${businessStep.stepId}/bot-callback`,
      {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: "run-arca-direct", status: "FAILED", error: "gateway restarted" }),
      },
    );
    expect(transport.status).toBe(200);
    expect((await repo.findStep(businessStep.stepId))?.status).toBe("dispatched");
  });

  it("extracts a valid Runner startup receipt from an ARCA Callback without completing the Step", async () => {
    await seedArcaBot();
    dispatch.mockResolvedValueOnce({
      runId: "run-arca-direct", sessionId: "session-arca-direct",
      platformResponse: { evolve_dispatch: { provider: "arca", transport: "message", runner_mode: "direct" } },
    });
    const createdResponse = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "ARCA Runner Receipt", userId: "user-1", botId: "bot-arca", botEnv: "pre",
        judgeBackend: "subagent", model: "GLM-5.1", diagnoseIntent: "扫描最近3天，抽取1个 bad case。",
      }),
    });
    const task = await createdResponse.json() as Record<string, unknown>;
    const businessStep = (task.steps as Array<{ stepId: string; stepType: string }>)[0];
    const transport = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${task.task_id}/steps/${businessStep.stepId}/bot-callback`,
      {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          run_id: "run-arca-direct", status: "COMPLETED",
          result: { payloads: [{ text: JSON.stringify({
            ok: true, status: "started", pid: 321,
            task_id: task.task_id, step_id: businessStep.stepId,
          }) }] },
        }),
      },
    );
    expect(transport.status).toBe(200);
    expect(await transport.json()).toEqual(expect.objectContaining({
      runnerStart: expect.objectContaining({ status: "started", pid: 321 }),
    }));
    expect((await repo.findStep(businessStep.stepId))?.status).toBe("dispatched");
  });

  it.each([
    { model: "antchat/GLM-5.2", explicitModel: undefined },
    { model: "antchat/Custom", explicitModel: undefined },
    { model: "antchat/Custom", explicitModel: "antchat/Explicit" },
  ])("creates a Bench evolution task with train and test domains ($model, $explicitModel)", async ({ model, explicitModel }) => {
    const expectedModel = explicitModel ?? model;
    for (const domainId of ["blog-train", "blog-test"]) {
      await benchDomainRepo.create({ domainId, name: domainId, ownerUserId: "user-1" });
      await benchTemplateRepo.create({
        domainId, templateName: `${domainId}-case`, displayName: domainId,
        ownerUserId: "user-1", status: "published",
      });
      await benchTemplateRepo.update("user-1", domainId, `${domainId}-case`, { publishedVersion: 1 });
    }
    const response = await fetch(`${baseUrl}/api/evolve/bench-optimizations`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "Blog Bench Evolution", userId: "user-1", botId: "bot-1",
        objective: "提升博客质量并保证测试集不回退",
        trainBenchDomainId: "blog-train", testBenchDomainId: "blog-test", model, maxRounds: 3,
        ...(explicitModel ? { nodeCommandYamls: {
          bench_plan: `version: "1.0"\ncommand: /clawevolve-workflow --stage bench-plan --model ${explicitModel}\n`,
          optimize: `version: "1.0"\ncommand: /clawevolve-workflow --stage optimize --model ${explicitModel}\n`,
        } } : {}),
      }),
    });
    const body = await response.json() as Record<string, unknown>;
    expect(response.status).toBe(201);
    expect(body.task_type).toBe("bench_optimize");
    const steps = body.steps as Array<{ stepType: string; command: string }>;
    expect(steps[0].stepType).toBe("bench_plan");
    expect(steps[0].command).toContain("/clawevolve-workflow --stage bench-plan");
    expect(steps[0].command).toContain("--train-domain-id blog-train");
    expect(steps[0].command).toContain("--test-domain-id blog-test");
    expect(steps[0].command).toContain("--owner-id user-1");
    expect([...steps[0].command.matchAll(/(?:^|\s)--model(?:=|\s+)([^\s]+)/g)].map((match) => match[1])).toEqual([expectedModel]);
    expect(steps[0].command).not.toContain("--final-action loop");
    expect(steps[0].command).not.toContain("提升博客质量");
    const saved = await repo.findTask(String(body.task_id));
    const config = JSON.parse(saved!.config_json) as Record<string, unknown>;
    expect(config).toEqual(expect.objectContaining({
      trainBenchDomainId: "blog-train", testBenchDomainId: "blog-test",
      model,
      objective: "提升博客质量并保证测试集不回退",
      pinnedBenchDomains: expect.objectContaining({
        "blog-train": [{ templateName: "blog-train-case", templateVersion: 1 }],
        "blog-test": [{ templateName: "blog-test-case", templateVersion: 1 }],
      }),
    }));
    const taskId = String(body.task_id);
    const planStepId = String((body.steps as Array<{ stepId: string }>)[0].stepId);
    for (const [role, domainId] of [["train", "blog-train"], ["test", "blog-test"]] as const) {
      await benchRunRepo.create({
        benchRunId: `bench-${role}`, domainId, templateName: "__domain__", templateVersion: 0,
        ownerUserId: "user-1", status: "succeeded",
        runConfigJson: JSON.stringify({ evolveTaskId: taskId, evolveStepId: planStepId, role: `baseline_${role}` }),
      });
    }
    const findBenchRun = benchRunRepo.findByBenchRunId.bind(benchRunRepo);
    vi.spyOn(benchRunRepo, "findByBenchRunId").mockImplementation(async (benchRunId) => {
      const run = await findBenchRun(benchRunId);
      return run ? { ...run, owner_user_id: Buffer.from(String(run.owner_user_id)) } : null;
    });
    const progressed = await callback(taskId, planStepId, {
      status: "succeeded", summary: "Baseline 与 Spec v0 已完成",
      output: {
        objective: { text: "提升博客质量并保证测试集不回退", path: "/workspace/objective.md" },
        spec: {
          version: "v0", content_type: "text", content: "# Spec v0\n\n初始优化规格",
          path: "/workspace/spec-v0.md",
        },
        baseline: {
          train: { role: "train", producerStepId: planStepId, source: "generated", ownerUserId: "user-1", benchRunId: "bench-train", domainId: "blog-train", metrics: { score: 0.6 } },
          test: { role: "test", producerStepId: planStepId, source: "generated", ownerUserId: "user-1", benchRunId: "bench-test", domainId: "blog-test", metrics: { score: 0.5 } },
        },
      },
    });
    expect(progressed.response.status).toBe(200);
    expect(progressed.body.nextStep).toEqual(expect.objectContaining({ stepType: "optimize", roundNo: 1 }));
    const updatedSteps = await repo.listSteps(taskId);
    expect(updatedSteps).toHaveLength(2);
    expect(updatedSteps[1].command).toContain("/clawevolve-workflow --stage optimize");
    expect(updatedSteps[1].command).toContain("--train-bench-domain-id blog-train");
    expect(updatedSteps[1].command).toContain("--test-bench-domain-id blog-test");
    expect([...updatedSteps[1].command.matchAll(/(?:^|\s)--model(?:=|\s+)([^\s]+)/g)].map((match) => match[1])).toEqual([expectedModel]);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({ command: updatedSteps[1].command }));
  });

  it("creates a Bench task from a published domain using existing tables", async () => {
    await benchDomainRepo.create({ domainId: "blog-writing", name: "Blog Writing", ownerUserId: "user-1" });
    await benchTemplateRepo.create({
      domainId: "blog-writing", templateName: "write-blog", displayName: "写 Blog",
      ownerUserId: "user-1", status: "published",
    });
    await benchTemplateRepo.update("user-1", "blog-writing", "write-blog", { publishedVersion: 1 });
    await benchTemplateRepo.create({
      domainId: "blog-writing", templateName: "draft-blog", displayName: "草稿模板",
      ownerUserId: "user-1", status: "draft",
    });
    const response = await fetch(`${baseUrl}/api/evolve/benches`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "Blog Bench", userId: "user-1", botId: "bot-1",
        benchDomainId: "blog-writing", model: "antchat/GLM-5", suite: "all",
      }),
    });
    const body = await response.json() as Record<string, unknown>;
    expect(response.status).toBe(201);
    expect(body.task_type).toBe("bench");
    const steps = body.steps as Array<{ stepId: string; stepType: string; command: string }>;
    expect(steps[0]).toEqual(expect.objectContaining({ stepType: "bench" }));
    expect(steps[0].command).toContain("--domain-id blog-writing");
    expect(steps[0].command).toContain("--owner-id user-1");
    expect(steps[0].command).toContain("--model antchat/GLM-5");
    expect(steps[0].command).toContain("--suite all");
    expect(steps[0].command).toContain("--scene claw-evolve-bench");
    expect(steps[0].command).toContain("--template-version 1");
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      stepType: "bench", userId: "user-1", botId: "bot-1",
      command: expect.stringContaining("/clawevolve-bench"),
    }));
    expect(await db.query("SELECT * FROM ce_tasks WHERE task_type = 'bench'")).toHaveLength(1);
    expect(await db.query("SELECT * FROM ce_steps WHERE step_type = 'bench'")).toHaveLength(1);
    const taskId = String(body.task_id);
    const inputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${taskId}/steps/${steps[0].stepId}/input`);
    const stepInput = await inputResponse.json() as { task: { config: { pinnedTemplates: unknown[] } } };
    expect(stepInput.task.config.pinnedTemplates).toEqual([{ templateName: "write-blog", templateVersion: 1 }]);
    // A shared Domain may be executed by a Task owned by another user. Bench
    // Run ownership remains the frozen template owner, not the Task initiator.
    await db.exec("UPDATE ce_tasks SET user_id = ? WHERE task_id = ?", ["task-initiator", taskId]);
    await benchRunRepo.create({
      benchRunId: "bench-wrong-domain", domainId: "other-domain", templateName: "__domain__",
      templateVersion: 0, ownerUserId: "user-1", status: "succeeded",
      runConfigJson: JSON.stringify({ evolveTaskId: taskId, evolveStepId: steps[0].stepId }),
    });
    const mismatched = await callback(taskId, steps[0].stepId, {
      status: "succeeded",
      output: { benchRunId: "bench-wrong-domain", domainId: "blog-writing", metrics: {}, detailUrl: "/wrong" },
    });
    expect(mismatched.response.status).toBe(422);
    expect((await repo.findTask(taskId))?.status).toBe("running");
    await benchRunRepo.create({
      benchRunId: "bench-blog-1", domainId: "blog-writing", templateName: "__domain__",
      templateVersion: 0, ownerUserId: "user-1", status: "running",
      runConfigJson: JSON.stringify({ evolveTaskId: taskId, evolveStepId: steps[0].stepId }),
    });
    await benchRunRepo.update("bench-blog-1", { status: "succeeded", score: 60, maxScore: 100, passRate: 0.6 });
    const completed = await callback(taskId, steps[0].stepId, {
      status: "succeeded", summary: "score 60/100",
      output: {
        benchRunId: "bench-blog-1", domainId: "blog-writing",
        metrics: { score: 60, maxScore: 100 },
        detailUrl: "/evolve/bench/runs/bench-blog-1",
      },
    });
    expect(completed.response.status).toBe(200);
    expect((await repo.findTask(taskId))?.status).toBe("completed");
    const savedStep = await repo.findStep(steps[0].stepId);
    expect(JSON.parse(savedStep!.output_json!)).toEqual(expect.objectContaining({
      domainId: "blog-writing",
      detailUrl: "/evolve/bench/runs/bench-blog-1",
      metrics: expect.objectContaining({ score: 60, maxScore: 100, scoreRatio: 0.6, passRate: 0.6 }),
    }));
  });

  it("persists a valid Optimize report with no ClawWeb warnings", async () => {
    const taskId = "EV-BENCH-LINKS";
    const stepId = "STEP-BENCH-LINKS";
    await repo.createTask({
      taskId, taskType: "optimize", userId: "user-1", botId: "bot-1",
      taskName: "Bench links", remark: null, configJson: JSON.stringify({ maxRounds: 1 }), createdBy: "user-1",
    });
    await repo.createStep({
      stepId, taskId, stepType: "optimize", stepNo: 1, roundNo: 1,
      command: "/clawevolve-workflow --stage optimize",
    });
    for (const [benchRunId, domainId, role] of [
      ["bench-baseline-train", "train-domain", "baseline_train"],
      ["bench-baseline-test", "test-domain", "baseline_test"],
      ["bench-candidate-train", "train-domain", "candidate_train"],
      ["bench-candidate-test", "test-domain", "candidate_test"],
    ] as const) {
      await benchRunRepo.create({
        benchRunId, domainId, templateName: "__domain__", templateVersion: 0,
        ownerUserId: "user-1", status: "succeeded",
        runConfigJson: JSON.stringify({ evolveTaskId: taskId, evolveStepId: stepId, role }),
      });
    }
    const report = await callback(taskId, stepId, {
      status: "succeeded",
      output: {
        baseline: {
          train: { role: "train", producerStepId: stepId, source: "generated", ownerUserId: "user-1", domainId: "train-domain", benchRunId: "bench-baseline-train", metrics: { score: 0.5 } },
          test: { role: "test", producerStepId: stepId, source: "generated", ownerUserId: "user-1", domainId: "test-domain", benchRunId: "bench-baseline-test", metrics: { score: 0.4 } },
        },
        metrics: [
          { role: "candidate_train", key: "train_task_completion_rate", value: 0.8, ownerUserId: "user-1", domainId: "train-domain", benchRunId: "bench-candidate-train" },
          { role: "candidate_test", key: "task_completion_rate", value: 0.7, ownerUserId: "user-1", domainId: "test-domain", benchRunId: "bench-candidate-test" },
        ],
        diff: { summary: "improved", files: [], artifact: { kind: "diff", ref: `oss://clawevolve-artifacts/evolution/${taskId}/rounds/round-001/diff.patch`, size: 1, sha256: "a".repeat(64), contentType: "text/x-diff; charset=utf-8" } },
        roundArtifacts: { manifestRef: `oss://clawevolve-artifacts/evolution/${taskId}/rounds/round-001/round-manifest.json` },
        roundDecision: { stop: true, reason: "target reached" },
        // Additive Bench/Review fields must survive the existing Bot output contract.
        benchDecision: "passed",
        reviewStatus: "fallback",
        scoreComparison: { name: "test_score", baseline: 0.4, candidate: 0.7, delta: 0.3 },
      },
    });

    expect(report.response.status).toBe(200);
    expect(report.body).toEqual(expect.objectContaining({ ok: true, status: "succeeded" }));
    expect(JSON.parse((await repo.findStep(stepId))!.output_json!)).toEqual(expect.objectContaining({
      benchDecision: "passed",
      reviewStatus: "fallback",
      scoreComparison: expect.objectContaining({ baseline: 0.4, candidate: 0.7, delta: 0.3 }),
      clawwebWarnings: [],
    }));
  });

  it.each([
    { model: "antchat/GLM-5.2", command: undefined, expectedModel: "antchat/GLM-5.2" },
    { model: "antchat/GLM-5.2", command: "/clawevolve-workflow --stage optimize", expectedModel: "antchat/GLM-5.2" },
    { model: "antchat/GLM-5.2", command: "/clawevolve-workflow --stage optimize --model antchat/GLM-5.1", expectedModel: "antchat/GLM-5.1" },
    { model: "antchat/GLM-5.2", command: "/clawevolve-workflow --stage optimize --model=antchat/GLM-5.1", expectedModel: "antchat/GLM-5.1" },
    { model: undefined, command: undefined, expectedModel: undefined },
  ])("records reused Candidate Bench roles as warnings and schedules the explicitly requested next round ($command, $model)", async ({ model, command, expectedModel }) => {
    const taskId = "EV-OPTIMIZE-WARNING";
    const round1StepId = "STEP-OPTIMIZE-R1";
    const round2StepId = "STEP-OPTIMIZE-R2";
    await repo.createTask({
      taskId, taskType: "optimize", userId: "user-1", botId: "bot-1",
      taskName: "Optimize warnings", remark: null,
      configJson: JSON.stringify({
        maxRounds: 3, dispatchMode: "run", model,
        ...(command ? { nodeCommands: { optimize: command } } : {}),
        trainBenchDomainId: "train-domain", testBenchDomainId: "test-domain",
      }),
      createdBy: "user-1",
    });
    await repo.createStep({
      stepId: round1StepId, taskId, stepType: "optimize", stepNo: 1, roundNo: 1,
      command: "/clawevolve-workflow --stage optimize --round 1",
    });
    await repo.updateStepStatus(round1StepId, { status: "succeeded", output: { roundDecision: { stop: false } } });
    await repo.createStep({
      stepId: round2StepId, taskId, stepType: "optimize", stepNo: 2, roundNo: 2,
      command: "/clawevolve-workflow --stage optimize --round 2",
    });
    await repo.markDispatched(round2StepId, "run-r2", null, {});

    for (const [benchRunId, domainId, producerStepId, role] of [
      ["bench-r1-candidate-train", "train-domain", round1StepId, "candidate_train"],
      ["bench-r1-candidate-test", "test-domain", round1StepId, "candidate_test"],
      ["bench-r2-candidate-train", "train-domain", round2StepId, "candidate_train"],
      ["bench-r2-candidate-test", "test-domain", round2StepId, "candidate_test"],
    ] as const) {
      await benchRunRepo.create({
        benchRunId, domainId, templateName: "__domain__", templateVersion: 0,
        ownerUserId: "user-1", status: "succeeded",
        runConfigJson: JSON.stringify({ evolveTaskId: taskId, evolveStepId: producerStepId, role }),
      });
    }

    const report = await callback(taskId, round2StepId, {
      status: "succeeded",
      output: {
        baseline: {
          train: { role: "train", producerStepId: round1StepId, source: "reused", ownerUserId: "user-1", domainId: "train-domain", benchRunId: "bench-r1-candidate-train" },
          test: { role: "test", producerStepId: round1StepId, source: "reused", ownerUserId: "user-1", domainId: "test-domain", benchRunId: "bench-r1-candidate-test" },
        },
        metrics: [
          { role: "candidate_train", ownerUserId: "user-1", domainId: "train-domain", benchRunId: "bench-r2-candidate-train" },
          { role: "candidate_test", ownerUserId: "user-1", domainId: "test-domain", benchRunId: "bench-r2-candidate-test" },
        ],
        diff: { summary: "improved", files: [], artifact: { kind: "diff", ref: `oss://clawevolve-artifacts/evolution/${taskId}/rounds/round-002/diff.patch`, size: 1, sha256: "a".repeat(64), contentType: "text/x-diff; charset=utf-8" } },
        roundArtifacts: { manifestRef: `oss://clawevolve-artifacts/evolution/${taskId}/rounds/round-002/round-manifest.json` },
        roundDecision: { stop: false, reason: "continue" },
      },
    });

    expect(report.response.status).toBe(200);
    expect(report.body.nextStep).toEqual(expect.objectContaining({ stepType: "optimize", roundNo: 3 }));
    const nextCommand = String(dispatch.mock.calls.at(-1)?.[0]?.command);
    const modelOptions = [...nextCommand.matchAll(/(?:^|\s)--model(?:=|\s+)([^\s]+)/g)].map((match) => match[1]);
    expect(modelOptions).toEqual(expectedModel ? [expectedModel] : []);
    const saved = JSON.parse((await repo.findStep(round2StepId))!.output_json!);
    expect(saved.clawwebWarnings).toEqual(expect.arrayContaining([
      expect.objectContaining({ code: "OPTIMIZE_BASELINE_RUN_WARNING" }),
    ]));
    expect((await repo.listSteps(taskId)).filter((step) => step.step_type === "optimize" && step.round_no === 3)).toHaveLength(1);

    const duplicate = await callback(taskId, round2StepId, {
      status: "succeeded",
      output: saved,
    });
    expect(duplicate.response.status).toBe(200);
    expect((await repo.listSteps(taskId)).filter((step) => step.step_type === "optimize" && step.round_no === 3)).toHaveLength(1);
  });

  it("does not infer Optimize continuation when roundDecision.stop is missing", async () => {
    const taskId = "EV-OPTIMIZE-NO-DECISION";
    const stepId = "STEP-OPTIMIZE-NO-DECISION";
    await repo.createTask({
      taskId, taskType: "optimize", userId: "user-1", botId: "bot-1",
      taskName: "Missing decision", remark: null,
      configJson: JSON.stringify({ maxRounds: 3, dispatchMode: "run" }), createdBy: "user-1",
    });
    await repo.createStep({
      stepId, taskId, stepType: "optimize", stepNo: 1, roundNo: 1,
      command: "/clawevolve-workflow --stage optimize --round 1",
    });
    await repo.markDispatched(stepId, "run-r1", null, {});

    const report = await callback(taskId, stepId, {
      status: "succeeded",
      output: { diff: {}, metrics: [], baseline: {} },
    });

    expect(report.response.status).toBe(200);
    expect(report.body.nextStep).toBeNull();
    expect((await repo.findTask(taskId))?.status).toBe("completed");
    expect((await repo.listSteps(taskId)).filter((step) => step.step_type === "optimize")).toHaveLength(1);
    const saved = JSON.parse((await repo.findStep(stepId))!.output_json!);
    expect(saved.clawwebWarnings).toEqual(expect.arrayContaining([
      expect.objectContaining({ code: "OPTIMIZE_ROUND_DECISION_MISSING" }),
    ]));
  });

  it("enforces maxRounds even when the Skill explicitly requests another round", async () => {
    const taskId = "EV-OPTIMIZE-MAX-ROUNDS";
    const stepId = "STEP-OPTIMIZE-MAX-ROUNDS";
    await repo.createTask({
      taskId, taskType: "optimize", userId: "user-1", botId: "bot-1",
      taskName: "Max rounds", remark: null,
      configJson: JSON.stringify({ maxRounds: 1, dispatchMode: "run" }), createdBy: "user-1",
    });
    await repo.createStep({
      stepId, taskId, stepType: "optimize", stepNo: 1, roundNo: 1,
      command: "/clawevolve-workflow --stage optimize --round 1",
    });
    await repo.markDispatched(stepId, "run-r1", null, {});

    const report = await callback(taskId, stepId, {
      status: "succeeded",
      output: { diff: {}, metrics: [], baseline: {}, roundDecision: { stop: false, reason: "continue" } },
    });

    expect(report.response.status).toBe(200);
    expect(report.body.nextStep).toBeNull();
    expect((await repo.findTask(taskId))?.status).toBe("completed");
  });

  it("uses the node command as the single source for Bench model, suite and judge", async () => {
    await benchDomainRepo.create({ domainId: "custom-bench", name: "Custom", ownerUserId: "user-1" });
    await benchTemplateRepo.create({
      domainId: "custom-bench", templateName: "case", displayName: "Case",
      ownerUserId: "user-1", status: "published",
    });
    await benchTemplateRepo.update("user-1", "custom-bench", "case", { publishedVersion: 1 });
    const response = await fetch(`${baseUrl}/api/evolve/benches`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "Custom Bench", userId: "user-1", botId: "bot-1", benchDomainId: "custom-bench",
        model: "ignored/model", suite: "ignored-suite",
        nodeCommandYamls: { bench: `version: "1.0"\ncommand: /clawevolve-bench --model antchat/Custom --suite smoke --judge antchat/Judge\n` },
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { config: { bench: { model: string; suite: string; judge: { model: string } } }; steps: Array<{ command: string }> };
    expect(body.config.bench).toEqual(expect.objectContaining({
      model: "antchat/Custom", suite: "smoke", judge: expect.objectContaining({ model: "antchat/Judge" }),
    }));
    expect(body.steps[0].command.match(/--judge/g)).toHaveLength(1);
  });

  it("rejects Bench tasks without owned published templates", async () => {
    await benchDomainRepo.create({ domainId: "empty", name: "Empty", ownerUserId: "user-1" });
    const response = await fetch(`${baseUrl}/api/evolve/benches`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({ taskName: "Empty Bench", userId: "user-1", botId: "bot-1", benchDomainId: "empty" }),
    });
    expect(response.status).toBe(422);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("creates diagnose step and dispatches command with task-id and step-id", async () => {
    const { response, body } = await createDiagnosis();
    expect(response.status).toBe(201);
    const steps = body.steps as Array<{ stepId: string }>;
    expect(steps).toHaveLength(1);
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      stepId: steps[0].stepId,
      stepType: "diagnose",
      userId: "user-1",
      botId: "bot-1",
      mode: "message",
      callbackUrl: expect.stringMatching(/\/api\/evolve\/internal\/tasks\/EV-.+\/steps\/STEP-.+\/bot-callback$/),
      command: expect.stringContaining(`--task-id ${String(body.task_id)} --step-id ${steps[0].stepId}`),
    }));
    expect(dispatch.mock.calls[0]?.[0].command).toContain("--model GLM-5.1");
    expect(JSON.stringify(body)).not.toContain("test-token");
  });

  it("includes structured diagnosis dates in the default command intent", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "diagnose", taskName: "指定日期诊断", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.2", goal: "检查日报准确性",
        diagnoseIntent: "检查日报准确性", startDate: "2026-09-11", endDate: "2026-09-14",
      }),
    });
    expect(response.status).toBe(201);
    const task = await response.json() as { task_id: string };
    const detail = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}`);
    expect(detail.status).toBe(200);
    const body = await detail.json() as { steps: Array<{ stepType: string; command: string }> };
    const command = body.steps.find((step) => step.stepType === "diagnose")?.command;
    expect(command).toMatch(/--intent '[^']*2026-09-11[^']*2026-09-14[^']*'/);
    expect(command).toContain("检查日报准确性");
    expect(dispatch.mock.calls.at(-1)?.[0].command).toBe(command);
  });

  it("preserves structured diagnosis dates when retrying a failed default command", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "diagnose", taskName: "日期诊断重试", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.2", goal: "检查日报准确性",
        diagnoseIntent: "检查日报准确性", startDate: "2026-09-11", endDate: "2026-09-14",
      }),
    });
    expect(response.status).toBe(201);
    const task = await response.json() as { task_id: string; steps: Array<{ stepId: string }> };
    const failedStepId = task.steps[0].stepId;
    const failed = await callback(task.task_id, failedStepId, {
      status: "failed", error: { code: "TEST_FAILURE", message: "retry fixture" },
    });
    expect(failed.response.status).toBe(200);
    const retried = await fetch(`${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${failedStepId}/retry`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: "{}",
    });
    expect(retried.status).toBe(201);
    const body = await retried.json() as { step: { command: string } };
    expect(body.step.command).toContain("--intent '时间范围：2026-09-11 至 2026-09-14。检查日报准确性'");
    expect(dispatch.mock.calls.at(-1)?.[0].command).toBe(body.step.command);
  });

  it.each([
    { name: "advanced form range", intent: "扫描2026-09-11 至 2026-09-14的历史 session；检查日报。", dates: { startDate: "2026-09-11", endDate: "2026-09-14" }, expected: "扫描2026-09-11 至 2026-09-14的历史 session；检查日报。" },
    { name: "no structured dates", intent: "检查日报准确性", dates: {}, expected: "检查日报准确性" },
    { name: "same-day range", intent: "检查日报准确性", dates: { startDate: "2026-09-11", endDate: "2026-09-11" }, expected: "时间范围：2026-09-11 至 2026-09-11。检查日报准确性" },
  ])("keeps compatible diagnosis intent for $name", async ({ intent, dates, expected }) => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({ taskType: "full", taskName: "诊断日期兼容", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.2", goal: "检查日报准确性", diagnoseIntent: intent, ...dates }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { steps: Array<{ command: string }> };
    expect(body.steps[0].command).toContain(`--intent '${expected}' --judge-backend`);
    expect(dispatch.mock.calls.at(-1)?.[0].command).toBe(body.steps[0].command);
  });

  it.each([
    { startDate: "2026-09-11" }, { endDate: "2026-09-14" },
    { startDate: "2026-09-14", endDate: "2026-09-11" },
  ])("rejects incomplete or reversed structured diagnosis dates: %j", async (dates) => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({ taskType: "diagnose", taskName: "非法诊断日期", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.2", diagnoseIntent: "检查日报准确性", ...dates }),
    });
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: "开始和结束日期必须同时提供，且开始日期不能晚于结束日期" });
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("creates Bot Diagnose with the default Subagent Judge and no API key", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "Agent 诊断",
        userId: "user-1",
        botId: "bot-1",
        judgeBackend: "subagent",
        model: "GLM-5.1",
        maxSessions: 12,
        diagnoseIntent: "扫描最近3天的历史 session；抽取1个 bad case；重点关注任务未完成。",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { steps: Array<{ command: string }> };
    expect(body.steps[0].command).toContain("--judge-backend subagent");
    expect(body.steps[0].command).toContain("--max-sessions 12");
    expect(body.steps[0].command).toContain("--source-bot-id bot-1");
    expect(body.steps[0].command).not.toContain("--api-key");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining("--judge-backend subagent"),
    }));
    expect(dispatch.mock.calls.at(-1)?.[0]).not.toHaveProperty("secrets");
  });

  it("freezes and dispatches multiple explicit Session selectors", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "指定 Session 诊断", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1", maxSessions: 10,
        diagnoseIntent: "只诊断指定 Session。",
        sessionFilter: {
          mode: "explicit",
          sessionIdentifiers: [" id-1 ", "agent:main:one", "id-1"],
        },
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { task_id: string; config: Record<string, unknown>; steps: Array<{ stepId: string; command: string }> };
    expect(body.config.sessionFilter).toEqual({
      mode: "explicit", sessionIdentifiers: ["id-1", "agent:main:one"],
    });
    expect(body.steps[0].command).toContain("--session-identifier 'id-1'");
    expect(body.steps[0].command).toContain("--session-identifier 'agent:main:one'");
    expect(dispatch.mock.calls.at(-1)?.[0].command).toContain("--session-identifier 'id-1'");
    expect(dispatch.mock.calls.at(-1)?.[0].command).toContain("--session-identifier 'agent:main:one'");

    const firstStep = body.steps[0];
    await callback(body.task_id, firstStep.stepId, {
      status: "failed", error: { code: "TEST", message: "retry", retryable: true },
    });
    const retry = await fetch(`${baseUrl}/api/evolve/tasks/${body.task_id}/steps/${firstStep.stepId}/retry`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });
    expect(retry.status).toBe(201);
    const retried = await retry.json() as { step: { command: string } };
    expect(retried.step.command).toContain("--session-identifier 'id-1'");
    expect(retried.step.command).toContain("--session-identifier 'agent:main:one'");
    expect(dispatch.mock.calls.at(-1)?.[0].command).toContain("--session-identifier 'agent:main:one'");
  });

  it("rejects empty and oversized explicit Session filters", async () => {
    for (const sessionFilter of [
      { mode: "explicit", sessionIdentifiers: [] },
      { mode: "explicit", sessionIdentifiers: Array.from({ length: 21 }, (_, index) => `id-${index}`) },
    ]) {
      const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
        body: JSON.stringify({
          taskName: "非法筛选", userId: "user-1", botId: "bot-1",
          judgeBackend: "subagent", model: "GLM-5.1", maxSessions: 10,
          diagnoseIntent: "test", sessionFilter,
        }),
      });
      expect(response.status).toBe(400);
    }
  });

  it("freezes the configured ClawEvolve default when a Subagent task omits model", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "ClawEvolve 默认模型诊断",
        userId: "user-1",
        botId: "bot-1",
        judgeBackend: "subagent",
        maxSessions: 12,
        diagnoseIntent: "扫描最近3天的历史 session；抽取1个 bad case；重点关注任务未完成。",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { config: Record<string, unknown>; steps: Array<{ command: string }> };
    expect(body.config.model).toBe("GLM-5.1");
    expect(body.steps[0].command).toContain("--model GLM-5.1");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining("--model GLM-5.1"),
    }));
  });

  it("runs service Session diagnosis on the draft Bot and only passes export source arguments", async () => {
    await seedBaasDraftBotWithService();
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "服务 Session 诊断",
        userId: "user-1",
        botId: "bot-service-source",
        botEnv: "prod",
        sessionSource: "service_export",
        judgeBackend: "subagent",
        model: "GLM-5.1",
        maxSessions: 10,
        diagnoseIntent: "扫描服务态历史 session；抽取1个 bad case；重点关注任务未完成。",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { config: Record<string, unknown>; steps: Array<{ command: string }> };
    expect(body.config).toMatchObject({ sessionSource: { mode: "service_export" } });
    expect(body.steps[0].command).toContain("--source service_export");
    expect(body.steps[0].command).toContain("--source-user-id user-1");
    expect(body.steps[0].command).toContain("--source-bot-id bot-service-source");
    expect(body.steps[0].command).toContain("--source-download-network office");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      userId: "user-1",
      botId: "bot-service-source",
      stepType: "diagnose",
      runtime: expect.objectContaining({ provider: "baas", botType: "personal", hasServiceBot: true }),
    }));
  });

  it("uses the same service Session source for diagnose-first full evolution", async () => {
    await seedBaasDraftBotWithService();
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskType: "full",
        inputMode: "diagnose_goal",
        taskName: "服务 Session 全流程",
        userId: "user-1",
        botId: "bot-service-source",
        botEnv: "prod",
        sessionSource: "service_export",
        judgeBackend: "subagent",
        model: "GLM-5.1",
        maxSessions: 10,
        maxRounds: 3,
        diagnoseIntent: "扫描服务态历史 session；抽取1个 bad case。",
        goal: "提升服务 Bot 任务完成率",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as {
      config: Record<string, unknown>;
      steps: Array<{ stepType: string; command: string }>;
    };
    expect(body.config).toMatchObject({
      inputMode: "diagnose_goal",
      sessionSource: { mode: "service_export" },
    });
    expect(body.steps).toHaveLength(1);
    expect(body.steps[0].stepType).toBe("diagnose");
    expect(body.steps[0].command).toContain("--source service_export");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      userId: "user-1",
      botId: "bot-service-source",
      stepType: "diagnose",
    }));
  });

  it("runs a selected service Bot on its BaaS draft binding while exporting service Sessions", async () => {
    await seedServiceBotWithBaasDraftBinding();
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "服务 Bot 草稿态诊断",
        userId: "user-1",
        botId: "bot-service-runtime",
        botEnv: "prod",
        sessionSource: "local",
        judgeBackend: "subagent",
        model: "GLM-5.1",
        maxSessions: 10,
        diagnoseIntent: "扫描服务态历史 session；抽取1个 bad case。",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { config: Record<string, unknown>; steps: Array<{ command: string }> };
    expect(body.config).toMatchObject({
      dispatchMode: "run",
      lifecycleStage: "draft",
      sessionSource: { mode: "service_export" },
    });
    expect(body.steps[0].command).toContain("--source service_export");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      botId: "bot-service-runtime",
      mode: "run",
      runtime: expect.objectContaining({ botType: "service", provider: "baas" }),
    }));
  });

  it("allows API Judge through the draft BaaS binding of a selected service Bot", async () => {
    await seedServiceBotWithBaasDraftBinding();
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "user-1" },
      body: JSON.stringify({
        taskName: "服务 Bot API Judge",
        userId: "user-1",
        botId: "bot-service-runtime",
        botEnv: "prod",
        sessionSource: "service_export",
        judgeBackend: "api",
        apiKey: "temporary-secret",
        model: "GLM-5.1",
        maxSessions: 10,
        diagnoseIntent: "扫描服务态历史 session；抽取1个 bad case。",
      }),
    });
    expect(response.status).toBe(201);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "diagnose",
      runtime: expect.objectContaining({ botType: "service", provider: "baas" }),
      secrets: { diagnoseApiKey: "temporary-secret" },
    }));
  });

  it("persists and dispatches a pure natural-language Diagnose intent with one case", async () => {
    const diagnoseIntent = "扫描最近7天的历史 session；抽取1个 bad case，不需要 good case；重点关注语雀 MCP 未调用和用户输入中的 '$(whoami)'。";
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "单 Case 自然语言诊断",
        userId: "user-1",
        botId: "bot-1",
        apiKey: "temporary-secret",
        model: "GLM-5.2",
        diagnoseIntent,
      }),
    });

    expect(response.status).toBe(201);
    const body = await response.json() as {
      config: Record<string, unknown>;
      steps: Array<{ command: string }>;
    };
    expect(body.config).toEqual(expect.objectContaining({ diagnoseIntent }));
    expect(body.config).not.toHaveProperty("lookbackDays");
    expect(body.config).not.toHaveProperty("caseCount");
    expect(body.config).not.toHaveProperty("badCaseRatio");
    expect(body.steps[0].command).toContain("--intent");
    expect(body.steps[0].command).toContain("--max-sessions 10");
    expect(body.steps[0].command).toContain("抽取1个 bad case");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining(`'"'"'$(whoami)'"'"'`),
    }));
  });

  it("rejects an empty Diagnose intent", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "空诊断要求",
        userId: "user-1",
        botId: "bot-1",
        apiKey: "temporary-secret",
        model: "GLM-5.1",
        diagnoseIntent: "   ",
      }),
    });
    expect(response.status).toBe(400);
    expect((await response.json()).error).toBe("diagnoseIntent 不能为空");
  });

  it("completes Diagnose without creating Plan when zero cases are found", async () => {
    const { body } = await createDiagnosis();
    const diagnoseStep = (body.steps as Array<{ stepId: string }>)[0];
    const result = await callback(String(body.task_id), diagnoseStep.stepId, {
      status: "succeeded",
      summary: "未找到符合条件的 case",
      output: diagnoseOutput("insufficient evidence", 0),
    });

    expect(result.response.status).toBe(200);
    expect(result.body).toEqual(expect.objectContaining({
      status: "succeeded",
      nextStep: null,
      reason: "diagnose_no_cases",
    }));
    expect(dispatch).toHaveBeenCalledTimes(1);
    const taskResponse = await fetch(`${baseUrl}/api/evolve/tasks/${String(body.task_id)}`);
    const task = await taskResponse.json() as { status: string; steps: unknown[] };
    expect(task.status).toBe("completed");
    expect(task.steps).toHaveLength(1);
  });

  it("moves a completed Insight optimization into verification automatically", async () => {
    const improvementId = await seedImprovement();
    const taskId = "EV-INSIGHT-AUTO-APPLY";
    const stepId = "EV-INSIGHT-AUTO-APPLY-OPT";
    await repo.createTask({
      taskId,
      taskType: "full",
      userId: "owner-1",
      botId: "bot-1",
      taskName: "Insight 自动应用测试",
      configJson: JSON.stringify({ input: { type: "insight_improvement", improvementId }, maxRounds: 1 }),
      createdBy: "owner-1",
    });
    await repo.createStep({
      stepId,
      taskId,
      stepType: "optimize",
      stepNo: 1,
      roundNo: 1,
      command: "/clawevolve-workflow --stage optimize",
    });
    await improvementRepo.linkEvolveTask({
      improvementId,
      ownerUserId: "owner-1",
      evolveTaskId: taskId,
      requestId: "insight-auto-apply-request",
      createdBy: "owner-1",
    });

    const completed = await callback(taskId, stepId, {
      status: "succeeded",
      summary: "Pack 已应用",
      output: { applied: true },
    });
    expect(completed.response.status).toBe(200);
    expect(completed.body).toEqual(expect.objectContaining({
      status: "succeeded",
      nextStep: null,
    }));
    expect(await repo.findTask(taskId)).toEqual(expect.objectContaining({ status: "completed" }));

    const detail = await improvementRepo.getDetail("owner-1", improvementId);
    expect(detail).toEqual(expect.objectContaining({
      status: "IN_PROGRESS",
      verificationStatus: "PENDING",
      appliedEvolveTaskId: taskId,
      appliedBy: "claw-evolve",
      appliedAt: expect.anything(),
    }));

    const duplicate = await callback(taskId, stepId, { status: "succeeded" });
    expect(duplicate.response.status).toBe(200);
    expect((await improvementRepo.getDetail("owner-1", improvementId))?.version).toBe(detail?.version);
  });

  it("accepts configured and custom diagnose models without a server-side model allowlist", async () => {
    const accepted = await createDiagnosis("GLM-5.2");
    expect(accepted.response.status).toBe(201);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining("--model GLM-5.2"),
    }));

    const custom = await createDiagnosis("provider/custom-model");
    expect(custom.response.status).toBe(201);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining("--model provider/custom-model"),
    }));
  });

  it("links a diagnosis task to the owned improvement item", async () => {
    const improvementId = await seedImprovement();
    const { response, body } = await createDiagnosisFromImprovement();
    expect(response.status).toBe(201);
    const link = await improvementRepo.findEvolveLinkByRequest(improvementId, "insight-evolve-request-1");
    expect(link).toEqual(expect.objectContaining({
      improvement_id: improvementId,
      evolve_task_id: body.task_id,
      created_by: "owner-1",
    }));
    const detail = await improvementRepo.getDetail("owner-1", improvementId);
    expect(detail).toEqual(expect.objectContaining({
      status: "IN_PROGRESS",
      version: 2,
      latestEvolveTaskId: body.task_id,
      latestEvolveTaskStatus: "running",
    }));
    expect(detail?.evolveLinks).toEqual([
      expect.objectContaining({ evolveTaskId: body.task_id, taskName: "效果中心改进项诊断" }),
    ]);
  });

  it("runs diagnosis in the Bot Owner space when the handler is a different user", async () => {
    const improvementId = await seedImprovement({
      ownerUserId: "specialist-1",
      botOwnerUserId: "owner-1",
      createdBy: "admin-1",
    });
    const { response, body } = await createDiagnosisFromImprovement(
      { userId: "owner-1" },
      "specialist-1",
    );
    expect(response.status).toBe(201);

    const task = await repo.findTask(String(body.task_id));
    expect(task).toEqual(expect.objectContaining({
      user_id: "owner-1",
      bot_id: "bot-1",
      created_by: "specialist-1",
    }));
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      userId: "owner-1",
      botId: "bot-1",
    }));
    const link = await improvementRepo.findEvolveLinkByRequest(
      improvementId,
      "insight-evolve-request-1",
    );
    expect(link).toEqual(expect.objectContaining({ created_by: "specialist-1" }));

    const wrongSpace = await createDiagnosisFromImprovement(
      { userId: "specialist-1", improvementRequestId: "wrong-space" },
      "specialist-1",
    );
    expect(wrongSpace.response.status).toBe(403);
    expect(String(wrongSpace.body.error)).toContain("Bot Owner");

    const botOwnerCannotOperate = await createDiagnosisFromImprovement(
      { userId: "owner-1", improvementRequestId: "wrong-actor" },
      "owner-1",
    );
    expect(botOwnerCannotOperate.response.status).toBe(404);
  });

  it("lists mine by task creator instead of target Bot owner", async () => {
    await repo.createTask({
      taskId: "EV-CREATOR-SCOPE", taskType: "diagnose",
      userId: "target-owner", botId: "target-bot",
      taskName: "管理员代发任务", configJson: "{}", createdBy: "task-creator",
    });

    const creatorResponse = await fetch(`${baseUrl}/api/evolve/tasks?scope=mine`, {
      headers: { "X-User-Id": "task-creator" },
    });
    const creatorBody = await creatorResponse.json() as { tasks: Array<{ task_id: string }> };
    expect(creatorResponse.status).toBe(200);
    expect(creatorBody.tasks.map((task) => task.task_id)).toContain("EV-CREATOR-SCOPE");

    const targetResponse = await fetch(`${baseUrl}/api/evolve/tasks?scope=mine`, {
      headers: { "X-User-Id": "target-owner" },
    });
    const targetBody = await targetResponse.json() as { tasks: Array<{ task_id: string }> };
    expect(targetResponse.status).toBe(200);
    expect(targetBody.tasks.map((task) => task.task_id)).not.toContain("EV-CREATOR-SCOPE");
  });

  it("lists Bench diagnosis under diagnosis and keeps Bench optimization under optimization", async () => {
    await repo.createTask({
      taskId: "EV-BENCH-DIAGNOSIS", taskType: "bench",
      userId: "owner-1", botId: "bot-1",
      taskName: "Bench诊断", configJson: "{}", createdBy: "owner-1",
    });
    await repo.createTask({
      taskId: "EV-BENCH-OPTIMIZATION", taskType: "bench_optimize",
      userId: "owner-1", botId: "bot-1",
      taskName: "Bench优化", configJson: "{}", createdBy: "owner-1",
    });

    const diagnosisResponse = await fetch(`${baseUrl}/api/evolve/tasks?scope=mine&category=diagnosis`, {
      headers: { "X-User-Id": "owner-1" },
    });
    const diagnosisBody = await diagnosisResponse.json() as { tasks: Array<{ task_id: string }> };
    expect(diagnosisResponse.status).toBe(200);
    expect(diagnosisBody.tasks.map((task) => task.task_id)).toContain("EV-BENCH-DIAGNOSIS");
    expect(diagnosisBody.tasks.map((task) => task.task_id)).not.toContain("EV-BENCH-OPTIMIZATION");

    const optimizationResponse = await fetch(`${baseUrl}/api/evolve/tasks?scope=mine&category=optimization`, {
      headers: { "X-User-Id": "owner-1" },
    });
    const optimizationBody = await optimizationResponse.json() as { tasks: Array<{ task_id: string }> };
    expect(optimizationResponse.status).toBe(200);
    expect(optimizationBody.tasks.map((task) => task.task_id)).toContain("EV-BENCH-OPTIMIZATION");
    expect(optimizationBody.tasks.map((task) => task.task_id)).not.toContain("EV-BENCH-DIAGNOSIS");
  });

  it("keeps tasks private until the creator enables sharing", async () => {
    await repo.createTask({
      taskId: "EV-SHARING", taskType: "diagnose",
      userId: "target-owner", botId: "target-bot",
      taskName: "分享测试", configJson: "{}", createdBy: "task-creator",
    });

    const privateResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-SHARING`, {
      headers: { "X-User-Id": "other-user" },
    });
    expect(privateResponse.status).toBe(403);
    expect(await privateResponse.json()).toEqual(expect.objectContaining({
      code: "TASK_NOT_SHARED",
    }));

    const legacyOwnerResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-SHARING`, {
      headers: { "X-User-Id": "target-owner" },
    });
    expect(legacyOwnerResponse.status).toBe(200);

    const forbiddenUpdate = await fetch(`${baseUrl}/api/evolve/tasks/EV-SHARING/share`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json", "X-User-Id": "other-user" },
      body: JSON.stringify({ shared: true }),
    });
    expect(forbiddenUpdate.status).toBe(403);

    const shareResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-SHARING/share`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json", "X-User-Id": "task-creator" },
      body: JSON.stringify({ shared: true }),
    });
    expect(shareResponse.status).toBe(200);

    const publicResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-SHARING`, {
      headers: { "X-User-Id": "other-user" },
    });
    expect(publicResponse.status).toBe(200);
    const publicBody = await publicResponse.json() as { config: { shared?: boolean } };
    expect(publicBody.config.shared).toBe(true);
  });

  it("reuses the linked task when an improvement diagnosis request is retried", async () => {
    const improvementId = await seedImprovement();
    const first = await createDiagnosisFromImprovement();
    const duplicate = await createDiagnosisFromImprovement();
    expect(first.response.status).toBe(201);
    expect(duplicate.response.status).toBe(200);
    expect(duplicate.body.task_id).toBe(first.body.task_id);
    expect(duplicate.body.idempotent).toBe(true);
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(await repo.listTasks()).toHaveLength(1);
    const detail = await improvementRepo.getDetail("owner-1", improvementId);
    expect(detail).toEqual(expect.objectContaining({ status: "IN_PROGRESS", version: 2 }));
    expect(detail?.evolveLinks).toHaveLength(1);
  });

  it("allows only ACTIVE improvements to start a new diagnosis request", async () => {
    const improvementId = await seedImprovement();
    const first = await createDiagnosisFromImprovement();
    expect(first.response.status).toBe(201);

    const inProgress = await createDiagnosisFromImprovement({
      improvementRequestId: "insight-evolve-request-2",
    });
    expect(inProgress.response.status).toBe(409);
    expect(inProgress.body.code).toBe("IMPROVEMENT_STATE_CONFLICT");

    await improvementRepo.update("owner-1", improvementId, {
      status: "ARCHIVED",
      expectedVersion: 2,
    });
    const archived = await createDiagnosisFromImprovement({
      improvementRequestId: "insight-evolve-request-3",
    });
    expect(archived.response.status).toBe(409);
    expect(String(archived.body.error)).toContain("先恢复处理");

    await improvementRepo.update("owner-1", improvementId, {
      status: "RESOLVED",
      expectedVersion: 3,
    });
    const resolved = await createDiagnosisFromImprovement({
      improvementRequestId: "insight-evolve-request-4",
    });
    expect(resolved.response.status).toBe(409);
    expect(String(resolved.body.error)).toContain("已处理完成");
    expect(await repo.listTasks()).toHaveLength(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("keeps the original request idempotent after the improvement is archived", async () => {
    const improvementId = await seedImprovement();
    const first = await createDiagnosisFromImprovement();
    await improvementRepo.update("owner-1", improvementId, {
      status: "ARCHIVED",
      expectedVersion: 2,
    });

    const duplicate = await createDiagnosisFromImprovement();
    expect(duplicate.response.status).toBe(200);
    expect(duplicate.body.task_id).toBe(first.body.task_id);
    expect(duplicate.body.idempotent).toBe(true);
    expect(await repo.listTasks()).toHaveLength(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("rejects an improvement diagnosis before task creation when ownership or Bot does not match", async () => {
    await seedImprovement();
    const wrongOwner = await createDiagnosisFromImprovement({}, "owner-2");
    expect(wrongOwner.response.status).toBe(404);

    const wrongTaskUser = await createDiagnosisFromImprovement({ userId: "user-1" });
    expect(wrongTaskUser.response.status).toBe(403);

    const wrongBot = await createDiagnosisFromImprovement({ botId: "bot-2" });
    expect(wrongBot.response.status).toBe(422);
    expect(await repo.listTasks()).toHaveLength(0);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("creates a full-flow task with a real diagnose step", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full",
        taskName: "全流程任务示例",
        userId: "user-1",
        botId: "bot-1",
        apiKey: "temporary-secret",
        model: "GLM-5.1",
        diagnoseIntent: "扫描最近3天的历史 session；抽取4个 bad case 和1个 good case；重点关注影响任务完成率的主要问题。",
        goal: "  将任务完成率提升到 90%\n以上  ",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as {
      task_id: string;
      task_type: string;
      config: { goal?: string };
      steps: Array<{ stepType: string }>;
    };
    expect(body.task_id).toMatch(/^EV-/);
    expect(body.task_type).toBe("full");
    expect(body.task_name).toBe("全流程任务示例");
    expect(body.config.goal).toBe("将任务完成率提升到 90% 以上");
    expect(body.steps).toHaveLength(1);
    expect(body.steps[0].stepType).toBe("diagnose");
  });

  it("creates a direct-goal full task with Plan as the first business step", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full",
        inputMode: "direct_goal",
        taskName: "一句话目标进化",
        userId: "user-1",
        botId: "bot-1",
        model: "antchat/GLM-5.1",
        goal: "将工具调用任务完成率提升到 90% 以上",
        maxRounds: 3,
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as {
      task_id: string;
      config: { inputMode: string; goal: string; model: string; diagnoseIntent?: string; nodeCommands: Record<string, string> };
      steps: Array<{ stepType: string; command: string }>;
    };
    expect(body.config).toEqual(expect.objectContaining({
      inputMode: "direct_goal",
      goal: "将工具调用任务完成率提升到 90% 以上",
      model: "antchat/GLM-5.1",
    }));
    expect(body.config.diagnoseIntent).toBeUndefined();
    expect(body.config.nodeCommands.diagnose).toBeUndefined();
    expect(body.steps).toHaveLength(1);
    expect(body.steps[0].stepType).toBe("plan");
    expect(body.steps[0].command).toContain("/clawevolve-plan");
    expect(body.steps[0].command).toContain("--goal '将工具调用任务完成率提升到 90% 以上'");
    expect(body.steps[0].command).toContain("--model antchat/GLM-5.1");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "plan",
      command: body.steps[0].command,
    }));
  });

  it("rejects a direct-goal full task without a goal", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full", inputMode: "direct_goal", taskName: "缺少目标",
        userId: "user-1", botId: "bot-1", maxRounds: 3,
      }),
    });
    expect(response.status).toBe(400);
    expect((await response.json()).error).toBe("启用 Plan 时必须提供非空 goal");
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("creates a full-flow task with the default Subagent Judge and no API key", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "Agent 全流程", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "antchat/Custom-Judge",
        diagnoseIntent: "扫描最近3天的历史 session；抽取1个 bad case；重点关注任务未完成。",
        goal: "提升任务完成率",
      }),
    });
    expect(response.status).toBe(201);
    const body = await response.json() as { steps: Array<{ command: string }> };
    expect(body.steps[0].command).toContain("--judge-backend subagent");
    expect(body.steps[0].command).toContain("--model antchat/Custom-Judge");
    expect(body.steps[0].command).not.toContain("--api-key");
  });

  it("freezes YAML command templates and renders dates without persisting the API key", async () => {
    const goal = `优先修复工具调用失败的 '高频' 根因，完成率达到 90%，不要执行 $(whoami)`;
    const nodeCommandYamls = {
      diagnose: `version: "1.0"\ncommand: /clawevolve-diagnose --api-key {{api_key}} --model GLM-5 --range {{start_date}}..{{end_date}}\n`,
      plan: `version: "1.0"\ncommand: /clawevolve-plan --strategy conservative\n`,
    };
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "自定义命令任务",
        userId: "user-1", botId: "bot-1", apiKey: "temporary-secret",
        model: "GLM-5.1", diagnoseIntent: "扫描指定日期的历史 session；抽取4个 bad case 和1个 good case；重点关注工具调用失败。",
        startDate: "2026-07-28", endDate: "2026-07-31", goal, nodeCommandYamls,
      }),
    });
    expect(response.status).toBe(201);
    const task = await response.json() as {
      task_id: string; config: { goal: string; nodeCommands: Record<string, string> }; steps: Array<{ stepId: string; command: string }>;
    };
    expect(task.config.goal).toBe(goal);
    expect(task.config.nodeCommands.plan).toContain("--strategy conservative");
    expect(task.steps[0].command).toContain("--range 2026-07-28..2026-07-31");
    expect(JSON.stringify(task)).not.toContain("temporary-secret");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      command: expect.stringContaining("--api-key temporary-secret"),
    }));

    const diagnoseResult = await callback(task.task_id, task.steps[0].stepId, {
      status: "succeeded",
      output: diagnoseOutput(),
    });
    const planStep = diagnoseResult.body.nextStep as { stepId: string };
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "plan",
      command: `/clawevolve-plan --strategy conservative --task-id ${task.task_id} --step-id ${planStep.stepId} --owner-id user-1 --bot-id bot-1 --clawweb-url http://localhost:3001 --goal '优先修复工具调用失败的 '"'"'高频'"'"' 根因，完成率达到 90%，不要执行 $(whoami)' --model GLM-5.1`,
    }));
  });

  it("passes a non-secret Diagnose command and an env secret to the BaaS dispatcher", async () => {
    vi.spyOn(repo, "resolveEvolveBotRuntime").mockResolvedValue({
      activeEngine: "openclaw",
      botType: "personal",
      hasServiceBot: false,
      botStatus: "active",
      bindingId: 1,
      provider: "baas",
      deviceId: "DEVICE-pre-1",
      bindingStatus: "active",
      env: "pre",
    });

    const { response } = await createDiagnosis();

    expect(response.status).toBe(201);
    const dispatched = dispatch.mock.calls.at(-1)?.[0];
    expect(dispatched.command).not.toContain("--api-key");
    expect(dispatched.command).not.toContain("test-token");
    expect(dispatched.secrets).toEqual({ diagnoseApiKey: "test-token" });
  });

  it("returns prior successful steps and exposes their output", async () => {
    const { body } = await createDiagnosis();
    const diagnoseExecution = (body.steps as Array<{ stepId: string }>)[0];
    const success = await callback(String(body.task_id), diagnoseExecution.stepId, {
      status: "succeeded",
      output: diagnoseOutput("issue", 5),
    });
    expect(success.response.status).toBe(200);
    const next = success.body.nextStep as { stepId: string; stepType: string };
    expect(next.stepType).toBe("plan");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepId: next.stepId,
      command: `/clawevolve-plan --task-id ${String(body.task_id)} --step-id ${next.stepId} --owner-id user-1 --bot-id bot-1 --clawweb-url http://localhost:3001 --model GLM-5.1`,
    }));

    const inputResponse = await fetch(`${baseUrl}/api/evolve/internal/tasks/${String(body.task_id)}/steps/${next.stepId}/input`);
    expect(inputResponse.status).toBe(200);
    const input = await inputResponse.json() as {
      inputs: { diagnose: { stepId: string; output: Record<string, unknown> } };
    };
    expect(input.inputs.diagnose.stepId).toBe(diagnoseExecution.stepId);
    expect(input.inputs.diagnose.output).toEqual(diagnoseOutput("issue", 5));
  });

  it("rejects succeeded callback without an object output", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const result = await callback(String(body.task_id), step.stepId, {
      status: "succeeded",
    });
    expect(result.response.status).toBe(422);
    expect(String(result.body.error)).toContain("output");
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("rejects benchTemplate from Diagnose output", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const result = await callback(String(body.task_id), step.stepId, {
      status: "succeeded", output: {
        ...diagnoseOutput(),
        cases: {
          ...(diagnoseOutput().cases),
          benchTemplate: { ownerUserId: "owner-1", domainId: "domain", templateName: "template" },
        },
      },
    });
    expect(result.response.status).toBe(422);
    expect(String(result.body.error)).toContain("尚未产生 Bench");
  });

  it("preserves optional diagnosis source session identity through report and detail", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const output = diagnoseOutput() as unknown as { cases: { items: Array<Record<string, unknown>> } };
    Object.assign(output.cases.items[0], {
      sourceSessionId: "historical-source-id",
      sourceSessionKey: "agent:main:session:historical-source:user:example",
    });
    const result = await callback(String(body.task_id), step.stepId, { status: "succeeded", output });
    expect(result.response.status).toBe(200);
    const response = await fetch(`${baseUrl}/api/evolve/tasks/${String(body.task_id)}`);
    expect(response.status).toBe(200);
    const task = await response.json() as { steps: Array<{ stepId: string; output: unknown }> };
    expect(task.steps.find((item) => item.stepId === step.stepId)?.output).toEqual(output);
  });

  it("rejects Bench run references from Diagnose output", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const output = diagnoseOutput() as unknown as { cases: { items: Array<Record<string, unknown>> } };
    output.cases.items[0].benchRunId = "BENCH-RUN-001";
    const result = await callback(String(body.task_id), step.stepId, { status: "succeeded", output });
    expect(result.response.status).toBe(422);
    expect(String(result.body.error)).toContain("benchRunId");
  });

  it("rejects legacy benchRef from Diagnose output", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const output = diagnoseOutput() as unknown as { cases: { items: Array<Record<string, unknown>> } };
    output.cases.items[0].benchRef = { taskId: "bench-task-1" };
    const result = await callback(String(body.task_id), step.stepId, { status: "succeeded", output });
    expect(result.response.status).toBe(422);
    expect(String(result.body.error)).toContain("benchRef");
  });

  it("handles terminal report retries idempotently", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const event = {
      status: "succeeded",
      output: diagnoseOutput("issue", 5),
    };
    expect((await callback(String(body.task_id), step.stepId, event)).response.status).toBe(200);
    const duplicate = await callback(String(body.task_id), step.stepId, event);
    expect(duplicate.response.status).toBe(200);
    expect(duplicate.body.duplicate).toBe(true);
  });

  it("allows a succeeded step to revise its summary and output without advancing again", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const first = await callback(String(body.task_id), step.stepId, {
      status: "succeeded",
      summary: "初次诊断结果",
      output: diagnoseOutput("初次结论", 5),
    });
    expect(first.response.status).toBe(200);
    expect(dispatch).toHaveBeenCalledTimes(2);

    const revised = await callback(String(body.task_id), step.stepId, {
      status: "succeeded",
      summary: "修订后的诊断结果",
      output: diagnoseOutput("修订后的结论", 6),
    });
    expect(revised.response.status).toBe(200);
    expect(revised.body).toEqual(expect.objectContaining({
      duplicate: false, revised: true, nextStep: null,
    }));
    expect(dispatch).toHaveBeenCalledTimes(2);

    const response = await fetch(`${baseUrl}/api/evolve/tasks/${String(body.task_id)}`);
    const task = await response.json() as {
      steps: Array<{ stepId: string; summary: string; output: Record<string, unknown> }>;
    };
    const persisted = task.steps.find((item) => item.stepId === step.stepId);
    expect(persisted?.summary).toBe("修订后的诊断结果");
    expect(persisted?.output).toEqual(diagnoseOutput("修订后的结论", 6));
  });

  it("accepts a minimal command report", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const result = await callback(String(body.task_id), step.stepId, {
      status: "succeeded",
      summary: "minimal diagnose report",
      output: diagnoseOutput("issue", 5),
    });
    expect(result.response.status).toBe(200);
    expect(result.body).toEqual(expect.objectContaining({
      ok: true, duplicate: false, status: "succeeded",
    }));
  });

  it("keeps bot callback transport-only", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const response = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/${String(body.task_id)}/steps/${step.stepId}/bot-callback`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          run_id: "run-bot-1",
          bot_id: "bot-1:user-1",
          status: "COMPLETED",
          result: "diagnosis completed",
          error: null,
          metadata: { key: "value" },
        }),
      },
    );
    expect(response.status).toBe(200);
    const callbackBody = await response.json() as {
      transportStatus: string;
    };
    expect(callbackBody.transportStatus).toBe("COMPLETED");
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("advances a full task from plan output to optimize round 1", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskType: "full", taskName: "全流程优化测试", userId: "user-1", botId: "bot-1",
        apiKey: "temporary-secret", model: "GLM-5.1",
        diagnoseIntent: "扫描最近3天的历史 session；抽取4个 bad case 和1个 good case；重点关注影响任务完成率的主要问题。", maxRounds: 3,
        goal: "优先解决诊断阶段识别出的高频根因",
      }),
    });
    const task = await response.json() as { task_id: string; steps: Array<{ stepId: string }> };
    const diagnoseStep = task.steps[0];
    const diagnoseResult = await callback(task.task_id, diagnoseStep.stepId, {
      status: "succeeded",
      output: diagnoseOutput(),
    });
    const planStep = diagnoseResult.body.nextStep as { stepId: string };
    await benchDomainRepo.create({ domainId: "TRAIN-001", name: "Train", ownerUserId: "user-1" });
    await benchDomainRepo.create({ domainId: "TEST-001", name: "Test", ownerUserId: "user-1" });
    await benchTemplateRepo.create({
      domainId: "TRAIN-001", templateName: "bench-task-1", displayName: "Case 1",
      ownerUserId: "user-1", status: "published",
    });
    await benchTemplateRepo.update("user-1", "TRAIN-001", "bench-task-1", { publishedVersion: 1 });
    const planResult = await callback(task.task_id, planStep.stepId, {
      status: "succeeded",
      output: {
        goal: {},
        spec: { version: "v0", content_type: "text", content: "初始优化规格" },
        benchCases: {
          trainCount: 1, testCount: 0,
          items: [{
            sourceCaseId: "diagnose-case-1", taskId: "bench-task-1", split: "train",
            template: { ownerUserId: "user-1", domainId: "TRAIN-001", templateName: "bench-task-1", version: 1 },
          }],
        },
        benchDomains: {
          trainBenchDomainId: "TRAIN-001",
          testBenchDomainId: "TEST-001",
        },
      },
    });
    expect(planResult.response.status).toBe(200);
    expect(planResult.body.nextStep).toEqual(expect.objectContaining({
      stepType: "optimize",
      roundNo: 1,
    }));
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "optimize",
      command: expect.stringMatching(
        /\/clawevolve-workflow --stage optimize .+--task-id EV-.+ --step-id STEP-.+ --round 1 --train-bench-domain-id TRAIN-001 --test-bench-domain-id TEST-001 --clawweb-url http:\/\/localhost:3001 --openclaw-execution-mode local --model GLM-5.1 --owner-id user-1/,
      ),
    }));
    expect(String(dispatch.mock.calls.at(-1)?.[0]?.command)).toContain("--owner-id user-1");

    const optimizeStep = planResult.body.nextStep as { stepId: string };
    // Simulate a Step created before owner-id became a required system argument.
    await db.exec(
      "UPDATE ce_steps SET command = REPLACE(command, ' --owner-id user-1', '') WHERE step_id = ?",
      [optimizeStep.stepId],
    );
    await callback(task.task_id, optimizeStep.stepId, {
      status: "failed",
      error: { code: "BENCH_FAILED", message: "historical command retry", retryable: true },
    });
    const retryResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${optimizeStep.stepId}/retry`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
    );
    expect(retryResponse.status).toBe(201);
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "optimize",
      command: expect.stringMatching(/--owner-id user-1$/),
    }));
  });

  it("rejects an optimization without a planned diagnosis task", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/optimizations`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "无诊断任务的调试优化",
        userId: "user-1",
        botId: "bot-1",
        sourceDiagnosisTaskIds: [],
        maxRounds: 3,
      }),
    });
    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({ error: "诊断进化必须选择一个已完成 Plan 的诊断任务" });
  });

  it.each([
    { nodeCommand: undefined, expectedModel: "antchat/Custom" },
    { nodeCommand: "/clawevolve-workflow --stage optimize --model antchat/Explicit", expectedModel: "antchat/Explicit" },
  ])("propagates the selected Optimize model unless a node command explicitly selects one ($expectedModel)", async ({ nodeCommand, expectedModel }) => {
    const sourceTaskId = await seedPlannedDiagnosis();
    const response = await fetch(`${baseUrl}/api/evolve/optimizations`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "模型传播回归", userId: "user-1", botId: "bot-1",
        sourceDiagnosisTaskIds: [sourceTaskId], model: "antchat/Custom", maxRounds: 1,
        ...(nodeCommand ? { nodeCommandYamls: { optimize: `version: "1.0"\ncommand: ${nodeCommand}\n` } } : {}),
      }),
    });
    expect(response.status, await response.clone().text()).toBe(201);
    const body = await response.json() as { config: { model: string }; steps: Array<{ command: string }> };
    expect(body.config.model).toBe("antchat/Custom");
    for (const command of [body.steps[0].command, String(dispatch.mock.calls.at(-1)?.[0]?.command)]) {
      expect([...command.matchAll(/(?:^|\s)--model(?:=|\s+)([^\s]+)/g)].map((match) => match[1])).toEqual([expectedModel]);
    }
  });

  it("rejects workflow control parameters in a node YAML", async () => {
    const sourceTaskId = await seedPlannedDiagnosis("EV-CONTROL-SOURCE");
    const response = await fetch(`${baseUrl}/api/evolve/optimizations`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "非法控制参数", userId: "user-1", botId: "bot-1",
        sourceDiagnosisTaskIds: [sourceTaskId], maxRounds: 3,
        nodeCommandYamls: {
          optimize: `version: "1.0"\ncommand: /clawevolve-workflow --stage optimize --action prepare\n`,
        },
      }),
    });
    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual(expect.objectContaining({
      error: expect.stringContaining("系统参数"),
    }));
  });

  it("publishes task node definitions from the server registry", async () => {
    const response = await fetch(`${baseUrl}/api/evolve/task-definitions`);
    expect(response.status).toBe(200);
    const body = await response.json() as {
      tasks: Array<{ type: string; nodes: Array<{ key: string; defaultCommand: string }> }>;
      variants: { insight_improvement: Array<{ key: string }> };
    };
    expect(body.tasks.find((item) => item.type === "bench_optimize")?.nodes).toEqual([
      expect.objectContaining({ key: "bench_plan", defaultCommand: expect.stringContaining("--stage bench-plan") }),
      expect.objectContaining({ key: "optimize", defaultCommand: expect.stringContaining("--stage optimize") }),
    ]);
    expect(body.variants.insight_improvement.map((item) => item.key)).toEqual(["plan", "optimize"]);
  });

  it("accepts 100 optimization rounds and rejects values outside 1 to 100", async () => {
    const sourceTaskId = await seedPlannedDiagnosis();
    const accepted = await fetch(`${baseUrl}/api/evolve/optimizations`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "百轮优化测试", userId: "user-1", botId: "bot-1",
        sourceDiagnosisTaskIds: [sourceTaskId], model: "antchat/GLM-5.2", maxRounds: 100,
      }),
    });
    expect(accepted.status).toBe(201);
    const acceptedBody = await accepted.json() as { config: { maxRounds: number; model: string }; steps: Array<{ command: string }> };
    expect(acceptedBody.config.maxRounds).toBe(100);
    expect(acceptedBody.config.model).toBe("antchat/GLM-5.2");
    expect(acceptedBody.steps[0].command).toContain("--model antchat/GLM-5.2");

    for (const maxRounds of [0, 101, 1.5]) {
      const rejected = await fetch(`${baseUrl}/api/evolve/optimizations`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
        body: JSON.stringify({
          taskName: "非法轮数测试", userId: "user-1", botId: "bot-1",
          sourceDiagnosisTaskIds: [sourceTaskId], maxRounds,
        }),
      });
      expect(rejected.status).toBe(400);
      await expect(rejected.json()).resolves.toEqual({ error: "maxRounds 必须是 1 到 100 的整数" });
    }
  });

  it("continues a failed step by creating and dispatching a new step", async () => {
    const { body } = await createDiagnosis();
    const failedStep = (body.steps as Array<{ stepId: string }>)[0];
    const failed = await callback(String(body.task_id), failedStep.stepId, {
      status: "failed",
      error: { code: "TIMEOUT", message: "Bot execution timed out", retryable: true },
    });
    expect(failed.response.status).toBe(200);

    const response = await fetch(
      `${baseUrl}/api/evolve/tasks/${String(body.task_id)}/steps/${failedStep.stepId}/retry`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
        body: JSON.stringify({ apiKey: "replacement-secret" }),
      },
    );
    expect(response.status).toBe(201);
    const retried = await response.json() as { step: { stepId: string; stepType: string; status: string; command: string } };
    expect(retried.step.stepId).not.toBe(failedStep.stepId);
    expect(retried.step.stepType).toBe("diagnose");
    expect(retried.step.status).toBe("dispatched");
    expect(retried.step.command).not.toContain("replacement-secret");
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepId: retried.step.stepId,
      command: expect.stringContaining("--api-key replacement-secret"),
    }));

    const taskResponse = await fetch(`${baseUrl}/api/evolve/tasks/${String(body.task_id)}`);
    const task = await taskResponse.json() as { status: string; steps: Array<{ stepId: string; status: string }> };
    expect(task.status).toBe("running");
    expect(task.steps).toEqual(expect.arrayContaining([
      expect.objectContaining({ stepId: failedStep.stepId, status: "failed" }),
      expect.objectContaining({ stepId: retried.step.stepId, status: "dispatched" }),
    ]));
  });

  it("retries a Subagent Judge Diagnose without requesting an API key", async () => {
    const created = await fetch(`${baseUrl}/api/evolve/diagnoses`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "Agent 重试", userId: "user-1", botId: "bot-1",
        judgeBackend: "subagent", model: "GLM-5.1",
        diagnoseIntent: "扫描最近3天的历史 session；抽取1个 bad case；重点关注任务未完成。",
      }),
    });
    const task = await created.json() as { task_id: string; steps: Array<{ stepId: string }> };
    await callback(task.task_id, task.steps[0].stepId, {
      status: "failed", error: { code: "TIMEOUT", message: "timeout", retryable: true },
    });

    const response = await fetch(
      `${baseUrl}/api/evolve/tasks/${task.task_id}/steps/${task.steps[0].stepId}/retry`,
      { method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}" },
    );
    expect(response.status).toBe(201);
    const retried = await response.json() as { step: { command: string } };
    expect(retried.step.command).toContain("--judge-backend subagent");
    expect(retried.step.command).toContain("--source-bot-id bot-1");
    expect(retried.step.command).not.toContain("--api-key");
  });

  it("keeps a retried task failed when dispatching the new step fails", async () => {
    const { body } = await createDiagnosis();
    const failedStep = (body.steps as Array<{ stepId: string }>)[0];
    await callback(String(body.task_id), failedStep.stepId, {
      status: "failed",
      error: { code: "TIMEOUT", message: "Bot execution timed out", retryable: true },
    });
    dispatch.mockRejectedValueOnce(new Error("retry dispatch failed"));

    const response = await fetch(
      `${baseUrl}/api/evolve/tasks/${String(body.task_id)}/steps/${failedStep.stepId}/retry`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
        body: JSON.stringify({ apiKey: "replacement-secret" }),
      },
    );
    expect(response.status).toBe(201);
    const retried = await response.json() as { step: { status: string } };
    expect(retried.step.status).toBe("failed");
    expect((await repo.findTask(String(body.task_id)))?.status).toBe("failed");
  });

  it("logically cancels a running step and idempotently ignores repeated late reports", async () => {
    const { body } = await createDiagnosis();
    const step = (body.steps as Array<{ stepId: string }>)[0];
    const cancelResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${String(body.task_id)}/steps/${step.stepId}/cancel`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason: "人工终止调试" }) },
    );
    expect(cancelResponse.status).toBe(200);
    const canceled = await cancelResponse.json() as { step: { status: string; error: { code: string; message: string } } };
    expect(canceled.step.status).toBe("canceled");
    expect(canceled.step.error).toEqual(expect.objectContaining({ code: "USER_CANCELED", message: "人工终止调试" }));
    expect(cancelExecution).toHaveBeenCalledWith(expect.objectContaining({
      taskId: String(body.task_id), stepId: step.stepId, stepType: "diagnose", sessionId: "session-1",
    }));
    expect((await repo.findTask(String(body.task_id)))?.status).toBe("canceled");

    for (let attempt = 0; attempt < 2; attempt += 1) {
      const lateReport = await callback(String(body.task_id), step.stepId, {
        status: "succeeded",
        output: diagnoseOutput(),
      });
      expect(lateReport.response.status).toBe(200);
      expect(lateReport.body).toEqual(expect.objectContaining({
        ok: true, duplicate: true, ignored: true, status: "canceled", nextStep: null,
      }));
    }
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("keeps cancellation authoritative when the remote stop fails and still allows retry", async () => {
    const taskId = "EV-CANCEL-REMOTE-FAILURE";
    const stepId = "STEP-CANCEL-REMOTE-FAILURE";
    await repo.createTask({
      taskId, taskType: "full", userId: "user-1", botId: "bot-1",
      taskName: "远端停止失败", remark: null,
      configJson: JSON.stringify({ dispatchMode: "run" }), createdBy: "owner-1",
    });
    await repo.createStep({
      stepId, taskId, stepType: "plan", stepNo: 1,
      command: `/clawevolve-plan --task-id ${taskId} --step-id ${stepId}`,
    });
    await repo.markDispatched(stepId, "message-1", "session-1", {
      evolve_dispatch: { provider: "baas", transport: "message", environment: "pre" },
    });
    cancelExecution.mockImplementationOnce(async () => {
      expect((await repo.findStep(stepId))?.status).toBe("canceled");
      throw new Error("Message session no longer exists");
    });

    const cancelResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/cancel`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "BaaS 已超时，准备重试" }),
      },
    );

    expect(cancelResponse.status).toBe(200);
    const canceled = await cancelResponse.json() as {
      step: { status: string; botResponse: Record<string, unknown> };
      cancellation: { status: string; error: string };
    };
    expect(canceled.step.status).toBe("canceled");
    expect(canceled.cancellation).toEqual(expect.objectContaining({
      status: "remote_stop_failed",
      error: "Message session no longer exists",
    }));
    expect(canceled.step.botResponse).toEqual(expect.objectContaining({
      evolve_cancel: expect.objectContaining({
        status: "remote_stop_failed",
        error: "Message session no longer exists",
      }),
    }));
    expect((await repo.findTask(taskId))?.status).toBe("canceled");

    const retryResponse = await fetch(
      `${baseUrl}/api/evolve/tasks/${taskId}/steps/${stepId}/retry`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
    );
    expect(retryResponse.status).toBe(201);
    const retried = await retryResponse.json() as { step: { status: string; stepId: string } };
    expect(retried.step.status).toBe("dispatched");
    expect(retried.step.stepId).not.toBe(stepId);
  });

  it("issues a one-day task-scoped upload URL without exposing OSS credentials", async () => {
    await repo.createTask({
      taskId: "EV-ARTIFACT", taskType: "pack", userId: "owner-1", botId: "bot-1",
      taskName: "Artifact URL", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-ARTIFACT", taskId: "EV-ARTIFACT", stepType: "pack", stepNo: 1,
      command: "/clawevolve-pack --mode pack",
    });
    const response = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/EV-ARTIFACT/steps/STEP-ARTIFACT/artifacts/upload-url`,
      {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "snapshot-pack", size: 12, sha256: "a".repeat(64),
          contentType: "application/zip",
        }),
      },
    );
    expect(response.status).toBe(200);
    const body = await response.json() as Record<string, unknown>;
    expect(body).toEqual(expect.objectContaining({
      method: "PUT", url: "https://oss.example.test/signed", expiresInSeconds: 86_400,
      artifact: expect.objectContaining({
        ref: "oss://clawevolve-artifacts/evolution/EV-ARTIFACT/snapshots/artifact.zip",
        size: 12, sha256: "a".repeat(64), contentType: "application/zip",
      }),
    }));
    expect(JSON.stringify(body)).not.toMatch(/OSS_AK|OSS_SK|accessKey/i);
    expect(createSignedUrl).toHaveBeenCalledWith(
      "evolution/EV-ARTIFACT/snapshots/artifact.zip", "PUT", 86_400,
      {},
    );
  });

  it("rejects baseline publication from an Optimize round after Round 1", async () => {
    await repo.createTask({
      taskId: "EV-BASELINE", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Baseline", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-ROUND-2", taskId: "EV-BASELINE", stepType: "optimize", stepNo: 2,
      roundNo: 2, command: "/clawevolve-workflow --stage optimize",
    });
    const response = await fetch(
      `${baseUrl}/api/evolve/internal/tasks/EV-BASELINE/steps/STEP-ROUND-2/artifacts/upload-url`,
      {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "baseline-pack", size: 12, sha256: "a".repeat(64),
          contentType: "application/zip",
        }),
      },
    );
    expect(response.status).toBe(422);
    await expect(response.json()).resolves.toEqual({ error: "Baseline Artifact 只能由第 1 轮 Optimize Step 上传" });
    expect(createSignedUrl).not.toHaveBeenCalled();
  });

  it("returns an explicit baseline source instead of inferring it from round number", async () => {
    await repo.createTask({
      taskId: "EV-PACK-LIST", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Pack list", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-PACK-LIST", taskId: "EV-PACK-LIST", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    await repo.updateStepStatus("STEP-PACK-LIST", {
      status: "succeeded", output: {
        baselineArtifact: { status: "available", artifact: {
          kind: "baseline_pack", ref: "oss://clawevolve-artifacts/evolution/EV-PACK-LIST/baseline/artifact_v0.zip",
          size: 12, sha256: "a".repeat(64), contentType: "application/zip",
        } },
      },
    });
    await repo.registerPack({
      pack_id: "PACK-BASELINE", user_id: "owner-1", bot_id: "bot-1",
      source_task_id: "EV-PACK-LIST", source_step_id: "STEP-PACK-LIST",
      source_kind: "baseline", source_round: 0,
      artifact_ref: "oss://clawevolve-artifacts/evolution/EV-PACK-LIST/baseline/artifact_v0.zip",
      artifact_size: 12, artifact_sha256: "a".repeat(64), artifact_content_type: "application/zip",
    });
    const response = await fetch(`${baseUrl}/api/evolve/packs?botId=bot-1`, { headers: { "X-User-Id": "owner-1" } });
    expect(response.status).toBe(200);
    const body = await response.json() as { items: Array<Record<string, unknown>> };
    expect(body.items).toEqual([expect.objectContaining({
      packId: "PACK-BASELINE", taskId: "EV-PACK-LIST", sourceKind: "baseline", sourceRound: null,
    })]);
  });

  it("lists accepted and rejected Optimize rounds as reviewable versions without changing Pack APIs", async () => {
    await repo.createTask({
      taskId: "EV-VERSION-REVIEW", taskType: "full", userId: "owner-1", botId: "bot-1",
      taskName: "Version review", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-VERSION-R1", taskId: "EV-VERSION-REVIEW", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    await repo.createStep({
      stepId: "STEP-VERSION-R2", taskId: "EV-VERSION-REVIEW", stepType: "optimize", stepNo: 2,
      roundNo: 2, command: "/clawevolve-workflow --stage optimize",
    });
    await repo.createStep({
      stepId: "STEP-VERSION-R3", taskId: "EV-VERSION-REVIEW", stepType: "optimize", stepNo: 3,
      roundNo: 3, command: "/clawevolve-workflow --stage optimize",
    });
    const baselineArtifact = {
      ref: "oss://clawevolve-artifacts/evolution/EV-VERSION-REVIEW/baseline/artifact.zip",
      size: 11, sha256: "a".repeat(64), contentType: "application/zip",
    };
    const roundArtifact = {
      ref: "oss://clawevolve-artifacts/evolution/EV-VERSION-REVIEW/rounds/round-001/artifact.zip",
      size: 12, sha256: "b".repeat(64), contentType: "application/zip",
    };
    await repo.updateStepStatus("STEP-VERSION-R1", {
      status: "succeeded", output: {
        benchDecision: "passed", accepted: true, promotionStatus: "succeeded", reviewStatus: "success",
        scoreComparison: { name: "test_score", baseline: 0.6, candidate: 0.7, delta: 0.1 },
        diff: { summary: "improved", files: [{ path: "skills-local/demo/SKILL.md", change: "modified" }] },
        spec: { version: "v1", content_type: "text", content: "# Spec" },
        pack: { status: "available", artifact: roundArtifact },
      },
    });
    await repo.updateStepStatus("STEP-VERSION-R2", {
      status: "succeeded", output: {
        benchDecision: "not_improved", accepted: false, promotionStatus: "not_started", reviewStatus: "success",
        scoreComparison: { name: "test_score", baseline: 0.7, candidate: 0.5, delta: -0.2 },
        diff: { summary: "regressed", files: [{ path: "skills-local/demo/SKILL.md", change: "modified" }] },
        spec: { version: "v2", content_type: "text", content: "# Spec" },
        pack: { status: "available", artifact: {
          ref: "oss://clawevolve-artifacts/evolution/EV-VERSION-REVIEW/rounds/round-002/artifacts/artifact_v2.zip",
          size: 14, sha256: "d".repeat(64), contentType: "application/zip",
        } },
      },
    });
    const unregisteredArtifact = {
      ref: "oss://clawevolve-artifacts/evolution/EV-VERSION-REVIEW/rounds/round-003/artifact.zip",
      size: 13, sha256: "c".repeat(64), contentType: "application/zip",
    };
    await repo.updateStepStatus("STEP-VERSION-R3", {
      status: "succeeded", output: {
        benchDecision: "passed", accepted: false, promotionStatus: "failed", reviewStatus: "success",
        scoreComparison: { name: "test_score", baseline: 0.7, candidate: 0.8, delta: 0.1 },
        pack: { status: "available", artifact: unregisteredArtifact },
      },
    });
    await repo.registerPack({
      pack_id: "PACK-VERSION-INITIAL", user_id: "owner-1", bot_id: "bot-1",
      source_task_id: "EV-VERSION-REVIEW", source_step_id: "STEP-VERSION-R1",
      source_kind: "baseline", source_round: 0,
      artifact_ref: baselineArtifact.ref, artifact_size: baselineArtifact.size,
      artifact_sha256: baselineArtifact.sha256, artifact_content_type: baselineArtifact.contentType,
    });
    await repo.registerPack({
      pack_id: "PACK-VERSION-R1", user_id: "owner-1", bot_id: "bot-1",
      source_task_id: "EV-VERSION-REVIEW", source_step_id: "STEP-VERSION-R1",
      source_kind: "round", source_round: 1,
      artifact_ref: roundArtifact.ref, artifact_size: roundArtifact.size,
      artifact_sha256: roundArtifact.sha256, artifact_content_type: roundArtifact.contentType,
    });
    await repo.registerPack({
      pack_id: "PACK-VERSION-R2", user_id: "owner-1", bot_id: "bot-1",
      source_task_id: "EV-VERSION-REVIEW", source_step_id: "STEP-VERSION-R2",
      source_kind: "round", source_round: 2,
      artifact_ref: "oss://clawevolve-artifacts/evolution/EV-VERSION-REVIEW/rounds/round-002/artifacts/artifact_v2.zip",
      artifact_size: 14, artifact_sha256: "d".repeat(64), artifact_content_type: "application/zip",
    });

    const response = await fetch(`${baseUrl}/api/evolve/versions?botId=bot-1`, {
      headers: { "X-User-Id": "owner-1" },
    });
    expect(response.status).toBe(200);
    const body = await response.json() as { items: Array<Record<string, unknown>> };
    expect(body.items).toHaveLength(4);
    expect(body.items).toEqual(expect.arrayContaining([
      expect.objectContaining({ kind: "initial", acceptanceStatus: "unassessed" }),
      expect.objectContaining({ kind: "round", round: 1, acceptanceStatus: "accepted", pack: expect.objectContaining({ packId: "PACK-VERSION-R1" }) }),
      expect.objectContaining({
        kind: "round", round: 2, acceptanceStatus: "rejected", accepted: false,
        pack: expect.objectContaining({ packId: "PACK-VERSION-R2" }),
        diff: expect.objectContaining({ available: true, artifactAvailable: false }),
      }),
      expect.objectContaining({
        kind: "round", round: 3, acceptanceStatus: "promotion_failed", accepted: false,
        promotionStatus: "failed", pack: null,
        reportedPack: expect.objectContaining({ status: "available", artifact: expect.objectContaining({ ref: unregisteredArtifact.ref }) }),
      }),
    ]));

    const packResponse = await fetch(`${baseUrl}/api/evolve/packs?botId=bot-1`, {
      headers: { "X-User-Id": "owner-1" },
    });
    const packs = await packResponse.json() as { items: Array<Record<string, unknown>> };
    expect(packs.items).toHaveLength(3);
  });

  it("registers the initial Optimize Pack while the round remains running", async () => {
    await repo.createTask({
      taskId: "EV-INITIAL-PACK", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Initial Pack", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-INITIAL-PACK", taskId: "EV-INITIAL-PACK", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    const artifact = {
      kind: "baseline_pack",
      ref: "oss://clawevolve-artifacts/evolution/EV-INITIAL-PACK/baseline/artifact_v0.zip",
      size: 12,
      sha256: "c".repeat(64),
      contentType: "application/zip",
    };

    const report = await callback("EV-INITIAL-PACK", "STEP-INITIAL-PACK", {
      status: "running",
      summary: "任务初始 Pack 已创建并登记，准备开始优化",
      output: { baselineArtifact: { status: "available", artifact } },
    });
    expect(report.response.status).toBe(200);
    expect((await repo.findStep("STEP-INITIAL-PACK"))?.status).toBe("running");

    const listResponse = await fetch(`${baseUrl}/api/evolve/packs?botId=bot-1`, {
      headers: { "X-User-Id": "owner-1" },
    });
    expect(listResponse.status).toBe(200);
    const list = await listResponse.json() as { items: Array<Record<string, unknown>> };
    expect(list.items).toEqual([
      expect.objectContaining({
        taskId: "EV-INITIAL-PACK",
        stepId: "STEP-INITIAL-PACK",
        sourceKind: "baseline",
        artifact: expect.objectContaining({ ref: artifact.ref }),
      }),
    ]);

    const detailResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-INITIAL-PACK`, {
      headers: { "X-User-Id": "owner-1" },
    });
    expect(detailResponse.status).toBe(200);
    const detail = await detailResponse.json() as { initialPack?: Record<string, unknown> };
    expect(detail.initialPack).toEqual(expect.objectContaining({
      taskId: "EV-INITIAL-PACK",
      stepId: "STEP-INITIAL-PACK",
      sourceKind: "baseline",
      status: "available",
      artifact: expect.objectContaining({ ref: artifact.ref }),
    }));

    await repo.createStep({
      stepId: "STEP-INITIAL-PACK-RETRY", taskId: "EV-INITIAL-PACK", stepType: "optimize", stepNo: 2,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    const roundArtifact = {
      kind: "pack",
      ref: "oss://clawevolve-artifacts/evolution/EV-INITIAL-PACK/rounds/round-001/artifacts/artifact_v1.zip",
      size: 13,
      sha256: "d".repeat(64),
      contentType: "application/zip",
    };
    const retryReport = await callback("EV-INITIAL-PACK", "STEP-INITIAL-PACK-RETRY", {
      status: "succeeded",
      output: {
        roundDecision: { stop: true, reason: "test complete" },
        pack: { status: "available", artifact: roundArtifact },
        baselineArtifact: { status: "available", artifact: { ...artifact, ref: artifact.ref.replace("artifact_v0", "artifact_changed") } },
      },
    });
    expect(retryReport.response.status).toBe(200);
    expect(await repo.listPacks("owner-1", "bot-1")).toEqual(expect.arrayContaining([
      expect.objectContaining({ source_kind: "baseline", artifact_ref: artifact.ref }),
      expect.objectContaining({ source_kind: "round", source_round: 1, artifact_ref: roundArtifact.ref }),
    ]));
  });

  it("does not backfill a missing Initial Pack from a later Optimize round", async () => {
    await repo.createTask({
      taskId: "EV-MISSING-INITIAL", taskType: "full", userId: "owner-1", botId: "bot-1",
      taskName: "Missing Initial Pack", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-MISSING-INITIAL-R2", taskId: "EV-MISSING-INITIAL", stepType: "optimize", stepNo: 2,
      roundNo: 2, command: "/clawevolve-workflow --stage optimize",
    });
    const report = await callback("EV-MISSING-INITIAL", "STEP-MISSING-INITIAL-R2", {
      status: "succeeded",
      output: {
        roundDecision: { stop: true, reason: "test complete" },
        baselineArtifact: { status: "available", artifact: {
          kind: "pack",
          ref: "oss://clawevolve-artifacts/evolution/EV-MISSING-INITIAL/rounds/round-001/artifacts/artifact_v1.zip",
          size: 13, sha256: "e".repeat(64), contentType: "application/zip",
        } },
      },
    });
    expect(report.response.status, JSON.stringify(report.body)).toBe(200);
    expect(await repo.listPacks("owner-1", "bot-1")).toHaveLength(0);
  });

  it("creates an isolated runtime cleanup on the existing BaaS runner path", async () => {
    vi.spyOn(repo, "resolveEvolveBotRuntime").mockResolvedValue({
      activeEngine: "openclaw", botType: "personal", hasServiceBot: false,
      botStatus: "active", bindingId: 1, provider: "baas", deviceId: "DEVICE-pre-1",
      bindingStatus: "active", env: "pre",
    });
    const response = await fetch(`${baseUrl}/api/evolve/runtime-cleanups`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "清理历史进化记录", userId: "owner-1", botId: "bot-1", botEnv: "pre",
      }),
    });
    expect(response.status).toBe(201);
    const task = await response.json() as {
      task_id: string;
      task_type: string;
      config: Record<string, unknown>;
      steps: Array<{ stepId: string; stepType: string; command: string }>;
    };
    expect(task.task_type).toBe("runtime_cleanup");
    expect(task.config).toEqual(expect.objectContaining({ scope: "bot_history", forceCleanup: false, runtimeMaintenance: false }));
    expect(task.steps[0]).toEqual(expect.objectContaining({
      stepType: "runtime_cleanup", command: expect.stringContaining("/clawevolve-runtime-cleanup --task-id "),
    }));
    expect(dispatch).toHaveBeenLastCalledWith(expect.objectContaining({
      stepType: "runtime_cleanup", runtimeMaintenance: false,
    }));

    const report = await callback(task.task_id, task.steps[0].stepId, {
      status: "succeeded",
      summary: "进化运行环境清理完成",
      output: { status: "ok", deletedAgentCount: 1, deletedSessionCount: 2 },
    });
    expect(report.response.status).toBe(200);
    expect((await repo.findTask(task.task_id))?.status).toBe("completed");
  });

  it("blocks cleanup for an active Bot task and allows explicit force without stopping it", async () => {
    vi.spyOn(repo, "resolveEvolveBotRuntime").mockResolvedValue({
      activeEngine: "openclaw", botType: "personal", hasServiceBot: false,
      botStatus: "active", bindingId: 1, provider: "baas", deviceId: "DEVICE-pre-1",
      bindingStatus: "active", env: "pre",
    });
    await repo.createTask({
      taskId: "EV-ACTIVE", taskType: "full", userId: "owner-1", botId: "bot-1",
      taskName: "仍在运行", configJson: JSON.stringify({ botEnv: "pre" }), createdBy: "owner-1",
    });

    const create = (forceCleanup: boolean) => fetch(`${baseUrl}/api/evolve/runtime-cleanups`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "清理历史进化记录", userId: "owner-1", botId: "bot-1", botEnv: "pre", forceCleanup,
        // A client cannot select openversion on an internal router.
        version: "openversion",
      }),
    });
    const blocked = await create(false);
    expect(blocked.status).toBe(409);
    expect(await blocked.json()).toEqual(expect.objectContaining({
      code: "EVOLVE_TASKS_STILL_RUNNING",
      activeTasks: [expect.objectContaining({ taskId: "EV-ACTIVE" })],
    }));
    expect(dispatch).not.toHaveBeenCalled();

    const forced = await create(true);
    expect(forced.status).toBe(201);
    const forcedTask = await forced.json() as { config: Record<string, unknown>; steps: Array<{ command: string }> };
    expect(forcedTask.config.forceCleanup).toBe(true);
    expect(forcedTask.steps[0].command).toContain("--force-cleanup");
    expect((await repo.findTask("EV-ACTIVE"))?.status).toBe("pending");
  });

  it("registers reported Packs and exposes their source and Restore applications", async () => {
    await repo.createTask({
      taskId: "EV-PACK-REGISTRY", taskType: "pack", userId: "owner-1", botId: "bot-1",
      taskName: "Pack registry", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-PACK-REGISTRY", taskId: "EV-PACK-REGISTRY", stepType: "pack", stepNo: 1,
      command: "/clawevolve-pack --mode pack",
    });
    const artifact = {
      kind: "pack", ref: "oss://clawevolve-artifacts/evolution/EV-PACK-REGISTRY/snapshots/artifact.zip",
      size: 42, sha256: "b".repeat(64), contentType: "application/zip",
    };
    const report = await callback("EV-PACK-REGISTRY", "STEP-PACK-REGISTRY", {
      status: "succeeded", output: { pack: { status: "available", artifact } },
    });
    expect(report.response.status).toBe(200);

    const listResponse = await fetch(`${baseUrl}/api/evolve/packs`, { headers: { "X-User-Id": "owner-1" } });
    expect(listResponse.status).toBe(200);
    const list = await listResponse.json() as { items: Array<{ packId: string; applicationCount: number }> };
    expect(list.items).toHaveLength(1);
    expect(list.items[0]).toEqual(expect.objectContaining({ applicationCount: 0 }));

    const restoreResponse = await fetch(`${baseUrl}/api/evolve/pack-restores`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" },
      body: JSON.stringify({
        taskName: "Apply Pack", userId: "owner-1", botId: "bot-1",
        packId: list.items[0].packId,
      }),
    });
    const restoreError = restoreResponse.status === 201 ? null : await restoreResponse.clone().json();
    expect(restoreResponse.status, JSON.stringify(restoreError)).toBe(201);
    const restore = await restoreResponse.json() as { task_id: string };

    const detailResponse = await fetch(`${baseUrl}/api/evolve/packs/${list.items[0].packId}`, {
      headers: { "X-User-Id": "owner-1" },
    });
    expect(detailResponse.status).toBe(200);
    const detail = await detailResponse.json() as {
      pack: { taskId: string }; sourceTask: { task_id: string };
      applications: Array<{ task_id: string; config: { packId: string } }>;
    };
    expect(detail.pack.taskId).toBe("EV-PACK-REGISTRY");
    expect(detail.sourceTask.task_id).toBe("EV-PACK-REGISTRY");
    expect(detail.applications).toEqual([
      expect.objectContaining({ task_id: restore.task_id, config: expect.objectContaining({ packId: list.items[0].packId }) }),
    ]);
    expect(await repo.countPackApplications(await repo.listPacks("owner-1"))).toEqual({ [list.items[0].packId]: 1 });
  });

  it("issues a download URL only for a registered Pack", async () => {
    await repo.createTask({
      taskId: "EV-PACK-DOWNLOAD", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Pack download", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-PACK-DOWNLOAD", taskId: "EV-PACK-DOWNLOAD", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    const artifact = {
      kind: "pack", ref: "oss://clawevolve-artifacts/evolution/EV-PACK-DOWNLOAD/rounds/round-001/artifacts/artifact_v1.zip",
      size: 12, sha256: "a".repeat(64), contentType: "application/zip",
    };
    await repo.updateStepStatus("STEP-PACK-DOWNLOAD", {
      status: "succeeded", output: { pack: { status: "available", artifact } },
    });
    await repo.registerPack({
      pack_id: "PACK-DOWNLOAD", user_id: "owner-1", bot_id: "bot-1",
      source_task_id: "EV-PACK-DOWNLOAD", source_step_id: "STEP-PACK-DOWNLOAD",
      source_kind: "round", source_round: 1,
      artifact_ref: artifact.ref, artifact_size: artifact.size,
      artifact_sha256: artifact.sha256, artifact_content_type: artifact.contentType,
    });
    const response = await fetch(`${baseUrl}/api/evolve/tasks/EV-PACK-DOWNLOAD/steps/STEP-PACK-DOWNLOAD/pack-download-url?sourceKind=round`);
    const downloadError = response.status === 200 ? null : await response.clone().json();
    expect(response.status, JSON.stringify(downloadError)).toBe(200);
    await expect(response.json()).resolves.toEqual(expect.objectContaining({
      url: "https://oss.example.test/signed", filename: "EV-PACK-DOWNLOAD-STEP-PACK-DOWNLOAD-round-1.zip", artifact,
    }));
    expect(createSignedUrl).toHaveBeenLastCalledWith(
      "evolution/EV-PACK-DOWNLOAD/rounds/round-001/artifacts/artifact_v1.zip", "GET", 86_400, {},
      { "response-content-disposition": 'attachment; filename="EV-PACK-DOWNLOAD-STEP-PACK-DOWNLOAD-round-1.zip"' },
    );
  });

  it("allows an Optimize Diff to follow the current globally visible task policy", async () => {
    await repo.createTask({
      taskId: "EV-DIFF", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Diff", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-DIFF", taskId: "EV-DIFF", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    const response = await fetch(`${baseUrl}/api/evolve/tasks/EV-DIFF/steps/STEP-DIFF/diff`);
    expect(response.status).toBe(422);
    await expect(response.json()).resolves.not.toEqual({ error: "Optimize Step 不存在" });
  });

  it("reads an Optimize Diff from the injected artifact store", async () => {
    const content = Buffer.from("diff --git a/a.txt b/a.txt\n+new line\n");
    const sha256 = (await import("node:crypto")).createHash("sha256").update(content).digest("hex");
    await repo.createTask({
      taskId: "EV-DIFF-OBJECT", taskType: "optimize", userId: "owner-1", botId: "bot-1",
      taskName: "Diff object", remark: null, configJson: "{}", createdBy: "owner-1",
    });
    await repo.createStep({
      stepId: "STEP-DIFF-OBJECT", taskId: "EV-DIFF-OBJECT", stepType: "optimize", stepNo: 1,
      roundNo: 1, command: "/clawevolve-workflow --stage optimize",
    });
    await repo.updateStepStatus("STEP-DIFF-OBJECT", { status: "succeeded", output: {
      diff: { artifact: {
        kind: "diff",
        ref: "oss://clawevolve-artifacts/evolution/EV-DIFF-OBJECT/rounds/round-001/diff.patch",
        size: content.byteLength,
        sha256,
        contentType: "text/x-diff; charset=utf-8",
      } },
    } });
    getObject.mockResolvedValue({ content, etag: null, contentType: "text/x-diff; charset=utf-8" });

    const response = await fetch(`${baseUrl}/api/evolve/tasks/EV-DIFF-OBJECT/steps/STEP-DIFF-OBJECT/diff`);

    expect(response.status).toBe(200);
    await expect(response.text()).resolves.toBe(content.toString("utf8"));
    expect(getObject).toHaveBeenCalledWith("evolution/EV-DIFF-OBJECT/rounds/round-001/diff.patch");

    getObject.mockResolvedValue({ content: Buffer.alloc(0), etag: null, contentType: "text/x-diff; charset=utf-8" });
    const emptyResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-DIFF-OBJECT/steps/STEP-DIFF-OBJECT/diff`);
    expect(emptyResponse.status).toBe(409);
    await expect(emptyResponse.json()).resolves.toEqual({ error: "Diff 内容与登记摘要不一致" });

    const corruptedContent = Buffer.from(content);
    corruptedContent[corruptedContent.length - 1] = 33;
    expect(corruptedContent.byteLength).toBe(content.byteLength);
    getObject.mockResolvedValue({ content: corruptedContent, etag: null, contentType: "text/x-diff; charset=utf-8" });
    const corruptedResponse = await fetch(`${baseUrl}/api/evolve/tasks/EV-DIFF-OBJECT/steps/STEP-DIFF-OBJECT/diff`);
    expect(corruptedResponse.status).toBe(409);
    await expect(corruptedResponse.json()).resolves.toEqual({ error: "Diff 内容与登记摘要不一致" });
  });
});

describe("ClawEvolve task log archive side channel", () => {
  it.each(["failed", "succeeded"])("downloads registered AIS Agent sessions from a %s execution without collecting Bot logs", async status => {
    const taskId = "SR-AIS-LOGS";
    await repo.createTask({ taskId, taskType: "session_recovery", userId: "owner-1", botId: "bot-1",
      taskName: "自愈日志", configJson: "{}", createdBy: "owner-1" });
    const objectKey = `evolution/${taskId}/executions/exec-1/openclawSessions.tar.gz`;
    const artifact = { objectKey, size: 128, sha256: "a".repeat(64), contentType: "application/gzip" };
    const stepId = `${taskId}-AIS-1`;
    await repo.createStep({ taskId, stepId, stepType: "agent_execution", stepNo: -1, command: "agent_execution",
      ext: { aisExecution: { stepId, aisBase: { executionId: "exec-1" }, artifacts: {
        openclawSessions: { objectKey, contentType: "application/gzip", requiredOnSuccess: true, allowEmpty: false },
      } } } });
    await repo.updateStepStatus(stepId, { status, output: { artifacts: { openclawSessions: artifact } } });
    const url = `${baseUrl}/api/evolve/tasks/${taskId}/log-archives`;
    const response = await fetch(url, { headers: { "X-User-Id": "owner-1" } });
    expect(response.status).toBe(200);
    const { items } = await response.json() as { items: Array<{ archiveId: string; status: string; metadata: Record<string, unknown> }> };
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ status: "succeeded", metadata: { source: "ais", executionId: "exec-1", stepId } });
    // A later execution must not replace the fixed archive contract of the earlier one.
    const secondStepId = `${taskId}-AIS-2`;
    const secondKey = `evolution/${taskId}/executions/exec-2/openclawSessions.tar.gz`;
    const secondContract = { stepId: secondStepId, aisBase: { executionId: "exec-2" }, artifacts: {
      openclawSessions: { objectKey: secondKey, contentType: "application/gzip", requiredOnSuccess: true, allowEmpty: false },
    } };
    await repo.createStep({ taskId, stepId: secondStepId, stepType: "agent_execution", stepNo: -2, command: "agent_execution", ext: { aisExecution: secondContract } });
    await repo.updateTaskConfig(taskId, { aisExecution: secondContract });
    const pending = await fetch(url, { headers: { "X-User-Id": "owner-1" } });
    expect((await pending.json() as { items: unknown[] }).items).toHaveLength(1);
    await repo.updateStepStatus(secondStepId, { status: "succeeded", output: { artifacts: { openclawSessions: { ...artifact, objectKey: secondKey } } } });
    const history = await fetch(url, { headers: { "X-User-Id": "owner-1" } });
    expect((await history.json() as { items: Array<{ metadata: { executionId: string } }> }).items.map(item => item.metadata.executionId)).toEqual(["exec-2", "exec-1"]);
    const download = await fetch(`${url}/${items[0].archiveId}/download-url`, { headers: { "X-User-Id": "owner-1" } });
    expect(download.status).toBe(200);
    expect(createSignedUrl).toHaveBeenCalledWith(objectKey, "GET", 86400, {},
      expect.objectContaining({ "response-content-disposition": expect.stringContaining("openclaw-sessions.tar.gz") }));
    expect(dispatchTaskLogArchive).not.toHaveBeenCalled();
    expect(await repo.listTaskLogArchives(taskId)).toEqual([]);
    const denied = await fetch(url, { headers: { "X-User-Id": "someone-else" } });
    expect(denied.status).toBe(403);
    createSignedUrl.mockClear();
    const deniedDownload = await fetch(`${url}/${items[0].archiveId}/download-url`, { headers: { "X-User-Id": "someone-else" } });
    expect(deniedDownload.status).toBe(403);
    await repo.createTask({ taskId: "SR-OTHER", taskType: "session_recovery", taskName: "另一个任务", userId: "owner-1", botId: "bot-1",
      configJson: "{}", createdBy: "owner-1" });
    const other = await fetch(`${baseUrl}/api/evolve/tasks/SR-OTHER/log-archives/${items[0].archiveId}/download-url`, { headers: { "X-User-Id": "owner-1" } });
    expect(other.status).toBe(404);
    await repo.updateStepStatus(stepId, { status, output: { artifacts: { openclawSessions: { ...artifact, objectKey: "unrelated/private.tar.gz" } } } });
    const changed = await fetch(`${url}/${items[0].archiveId}/download-url`, { headers: { "X-User-Id": "owner-1" } });
    expect(changed.status).toBe(404);
    expect(createSignedUrl).not.toHaveBeenCalled();
  });

  it("returns an actionable error when task log storage is unavailable", async () => {
    await seedArcaBot("owner-1", "bot-arca");
    await repo.createTask({
      taskId: "EV-LOG-STORAGE", taskType: "full", userId: "owner-1", botId: "bot-arca",
      taskName: "日志存储异常", configJson: JSON.stringify({ botEnv: "pre" }), createdBy: "owner-1",
    });
    vi.spyOn(repo, "findActiveTaskLogArchive").mockRejectedValueOnce(new Error("table missing"));

    const response = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-STORAGE/log-archives`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });

    expect(response.status).toBe(503);
    await expect(response.json()).resolves.toEqual({
      code: "TASK_LOG_STORAGE_UNAVAILABLE",
      error: "日志归档存储不可用，请确认 ClawWeb 数据库已完成日志归档表升级",
    });
    expect(dispatchTaskLogArchive).not.toHaveBeenCalled();
  });

  it("reuses an active request and keeps Task and Step state untouched", async () => {
    await seedArcaBot("owner-1", "bot-arca");
    await repo.createTask({
      taskId: "EV-LOG-001", taskType: "full", userId: "owner-1", botId: "bot-arca",
      taskName: "日志旁路", configJson: JSON.stringify({ botEnv: "pre" }), createdBy: "owner-1",
    });

    const first = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-001/log-archives`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });
    const firstBody = await first.json() as { archive: { archiveId: string; status: string }; reused: boolean };
    const second = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-001/log-archives`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });
    const secondBody = await second.json() as typeof firstBody;

    expect(first.status).toBe(202);
    expect(firstBody.reused).toBe(false);
    expect(secondBody.reused).toBe(true);
    expect(secondBody.archive.archiveId).toBe(firstBody.archive.archiveId);
    expect(dispatchTaskLogArchive).toHaveBeenCalledTimes(1);
    expect((await repo.findTask("EV-LOG-001"))?.status).toBe("pending");
    expect(await repo.listSteps("EV-LOG-001")).toHaveLength(0);
  });

  it("registers a completed artifact and exposes the newest archive from the side-channel API", async () => {
    await seedArcaBot("owner-1", "bot-arca");
    await repo.createTask({
      taskId: "EV-LOG-002", taskType: "full", userId: "owner-1", botId: "bot-arca",
      taskName: "日志归档", configJson: JSON.stringify({ botEnv: "pre" }), createdBy: "owner-1",
    });
    const created = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-002/log-archives`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });
    const { archive } = await created.json() as { archive: { archiveId: string } };
    const ref = `oss://clawevolve-artifacts/evolution/EV-LOG-002/support/log-archives/${archive.archiveId}.tar.gz`;
    const report = await fetch(`${baseUrl}/api/evolve/internal/tasks/EV-LOG-002/log-archives/${archive.archiveId}/report`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "succeeded", artifact: {
        ref, size: 128, sha256: "a".repeat(64), contentType: "application/gzip",
      }, metadata: { entryCount: 3 } }),
    });
    expect(report.status).toBe(200);

    const detail = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-002/log-archives`, { headers: { "X-User-Id": "owner-1" } });
    const body = await detail.json() as { items: Array<{ archiveId: string; status: string }> };
    expect(body.items[0]).toMatchObject({ archiveId: archive.archiveId, status: "succeeded" });
    const download = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-002/log-archives/${archive.archiveId}/download-url`, {
      headers: { "X-User-Id": "owner-1" },
    });
    expect(download.status).toBe(200);
    expect(createSignedUrl).toHaveBeenLastCalledWith(
      `evolution/EV-LOG-002/support/log-archives/${archive.archiveId}.tar.gz`, "GET", 86400, {},
      expect.objectContaining({ "response-content-disposition": expect.stringContaining("EV-LOG-002") }),
    );

    const repeated = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-002/log-archives`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-User-Id": "owner-1" }, body: "{}",
    });
    const repeatedBody = await repeated.json() as { archive: { archiveId: string }; reused: boolean };
    expect(repeatedBody.reused).toBe(false);
    expect(repeatedBody.archive.archiveId).not.toBe(archive.archiveId);

    const history = await fetch(`${baseUrl}/api/evolve/tasks/EV-LOG-002/log-archives`, {
      headers: { "X-User-Id": "owner-1" },
    });
    const historyBody = await history.json() as { items: Array<{ archiveId: string; status: string }> };
    expect(historyBody.items.map((item) => item.archiveId)).toEqual([
      repeatedBody.archive.archiveId,
      archive.archiveId,
    ]);
    expect(historyBody.items[1]?.status).toBe("succeeded");
    expect(dispatchTaskLogArchive).toHaveBeenCalledTimes(2);
  });
});

describe("business output preflight", () => {
  it("does not classify a Loop storage outage as an Agent protocol mistake", async () => {
    await repo.createTask({ taskId: "PREFLIGHT-DB", taskName: "Protocol preflight", taskType: "hardening", userId: "owner",
      botId: "bot", createdBy: "owner", configJson: "{}" });
    await repo.createStep({ taskId: "PREFLIGHT-DB", stepId: "PREFLIGHT-DB-S", stepType: "stage_extension", stepNo: 1, command: "test" });
    vi.spyOn(stageSkillRepo, "findExtensionRun").mockRejectedValueOnce(new Error("database unavailable"));
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/PREFLIGHT-DB/steps/PREFLIGHT-DB-S/validate-output`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ output: {
        hitl: false, result: { summary: "Complete" },
        loop: { action: "request_feedback", prompt: "Continue?", accepts: { text: true, files: [] } },
      } }),
    });
    expect(response.status).toBe(500);
    expect(await db.query("SELECT * FROM ce_stage_interactions WHERE task_id = ?", ["PREFLIGHT-DB"])).toEqual([]);
  });

  it("uses report's form validation without changing Steps or creating interactions", async () => {
    await repo.createTask({ taskId: "PREFLIGHT", taskName: "Protocol preflight", taskType: "hardening", userId: "owner",
      botId: "bot", createdBy: "owner", configJson: "{}" });
    await repo.createStep({ taskId: "PREFLIGHT", stepId: "PREFLIGHT-S", stepType: "hardening", stepNo: 1, command: "test" });
    const before = await repo.findStep("PREFLIGHT-S");
    for (const field of [{ id: "q", type: "text", title: "Q" }, { id: "q", type: "single_choice", title: "Q" }]) {
      const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/PREFLIGHT/steps/PREFLIGHT-S/validate-output`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
          output: { hitl: true, question: { format: "form", title: "Confirm", questions: [field] } },
        }),
      });
      expect(response.status).toBe(422);
      expect(await response.json()).toMatchObject({ code: "STAGE_OUTPUT_CONTRACT_INVALID" });
    }
    const response = await fetch(`${baseUrl}/api/evolve/internal/tasks/PREFLIGHT/steps/PREFLIGHT-S/validate-output`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
        output: { hitl: true, question: { format: "form", title: "Confirm", questions: [{ id: "q", type: "short_text", title: "Q" }] } },
      }),
    });
    expect(response.status).toBe(200);
    expect(await repo.findStep("PREFLIGHT-S")).toEqual(before);
    expect(await db.query("SELECT * FROM ce_stage_interactions WHERE task_id = ?", ["PREFLIGHT"])).toEqual([]);
  });
});

it('uses the registered environment before dispatch and rejects an explicitly different task environment', async () => {
  await seedArcaBot('user-1', 'default', 'prod');
  await skillAssetRepo.createAsset({ assetId: 'ENV-SKILL', versionId: 'ENV-V1', ownerUserId: 'user-1',
    botId: 'default', botEnv: 'prod', externalSkillId: 'env-skill', displayName: 'Example',
    packageRef: 'oss://bucket/example.zip', packageSha256: 'sha' });
  const body = { taskType: 'diagnose', taskName: '环境回归', userId: 'user-1', botId: 'default',
    targetSkillAssetId: 'ENV-SKILL', judgeBackend: 'subagent', model: 'GLM-5.2', diagnoseIntent: '检查实际表现' };
  const send = (input: unknown) => fetch(`${baseUrl}/api/evolve/tasks`, { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-User-Id': 'user-1' }, body: JSON.stringify(input) });
  expect((await send({ ...body, botEnv: 'pre' })).status).toBe(409);
  expect(dispatch).not.toHaveBeenCalled();
  expect(hostLocalSkills.exportLocalSkill).not.toHaveBeenCalled();
  const response = await send(body);
  expect(response.status).toBe(201);
  const task = await repo.findTask((await response.json()).task_id);
  expect(JSON.parse(task!.config_json!)).toMatchObject({ botEnv: 'prod', targetSkill: { botEnv: 'prod' } });
  expect(hostLocalSkills.exportLocalSkill).toHaveBeenCalledWith(expect.objectContaining({ botId: 'default', botEnv: 'prod' }));
});


describe("optional task list filters", () => {
  it.each(["completed", "failed", "canceled"])("shows the %s recovery result while its scheduler permit is settling", async status => {
    await repo.createTask({ taskId: "settling-recovery", taskType: "session_recovery", userId: "owner-1", botId: "bot-1",
      taskName: "recovery", configJson: JSON.stringify({ status }), createdBy: "owner-1" });
    await db.exec("UPDATE ce_tasks SET status = 'settling' WHERE task_id = ?", ["settling-recovery"]);
    const detail = await fetch(`${baseUrl}/api/evolve/tasks/settling-recovery`, { headers: { "X-User-Id": "owner-1" } });
    expect(detail.status).toBe(200);
    expect(await detail.json()).toMatchObject({ status, config: { status } });
    const filter = status === "completed" ? "success" : "failed";
    const response = await fetch(`${baseUrl}/api/evolve/tasks?status=${filter}`, { headers: { "X-User-Id": "owner-1" } });
    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({ total: 1, tasks: [{ status, config: { status } }] });
    expect((await list("status=running")).body.total).toBe(0);
    expect((await repo.findTask("settling-recovery"))!.status).toBe("settling");
  });

  const filters = "taskTypes=diagnose,bench,bench_optimize,optimize,full&targetType=bot";
  async function seed(id: string, type = "diagnose", config = "{}", creator = "owner-1") {
    await repo.createTask({ taskId: id, taskType: type, userId: "bot-owner", botId: "bot-1",
      taskName: id, configJson: config, createdBy: creator });
  }
  async function list(query = "") {
    const response = await fetch(`${baseUrl}/api/evolve/tasks?${query}`, { headers: { "X-User-Id": "owner-1" } });
    return { status: response.status, body: await response.json() as {
      tasks: Array<{ task_id: string }>; total: number; totalPages: number;
    } };
  }
  it("filters before pagination and count, while preserving legacy calls and creator scope", async () => {
    for (const type of ["diagnose", "bench", "bench_optimize", "optimize", "full", "session_analysis", "pack"]) {
      await seed(`EV-${type}`, type);
    }
    await seed("EV-skill", "full", JSON.stringify({ targetSkillAssetId: "asset-1" }));
    await seed("EV-other-creator", "diagnose", "{}", "someone-else");
    expect((await list()).body.total).toBe(8);
    const pages = await Promise.all([1, 2, 3].map((page) => list(`${filters}&pageSize=2&page=${page}`)));
    expect(pages.map((page) => page.body.total)).toEqual([5, 5, 5]);
    expect(pages.map((page) => page.body.totalPages)).toEqual([3, 3, 3]);
    expect(pages.flatMap((page) => page.body.tasks.map((task) => task.task_id)).sort()).toEqual(
      ["diagnose", "bench", "bench_optimize", "optimize", "full"].map((type) => `EV-${type}`).sort(),
    );
    expect((await list(`${filters}&category=diagnosis`)).body.total).toBe(2);
    expect((await list(`${filters}&category=repair`)).body).toMatchObject({ tasks: [], total: 0, totalPages: 1 });
    expect((await list(`${filters}&query=EV-full`)).body.total).toBe(1);
    expect((await list(`${filters}&status=success`)).body.total).toBe(0);
    expect((await list(`${filters}&scope=all`)).status).toBe(403);
  });
  it("does not produce an empty filtered first page when the newest raw page consists of Skill tasks", async () => {
    await seed("EV-bot");
    for (let i = 0; i < 21; i++) await seed(`EV-skill-${i}`, "diagnose", '{"targetSkillAssetId":"asset"}');
    await db.exec("UPDATE ce_tasks SET gmt_create = 9999999999 WHERE task_id LIKE 'EV-skill-%'");
    const result = await list(`${filters}&pageSize=20`);
    expect(result.body).toMatchObject({ tasks: [{ task_id: "EV-bot" }], total: 1, totalPages: 1 });
  });
  it("keeps legacy Bot configs with missing, null, empty or malformed JSON fields", async () => {
    for (const [index, config] of ["{}", '{"targetSkillAssetId":null}', '{"targetSkillAssetId":""}', "", "invalid", "null"].entries()) {
      await seed(`EV-legacy-${index}`, "diagnose", config);
    }
    expect((await list(filters)).body.total).toBe(6);
  });
  it("deduplicates task types and supports target-only filtering", async () => {
    await seed("EV-bot");
    await seed("EV-skill", "diagnose", '{"targetSkillAssetId":"asset"}');
    expect((await list("taskTypes=diagnose,diagnose")).body.total).toBe(2);
    expect((await list("targetType=bot")).body.total).toBe(1);
  });
  it.each(["taskTypes=", "taskTypes=unknown", "taskTypes=diagnose,", "taskTypes=pack", "taskTypes=diagnose&taskTypes=bench", "targetType=", "targetType=skill", "targetType=bot&targetType=bot"])(
    "rejects invalid explicit filters: %s", async (query) => {
      expect((await list(query)).status).toBe(400);
    },
  );
});
