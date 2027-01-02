import { callbackConfigured, watchDelegation, type Delegation } from "../services/evolve/rsi-sync.js";
import { withStepReportDelivery } from "./step-report-delivery.js";
import { createReferenceMaterialsRouter } from "./reference-materials.js";
import { ReferenceMaterials, signedMaterials, referenceMaterialsCommand } from "../services/evolve/reference-materials.js";
import { createEvolveTaskAccess, isSkillTask } from "./evolve-task-access.js";
import { teamclawScope, teamclawTaskConfig, matchesSpaceBot } from "../services/evolve/teamclaw-scope.js";
import type { AisStatusHandler } from "../services/ais/status-handler.js";
import { aisSessionLogArchives } from "../services/ais/session-log-archives.js";
import { SkillPackageStorage } from "../services/object-storage/skill-package-storage.js";
import { applySkillVersion } from "../services/evolve/skill-application.js";
import type { EvolveHostCapabilities } from "../services/evolve/host-capabilities.js";
import { coreStageBinding, coreStageRequiresAgentMessage, preparedStageSkillTarget } from "../services/evolve/stage-handler.js";
import { validateHardeningChangedFiles } from "../services/evolve/hardening-result.js";
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { normalizeSessionIds, withFrozenSessionIds } from "../services/evolve/session-scope.js";
import { planBusinessContract, planBusinessResume } from "../services/evolve/plan-business.js";
import { Router, type Request, type Response } from "express";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { getClawWebPublicBaseUrl } from "../env.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import type { EvolveBotRuntime, EvolvePackRow, EvolveStepRow, EvolveRepository, EvolveSuggestionRow, EvolveTaskRow } from "../repositories/evolve-repository.js";
import type { BenchDomainRepository } from "../repositories/bench-domain-repository.js";
import type { BenchTemplateRepository } from "../repositories/bench-template-repository.js";
import type { BenchRunRepository } from "../repositories/bench-run-repository.js";
import type { StageSkillRepository } from "../repositories/stage-skill-repository.js";
import type { SkillAssetRepository } from "../repositories/skill-asset-repository.js";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { WorkflowEvolutionRepository } from "../repositories/workflow-evolution-repository.js";
import { IssueAggregationRepository } from '../repositories/issue-aggregation-repository.js';
import { ISSUE_AGGREGATION_INPUT_V2 } from '../services/evolution/issue-aggregation.js';
import { repairCandidates, selectRepairCandidates, type RepairSelection } from '../services/evolution/group-repair.js';
import {
  digestCanonicalJson,
  validateWorkflowEvolutionAnalysisResult,
  validateWorkflowPatchProposal,
  WORKFLOW_EVOLUTION_ANALYSIS_VERSION,
} from "../services/evolution/contracts.js";
import { presentEvidence } from "../services/evolution/evidence-presentation.js";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import { resolveRunViewRestriction, knowledgeRunViewScopeCanRead, readableRunFlowIds } from "../services/run-view-scope-guard.js";
import type { InsightImprovementPort, InsightTaskSourcePort } from "../internal/module-api.js";
import type { BotSkillGateway } from "../contracts/bot-skill-gateway.js";
import {
  cancelEvolveExecution,
  dispatchEvolveCommand,
  dispatchEvolveTaskLogArchive,
  parseDirectRunnerCallback,
  resolveEvolveTransport,
} from "../services/evolve-dispatcher.js";
import {
  diagnoseSessionFilterSystemArgs,
  normalizeDiagnoseSessionFilter,
  parseNodeCommandYamls,
  normalizeDiagnoseIntent,
  diagnoseIntentWithDates,
  normalizeEvolutionGoal,
  quoteCommandArgument,
  readDiagnoseJudgeBackend,
  readNodeCommandOption,
  renderCommand,
  resolveDiagnoseJudgeBackend,
  resolveOpenClawExecutionMode,
  withoutDiagnoseApiKey,
  type NodeCommandYamls,
} from "../services/evolve/command.js";
import {
  EVOLVE_NODE_REGISTRY, EVOLVE_TASK_REGISTRY, defaultNodeCommand,
  taskNodeKeys,
} from "../services/evolve/task-registry.js";
import type { EvolveModelConfig } from "../model-config.js";
import { parseEvolveArtifactRef, validatePackArtifact } from "../services/evolve/artifact-ref.js";
import {
  EVOLVE_ARTIFACT_URL_TTL_SECONDS,
  objectKeyFromFrozenPack,
  restoreManifestLocation,
  uploadArtifactLocation,
  taskLogArchiveLocation,
} from "../services/evolve/artifact-url.js";
import { getArtifactBucket, UnavailableObjectStore, type ObjectStore } from "../services/object-storage/oss-object-store.js";
import {
  parseAisArtifactContract, aisContractForStep,
  validateAisArtifactRequest,
  validateAisOutput,
} from "../services/ais/ais-artifact-contract.js";
import {
  findOfficialStage,
  isStageExtensionMode,
  stageRuntimeInputSchema,
  validateJsonSchema,
  type StageExtensionMode,
  type StageKey,
} from "../services/evolve/stage-catalog.js";
import {
  completeStageExtension,
  nextStageExecution,
  resolveStageImplementationEntrypoint,
  type FrozenStageExtensions,
  type FrozenTaskStageExtensions,
  type StageExecutionPhase,
} from "../services/evolve/stage-execution.js";
import {
  freezeEvolutionFlow,
  resolveFrozenEvolutionFlow,
  resolveEvolutionFlow,
  skillHardeningFlow,
  type EvolutionFlowKey,
  type FrozenEvolutionFlow,
  type FrozenStageSelection,
} from "../services/evolve/evolution-flow.js";
import {
  parseStageSkillResult,
  validateStageInteractionAnswer,
  validateStageLoopFeedbackAnswer,
  type StageLoopFeedbackAnswer,
  type StageLoopFeedbackQuestion,
  type StageLoopRequest,
} from "../services/evolve/stage-skill-result.js";
import {
  candidateWorkspacePath,
  expectedCandidateSkillPath,
  freezeSkillTarget,
  recordPreparedSkillCandidate,
  requirePreparedSkillCandidate,
  type FrozenSkillTarget,
} from "../services/evolve/skill-candidate.js";
import { skillPackageDiff, skillPackagesEquivalent } from "../services/evolve/skill-package-view.js";
import {
  freezeStageTestFixture, stageTestFixtureInput, stageTestFixturePreviewInput,
  selectStageTestFixtureVersion, usesStageTestFixture,
  type FrozenStageTestFixture,
} from "../services/evolve/stage-test-fixture.js";

type InsightBoundaryError = Error & {
  code: string;
  category?: "validation" | "auth" | "forbidden" | "not_found" | "conflict" | "source";
  stage?: string;
  retryable?: boolean;
};

function isInsightBoundaryError(error: unknown): error is InsightBoundaryError {
  return error instanceof Error && typeof (error as { code?: unknown }).code === "string";
}

function textOrNull(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  const s = String(value).trim();
  return s.length > 0 ? s : null;
}
import { createEvolveKnowledgeRouter } from "./evolve-knowledge.js";
import {
  dispatchPendingBusinessStep,
  startInitialEvolveStep,
} from "../services/evolve/task-start.js";
import {
  createRunAnalysisStarter,
  RunAnalysisStartError,
  type RunAnalysisStarter,
} from "../services/evolve/run-analysis-starter.js";

type Dispatch = typeof dispatchEvolveCommand;
import type { AccessibleSpace, SpaceDirectory } from "../contracts/space-directory.js";
import { canReadSpaceRecord } from "../services/evolve/space-access.js";
import { resolveTaskHostPresentation } from "../services/evolve/evolve-extensions.js";
import { type EvolveExtension } from "../contracts/evolve-extension.js";
type DispatchTaskLogArchive = typeof dispatchEvolveTaskLogArchive;
type CancelExecution = typeof cancelEvolveExecution;
export type EvolveRouterDeps = {
  capabilities?: EvolveHostCapabilities;
  /** Trusted persisted aisBase.statusHandler selects a Host-registered lifecycle handler. */
  aisStatusHandlers?: Readonly<Record<string, AisStatusHandler>>;
  /** Never read from HTTP input; absent means unchanged internal behavior. */
  version?: "openversion" | "internalversion";
  db?: IDatabase;
  dispatch?: Dispatch;
  dispatchTaskLogArchive?: DispatchTaskLogArchive;
  cancelExecution?: CancelExecution;
  improvementRepo?: InsightImprovementPort | null;
  taskSourceService?: InsightTaskSourcePort | null;
  resolveRepairActor?: (req: Request) => Promise<{ userId: string; isAdmin: boolean } | null>;
  benchDomainRepo?: BenchDomainRepository | null;
  benchTemplateRepo?: BenchTemplateRepository | null;
  benchRunRepo?: BenchRunRepository | null;
  artifactStore?: ObjectStore;
  skillPackages?: SkillPackageStorage;
  /** Backward-compatible signing-only dependency used by an embedding host. */
  artifactUrlStore?: Pick<ObjectStore, "createSignedUrl">;
  /** Signing-only dependency for artifacts uploaded from AIS containers. */
  aisArtifactUrlStore?: Pick<ObjectStore, "createSignedUrl">;
  botWorkflowPermissionRepo?: BotWorkflowPermissionRepository | null;
  runAnalysisStarter?: RunAnalysisStarter | null;
  hostLocalSkills?: BotSkillGateway | null;
  hostSpaces?: SpaceDirectory;
  localTaskVisibilityOnly?: boolean;
  hostExtensions?: readonly EvolveExtension[];
  stageSkillRepo?: StageSkillRepository | null;
  skillAssetRepo?: SkillAssetRepository | null;
  modelConfig?: EvolveModelConfig;
};
type BenchDomains = { trainBenchDomainId: string; testBenchDomainId: string };

const TERMINAL_STATUSES = new Set(["succeeded", "failed", "canceled"]);
const TERMINAL_TASK_STATUSES = new Set(["completed", "failed", "canceled"]);
const ALLOWED_STATUSES = new Set(["running", "waiting_context", ...TERMINAL_STATUSES]);

type ExtendedTaskConfig = Record<string, unknown> & {
  flow?: FrozenEvolutionFlow;
  stageExtensions?: FrozenTaskStageExtensions;
  stageTest?: {
    implementationId: string;
    stage: StageKey;
    mode: StageExtensionMode;
    flow?: EvolutionFlowKey;
    fixture?: FrozenStageTestFixture;
    inputFixture?: "optimize-v1";
  };
  /** Historical POC tasks persisted this separately; new tasks freeze it in flow.stages. */
  stageSelection?: FrozenStageSelection;
  targetSkill?: FrozenSkillTarget;
};

function stageEnabled(task: { config_json: string }, stage: StageKey): boolean {
  const config = parseJson(task.config_json) as ExtendedTaskConfig | null;
  return taskStageSelection(config)[stage] !== false;
}

function taskStageSelection(config: ExtendedTaskConfig | null | undefined): FrozenStageSelection {
  return config?.flow?.stages ?? config?.stageSelection ?? {
    diagnose: true,
    hardening: false,
    plan: true,
    optimize: true,
  };
}


function taskExtensions(task: { config_json: string }, stage: StageKey): FrozenStageExtensions {
  const config = parseJson(task.config_json) as ExtendedTaskConfig | null;
  return config?.stageExtensions?.[stage] ?? {};
}

function hasEnabledStageExtensions(value: FrozenTaskStageExtensions | undefined): boolean {
  return Object.values(value ?? {}).some((stage) => Object.values(stage ?? {})
    .some((binding) => binding?.enabled === true));
}

function objectKeyFromEvolveRef(ref: string): string {
  const prefix = `oss://${getArtifactBucket()}/`;
  if (!ref.startsWith(prefix)) throw new Error("Artifact 引用不属于当前 Evolve Bucket");
  const key = ref.slice(prefix.length);
  if (!key || key.startsWith("/") || key.split("/").some((part) => !part || part === "." || part === "..")) {
    throw new Error("Artifact 引用路径不合法");
  }
  return key;
}

type StageLoopLineage = {
  root_step_id: string;
  round: number;
  previous_step_id: string | null;
};

type StageRetryLineage = {
  previous_step_id: string;
  human_input_step_ids: string[];
};

function stageLoopLineage(step: Pick<EvolveStepRow, "step_id" | "ext_json">): StageLoopLineage | null {
  const ext = parseJson(step.ext_json);
  const loop = isRecord(ext) && isRecord(ext.loop) ? ext.loop : null;
  if (!loop) return null;
  const rootStepId = String(loop.root_step_id ?? "").trim();
  const round = Number(loop.round);
  const previousStepId = loop.previous_step_id == null ? null : String(loop.previous_step_id).trim();
  if (!rootStepId || !Number.isSafeInteger(round) || round < 1 || (round > 1 && !previousStepId)) {
    throw new Error("Stage Loop 关联信息无效");
  }
  return { root_step_id: rootStepId, round, previous_step_id: previousStepId };
}

function stageRetryLineage(step: Pick<EvolveStepRow, "step_id" | "ext_json">): StageRetryLineage | null {
  const ext = parseJson(step.ext_json);
  const retry = isRecord(ext) && isRecord(ext.retry) ? ext.retry : null;
  if (!retry) return null;
  const previousStepId = String(retry.previous_step_id ?? "").trim();
  const humanInputStepIds = Array.isArray(retry.human_input_step_ids)
    ? [...new Set(retry.human_input_step_ids.map((value) => String(value).trim()).filter(Boolean))]
    : [];
  if (!previousStepId || humanInputStepIds.includes(step.step_id)) {
    throw new Error("Stage 重试关联信息无效");
  }
  return { previous_step_id: previousStepId, human_input_step_ids: humanInputStepIds };
}

function loopQuestion(request: StageLoopRequest): StageLoopFeedbackQuestion {
  return { kind: "loop_feedback", ...request };
}

function loopFeedbackObjectPrefix(taskId: string, interactionId: string): string {
  return `evolution/${taskId}/stage-feedback/${interactionId}/`;
}

function summaryForLoopResult(summary: string | null): string {
  return !summary || summary === "等待用户反馈" ? "本轮处理已完成" : summary;
}

function safeFeedbackFilename(value: unknown): string {
  const name = String(value ?? "").trim();
  if (!name || name.length > 255 || name.includes("/") || name.includes("\\") || name === "." || name === "..") {
    throw new Error("文件名不合法");
  }
  return name;
}

async function signedLoopStageInput(
  input: Record<string, unknown>,
  signer: Pick<ObjectStore, "createSignedUrl">,
): Promise<Record<string, unknown>> {
  if (input.reference_materials) {
    const taskId = String((input.task as { task_id?: string } | undefined)?.task_id ?? "");
    input = { ...input, reference_materials: await signedMaterials(input.reference_materials, taskId, signer) };
  }
  const loop = isRecord(input.loop) ? input.loop : null;
  const feedback = loop && isRecord(loop.user_feedback) ? loop.user_feedback : null;
  const files = feedback && Array.isArray(feedback.files) ? feedback.files : null;
  if (!files?.length) return input;
  const signedFiles = await Promise.all(files.map(async (value) => {
    if (!isRecord(value)) throw new Error("Stage Loop 文件信息无效");
    const ref = String(value.ref ?? "");
    return {
      ...value,
      download: {
        method: "GET",
        url: await signer.createSignedUrl(
          objectKeyFromEvolveRef(ref),
          "GET",
          EVOLVE_ARTIFACT_URL_TTL_SECONDS,
        ),
      },
    };
  }));
  return {
    ...input,
    loop: { ...loop, user_feedback: { ...feedback, files: signedFiles } },
  };
}

async function resolveFrozenStageExtensions(
  value: unknown,
  ownerUserId: string,
  repo: StageSkillRepository | null,
  requirePassedIntegrationTest = false,
  spaces: readonly AccessibleSpace[] = [],
): Promise<FrozenTaskStageExtensions> {
  if (value == null) return {};
  if (!isRecord(value)) throw new Error("stageExtensions 必须是 JSON 对象");
  if (!repo) throw new Error("Stage Skill 服务不可用");
  const frozen: FrozenTaskStageExtensions = {};
  for (const [stageValue, modesValue] of Object.entries(value)) {
    const stage = findOfficialStage(stageValue);
    if (!stage || !isRecord(modesValue)) throw new Error(`未知 Stage: ${stageValue}`);
    const modes: FrozenStageExtensions = {};
    for (const [modeValue, bindingValue] of Object.entries(modesValue)) {
      if (!isStageExtensionMode(modeValue) || !stage.extensionModes.includes(modeValue)
        || !isRecord(bindingValue)) {
        throw new Error(`${stage.name} 的接入方式不合法: ${modeValue}`);
      }
      const enabled = bindingValue.enabled === true;
      const implementationId = String(bindingValue.implementationId ?? "").trim();
      if (!enabled) {
        modes[modeValue] = { enabled: false, implementationId };
        continue;
      }
      const implementation = implementationId
        ? await repo.findImplementation(implementationId)
        : null;
      if (implementation && !canReadSpaceRecord(implementation, ownerUserId, spaces)) {
        throw Object.assign(new Error("无权使用所选 Stage Skill"), { status: 403 });
      }
      if (!implementation || !canReadSpaceRecord(implementation, ownerUserId, spaces)
        || implementation.status !== "registered"
        || (requirePassedIntegrationTest && implementation.integration_test_status !== "test_passed")
        || implementation.stage_key !== stage.stage
        || implementation.extension_mode !== modeValue) {
        throw new Error(requirePassedIntegrationTest
          ? `${stage.name} ${modeValue} 需要选择已完成集成测试的 Skill 实现`
          : `${stage.name} ${modeValue} 没有可用的已注册 Skill 实现`);
      }
      modes[modeValue] = {
        enabled: true,
        implementationId: implementation.implementation_id,
        displayName: implementation.display_name,
        stageSkillId: implementation.stage_skill_id,
        ownerUserId: implementation.owner_user_id,
        spaceId: implementation.space_id ?? null,
      };
    }
    const enabledModes = Object.entries(modes)
      .filter(([, binding]) => binding?.enabled === true)
      .map(([mode]) => mode);
    if (enabledModes.includes("replace") && enabledModes.length > 1) {
      throw new Error(`${stage.name}的整体替换不能与前置处理或后置处理同时启用`);
    }
    frozen[stage.stage] = modes;
  }
  return frozen;
}

async function rejectUnsupportedBotEngine(
  repo: EvolveRepository,
  res: Response,
  userId: string,
  botId: string,
  botEnv?: string,
): Promise<boolean> {
  const runtime = await repo.resolveEvolveBotRuntime(userId, botId, botEnv);
  if (runtime?.activeEngine && runtime.activeEngine.toLowerCase() !== "openclaw") {
    res.status(422).json({
      code: "EVOLVE_ENGINE_UNSUPPORTED",
      error: `当前进化流程仅支持 OpenClaw 引擎，所选 Bot 为 ${runtime.activeEngine}`,
      activeEngine: runtime.activeEngine,
    });
    return true;
  }
  return false;
}
function taskBotEnv(task: { config_json: string }): string {
  const config = parseJson(task.config_json);
  return isRecord(config) ? String(config.botEnv ?? "") : "";
}

function timestampMinute(now = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(now);
  const value = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value ?? "";
  return `${value("year")}${value("month")}${value("day")}${value("hour")}${value("minute")}`;
}
function id(prefix: string): string {
  return `${prefix}-${timestampMinute()}-${randomUUID().slice(0, 8).toUpperCase()}`;
}
function evolveTaskId(): string {
  return `EV-${timestampMinute()}-${randomUUID().slice(0, 8).toUpperCase()}`;
}
async function registerStepPacks(
  repo: EvolveRepository,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  output: unknown,
): Promise<void> {
  if (!isRecord(output)) return;
  const candidates = [
    { value: output.pack, kind: task.task_type === "pack" ? "snapshot" as const : "round" as const,
      round: task.task_type === "pack" ? 0 : Number(step.round_no ?? 0) },
    { value: output.baselineArtifact, kind: "baseline" as const, round: 0 },
  ];
  for (const candidate of candidates) {
    if (!isRecord(candidate.value) || candidate.value.status !== "available" || !isRecord(candidate.value.artifact)) continue;
    try {
      // baselineArtifact is the immutable task-initial Pack only when it is
      // reported by an Optimize Round 1 Step. Later rounds carry their current
      // Baseline as provenance and must never backfill a missing Initial Pack.
      if (candidate.kind === "baseline"
        && (step.step_type !== "optimize" || Number(step.round_no ?? 0) !== 1)) {
        continue;
      }
      const artifact = validatePackArtifact(candidate.value.artifact);
      if (candidate.kind === "baseline") {
        const existing = (await repo.listPacks(task.user_id, task.bot_id)).find((pack) =>
          pack.source_task_id === task.task_id && pack.source_kind === "baseline");
        // Later rounds report their current accepted Baseline as provenance.
        // Once the immutable task-initial Pack exists, it must not be compared
        // with or overwrite that initial version.
        if (existing) {
          continue;
        }
      }
      await repo.registerPack({
        pack_id: id("PACK"), user_id: task.user_id, bot_id: task.bot_id,
        source_task_id: task.task_id, source_step_id: step.step_id,
        source_kind: candidate.kind, source_round: candidate.round,
        artifact_ref: String(artifact.ref), artifact_size: Number(artifact.size),
        artifact_sha256: String(artifact.sha256), artifact_content_type: String(artifact.contentType),
      });
    } catch (error) {
      // Pack registry is a control-plane index. A single candidate registry
      // failure must not prevent another valid artifact from being recorded or
      // reverse an already completed Bot-side Optimize result.
      console.warn("[clawweb][evolve] Pack registration warning", {
        taskId: task.task_id, stepId: step.step_id, kind: candidate.kind,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }
}
function parseJson(value: string | null): unknown {
  if (!value) return null;
  try { return JSON.parse(value); } catch { return null; }
}
function validateSpec(spec: unknown): string | null {
  if (!spec || typeof spec !== "object" || Array.isArray(spec)) {
    return "spec 必须是包含 version、content_type 和 content 的 JSON 对象";
  }
  const value = spec as Record<string, unknown>;
  if (typeof value.version !== "string" || !value.version.trim()) {
    return "spec.version 必须是非空字符串，例如 v0";
  }
  if (value.content_type !== "text") {
    return "spec.content_type 当前只支持 text";
  }
  if (typeof value.content !== "string" || !value.content.trim()) {
    return "content_type=text 时 spec.content 必须是非空字符串";
  }
  return null;
}
function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}
function containsKey(value: unknown, keys: Set<string>): boolean {
  if (Array.isArray(value)) return value.some((item) => containsKey(item, keys));
  if (!isRecord(value)) return false;
  return Object.entries(value).some(([key, child]) => keys.has(key) || containsKey(child, keys));
}
function nonEmptyString(value: unknown): boolean {
  return typeof value === "string" && Boolean(value.trim());
}
function dbText(value: unknown): string {
  if (value == null) return "";
  if (Buffer.isBuffer(value)) return value.toString("utf8");
  if (typeof value === "object") {
    const serialized = value as { type?: unknown; data?: unknown };
    if (serialized.type === "Buffer" && Array.isArray(serialized.data)) {
      return Buffer.from(serialized.data as number[]).toString("utf8");
    }
  }
  return String(value);
}
function safeBenchCommandValue(name: string, value: unknown): string {
  const text = String(value ?? "").trim();
  if (!/^[A-Za-z0-9._/@:+-]{1,255}$/.test(text)) {
    throw new Error(`${name} 包含不支持的命令参数字符`);
  }
  return text;
}
function validateDiagnoseCases(cases: unknown): string | null {
  if (!isRecord(cases)) return "Diagnose Output cases 必须是 JSON 对象";
  if (cases.benchTemplate != null) return "Diagnose 阶段尚未产生 Bench，不允许上报 cases.benchTemplate";
  if (!Array.isArray(cases.items)) return "Diagnose Output cases.items 必须是数组";
  for (const item of cases.items) {
    if (!isRecord(item) || !nonEmptyString(item.caseId)) {
      return "Diagnose Output cases.items[].caseId 必须是非空诊断 Case ID";
    }
    if (item.type !== "good" && item.type !== "bad") {
      return "Diagnose Output cases.items[].type 只能是 good 或 bad";
    }
    if (item.benchRef != null) {
      return "Diagnose 阶段尚未产生 Bench，不允许上报 cases.items[].benchRef";
    }
  }
  if (containsKey(cases, new Set(["benchRunId", "resultId"]))) {
    return "Diagnose 阶段尚未产生 Bench，不允许上报 benchRunId 或 resultId";
  }
  return null;
}
function validatePlanBenchCases(benchCases: unknown): string | null {
  if (!isRecord(benchCases) || !Array.isArray(benchCases.items)) {
    return "Plan Output benchCases.items 必须是数组";
  }
  for (const item of benchCases.items) {
    if (!isRecord(item) || !nonEmptyString(item.sourceCaseId) || !nonEmptyString(item.taskId)) {
      return "Plan Output benchCases.items[] 必须包含 sourceCaseId 和 taskId";
    }
    if (item.split !== "train" && item.split !== "test") {
      return "Plan Output benchCases.items[].split 只能是 train 或 test";
    }
    const template = item.template;
    if (!isRecord(template) || !nonEmptyString(template.ownerUserId)
      || !nonEmptyString(template.domainId) || !nonEmptyString(template.templateName)) {
      return "Plan Output benchCases.items[].template 必须包含 ownerUserId、domainId 和 templateName";
    }
  }
  if (containsKey(benchCases, new Set(["benchRunId", "resultId"]))) {
    return "Plan 只处理 Bench 模板，不允许上报 benchRunId 或 resultId";
  }
  return null;
}
function validateBaselineRole(role: "train" | "test", value: unknown): string | null {
  if (!isRecord(value) || value.role !== role || !nonEmptyString(value.producerStepId)
    || !nonEmptyString(value.ownerUserId) || !nonEmptyString(value.domainId)
    || !nonEmptyString(value.benchRunId) || !isRecord(value.metrics)) {
    return `${role} Baseline 必须包含 role、producerStepId、ownerUserId、domainId、benchRunId 和 metrics`;
  }
  if (value.source !== "generated" && value.source !== "reused") {
    return `${role} Baseline source 只能是 generated 或 reused`;
  }
  return null;
}
function validateBaseline(value: unknown): string | null {
  if (!isRecord(value)) return "Baseline 必须是 JSON 对象";
  return validateBaselineRole("train", value.train) || validateBaselineRole("test", value.test);
}
function validateStepOutput(stepType: string, output: unknown): string | null {
  if (!output || typeof output !== "object" || Array.isArray(output)) return "succeeded 必须携带 JSON 对象 output";
  const value = output as Record<string, unknown>;
  if (stepType === "skill_init") {
    if (value.schemaVersion !== "clawevolve.skill-init.v1"
      || !new Set(["installed", "unchanged"]).has(String(value.result))
      || !/^[A-Za-z0-9._-]{1,128}$/.test(String(value.releaseVersion ?? ""))
      || value.user !== "admin"
      || value.transport !== "arca_message_exec") {
      return "Skill 初始化 Output 必须符合 clawevolve.skill-init.v1 契约";
    }
  }
  if (stepType === "diagnose") {
    if (!value.diagnosis || !value.cases) return "Diagnose Output 必须包含 diagnosis 和 cases";
    const casesError = validateDiagnoseCases(value.cases);
    if (casesError) return casesError;
  }
  if (stepType === "hardening") {
    if (!nonEmptyString(value.summary) || typeof value.changed !== "boolean") {
      return "Skill 加固 Output 必须包含 summary 和 changed";
    }
    if (value.changed_files != null
      && (!Array.isArray(value.changed_files) || value.changed_files.some((item) => !nonEmptyString(item)))) {
      return "Skill 加固 Output changed_files 必须是非空字符串数组";
    }
  }
  if (stepType === "plan") {
    const domains = value.benchDomains as Record<string, unknown> | undefined;
    if (!value.goal || !value.spec || !value.benchCases
      || !domains?.trainBenchDomainId || !domains?.testBenchDomainId) {
      return "Plan Output 必须包含 goal、spec、benchCases 和完整 benchDomains";
    }
    const specError = validateSpec(value.spec);
    if (specError) return `Plan Output ${specError}`;
    const benchCasesError = validatePlanBenchCases(value.benchCases);
    if (benchCasesError) return benchCasesError;
  }
  if (stepType === "optimize") {
    if (!value.diff || !Array.isArray(value.metrics) || !value.roundDecision || !value.baseline) {
      return "Optimize Output 必须包含 diff、metrics、baseline 和 roundDecision";
    }
    const baselineError = validateBaseline(value.baseline);
    if (baselineError) return `Optimize Output ${baselineError}`;
    for (const metric of value.metrics) {
      if (!isRecord(metric) || !nonEmptyString(metric.benchRunId)
        || !nonEmptyString(metric.ownerUserId) || !nonEmptyString(metric.domainId)) {
        return "Optimize Output metrics[] 必须包含 benchRunId、ownerUserId 和 domainId";
      }
    }
    if (value.spec != null) {
      const specError = validateSpec(value.spec);
      if (specError) return `Optimize Output ${specError}`;
    }
  }
  if (stepType === "bench") {
    if (!nonEmptyString(value.benchRunId) || !nonEmptyString(value.domainId)
      || !isRecord(value.metrics) || !nonEmptyString(value.detailUrl)) {
      return "Bench Output 必须包含 benchRunId、domainId、metrics 和 detailUrl";
    }
  }
  if (stepType === "bench_plan") {
    const baseline = value.baseline as Record<string, unknown> | undefined;
    const objective = value.objective as Record<string, unknown> | undefined;
    const spec = value.spec as Record<string, unknown> | undefined;
    const baselineError = validateBaseline(baseline);
    if (baselineError || !nonEmptyString(objective?.text) || !nonEmptyString(objective?.path)
      || spec?.version !== "v0" || !nonEmptyString(spec?.path)) {
      return "Bench Plan Output 必须包含目标、Spec v0 和完整 Train/Test Baseline";
    }
    const specError = validateSpec(spec);
    if (specError) return `Bench Plan Output ${specError}`;
  }
  if (stepType === "pack" && !isRecord(value.pack)) return "Pack Output 必须包含 pack";
  if (stepType === "restore" && !isRecord(value.restore)) return "Restore Output 必须包含 restore";
  return null;
}

type OptimizeReportWarning = {
  code: string;
  message: string;
  details?: Record<string, unknown>;
};

function addOptimizeWarning(
  warnings: OptimizeReportWarning[],
  code: string,
  message: string,
  details?: Record<string, unknown>,
): void {
  warnings.push({ code, message, ...(details ? { details } : {}) });
}

async function collectOptimizeReportWarnings(
  repo: EvolveRepository,
  benchRunRepo: BenchRunRepository | null,
  step: EvolveStepRow,
  output: unknown,
): Promise<OptimizeReportWarning[]> {
  const warnings: OptimizeReportWarning[] = [];
  const outputError = validateStepOutput("optimize", output);
  if (outputError) addOptimizeWarning(warnings, "OPTIMIZE_OUTPUT_CONTRACT_WARNING", outputError);
  if (!isRecord(output)) return warnings;

  if (typeof (output.roundDecision as { stop?: unknown } | undefined)?.stop !== "boolean") {
    addOptimizeWarning(
      warnings,
      "OPTIMIZE_ROUND_DECISION_MISSING",
      "Optimize Output 未提供明确的 roundDecision.stop，本次不会自动创建下一轮",
    );
  }

  const taskSteps = await repo.listSteps(step.task_id);
  const stepById = new Map(taskSteps.map((item) => [item.step_id, item]));
  const baseline = isRecord(output.baseline) ? output.baseline : {};
  if (!benchRunRepo) {
    addOptimizeWarning(
      warnings,
      "OPTIMIZE_BENCH_LOOKUP_UNAVAILABLE",
      "Bench Run 数据库不可用，已跳过 Optimize 结果关联检查",
    );
  } else {
    for (const role of ["train", "test"] as const) {
      const reported = isRecord(baseline[role]) ? baseline[role] : null;
      if (!reported) continue;
      const producerStepId = String(reported.producerStepId ?? "");
      const benchRunId = String(reported.benchRunId ?? "");
      const producer = stepById.get(producerStepId);
      const run = benchRunId ? await benchRunRepo.findByBenchRunId(benchRunId) : null;
      const runConfig = run ? (parseJson(run.run_config_json) as {
        evolveTaskId?: string; evolveStepId?: string; role?: string;
      } | null) : null;
      const expectedSource = producer?.step_id === step.step_id ? "generated" : "reused";
      const expectedRunRole = `baseline_${role}`;
      const issues = [
        producer?.step_type === "bench_plan" || producer?.step_type === "optimize" ? "" : "producer_step",
        run?.status === "succeeded" ? "" : "bench_run_status",
        reported.source === expectedSource ? "" : "source",
        dbText(run?.owner_user_id) === String(reported.ownerUserId ?? "") ? "" : "owner",
        dbText(run?.domain_id) === String(reported.domainId ?? "") ? "" : "domain",
        runConfig?.evolveTaskId === step.task_id ? "" : "task",
        runConfig?.evolveStepId === producerStepId ? "" : "step",
        runConfig?.role === expectedRunRole ? "" : "historical_role",
      ].filter(Boolean);
      if (issues.length) {
        addOptimizeWarning(
          warnings,
          "OPTIMIZE_BASELINE_RUN_WARNING",
          `${role} Baseline 的关联信息与 ClawWeb 当前记录不完全一致`,
          {
            role, benchRunId, producerStepId, issues,
            expectedHistoricalRole: expectedRunRole,
            actualHistoricalRole: runConfig?.role ?? null,
          },
        );
      }
    }

    const metrics = Array.isArray(output.metrics) ? output.metrics : [];
    for (const metric of metrics) {
      if (!isRecord(metric)) continue;
      const role = metric.role === "candidate_train" ? "train"
        : metric.role === "candidate_test" ? "test" : null;
      const benchRunId = String(metric.benchRunId ?? "");
      if (!role) {
        addOptimizeWarning(
          warnings,
          "OPTIMIZE_CANDIDATE_ROLE_WARNING",
          "Optimize Candidate 指标包含未知角色",
          { role: metric.role ?? null, benchRunId },
        );
        continue;
      }
      const run = benchRunId ? await benchRunRepo.findByBenchRunId(benchRunId) : null;
      const runConfig = run ? (parseJson(run.run_config_json) as {
        evolveTaskId?: string; evolveStepId?: string; role?: string;
      } | null) : null;
      const issues = [
        run?.status === "succeeded" ? "" : "bench_run_status",
        dbText(run?.owner_user_id) === String(metric.ownerUserId ?? "") ? "" : "owner",
        dbText(run?.domain_id) === String(metric.domainId ?? "") ? "" : "domain",
        runConfig?.evolveTaskId === step.task_id ? "" : "task",
        runConfig?.evolveStepId === step.step_id ? "" : "step",
        runConfig?.role === `candidate_${role}` ? "" : "historical_role",
      ].filter(Boolean);
      if (issues.length) {
        addOptimizeWarning(
          warnings,
          "OPTIMIZE_CANDIDATE_RUN_WARNING",
          `${role} Candidate 的关联信息与 ClawWeb 当前记录不完全一致`,
          { role, benchRunId, issues },
        );
      }
    }
  }

  try {
    const round = Number(step.round_no || 0);
    const diff = isRecord(output.diff) ? output.diff : {};
    const roundArtifacts = isRecord(output.roundArtifacts) ? output.roundArtifacts : {};
    if (diff.artifact != null) {
      parseEvolveArtifactRef(diff.artifact, { taskId: step.task_id, round, kind: "diff" });
    }
    if (roundArtifacts.manifestRef != null) {
      parseEvolveArtifactRef({ ref: roundArtifacts.manifestRef }, { taskId: step.task_id, round, kind: "manifest" });
    }
    const pack = isRecord(output.pack) ? output.pack : null;
    if (pack?.status === "available") {
      parseEvolveArtifactRef(pack.artifact, { taskId: step.task_id, round, kind: "pack" });
    } else if (pack?.status === "unchanged" && isRecord(pack.effectiveArtifact)) {
      validatePackArtifact(pack.effectiveArtifact);
    }
  } catch (error) {
    addOptimizeWarning(
      warnings,
      "OPTIMIZE_ARTIFACT_WARNING",
      error instanceof Error ? error.message : String(error),
    );
  }

  return warnings;
}
function botCallbackUrl(req: Request, taskId: string, stepId: string): string {
  return `${req.protocol}://${req.get("host")}/api/evolve/internal/tasks/${encodeURIComponent(taskId)}/steps/${encodeURIComponent(stepId)}/bot-callback`;
}
function resolveRequestUserId(req: Request): string | null {
  if (teamclawScope(req)) return teamclawScope(req)!.identity.userId;
  const cookies = req.cookies as Record<string, string> | undefined;
  const userId = [
    req.header("X-Staff-Id"),
    req.header("staff_id"),
    req.header("X-User-Id"),
    cookies?.staff_id,
  ].map((value) => value?.trim()).find(Boolean);
  if (userId) return userId;
  const host = req.get("host") ?? "";
  return host.includes("localhost") || host.includes("127.0.0.1") ? "dev_local" : null;
}
function stepView(row: EvolveStepRow, includeOutput = false, canReadDiagnosis = false) {
  const progress = includeOutput && row.step_type === "hardening"
    ? (parseJson(row.ext_json) as Record<string, unknown> | null)?.hardening_progress : null;
  const loop = stageLoopLineage(row);
  return {
    stepId: row.step_id,
    taskId: row.task_id,
    stepType: row.step_type,
    stepNo: row.step_no,
    roundNo: row.round_no,
    stageLoop: loop ? {
      rootStepId: loop.root_step_id,
      round: loop.round,
      previousStepId: loop.previous_step_id,
    } : null,
    command: row.command,
    status: row.status,
    botRunId: row.bot_run_id,
    botSessionId: row.bot_session_id,
    botResponse: parseJson(row.bot_response_json),
    startedAt: row.started_at,
    completedAt: row.completed_at,
    gmtCreate: row.gmt_create,
    gmtModified: row.gmt_modified,
    summary: row.summary,
    ...(includeOutput ? { output: parseJson(row.output_json) } : {}),
    // A shared link grants visibility into the phase, never the model's private notes.
    ...(isRecord(progress) && Number.isSafeInteger(progress.attempt) ? {
      hardeningProgress: {
        attempt: progress.attempt,
        phase: progress.diagnosis ? "executing" : "diagnosing",
        ...(canReadDiagnosis && typeof progress.diagnosis === "string" ? { diagnosis: progress.diagnosis } : {}),
      },
    } : {}),
    error: row.error_code || row.error_message ? {
      code: row.error_code, message: row.error_message, retryable: row.retryable == null ? null : Boolean(row.retryable),
    } : null,
  };
}
function publicTask(task: Record<string, unknown>, steps?: EvolveStepRow[], includeStepOutput = false, canReadDiagnosis = false) {
  const config = parseJson(String(task.config_json ?? "{}"));
  const rest = { ...task };
  delete rest.config_json;
  const status = config && typeof config === "object" && "status" in config ? config.status : undefined;
  if ((task.task_type === "session_recovery" || task.task_type === "runtime_repair") && task.status === "settling"
    && ["completed", "failed", "canceled"].includes(String(status))) rest.status = status;
  if (task.task_type === "runtime_repair") {
    // The Repair detail endpoint owns evidence, action receipts and control fields.
    return { task_id: task.task_id, task_name: task.task_name, task_type: task.task_type, status: rest.status,
      remark: task.remark, bot_id: task.bot_id, user_id: task.user_id, bot_name: task.bot_name,
      gmt_create: task.gmt_create, gmt_modified: task.gmt_modified, config: {},
      steps: steps?.filter(step => step.step_type.startsWith("runtime_repair_")).map(step => ({
        stepId: step.step_id, stepType: step.step_type, status: step.status, startedAt: step.started_at, completedAt: step.completed_at,
      })) };
  }
  return { ...rest, config, steps: steps?.map((item) => stepView(item, includeStepOutput, canReadDiagnosis)) };
}
function taskLogArchiveView(row: import("../repositories/evolve-repository.js").EvolveTaskLogArchiveRow) {
  return {
    archiveId: row.archive_id,
    taskId: row.task_id,
    status: row.status,
    requestedBy: row.requested_by,
    transport: row.transport,
    artifact: row.artifact_ref ? {
      ref: row.artifact_ref, size: Number(row.artifact_size ?? 0), sha256: row.artifact_sha256,
      contentType: row.artifact_content_type,
    } : null,
    metadata: parseJson(row.metadata_json),
    error: row.error_code || row.error_message ? { code: row.error_code, message: row.error_message } : null,
    startedAt: row.started_at,
    completedAt: row.completed_at,
    gmtCreate: row.gmt_create,
    gmtModified: row.gmt_modified,
  };
}
async function withTaskSource(
  view: Record<string, unknown>,
  task: { task_id: string; config_json: string },
  taskSourceService: InsightTaskSourcePort | null,
) {
  if (view.task_type === "runtime_repair" || !taskSourceService || !isInsightImprovementTask(task)) return view;
  const source = await taskSourceService.findView(task.task_id);
  return source ? { ...view, source } : view;
}
function isInsightImprovementTask(task: { config_json: string }): boolean {
  const config = parseJson(task.config_json) as { input?: { type?: string } } | null;
  return config?.input?.type === "insight_improvement";
}

async function markInsightTaskApplied(
  repo: EvolveRepository,
  improvementRepo: InsightImprovementPort | null,
  taskId: string,
): Promise<void> {
  if (!improvementRepo) return;
  const task = await repo.findTask(taskId);
  if (!task || !isInsightImprovementTask(task)) return;

  const link = await improvementRepo.findEvolveLinkByTaskId(taskId);
  if (!link) {
    console.warn("[clawweb][evolve][insight-apply] completed Insight Task has no improvement link", { taskId });
    return;
  }

  const result = await improvementRepo.resolveFromApply({
    improvementId: link.improvement_id,
    applyTaskId: taskId,
    requestId: link.request_id,
    appliedBy: "claw-evolve",
  });
  if (result.outcome === "NOT_FOUND") {
    console.warn("[clawweb][evolve][insight-apply] improvement not found", {
      taskId, improvementId: link.improvement_id,
    });
    return;
  }
  if (result.outcome === "STATE_CONFLICT") {
    console.warn("[clawweb][evolve][insight-apply] improvement state does not allow apply confirmation", {
      taskId, improvementId: link.improvement_id, currentStatus: result.currentStatus,
    });
    return;
  }
  console.info("[clawweb][evolve][insight-apply] improvement moved to verification", {
    taskId,
    improvementId: link.improvement_id,
    idempotent: result.outcome === "IDEMPOTENT",
  });
}

function stageRuntimeCommand(taskId: string, stepId: string, action: "execute" | "prepare" | "finalize"): string {
  return `/clawevolve-stage --action ${action} --task-id ${taskId} --step-id ${stepId} --clawweb-url ${getClawWebPublicBaseUrl()}`;
}

async function dispatchCreatedStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  options: {
    initial?: boolean;
    runtime?: EvolveBotRuntime | null;
    dispatchCommand?: string;
    messageId?: string;
    secrets?: { diagnoseApiKey?: string };
  } = {},
): Promise<void> {
  const config = (parseJson(task.config_json) as {
    dispatchMode?: "message" | "run";
    forceMessage?: boolean;
    runtimeMaintenance?: boolean;
    clawwebUrl?: string;
    trainBenchDomainId?: string;
    testBenchDomainId?: string;
  } | null) ?? {};
  const runtime = options.runtime ?? await repo.resolveEvolveBotRuntime(
    task.user_id,
    task.bot_id,
    taskBotEnv(task),
  );
  const mode = config.dispatchMode
    ?? await repo.resolveBotDispatchMode(task.user_id, task.bot_id, taskBotEnv(task));
  const businessDispatch = {
    taskId: task.task_id,
    stepPk: step.id,
    stepId: step.step_id,
    ...(options.messageId ? { messageId: options.messageId } : {}),
    stepType: step.step_type,
    userId: task.user_id,
    botId: task.bot_id,
    command: options.dispatchCommand ?? step.command,
    mode,
    callbackUrl: botCallbackUrl(req, task.task_id, step.step_id),
    runtime,
    forceMessage: config.forceMessage === true,
    agentMessageOnly: coreStageRequiresAgentMessage(task, step.step_type),
    runtimeMaintenance: step.step_type === "stage_extension" || step.step_type === "skill_prepare"
      || step.step_type === "skill_finalize" ? false : config.runtimeMaintenance !== false,
    ...(options.secrets ? { secrets: options.secrets } : {}),
    ...(step.step_type === "optimize" ? {
      optimizeArgs: {
        round: Number(step.round_no ?? 1),
        trainBenchDomainId: config.trainBenchDomainId,
        testBenchDomainId: config.testBenchDomainId,
      },
    } : {}),
  };
  if (options.initial) {
    await startInitialEvolveStep({
      repo,
      dispatch,
      task: { task_id: task.task_id, user_id: task.user_id, bot_id: task.bot_id },
      businessStep: step,
      runtime,
      clawwebUrl: config.clawwebUrl ?? getClawWebPublicBaseUrl(),
      callbackUrl: (createdStepId) => botCallbackUrl(req, task.task_id, createdStepId),
      businessDispatch,
    });
    return;
  }
  try {
    const result = await dispatch(businessDispatch);
    await repo.markDispatched(step.step_id, result.runId, result.sessionId, result.platformResponse);
  } catch (error) {
    await repo.markDispatchFailed(step.step_id, error instanceof Error ? error.message : String(error));
  }
}

function matchesFrozenStageOwner(
  task: EvolveTaskRow, stage: StageKey, mode: StageExtensionMode,
  implementation: { owner_user_id: string; implementation_id: string; space_id?: string | null; space_type?: string | null },
): boolean {
  const binding = taskExtensions(task, stage)[mode];
  // Team use is authorized once at task creation and frozen server-side. Internal
  // callbacks have no browser identity and must never re-interpret request claims.
  if (binding?.enabled && binding.implementationId === implementation.implementation_id
    && binding.ownerUserId && binding.spaceId && implementation.space_type === "TEAM") {
    return binding.ownerUserId === implementation.owner_user_id && binding.spaceId === implementation.space_id;
  }
  return implementation.owner_user_id === task.user_id;
}

async function createStageExtensionStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  stage: StageKey,
  mode: StageExtensionMode,
  binding: { implementationId: string },
  options: { initial?: boolean; roundNo?: number | null; runtime?: EvolveBotRuntime | null } = {},
) {
  const existingSteps = await repo.listSteps(task.task_id);
  const existingStepById = new Map(existingSteps.map((item) => [item.step_id, item]));
  const existing = (await stageSkillRepo.listExtensionRuns(task.task_id)).find((run) =>
    run.stage_key === stage && run.extension_mode === mode
      && (stage !== "optimize"
        || Number(existingStepById.get(run.step_id)?.round_no ?? 0) === Number(options.roundNo ?? 0)));
  if (existing) {
    const step = await repo.findStep(existing.step_id);
    if (step) return step;
  }
  const implementation = await stageSkillRepo.findImplementation(binding.implementationId);
  const testBinding = task.task_type === "stage_test"
    && (parseJson(task.config_json) as ExtendedTaskConfig | null)?.stageTest?.implementationId
      === binding.implementationId;
  if (!implementation || implementation.status === "deleted"
    || (!testBinding && implementation.status !== "registered")
    || !matchesFrozenStageOwner(task, stage, mode, implementation)
    || implementation.stage_key !== stage || implementation.extension_mode !== mode) {
    throw new Error(`冻结的 ${stage} ${mode} Skill 实现不可用`);
  }
  const stepId = id("STEP");
  const step = await repo.createStep({
    stepId,
    taskId: task.task_id,
    stepType: "stage_extension",
    stepNo: Math.max(0, ...existingSteps.map((item) => item.step_no)) + 1,
    roundNo: options.roundNo ?? null,
    command: referenceMaterialsCommand(task, stageRuntimeCommand(task.task_id, stepId, "execute")),
  });
  await stageSkillRepo.createExtensionRun({
    stepId,
    taskId: task.task_id,
    stage,
    mode,
    implementationId: implementation.implementation_id,
  });
  await dispatchCreatedStep(req, repo, dispatch, task, step, options);
  return step;
}

async function createBuiltinDiagnoseStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: EvolveTaskRow,
  options: {
    initial?: boolean;
    runtime?: EvolveBotRuntime | null;
    diagnoseApiKey?: string;
  } = {},
) {
  const config = (parseJson(task.config_json) as {
    nodeCommands?: NodeCommandYamls;
    model?: string;
    diagnoseIntent?: string;
    maxSessions?: number;
    startDate?: string;
    endDate?: string;
    judgeBackend?: "subagent" | "api";
    sessionSource?: { mode?: string; session_ids?: unknown };
    sessionFilter?: { mode: "explicit"; sessionIdentifiers: string[] };
    clawwebUrl?: string;
    forceMessage?: boolean;
  } | null) ?? {};
  const judgeBackend = config.judgeBackend ?? "subagent";
  const effectiveDiagnoseIntent = diagnoseIntentWithDates(config.diagnoseIntent ?? "", config.startDate, config.endDate);
  const diagnoseApiKey = String(options.diagnoseApiKey ?? "").trim();
  if (judgeBackend === "api" && !diagnoseApiKey) throw new Error("API Judge 缺少临时 API Key");
  const stepId = id("STEP");
  const diagnoseTemplate = config.nodeCommands?.diagnose ?? defaultNodeCommand("diagnose");
  const systemArgs: Array<[string, string | number]> = [
    ["judge-backend", judgeBackend], ["max-sessions", Number(config.maxSessions ?? 10)],
    ["task-id", task.task_id], ["step-id", stepId],
    ["clawweb-url", config.clawwebUrl ?? getClawWebPublicBaseUrl()],
    ["source-bot-id", task.bot_id],
  ];
  if (config.model && !readNodeCommandOption(diagnoseTemplate, "model")) {
    systemArgs.push(["model", safeBenchCommandValue("model", config.model)]);
  }
  if (config.sessionSource?.mode === "service_export") {
    systemArgs.push(
      ["source", "service_export"], ["source-user-id", task.user_id],
      ["source-download-network", "office"],
    );
  }
  let publicCommand = renderCommand(
    diagnoseTemplate,
    {
      api_key: "******",
      model: config.model ?? "",
      diagnose_intent: quoteCommandArgument(effectiveDiagnoseIntent),
      start_date: config.startDate ?? "",
      end_date: config.endDate ?? "",
    },
    [...systemArgs, ...diagnoseSessionFilterSystemArgs(config.sessionFilter)],
  );
  const diagAuth = judgeBackend === "api" ? diagnoseApiKey : "******";
  let dispatchCommand = renderCommand(
    diagnoseTemplate,
    {
      api_key: diagAuth,
      model: config.model ?? "",
      diagnose_intent: quoteCommandArgument(effectiveDiagnoseIntent),
      start_date: config.startDate ?? "",
      end_date: config.endDate ?? "",
    },
    [...systemArgs, ...diagnoseSessionFilterSystemArgs(config.sessionFilter)],
  );
  if (judgeBackend === "subagent") {
    publicCommand = withoutDiagnoseApiKey(publicCommand);
    dispatchCommand = withoutDiagnoseApiKey(dispatchCommand);
  }
  publicCommand = referenceMaterialsCommand(task, withFrozenSessionIds(publicCommand, config.sessionSource));
  dispatchCommand = referenceMaterialsCommand(task, withFrozenSessionIds(dispatchCommand, config.sessionSource));
  const steps = await repo.listSteps(task.task_id);
  const step = await repo.createStep({
    stepId,
    taskId: task.task_id,
    stepType: "diagnose",
    stepNo: Math.max(0, ...steps.map((item) => item.step_no)) + 1,
    command: publicCommand,
  });
  const transport = resolveEvolveTransport({
    stepType: "diagnose",
    runtime: options.runtime,
    forceMessage: config.forceMessage === true,
    agentMessageOnly: coreStageRequiresAgentMessage(task, "diagnose"),
  });
  const baasApiJudge = judgeBackend === "api" && transport === "baas_execute_command";
  await dispatchCreatedStep(req, repo, dispatch, task, step, {
    ...options,
    dispatchCommand: baasApiJudge ? withoutDiagnoseApiKey(publicCommand) : dispatchCommand,
    ...(baasApiJudge ? { secrets: { diagnoseApiKey } } : {}),
  });
  return step;
}

async function createBuiltinHardeningStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: EvolveTaskRow,
  options: { initial?: boolean; runtime?: EvolveBotRuntime | null } = {},
) {
  const config = (parseJson(task.config_json) as {
    nodeCommands?: NodeCommandYamls;
    goal?: string;
    model?: string;
    clawwebUrl?: string;
  } | null) ?? {};
  const target = preparedStageSkillTarget(task);
  if (!target) throw new Error("Hardening 缺少冻结目标 Skill");
  const stepId = id("STEP");
  const hardeningTemplate = config.nodeCommands?.hardening ?? defaultNodeCommand("hardening");
  const hardeningSystemArgs: Array<[string, string | number]> = [
    ["task-id", task.task_id], ["step-id", stepId],
    ["workspace", quoteCommandArgument(target.workspacePath)],
    ["target", quoteCommandArgument(target.skillPath)],
    ["goal", quoteCommandArgument(config.goal ?? "")],
    ["clawweb-url", config.clawwebUrl ?? getClawWebPublicBaseUrl()],
  ];
  if (config.model && !readNodeCommandOption(hardeningTemplate, "model")) {
    hardeningSystemArgs.push(["model", safeBenchCommandValue("model", config.model)]);
  }
  const command = referenceMaterialsCommand(task, renderCommand(
    hardeningTemplate,
    {},
    hardeningSystemArgs,
  ));
  const steps = await repo.listSteps(task.task_id);
  const step = await repo.createStep({
    stepId, taskId: task.task_id, stepType: "hardening",
    stepNo: Math.max(0, ...steps.map((item) => item.step_no)) + 1,
    command,
  });
  await dispatchCreatedStep(req, repo, dispatch, task, step, options);
  return step;
}

async function createPlanStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: EvolveTaskRow,
  initialTaskStep = false,
  initialRuntime?: EvolveBotRuntime | null,
) {
  const taskConfig = parseJson(task.config_json) as {
    dispatchMode?: "message" | "run"; nodeCommands?: NodeCommandYamls; forceMessage?: boolean; runtimeMaintenance?: boolean; clawwebUrl?: string;
    model?: string;
    goal?: string;
    targetSkill?: FrozenSkillTarget;
  } | null;
  const nextStepId = id("STEP");
  const systemArgs: Array<[string, string | number]> = [
    ["task-id", task.task_id], ["step-id", nextStepId],
    ["owner-id", task.user_id],
    ["bot-id", task.bot_id],
    ["clawweb-url", taskConfig?.clawwebUrl ?? getClawWebPublicBaseUrl()],
  ];
  if (taskConfig?.goal) systemArgs.push(["goal", quoteCommandArgument(taskConfig.goal)]);
  if (taskConfig?.model
    && !readNodeCommandOption(taskConfig.nodeCommands?.plan ?? "/clawevolve-plan", "model")) {
    systemArgs.push(["model", safeBenchCommandValue("model", taskConfig.model)]);
  }
  const prepared = preparedStageSkillTarget(task);
  if (prepared) {
    systemArgs.push(
      ["workspace", quoteCommandArgument(prepared.workspacePath)],
      ["target", quoteCommandArgument(prepared.skillPath)],
      ["run-dir", quoteCommandArgument(`/home/admin/.openclaw/workspace/clawevolve_results/${task.task_id}/diagnose`)],
    );
  }
  const nextCommand = referenceMaterialsCommand(task, renderCommand(
    taskConfig?.nodeCommands?.plan ?? "/clawevolve-plan",
    {},
    systemArgs,
  ));
  const existingSteps = await repo.listSteps(task.task_id);
  const next = await repo.createStep({
    stepId: nextStepId, taskId: task.task_id, stepType: "plan",
    stepNo: Math.max(0, ...existingSteps.map((item) => item.step_no)) + 1, command: nextCommand,
  });
  await dispatchCreatedStep(req, repo, dispatch, task, next, {
    initial: initialTaskStep,
    runtime: initialRuntime,
  });
  return { stepId: nextStepId, stepType: "plan" as const };
}

async function createOptimizeStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: { task_id: string; user_id: string; bot_id: string; config_json: string },
  roundNo: number,
  initialTaskStep = false,
) {
  const existingSteps = await repo.listSteps(task.task_id);
  const existingRound = existingSteps.find((item) =>
    item.step_type === "optimize" && Number(item.round_no) === roundNo);
  if (existingRound) {
    return {
      stepId: existingRound.step_id,
      stepType: "optimize" as const,
      roundNo,
    };
  }
  const config = parseJson(task.config_json) as {
    dispatchMode?: "message" | "run"; trainBenchDomainId?: string; testBenchDomainId?: string; trainBenchOwnerUserId?: string; testBenchOwnerUserId?: string;
    ownerUserId?: string; model?: string; nodeCommands?: NodeCommandYamls; forceMessage?: boolean; runtimeMaintenance?: boolean; clawwebUrl?: string; openclawExecutionMode?: "local" | "gateway";
    targetSkill?: FrozenSkillTarget;
  } | null;
  const dispatchMode = config?.dispatchMode ?? await repo.resolveBotDispatchMode(task.user_id, task.bot_id, taskBotEnv(task));
  const stepId = id("STEP");
  const nodeOptimize = config?.nodeCommands?.optimize ?? defaultNodeCommand("optimize");
  const preparedTarget = preparedStageSkillTarget(task);
  const optimizeSystemArgs: Array<[string, string | number]> = [
    ["task-id", task.task_id], ["step-id", stepId], ["round", roundNo],
    ["train-bench-domain-id", config?.trainBenchDomainId ?? ""],
    ["test-bench-domain-id", config?.testBenchDomainId ?? ""],
    ["clawweb-url", config?.clawwebUrl ?? getClawWebPublicBaseUrl()],
    ["openclaw-execution-mode", config?.openclawExecutionMode ?? "local"],
    ...(preparedTarget
      ? [["workspace", quoteCommandArgument(preparedTarget.workspacePath)] as [string, string]]
      : []),
  ];
  if (config?.model && !readNodeCommandOption(nodeOptimize, "model")) {
    optimizeSystemArgs.push(["model", safeBenchCommandValue("model", config.model)]);
  }
  if (config?.trainBenchOwnerUserId) optimizeSystemArgs.push(["train-bench-owner-id", safeBenchCommandValue("trainOwner", config.trainBenchOwnerUserId)]);
  if (config?.testBenchOwnerUserId) optimizeSystemArgs.push(["test-bench-owner-id", safeBenchCommandValue("testOwner", config.testBenchOwnerUserId)]);
  const command = referenceMaterialsCommand(task, renderCommand(nodeOptimize, {}, optimizeSystemArgs));
  const ownerUserId = safeBenchCommandValue("ownerId", config?.ownerUserId ?? task.user_id);
  const commandWithOwner = `${command} --owner-id ${ownerUserId}`;
  const stepNo = Math.max(0, ...existingSteps.map((item) => item.step_no)) + 1;
  const step = await repo.createStep({
    stepId, taskId: task.task_id, stepType: "optimize",
    stepNo, roundNo, command: commandWithOwner,
  });
  const runtime = await repo.resolveEvolveBotRuntime(task.user_id, task.bot_id, taskBotEnv(task));
  if (initialTaskStep) {
    await startInitialEvolveStep({
      repo, dispatch, task, businessStep: step, runtime,
      clawwebUrl: config?.clawwebUrl ?? getClawWebPublicBaseUrl(),
      callbackUrl: (createdStepId) => botCallbackUrl(req, task.task_id, createdStepId),
      businessDispatch: {
        taskId: task.task_id, stepId, stepType: "optimize",
        userId: task.user_id, botId: task.bot_id, command: commandWithOwner, mode: dispatchMode,
        callbackUrl: botCallbackUrl(req, task.task_id, stepId), runtime,
        forceMessage: config?.forceMessage === true,
        agentMessageOnly: coreStageRequiresAgentMessage(task, step.step_type),
        runtimeMaintenance: config?.runtimeMaintenance !== false,
        optimizeArgs: {
          round: roundNo,
          trainBenchDomainId: config?.trainBenchDomainId,
          testBenchDomainId: config?.testBenchDomainId,
        },
      },
    });
  } else {
    try {
      const result = await dispatch({
        taskId: task.task_id, stepPk: step.id, stepId: stepId, stepType: "optimize",
        userId: task.user_id, botId: task.bot_id, command: commandWithOwner, mode: dispatchMode,
        callbackUrl: botCallbackUrl(req, task.task_id, stepId),
        runtime,
        forceMessage: config?.forceMessage === true,
        agentMessageOnly: coreStageRequiresAgentMessage(task, step.step_type),
        runtimeMaintenance: config?.runtimeMaintenance !== false,
        optimizeArgs: {
          round: roundNo,
          trainBenchDomainId: config?.trainBenchDomainId,
          testBenchDomainId: config?.testBenchDomainId,
        },
      });
      await repo.markDispatched(stepId, result.runId, result.sessionId, result.platformResponse);
    } catch (error) {
      await repo.markDispatchFailed(stepId, error instanceof Error ? error.message : String(error));
    }
  }
  return { stepId: stepId, stepType: "optimize" as const, roundNo };
}

async function scheduleStageCut(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  stageSkillRepo: StageSkillRepository | null,
  task: EvolveTaskRow,
  stage: StageKey,
  completed: StageExecutionPhase,
  options: {
    initial?: boolean;
    roundNo?: number | null;
    runtime?: EvolveBotRuntime | null;
    diagnoseApiKey?: string;
  } = {},
): Promise<{ stepId: string; stepType: string; roundNo?: number | null } | null> {
  const decision = nextStageExecution(taskExtensions(task, stage), completed);
  if (decision.kind === "complete") return null;
  if (decision.kind === "extension") {
    if (!stageSkillRepo) throw new Error("Stage 扩展服务不可用");
    const step = await createStageExtensionStep(
      req,
      repo,
      dispatch,
      stageSkillRepo,
      task,
      stage,
      decision.mode,
      decision.binding,
      options,
    );
    return { stepId: step.step_id, stepType: step.step_type, roundNo: step.round_no };
  }
  const binding = coreStageBinding(task, stage);
  if (binding) {
    if (!stageSkillRepo) throw new Error("Stage 替换服务不可用");
    const implementation = await stageSkillRepo.findImplementation(binding.implementationId);
    const testBinding = task.task_type === "stage_test"
      && (parseJson(task.config_json) as ExtendedTaskConfig | null)?.stageTest?.implementationId === binding.implementationId;
    if (!implementation || implementation.status === "deleted"
      || (!testBinding && implementation.status !== "registered")
      || !matchesFrozenStageOwner(task, stage, "replace", implementation)
      || implementation.stage_key !== stage || implementation.extension_mode !== "replace") {
      throw new Error(`冻结的 ${stage} replace Skill 实现不可用`);
    }
  }
  if (stage === "diagnose") {
    const step = await createBuiltinDiagnoseStep(req, repo, dispatch, task, options);
    return { stepId: step.step_id, stepType: step.step_type, roundNo: step.round_no };
  }
  if (stage === "hardening") {
    const step = await createBuiltinHardeningStep(req, repo, dispatch, task, options);
    return { stepId: step.step_id, stepType: step.step_type, roundNo: step.round_no };
  }
  if (stage === "plan") {
    return createPlanStep(req, repo, dispatch, task, options.initial === true, options.runtime);
  }
  return createOptimizeStep(
    req,
    repo,
    dispatch,
    task,
    Number(options.roundNo ?? 1),
    options.initial === true,
  );
}

async function createSkillLifecycleStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  task: EvolveTaskRow,
  action: "prepare" | "finalize",
  initial = false,
  runtime?: EvolveBotRuntime | null,
) {
  const existing = (await repo.listSteps(task.task_id)).find((item) => item.step_type === `skill_${action}`);
  if (existing) return existing;
  const steps = await repo.listSteps(task.task_id);
  const stepId = id("STEP");
  const step = await repo.createStep({
    stepId,
    taskId: task.task_id,
    stepType: `skill_${action}`,
    stepNo: Math.max(0, ...steps.map((item) => item.step_no)) + 1,
    command: stageRuntimeCommand(task.task_id, stepId, action),
  });
  await dispatchCreatedStep(req, repo, dispatch, task, step, { initial, runtime });
  return step;
}

async function logicalStageProducer(
  repo: EvolveRepository,
  stageSkillRepo: StageSkillRepository | null,
  taskId: string,
  stage: StageKey,
  beforeStepNo = Number.MAX_SAFE_INTEGER,
  roundNo?: number | null,
): Promise<{ stepId: string; output: Record<string, unknown> } | null> {
  const sourceTask = await repo.findTask(taskId);
  if (!sourceTask) return null;
  const continuedStepIds = new Set<string>();
  if (stageSkillRepo) {
    for (const interaction of await stageSkillRepo.listInteractions(taskId)) {
      const request = parseJson(interaction.request_json);
      const answer = parseJson(interaction.response_json);
      if (isRecord(request) && request.kind === "loop_feedback"
        && isRecord(answer) && answer.action === "continue") {
        continuedStepIds.add(interaction.step_id);
      }
    }
  }
  const steps = (await repo.listSteps(taskId)).filter((item) =>
    item.task_id === taskId && item.status === "succeeded" && item.step_no < beforeStepNo
      && !continuedStepIds.has(item.step_id)
      && (stage !== "optimize" || roundNo == null || Number(item.round_no ?? 0) === Number(roundNo)));
  const runs = stageSkillRepo ? await stageSkillRepo.listExtensionRuns(taskId) : [];
  const validRuns = [];
  for (const run of runs) {
    if (run.task_id !== taskId || run.stage_key !== stage || run.extension_mode === "preprocess") continue;
    const implementation = await stageSkillRepo!.findImplementation(run.implementation_id);
    if (implementation?.owner_user_id === sourceTask.user_id
      && implementation.stage_key === stage && implementation.extension_mode === run.extension_mode) validRuns.push(run);
  }
  const runByStep = new Map(validRuns.map((run) => [run.step_id, run]));
  const ranked = steps.flatMap((step) => {
    if (step.step_type === stage) return [{ step, rank: 1 }];
    const run = runByStep.get(step.step_id);
    if (step.step_type !== "stage_extension" || !run) return [];
    return [{ step, rank: run.extension_mode === "postprocess" ? 3 : run.extension_mode === "replace" ? 2 : 0 }];
  }).filter((item) => item.rank > 0)
    .sort((left, right) => right.rank - left.rank || right.step.step_no - left.step.step_no);
  const output = ranked[0] ? parseJson(ranked[0].step.output_json) : null;
  return isRecord(output) ? { stepId: ranked[0].step.step_id, output } : null;
}

async function logicalStageOutput(
  repo: EvolveRepository, stageSkillRepo: StageSkillRepository, taskId: string,
  stage: StageKey, beforeStepNo = Number.MAX_SAFE_INTEGER, roundNo?: number | null,
): Promise<Record<string, unknown> | null> {
  return (await logicalStageProducer(repo, stageSkillRepo, taskId, stage, beforeStepNo, roundNo))?.output ?? null;
}

function diagnoseHasNoCases(output: Record<string, unknown>): boolean {
  const items = isRecord(output.cases) ? output.cases.items : null;
  return Array.isArray(items) && items.length === 0;
}

async function stageRuntimeInput(
  repo: EvolveRepository,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  stage: StageKey,
  mode: StageExtensionMode,
  initialInput: unknown,
  skillPackages: SkillPackageStorage,
): Promise<Record<string, unknown>> {
  const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
  const retry = stageRetryLineage(step);
  const interactionStepIds = new Set([step.step_id]);
  if (retry) {
    const previous = await repo.findStep(retry.previous_step_id);
    if (!previous || previous.task_id !== task.task_id || previous.step_type !== step.step_type
      || previous.step_no >= step.step_no) {
      throw new Error("Stage 重试来源不存在或不属于当前逻辑阶段");
    }
    const currentLoop = stageLoopLineage(step);
    for (const sourceStepId of retry.human_input_step_ids) {
      const source = await repo.findStep(sourceStepId);
      const sourceLoop = source ? stageLoopLineage(source) : null;
      const sameLoop = currentLoop == null
        ? sourceLoop == null
        : sourceLoop != null && sourceLoop.root_step_id === currentLoop.root_step_id
          && sourceLoop.round === currentLoop.round;
      if (!source || source.task_id !== task.task_id || source.step_type !== step.step_type
        || source.step_no >= step.step_no || source.round_no !== step.round_no || !sameLoop) {
        throw new Error("Stage 重试的交互历史不属于当前逻辑阶段");
      }
      interactionStepIds.add(sourceStepId);
    }
  }
  const answeredInteractions = (await stageSkillRepo.listInteractions(task.task_id))
    .filter((interaction) => {
      if (!interactionStepIds.has(interaction.step_id)
        || interaction.status !== "answered" || !interaction.response_json) return false;
      const request = parseJson(interaction.request_json);
      return !isRecord(request) || request.kind !== "loop_feedback";
    });
  const latestAnswer = answeredInteractions.at(-1) ?? null;
  const preparedTarget = config.targetSkill
    ? requirePreparedSkillCandidate(config.targetSkill)
    : null;
  const targetSkill = task.task_type === "stage_test" && config.stageTest?.fixture
    ? stageTestFixtureInput(task.task_id, config.stageTest.fixture, skillPackages)
    : config.targetSkill && preparedTarget ? {
    asset_id: config.targetSkill.assetId,
    skill_id: config.targetSkill.skillId,
    name: config.targetSkill.name,
    workspace: preparedTarget.workspacePath,
    path: preparedTarget.skillPath,
    baseline_sha256: config.targetSkill.baseline.sha256,
  } : undefined;
  const rawTestInput = task.task_type === "stage_test"
    ? isRecord(initialInput)
      ? initialInput
      : isRecord(config.caseInput) ? config.caseInput : null
    : null;
  // Old saved business inputs can contain keys now reserved for the platform.
  // Drop them only in the delivered copy; preserve history and frozen answers.
  const testInput = rawTestInput ? Object.fromEntries(Object.entries(rawTestInput)
    .filter(([key]) => !["target_skill", "resources", "testSkillFixture", "stageTest"].includes(key))) : null;
  const humanInput = (() => {
    if (!latestAnswer?.response_json) return null;
    const answer = parseJson(latestAnswer.response_json);
    const request = parseJson(latestAnswer.request_json);
    const history = answeredInteractions.map((interaction) => ({
      question: parseJson(interaction.request_json),
      answer: parseJson(interaction.response_json),
    }));
    if (isRecord(request) && request.format === "form" && isRecord(answer)) return { ...answer, history };
    const tag = isRecord(request) ? String(request.tag ?? "") : "";
    if (isRecord(answer)) {
      return "tag" in answer ? { ...answer, history } : { tag, fields: answer, history };
    }
    return { tag, content: String(answer ?? ""), history };
  })();
  const lineage = stageLoopLineage(step);
  let loopInput: Record<string, unknown> | null = null;
  if (lineage && lineage.round > 1) {
    const previous = lineage.previous_step_id
      ? await repo.findStep(lineage.previous_step_id)
      : null;
    const previousLineage = previous ? stageLoopLineage(previous) : null;
    const interaction = previous
      ? await stageSkillRepo.findLatestAnsweredInteraction(task.task_id, previous.step_id)
      : null;
    const request = interaction ? parseJson(interaction.request_json) : null;
    const answer = interaction ? parseJson(interaction.response_json) : null;
    const previousResult = previous ? parseJson(previous.output_json) : null;
    if (!previous || previous.task_id !== task.task_id || previous.step_type !== step.step_type
      || previous.status !== "succeeded" || !previousLineage
      || previousLineage.root_step_id !== lineage.root_step_id
      || previousLineage.round !== lineage.round - 1
      || !isRecord(previousResult) || !isRecord(request) || request.kind !== "loop_feedback"
      || !isRecord(answer) || answer.action !== "continue" || !isRecord(answer.feedback)) {
      throw new Error("Stage Loop 上一轮结果或用户反馈不存在");
    }
    loopInput = {
      round: lineage.round,
      previous_result: previousResult,
      user_feedback: answer.feedback,
    };
  }
  const referenceMaterials = (parseJson(task.config_json) as Record<string, unknown> | null)?.reference_materials;
  const common = {
    ...(testInput ?? {}),
    ...(referenceMaterials ? { reference_materials: referenceMaterials } : {}),
    ...(mode === "replace" ? { model: config.model ?? "", command: step.command } : {}),
    task: {
      task_id: task.task_id,
      task_type: task.task_type,
      target_bot_id: task.bot_id,
    },
    ...(targetSkill ? { target_skill: targetSkill } : {}),
  };
  const inputRootId = lineage?.root_step_id ?? retry?.human_input_step_ids[0] ?? step.step_id;
  const inputRoot = inputRootId === step.step_id ? step : await repo.findStep(inputRootId);
  if (!inputRoot || inputRoot.task_id !== task.task_id || inputRoot.step_type !== step.step_type) {
    throw new Error("Stage 首轮输入来源不属于当前逻辑阶段");
  }
  const deliver = async (input: Record<string, unknown>) => {
    const frozen = await repo.freezeStageInput(inputRootId, input);
    return {
      ...frozen,
      ...(task.task_type === "hardening" && step.step_type === "hardening" ? {
        hardening_attempt: latestAnswer?.step_id === step.step_id ? latestAnswer.attempt_no : 0,
      } : {}),
      ...(mode === "replace" ? { command: step.command } : {}),
      ...(humanInput ? { human_input: humanInput } : {}),
      ...(loopInput ? { loop: loopInput } : {}),
    };
  };
  const currentResult = await logicalStageOutput(
    repo,
    stageSkillRepo,
    task.task_id,
    stage,
    step.step_no,
    step.round_no,
  );
  if (stage === "diagnose") {
    return deliver({
      ...common,
      diagnose_goal: testInput?.diagnose_goal ?? config.diagnoseIntent ?? "",
      session_source: testInput?.session_source ?? config.sessionSource ?? { mode: "local" },
      ...(mode === "postprocess" && currentResult ? { builtin_result: currentResult } : {}),
    });
  }
  if (stage === "hardening") {
    return deliver({
      ...common,
      goal: testInput?.goal ?? config.goal ?? "",
      model: testInput?.model ?? config.model ?? "",
      ...(mode === "postprocess" && currentResult ? { builtin_result: currentResult } : {}),
    });
  }
  if (stage === "plan") {
    const diagnoseResult = testInput?.diagnose_result
      ?? await logicalStageOutput(repo, stageSkillRepo, task.task_id, "diagnose", step.step_no);
    return deliver({
      ...common,
      goal: testInput?.goal ?? config.goal ?? "",
      ...(diagnoseResult ? { diagnose_result: diagnoseResult } : {}),
      ...(mode === "postprocess" && currentResult ? { builtin_result: currentResult } : {}),
    });
  }
  const previousRound = Number(step.round_no ?? 1) > 1
    ? await logicalStageOutput(repo, stageSkillRepo, task.task_id, "optimize", step.step_no, Number(step.round_no) - 1)
    : null;
  return deliver({
    ...common,
    round: Number(testInput?.round ?? step.round_no ?? 1),
    plan_result: config.stageTest?.inputFixture
      ? await logicalStageOutput(repo, stageSkillRepo, task.task_id, "plan", step.step_no)
      : testInput?.plan_result ?? await logicalStageOutput(repo, stageSkillRepo, task.task_id, "plan", step.step_no),
    ...(previousRound ? { previous_round_result: previousRound } : {}),
    ...(mode === "postprocess" && currentResult ? { builtin_result: currentResult } : {}),
  });
}

async function finishLogicalStage(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  stage: StageKey,
  sourceStep: EvolveStepRow,
  output: Record<string, unknown>,
  improvementRepo: InsightImprovementPort | null,
) {
  const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
  const selection = taskStageSelection(config);
  const flow = config.flow
    ? resolveFrozenEvolutionFlow(config.flow)
    : resolveEvolutionFlow(Boolean(config.targetSkill));
  if (task.task_type === "stage_test") {
    if (config.stageTest) {
      await stageSkillRepo.updateIntegrationTest(
        config.stageTest.implementationId,
        task.task_id,
        "test_passed",
      );
    }
    await repo.completeTask(task.task_id);
    return null;
  }
  const finishTask = async () => {
    if (config?.targetSkill && (task.task_type === "full" || task.task_type === "hardening")) {
      const finalStep = await createSkillLifecycleStep(req, repo, dispatch, task, "finalize");
      return { stepId: finalStep.step_id, stepType: finalStep.step_type };
    }
    await repo.completeTask(task.task_id);
    return null;
  };
  if (stage === "diagnose") {
    const diagnoseCases = (output as { cases?: { items?: unknown[] } }).cases?.items;
    if (Array.isArray(diagnoseCases) && diagnoseCases.length === 0) {
      await repo.completeTask(task.task_id, 'no_cases');
      return null;
    }
    const nextStage = flow.nextStage(selection, stage);
    return nextStage
      ? scheduleStageCut(req, repo, dispatch, stageSkillRepo, task, nextStage, "start")
      : finishTask();
  }
  if (stage === "hardening") return finishTask();
  if (stage === "plan") {
    const nextStage = flow.nextStage(selection, stage);
    if (task.task_type !== "full" || !nextStage) return finishTask();
    const domains = output.benchDomains as { trainBenchDomainId?: unknown; testBenchDomainId?: unknown };
    const nextConfig = {
      ...config,
      trainBenchDomainId: String(domains.trainBenchDomainId),
      testBenchDomainId: String(domains.testBenchDomainId),
    };
    await repo.updateTaskConfig(task.task_id, nextConfig);
    const updatedTask = await repo.findTask(task.task_id);
    if (!updatedTask) throw new Error("任务不存在");
    return scheduleStageCut(req, repo, dispatch, stageSkillRepo, updatedTask, nextStage, "start", { roundNo: 1 });
  }
  return advanceOptimizeTask(req, repo, dispatch, sourceStep, output, improvementRepo, stageSkillRepo);
}

async function managedStageResult(
  repo: EvolveRepository,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  rawResult: Record<string, unknown>,
): Promise<{ stage: StageKey; phase: StageExecutionPhase; output: Record<string, unknown> }> {
  if (step.step_type !== "stage_extension") {
    const binding = coreStageBinding(task, step.step_type);
    if ((!binding && step.step_type !== "hardening") || !["diagnose", "hardening", "plan", "optimize"].includes(step.step_type)) {
      throw new Error("当前 Step 不是可继续反馈的自定义 Stage");
    }
    return { stage: step.step_type as StageKey, phase: "builtin", output: rawResult };
  }
  const run = await stageSkillRepo.findExtensionRun(step.step_id);
  if (!run || run.task_id !== task.task_id) throw new Error("Stage Skill 运行记录不存在");
  const definition = findOfficialStage(run.stage_key);
  if (!definition) throw new Error("Stage Contract 不存在");
  const completion = completeStageExtension({
    stage: definition,
    mode: run.extension_mode,
    result: rawResult,
    builtinOutput: run.extension_mode === "postprocess"
      ? await logicalStageOutput(repo, stageSkillRepo, task.task_id, run.stage_key, step.step_no, step.round_no)
      : null,
  });
  return {
    stage: run.stage_key,
    phase: run.extension_mode,
    output: completion.kind === "stage_output" ? completion.output : completion.receipt,
  };
}

async function advanceManagedStage(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  stage: StageKey,
  phase: StageExecutionPhase,
  output: Record<string, unknown>,
  improvementRepo: InsightImprovementPort | null,
) {
  const next = await scheduleStageCut(
    req, repo, dispatch, stageSkillRepo, task, stage, phase, { roundNo: step.round_no },
  );
  if (next) return next;
  const finalStep = await repo.findStep(step.step_id) ?? step;
  return finishLogicalStage(
    req, repo, dispatch, stageSkillRepo, task, stage, finalStep, output, improvementRepo,
  );
}

async function stageFeedbackLoopError(stageSkillRepo: StageSkillRepository, step: EvolveStepRow): Promise<string | null> {
  const run = step.step_type === "stage_extension" ? await stageSkillRepo.findExtensionRun(step.step_id) : null;
  return step.step_type === "optimize" || (run?.stage_key === "optimize" && run.extension_mode === "replace")
    ? "Optimize replace 不支持反馈 Loop，请使用原有优化流程；需要用户补充信息时可使用 HITL"
    : null;
}

async function createNextStageLoopStep(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  stageSkillRepo: StageSkillRepository,
  task: EvolveTaskRow,
  step: EvolveStepRow,
  lineage: StageLoopLineage,
): Promise<EvolveStepRow> {
  const steps = await repo.listSteps(task.task_id);
  const stepId = id("STEP");
  const ext = { loop: {
    root_step_id: lineage.root_step_id,
    round: lineage.round + 1,
    previous_step_id: step.step_id,
  } };
  let next: EvolveStepRow;
  if (step.step_type === "stage_extension") {
    const run = await stageSkillRepo.findExtensionRun(step.step_id);
    if (!run || run.task_id !== task.task_id) throw new Error("原 Stage Skill 冻结绑定不存在");
    next = await repo.createStep({
      stepId,
      taskId: task.task_id,
      stepType: "stage_extension",
      stepNo: Math.max(0, ...steps.map((item) => item.step_no)) + 1,
      roundNo: step.round_no,
      command: referenceMaterialsCommand(task, stageRuntimeCommand(task.task_id, stepId, "execute")),
      ext,
    });
    await stageSkillRepo.createExtensionRun({
      stepId,
      taskId: task.task_id,
      stage: run.stage_key,
      mode: run.extension_mode,
      implementationId: run.implementation_id,
      ...(run.initial_input_json == null ? {} : { initialInput: parseJson(run.initial_input_json) }),
    });
  } else {
    if (!coreStageBinding(task, step.step_type) && step.step_type !== "hardening") throw new Error("核心 Stage 没有冻结的自定义实现");
    const command = step.command.replace(/--step[_-]id(?:\s+|=)[^\s]+/i, `--step-id ${stepId}`);
    if (command === step.command) throw new Error("原 Stage 命令缺少 step_id，无法继续下一轮");
    next = await repo.createStep({
      stepId,
      taskId: task.task_id,
      stepType: step.step_type,
      stepNo: Math.max(0, ...steps.map((item) => item.step_no)) + 1,
      roundNo: step.round_no,
      command,
      ext,
    });
  }
  await dispatchCreatedStep(req, repo, dispatch, task, next);
  return await repo.findStep(stepId) ?? next;
}

async function advanceOptimizeTask(
  req: Request,
  repo: EvolveRepository,
  dispatch: Dispatch,
  step: EvolveStepRow,
  output: unknown,
  improvementRepo: InsightImprovementPort | null,
  stageSkillRepo?: StageSkillRepository | null,
) {
  const task = await repo.findTask(step.task_id);
  if (!task) throw new Error("step 关联任务不存在");
  if (["canceled", "failed"].includes(task.status)) return null;
  if (task.status === "completed") {
    // A duplicate final report can safely repair an older completed task whose
    // Apply callback was lost between Evolve and Insight Center.
    await markInsightTaskApplied(repo, improvementRepo, step.task_id);
    return null;
  }

  const config = parseJson(task.config_json) as ExtendedTaskConfig & { maxRounds?: number } | null;
  const configuredMaxRounds = Number(config?.maxRounds ?? 1);
  const maxRounds = Number.isSafeInteger(configuredMaxRounds) && configuredMaxRounds > 0
    ? configuredMaxRounds : 1;
  const roundNo = Number(step.round_no ?? 0);
  const explicitContinue = isRecord(output)
    && isRecord(output.roundDecision)
    && output.roundDecision.stop === false;
  const candidateRejected = isRecord(output)
    && (output.accepted === false || output.benchDecision === "not_improved");

  if (explicitContinue && roundNo < maxRounds) {
    if (stageSkillRepo && (config?.targetSkill || hasEnabledStageExtensions(config?.stageExtensions))) {
      return scheduleStageCut(req, repo, dispatch, stageSkillRepo, task, "optimize", "start", {
        roundNo: roundNo + 1,
      });
    }
    return createOptimizeStep(req, repo, dispatch, task, roundNo + 1);
  }
  if (config?.targetSkill) {
    // Freeze only the producer selected by this terminal round. A postprocessor
    // owns its patch, not the Bench score; keep the actual upstream producer ID.
    const run = step.step_type === 'stage_extension' ? await stageSkillRepo?.findExtensionRun(step.step_id) : null;
    const producer = run?.extension_mode === 'postprocess'
      ? await logicalStageProducer(repo, stageSkillRepo ?? null, task.task_id, 'optimize', step.step_no, step.round_no)
      : { stepId: step.step_id };
    if (!producer) throw new Error('Cannot identify the selected Skill Optimize producer');
    await repo.freezeSkillTestBenchSelection(task.task_id, producer.stepId);
    if (candidateRejected) {
      await repo.completeTask(step.task_id, output.benchDecision === 'not_improved' ? 'not_improved' : 'candidate_not_accepted');
      return null;
    }
    const finalStep = await createSkillLifecycleStep(req, repo, dispatch, task, "finalize");
    return { stepId: finalStep.step_id, stepType: finalStep.step_type };
  }
  await markInsightTaskApplied(repo, improvementRepo, step.task_id);
  // Mark the Evolve Task completed only after the linked Insight item has
  // entered verification. If the Apply write fails, the task remains retryable
  // instead of exposing a completed task with a stale improvement item.
  await repo.completeTask(step.task_id);
  return null;
}

async function createBenchEvolutionOptimizeStep(
  req: Request, repo: EvolveRepository, dispatch: Dispatch,
  task: { task_id: string; user_id: string; bot_id: string; config_json: string },
) {
  const existingSteps = await repo.listSteps(task.task_id);
  const existing = existingSteps.find((item) => item.step_type === "optimize" && item.round_no === 1);
  if (existing) return { stepId: existing.step_id, stepType: "optimize" as const, roundNo: 1 };
  const config = parseJson(task.config_json) as {
    dispatchMode?: "message" | "run"; trainBenchDomainId?: string; testBenchDomainId?: string; trainBenchOwnerUserId?: string; testBenchOwnerUserId?: string;
    ownerUserId?: string; model?: string; nodeCommands?: NodeCommandYamls; forceMessage?: boolean; runtimeMaintenance?: boolean; clawwebUrl?: string; openclawExecutionMode?: "local" | "gateway";
  } | null;
  const stepId = id("STEP");
  const optimizeTemplate = config?.nodeCommands?.optimize ?? defaultNodeCommand("optimize");
  const optimizeSystemArgs: Array<[string, string | number]> = [
    ["task-id", task.task_id], ["step-id", stepId], ["round", 1],
    ["owner-id", config?.ownerUserId ?? task.user_id],
    ["train-bench-domain-id", config?.trainBenchDomainId ?? ""],
    ["test-bench-domain-id", config?.testBenchDomainId ?? ""],
    ["clawweb-url", config?.clawwebUrl ?? getClawWebPublicBaseUrl()],
    ["openclaw-execution-mode", config?.openclawExecutionMode ?? "local"],
  ];
  if (config?.model && !readNodeCommandOption(optimizeTemplate, "model")) {
    optimizeSystemArgs.push(["model", safeBenchCommandValue("model", config.model)]);
  }
  if (config?.trainBenchOwnerUserId) optimizeSystemArgs.push(["train-bench-owner-id", safeBenchCommandValue("trainOwner", config.trainBenchOwnerUserId)]);
  if (config?.testBenchOwnerUserId) optimizeSystemArgs.push(["test-bench-owner-id", safeBenchCommandValue("testOwner", config.testBenchOwnerUserId)]);
  const command = renderCommand(optimizeTemplate, {
    train_bench_domain_id: config?.trainBenchDomainId,
    test_bench_domain_id: config?.testBenchDomainId,
  }, optimizeSystemArgs);
  const stepNo = Math.max(0, ...existingSteps.map((item) => item.step_no)) + 1;
  const step = await repo.createStep({ stepId, taskId: task.task_id, stepType: "optimize", stepNo, roundNo: 1, command });
  console.info("[clawweb][evolve][bench-plan] progressing to optimize", {
    taskId: task.task_id, createdOptimizeStepId: stepId,
  });
  try {
    const runtime = await repo.resolveEvolveBotRuntime(task.user_id, task.bot_id, taskBotEnv(task));
    const result = await dispatch({
      taskId: task.task_id, stepPk: step.id, stepId, stepType: "optimize",
      userId: task.user_id, botId: task.bot_id, command,
      mode: config?.dispatchMode ?? await repo.resolveBotDispatchMode(task.user_id, task.bot_id, taskBotEnv(task)),
      callbackUrl: botCallbackUrl(req, task.task_id, stepId), runtime,
      forceMessage: config?.forceMessage === true,
      runtimeMaintenance: config?.runtimeMaintenance !== false,
      optimizeArgs: { round: 1, trainBenchDomainId: config?.trainBenchDomainId, testBenchDomainId: config?.testBenchDomainId },
    });
    await repo.markDispatched(stepId, result.runId, result.sessionId, result.platformResponse);
  } catch (error) {
    await repo.markDispatchFailed(stepId, error instanceof Error ? error.message : String(error));
  }
  return { stepId, stepType: "optimize" as const, roundNo: 1 };
}


function buildSuggestionApplyMessage(input: {
  taskId: string;
  stepId: string;
  workflowId: string;
  applicationSpec: string;
  proposal?: Record<string, unknown>;
  claimToken: string;
}): string {
  return `[clawmind-task-guard-apply:v1]\n请调用一次 workflow_engine_dispatch，完整参数如下：\n${JSON.stringify({
    command: `apply-suggestion ${input.workflowId}`,
    spec: input.applicationSpec,
    ...(input.proposal ? { proposal: input.proposal } : {}),
    deploy: true,
    taskContext: {
      taskId: input.taskId,
      stepId: input.stepId,
      claimToken: input.claimToken,
    },
  })}`;
}

type SuggestionDiagnosisContext = {
  schemaVersion: "task-guard-diagnosis-context/v1";
  readOnly: true;
  diagnoses: Array<{
    diagnosisId: string;
    analysisId?: string;
    flowIds: string[];
    nodeId: string | null;
    failureSignature: string;
    failureMode: string | null;
    conclusion: string;
    problemSources: Array<{ eventId: string; eventType: string; summary: string }>;
  }>;
};

function storedStringArray(value: string | null | undefined): string[] {
  if (!value) return [];
  try {
    const parsed = JSON.parse(value) as unknown;
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === "string" && Boolean(item.trim()))
      : [];
  } catch {
    return [];
  }
}

async function buildSuggestionDiagnosisContext(
  suggestions: EvolveSuggestionRow[],
  workflowEvolutionRepo: WorkflowEvolutionRepository | null,
  repo: EvolveRepository,
): Promise<SuggestionDiagnosisContext | undefined> {
  const diagnosisIds = [...new Set(suggestions.flatMap((suggestion) => storedStringArray(suggestion.source_diagnosis_ids)))]
    .slice(-8);
  if (diagnosisIds.length === 0) return undefined;

  try {
    const projected = workflowEvolutionRepo
      ? (await workflowEvolutionRepo.listProjectedDiagnoses({
          workflowId: suggestions[0]?.workflow_id,
          limit: 200,
        })).rows
      : [];
    const projectedById = new Map(projected.flatMap((item) => {
      const diagnosisId = typeof item.diagnosis_id === "string" ? item.diagnosis_id : "";
      return diagnosisId ? [[diagnosisId, item] as const] : [];
    }));
    const selectedProjected = diagnosisIds.flatMap((diagnosisId) => {
      const item = projectedById.get(diagnosisId);
      return item ? [item] : [];
    });
    const citedEventIds = selectedProjected.flatMap((item) => Array.isArray(item.evidence_event_ids)
      ? item.evidence_event_ids.filter((eventId): eventId is string => typeof eventId === "string")
      : []);
    const evidenceRows = workflowEvolutionRepo
      ? await workflowEvolutionRepo.listEvidenceByEventIds(citedEventIds.slice(0, 40))
      : [];
    const evidenceById = new Map(evidenceRows.map((row) => [row.event_id, row]));
    const diagnoses: SuggestionDiagnosisContext["diagnoses"] = [];

    for (const diagnosisId of diagnosisIds) {
      const item = projectedById.get(diagnosisId);
      if (item) {
        const flowIds = Array.isArray(item.flow_ids)
          ? item.flow_ids.filter((flowId): flowId is string => typeof flowId === "string").slice(0, 10)
          : typeof item.flow_id === "string" ? [item.flow_id] : [];
        const eventIds = Array.isArray(item.evidence_event_ids)
          ? item.evidence_event_ids.filter((eventId): eventId is string => typeof eventId === "string").slice(0, 5)
          : [];
        diagnoses.push({
          diagnosisId,
          ...(typeof item.analysis_id === "string" ? { analysisId: item.analysis_id } : {}),
          flowIds,
          nodeId: typeof item.node_id === "string" ? item.node_id : null,
          failureSignature: String(item.failure_signature ?? "").slice(0, 512),
          failureMode: typeof item.failure_mode === "string" ? item.failure_mode : null,
          conclusion: String(item.reasoning ?? item.failure_signature ?? "").slice(0, 1_000),
          problemSources: presentEvidence(eventIds, evidenceById).map((source) => ({
            eventId: source.eventId,
            eventType: source.eventType,
            summary: source.summary,
          })),
        });
        continue;
      }

      const legacy = await repo.findDiagnosis(diagnosisId);
      if (!legacy) continue;
      diagnoses.push({
        diagnosisId,
        flowIds: [legacy.flow_id].filter(Boolean).slice(0, 10),
        nodeId: legacy.node_id,
        failureSignature: legacy.failure_signature,
        failureMode: legacy.failure_mode,
        conclusion: (legacy.error_text || legacy.failure_signature).slice(0, 1_000),
        problemSources: [],
      });
    }

    return diagnoses.length > 0
      ? { schemaVersion: "task-guard-diagnosis-context/v1", readOnly: true, diagnoses }
      : undefined;
  } catch (error) {
    console.warn(`[task-guard] suggestion diagnosis context unavailable: ${error instanceof Error ? error.message : String(error)}`);
    return undefined;
  }
}

function diffSuggestionProposals(previous: Record<string, unknown>, current: Record<string, unknown>): Record<string, unknown> {
  const operations = (value: Record<string, unknown>) => Array.isArray(value.operations)
    ? value.operations.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object" && !Array.isArray(item))
    : [];
  const key = (item: Record<string, unknown>) => `${String(item.nodeId ?? "")}\u0000${String(item.path ?? "")}`;
  const before = new Map(operations(previous).map((item) => [key(item), item]));
  const after = new Map(operations(current).map((item) => [key(item), item]));
  return {
    added: [...after].filter(([operationKey]) => !before.has(operationKey)).map(([, item]) => item),
    changed: [...after].filter(([operationKey, item]) => before.has(operationKey) && JSON.stringify(before.get(operationKey)) !== JSON.stringify(item)).map(([, item]) => item),
    removed: [...before].filter(([operationKey]) => !after.has(operationKey)).map(([, item]) => item),
  };
}



function buildRunAnalysisMessage(input: {
  analysisId: string;
  flowId: string;
}): string {
  return [
    `ClawWeb 发起了一个运行日志进化分析任务，请使用你的 workflow_engine_dispatch 工具处理。`,
    ``,
    `请调用 workflow_engine_dispatch，command 必须精确为：`,
    `analyze ${input.flowId} --analysis-id ${input.analysisId}`,
    ``,
    `分析结果和任务终态由插件通过签名内部 API 自动回写。不要自行 curl/fetch，也不要额外发送 HTTP 报告。`,
  ].join("\n");
}
/** Every run an analysis covers: its declared scope (scope_json.flowIds) plus its
 * own flow_id. A run-set read must be readable in full before any part returns. */
function analysisDeclaredFlowIds(analysis: { scope_json: string; flow_id: string | null }): string[] {
  const ids = new Set<string>();
  if (analysis.flow_id) ids.add(analysis.flow_id);
  try {
    const scope = JSON.parse(analysis.scope_json) as { flowIds?: unknown };
    if (Array.isArray(scope.flowIds)) for (const id of scope.flowIds) if (typeof id === "string" && id) ids.add(id);
  } catch { /* legacy scope without flowIds: fall back to flow_id */ }
  return [...ids];
}

/** A frozen group-repair selection is readable only when every candidate source
 * flow is inside the caller's readable run set; a mixed selection would disclose
 * another Bot's proposals/flow ids, so it is rejected in full. */
function repairSelectionFullyReadable(selection: unknown, readableFlows: ReadonlySet<string>): boolean {
  const candidates = (selection as { candidates?: unknown } | null | undefined)?.candidates;
  if (!Array.isArray(candidates) || candidates.length === 0) return false;
  return candidates.every(candidate => {
    const sources = (candidate as { sources?: unknown } | null | undefined)?.sources;
    return Array.isArray(sources) && sources.length > 0
      && sources.every(source => typeof (source as { flowId?: unknown } | null | undefined)?.flowId === "string"
        && readableFlows.has((source as { flowId: string }).flowId));
  });
}

export function createEvolveRouter(repo: EvolveRepository | null, deps: EvolveRouterDeps = {}): Router {
  const router = Router();
  const db = deps.db;
  const workflowEvolutionRepo = db ? new WorkflowEvolutionRepository(db) : null;
  const dispatch = deps.dispatch ?? dispatchEvolveCommand;
  const dispatchTaskLogArchive = deps.dispatchTaskLogArchive ?? dispatchEvolveTaskLogArchive;
  const cancelExecution = deps.cancelExecution ?? cancelEvolveExecution;
  async function stopCurrent(repo: EvolveRepository, task: EvolveTaskRow, step: EvolveStepRow, reason: string, actor?: string) {
    const taskId = task.task_id, stepId = step.step_id;
    await repo.updateStepStatus(stepId, {
      status: "canceled",
      errorCode: "USER_CANCELED",
      errorMessage: reason,
      retryable: true,
      auditActorId: actor,
    });
    let cancellation: {
      status: "not_required" | "remote_stopped" | "remote_stop_failed";
      transport?: string;
      error?: string;
      auditError?: string;
    } = { status: "not_required" };
    if (step.status === "dispatched" || step.status === "running") {
      const runtime = await repo.resolveEvolveBotRuntime(task.user_id, task.bot_id, taskBotEnv(task));
      let remoteCancellation: {
        status: "remote_stopped" | "remote_stop_failed";
        transport?: string;
        error?: string;
      };
      try {
        const result = await cancelExecution({
          taskId, stepId, stepType: step.step_type, userId: task.user_id, botId: task.bot_id,
          sessionId: step.bot_session_id,
          platformResponse: parseJson(step.bot_response_json), runtime,
          command: step.command,
          agentMessageOnly: coreStageRequiresAgentMessage(task, step.step_type),
        });
        remoteCancellation = { status: "remote_stopped", transport: result.transport };
      } catch (error) {
        remoteCancellation = {
          status: "remote_stop_failed",
          error: (error instanceof Error ? error.message : String(error)).slice(0, 500),
        };
      }
      cancellation = remoteCancellation;
      try {
        await repo.recordCancellationAttempt(stepId, remoteCancellation);
      } catch (error) {
        cancellation.auditError = (error instanceof Error ? error.message : String(error)).slice(0, 500);
        console.error(`[evolve] failed to persist cancellation audit for ${taskId}/${stepId}: ${cancellation.auditError}`);
      }
    }
    return cancellation;
  }
  const observe = (store: EvolveRepository, task: EvolveTaskRow, d: Delegation, launch?: () => Promise<void>) =>
    watchDelegation(store, task.task_id, d, async step => {
      await stopCurrent(store,task,step,"RSI Run ended",task.created_by);
    },launch);
  if (repo && callbackConfigured()) {
    void repo.listTasks(200).then(async tasks => {
      for (const task of tasks) {
        if (!task.task_id.startsWith("EV-RSI-")) continue;
        const d = (parseJson(task.config_json) as {rsiDelegate?: Delegation} | null)?.rsiDelegate;
        if (!d || d.deadline < Date.now()/1000) continue;
        if (!(await repo.listSteps(task.task_id)).length) {
          await repo.updateTaskState({taskId:task.task_id,status:"failed",errorMessage:"Interrupted before first dispatch"});
        }
        observe(repo,task,d);
      }
    }).catch(() => console.warn("[rsi] recovery unavailable"));
  }
  const improvementRepo = deps.improvementRepo ?? null;
  const taskSourceService = deps.taskSourceService ?? null;
  const benchDomainRepo = deps.benchDomainRepo ?? null;
  const benchTemplateRepo = deps.benchTemplateRepo ?? null;
  const benchRunRepo = deps.benchRunRepo ?? null;
  const unavailableArtifactStore = new UnavailableObjectStore();
  const skillPackages = deps.skillPackages ?? new SkillPackageStorage(undefined, deps.artifactStore, deps.artifactUrlStore);
  const artifactStore = deps.artifactStore ?? unavailableArtifactStore;
  const artifactUrlStore = deps.artifactUrlStore ?? deps.artifactStore ?? unavailableArtifactStore;
  const aisArtifactUrlStore = deps.aisArtifactUrlStore ?? artifactUrlStore;
  const botWorkflowPermissionRepo = deps.botWorkflowPermissionRepo ?? null;
  const hostLocalSkills = deps.hostLocalSkills ?? null;
  const stageSkillRepo = deps.stageSkillRepo ?? null;
  const skillAssetRepo = deps.skillAssetRepo ?? null;
  const runAnalysisStarter = deps.runAnalysisStarter
    ?? (repo && db ? createRunAnalysisStarter({ repo, db, dispatch }) : null);
  const modelConfig = deps.modelConfig ?? { defaultModel: "", models: [] };
  const { canReadTask, canManageTask, canManageTaskLogs, teamSpaceIds } = createEvolveTaskAccess({
    spaces: deps.hostSpaces, resolveUserId: resolveRequestUserId,
  });

  const materials = new ReferenceMaterials(artifactStore, artifactUrlStore);
  router.use(createReferenceMaterialsRouter({ repo, materials, actor: resolveRequestUserId, canRead: canReadTask }));

  router.use((req, res, next) => {
    if (!deps.capabilities) { next(); return; }
    const skillPath = /^\/(?:skill-assets|skill-events|skill-task-defaults|spaces)(?:\/|$)/i.test(req.path);
    const stagePath = /^\/(?:stage-skills|stage-developments|stage-catalog)(?:\/|$)/i.test(req.path);
    if ((skillPath && !deps.capabilities?.skillManagement) || (stagePath && !deps.capabilities?.stageCustomization)) {
      res.status(404).json({ code: "EVOLVE_CAPABILITY_UNAVAILABLE", error: "当前宿主未启用此能力" }); return;
    }
    next();
  });

  router.get("/capabilities", (_req, res) => {
    res.json(deps.capabilities ?? { skillManagement: false, stageCustomization: false });
  });

  router.get("/model-options", (_req, res) => {
    res.json(modelConfig);
  });

  router.get("/task-definitions", (_req, res) => {
    res.json({
      tasks: Object.values(EVOLVE_TASK_REGISTRY).map((definition) => ({
        type: definition.type,
        label: definition.label,
        nodes: definition.nodes.map((key) => ({ ...EVOLVE_NODE_REGISTRY[key] })),
      })),
      variants: {
        insight_improvement: taskNodeKeys("full", "insight_improvement").map((key) => ({ ...EVOLVE_NODE_REGISTRY[key] })),
      },
    });
  });

  router.post("/benches", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !benchDomainRepo || !benchTemplateRepo) {
      res.status(503).json({ error: "Bench 或 Evolve 数据库不可用" }); return;
    }
    const {
      taskName, remark, userId, botId, botEnv, benchDomainId, templateName = "", templateVersion = null,
      model, suite = "all", scene = "claw-evolve-bench", judge,
      openclawExecutionMode: rawOpenClawExecutionMode,
      nodeCommandYamls, forceMessage: rawForceMessage, runtimeMaintenance: rawRuntimeMaintenance,
    } = req.body ?? {};
    if (!String(taskName ?? "").trim() || !userId || !botId || !String(benchDomainId ?? "").trim()) {
      res.status(400).json({ error: "taskName、userId、botId、benchDomainId 为必填项" }); return;
    }
    if (String(taskName).trim().length > 128 || String(remark ?? "").length > 1000) {
      res.status(400).json({ error: "任务名称不能超过128字，备注不能超过1000字" }); return;
    }
    const ownerUserId = String(userId);
    const actorUserId = resolveRequestUserId(req);
    if (!actorUserId) { res.status(401).json({ error: "无法识别当前登录用户" }); return; }
    if (actorUserId !== ownerUserId && !teamclawScope(req)) {
      res.status(403).json({ error: "Bench 任务只能在当前登录用户空间发起" }); return;
    }
    if (await rejectUnsupportedBotEngine(repo, res, ownerUserId, String(botId), String(botEnv ?? ""))) return;
    const domainOwner = teamclawScope(req) ? String(req.body.benchDomainOwnerUserId ?? ownerUserId) : ownerUserId;
    const selectedDomainId = String(benchDomainId).trim();
    const domain = await benchDomainRepo.findByOwnerAndDomainId(domainOwner, selectedDomainId);
    if (!domain || domain.status !== "active") {
      res.status(422).json({ error: "Bench Domain 不存在、无权访问或已归档" }); return;
    }
    const templates = await benchTemplateRepo.listAll({ ownerUserId: domainOwner, domainId: selectedDomainId });
    const requestedTemplateName = String(templateName).trim();
    const selectedTemplates = requestedTemplateName
      ? templates.filter((item) => item.template_name === requestedTemplateName)
      : templates.filter((item) => item.status === "published" && item.published_version != null);
    if (!selectedTemplates.length || (requestedTemplateName
      && selectedTemplates.some((item) => item.status !== "published" || item.published_version == null))) {
      res.status(422).json({ error: "所选 Bench Domain/Template 必须至少包含一个已发布模板" }); return;
    }
    if (templateVersion != null && (!Number.isSafeInteger(Number(templateVersion)) || Number(templateVersion) < 1)) {
      res.status(400).json({ error: "templateVersion 必须是正整数" }); return;
    }
    if (String(templateName).trim() && templateVersion != null
      && Number(templateVersion) !== selectedTemplates[0]?.published_version) {
      res.status(422).json({ error: "templateVersion 必须是当前 published version" }); return;
    }
    let nodeCommands: NodeCommandYamls;
    try { nodeCommands = parseNodeCommandYamls(nodeCommandYamls, [...taskNodeKeys("bench")]); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const taskId = evolveTaskId();
    const stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const forceMessage = rawForceMessage === true;
    const runtimeMaintenance = rawRuntimeMaintenance !== false;
    let openclawExecutionMode: "local" | "gateway";
    try { openclawExecutionMode = resolveOpenClawExecutionMode(rawOpenClawExecutionMode); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const dispatchMode = await repo.resolveBotDispatchMode(ownerUserId, String(botId), String(botEnv ?? ""));
    const judgeInput = isRecord(judge) ? judge : {};
    if ("apiKey" in judgeInput || "apiKeyRef" in judgeInput || "baseUrlRef" in judgeInput) {
      res.status(400).json({ error: "judge credential 由服务端环境配置，不能从请求传入" }); return;
    }
    const requestedModel = String(model ?? "").trim() || modelConfig.defaultModel;
    safeBenchCommandValue("model", requestedModel);
    const defaultBenchCommand = `${defaultNodeCommand("bench")}`
      .replace("--suite all", `--suite ${safeBenchCommandValue("suite", suite)}`);
    const benchCommand = nodeCommands.bench ?? defaultBenchCommand;
    const commandModel = readNodeCommandOption(benchCommand, "model") ?? requestedModel;
    const commandSuite = readNodeCommandOption(benchCommand, "suite") ?? String(suite);
    const commandJudge = readNodeCommandOption(benchCommand, "judge")
      ?? (typeof judge === "string" ? judge : (nonEmptyString(judgeInput.model) ? String(judgeInput.model) : ""));
    for (const [name, value] of [["model", commandModel], ["suite", commandSuite], ["judge", commandJudge]] as const) {
      if (value) safeBenchCommandValue(name, value);
    }
    const bench = {
      domainId: selectedDomainId, ownerUserId: domainOwner,
      templateName: String(templateName).trim(),
      templateVersion: templateVersion == null ? null : Number(templateVersion),
      model: commandModel, suite: commandSuite, scene: String(scene),
      judge: {
        model: commandJudge,
        baseUrlRef: "env:CLAWBENCH_JUDGE_BASE_URL",
        apiKeyRef: "env:CLAWBENCH_JUDGE_API_KEY",
      },
    };
    const config = {
      bench, versionPolicy: { policy: "warn" }, reportConfig: { enabled: true },
      nodeCommands: { bench: benchCommand }, dispatchMode, forceMessage, runtimeMaintenance, clawwebUrl, openclawExecutionMode, botEnv: String(botEnv ?? ""),
      pinnedTemplates: selectedTemplates.map((item) => ({
        templateName: item.template_name, templateVersion: item.published_version,
      })),
    };
    const template = config.nodeCommands.bench;
    let command: string;
    try {
      const systemArgs: Array<[string, string | number]> = [
        ["task-id", taskId], ["step-id", stepId],
        ["domain-id", safeBenchCommandValue("domainId", selectedDomainId)],
        ["owner-id", safeBenchCommandValue("ownerId", domainOwner)],
        ["scene", safeBenchCommandValue("scene", scene)],
        ["clawweb-url", clawwebUrl],
        ["openclaw-execution-mode", openclawExecutionMode],
      ];
      if (commandModel && !readNodeCommandOption(template, "model")) {
        systemArgs.push(["model", safeBenchCommandValue("model", commandModel)]);
      }
      if (requestedTemplateName) systemArgs.push(["template-name", safeBenchCommandValue("templateName", requestedTemplateName)]);
      if (selectedTemplates.length === 1) systemArgs.push(["template-version", Number(selectedTemplates[0].published_version)]);
      if (bench.judge.model && !readNodeCommandOption(template, "judge")) {
        systemArgs.push(["judge", safeBenchCommandValue("judge", bench.judge.model)]);
      }
      command = renderCommand(template, { domainId: selectedDomainId }, systemArgs);
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    await repo.createTask({
      taskId, taskType: "bench", userId: ownerUserId, botId: String(botId),
      taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null,
      configJson: JSON.stringify(teamclawTaskConfig(req, config)), createdBy: String(req.header("X-User-Id") || ownerUserId),
    });
    const step = await repo.createStep({ stepId, taskId, stepType: "bench", stepNo: 1, command });
    const runtime = await repo.resolveEvolveBotRuntime(ownerUserId, String(botId), String(botEnv ?? ""));
    await startInitialEvolveStep({
      repo, dispatch,
      task: { task_id: taskId, user_id: ownerUserId, bot_id: String(botId) },
      businessStep: step, runtime, clawwebUrl,
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      businessDispatch: {
        taskId, stepId, stepType: "bench", userId: ownerUserId,
        botId: String(botId), command, mode: dispatchMode,
        callbackUrl: botCallbackUrl(req, taskId, stepId), runtime, forceMessage, runtimeMaintenance,
      },
    });
    const task = await repo.findTask(taskId);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.post(["/diagnoses", "/tasks"], asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const materialUploadId = req.body?.referenceMaterialsUploadId;
    if (materialUploadId !== undefined) {
      if (typeof materialUploadId !== "string" || req.body?.input != null || req.body?.improvementId != null
        || !["full", "hardening"].includes(req.body?.taskType)) {
        res.status(422).json({ error: "参考材料仅支持 Bot 自进化、Skill 优化与 Skill 加固任务" }); return;
      }
      if (!resolveRequestUserId(req)) { res.status(401).json({ error: "请先登录再绑定参考材料" }); return; }
    }
    if (req.body?.input != null || (req.body?.taskType != null && !["diagnose", "hardening", "full"].includes(req.body.taskType))) {
      res.status(400).json({ error: "不支持的进化任务类型或输入" }); return;
    }
    const {
      taskType: requestedTaskType, taskName, remark, userId, botId, botEnv: rawBotEnv,
      apiKey: rawApiKey, judgeBackend: rawJudgeBackend,
      model = "", diagnoseIntent: rawDiagnoseIntent, maxSessions: rawMaxSessions = 10, maxRounds = 3,
      startDate, endDate, goal: rawGoal, inputMode: rawInputMode, nodeCommandYamls,
      sessionSource: rawSessionSource, sessionFilter: rawSessionFilter, sessionIds: rawSessionIds,
      forceMessage: rawForceMessage, runtimeMaintenance: rawRuntimeMaintenance,
      openclawExecutionMode: rawOpenClawExecutionMode,
      improvementId: rawImprovementId, improvementRequestId: rawImprovementRequestId,
      targetSkillAssetId: rawTargetSkillAssetId,
      stageExtensions: rawStageExtensions,
      stageSelection: rawStageSelection,
    } = req.body ?? {};
    const taskType = requestedTaskType === "hardening" ? "hardening"
      : requestedTaskType === "full" ? "full" : "diagnose";
    let inputMode = taskType === "full" ? String(rawInputMode ?? "diagnose_goal") : "diagnose_goal";
    if (!new Set(["diagnose_goal", "direct_goal"]).has(inputMode)) {
      res.status(400).json({ error: "inputMode 必须是 diagnose_goal 或 direct_goal" }); return;
    }
    const targetSkillAssetId = String(rawTargetSkillAssetId ?? "").trim();
    if (deps.capabilities && ((targetSkillAssetId && !deps.capabilities.skillManagement)
      || ((taskType === "hardening" || hasEnabledStageExtensions(rawStageExtensions)) && !deps.capabilities.stageCustomization))) {
      res.status(404).json({ code: "EVOLVE_CAPABILITY_UNAVAILABLE", error: "当前宿主未启用此能力" }); return;
    }
    let botEnv = rawBotEnv;
    if (targetSkillAssetId && skillAssetRepo) {
      const asset = await skillAssetRepo.findAsset(targetSkillAssetId);
      if (asset?.bot_env) {
        if (botEnv && String(botEnv).trim().toLowerCase() !== asset.bot_env) {
          res.status(409).json({ error: "任务 Bot 环境与登记 Skill 不一致" }); return;
        }
        botEnv = asset.bot_env;
      }
    }
    const skillDiagnosis = Boolean(targetSkillAssetId) && taskType === "diagnose";
    let goal: string;
    try {
      goal = taskType === "full" || taskType === "hardening" ? normalizeEvolutionGoal(rawGoal) : "";
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const flow = taskType === "hardening" ? skillHardeningFlow : resolveEvolutionFlow(Boolean(targetSkillAssetId));
    const flowStartInput = {
      taskType,
      inputMode,
      goal,
      hasTargetSkill: Boolean(targetSkillAssetId),
    } as const;
    let stageSelection: FrozenStageSelection;
    try {
      // Preserve the existing Diagnose flow (optional Plan, no Optimize),
      // independently of whether its target is a frozen Skill or the Bot.
      stageSelection = (skillDiagnosis ? resolveEvolutionFlow(false) : flow)
        .resolveSelection(flowStartInput, rawStageSelection);
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    inputMode = stageSelection.diagnose ? "diagnose_goal" : "direct_goal";
    const requiresDiagnose = stageSelection.diagnose;
    if (taskType === "hardening" && !targetSkillAssetId) {
      res.status(400).json({ error: "Skill 加固任务必须选择待加固 Skill" }); return;
    }
    let sessionFilter;
    try {
      if (!requiresDiagnose && rawSessionFilter != null) {
        throw new Error("当前任务不包含 Diagnose 节点，不能设置 sessionFilter");
      }
      sessionFilter = requiresDiagnose
        ? normalizeDiagnoseSessionFilter(rawSessionFilter)
        : undefined;
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    let sessionSourceMode = rawSessionSource == null || rawSessionSource === "local"
      ? "local"
      : rawSessionSource === "service_export" ? "service_export" : null;
    if (requiresDiagnose && !sessionSourceMode) {
      res.status(400).json({ error: "sessionSource 必须是 local 或 service_export" }); return;
    }
    let sessionIds: string[];
    try { sessionIds = normalizeSessionIds(rawSessionIds, sessionSourceMode, requiresDiagnose); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    if (taskType === "full" && stageSelection.plan && !goal) {
      res.status(400).json({ error: "启用 Plan 时必须提供非空 goal" }); return;
    }
    const improvementIdRaw = String(rawImprovementId ?? "").trim();
    const improvementId = improvementIdRaw ? Number(improvementIdRaw) : null;
    const forceMessage = rawForceMessage === true;
    let openclawExecutionMode: "local" | "gateway";
    try { openclawExecutionMode = resolveOpenClawExecutionMode(rawOpenClawExecutionMode); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const runtimeMaintenance = rawRuntimeMaintenance !== false;
    const improvementRequestId = String(rawImprovementRequestId ?? "").trim();
    const apiKey = String(rawApiKey ?? "").trim();
    let judgeBackend: "subagent" | "api";
    try {
      judgeBackend = requiresDiagnose ? resolveDiagnoseJudgeBackend(rawJudgeBackend, apiKey) : "subagent";
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    if (!String(taskName ?? "").trim() || !userId || !botId) {
      res.status(400).json({ error: "taskName、userId、botId 为必填项" }); return;
    }
    if (requiresDiagnose && judgeBackend === "api" && !apiKey) {
      res.status(400).json({ error: "API Judge 模式必须提供 apiKey" }); return;
    }
    if (String(taskName).trim().length > 128 || String(remark ?? "").length > 1000) {
      res.status(400).json({ error: "任务名称不能超过128字，备注不能超过1000字" }); return;
    }
    const requestedDiagnoseModel = String(model ?? "").trim();
    const diagnoseModel = requestedDiagnoseModel || modelConfig.defaultModel;
    const requiresModel = taskType === "hardening"
      || requiresDiagnose || (taskType === "full" && inputMode === "direct_goal");
    if (requiresModel && (!diagnoseModel.trim() || diagnoseModel.length > 128 || /[\0\r\n\s]/.test(diagnoseModel))) {
      res.status(400).json({ error: "model 必须是 1 到 128 字符且不能包含空白字符" }); return;
    }
    if (requiresDiagnose && judgeBackend === "api" && !requestedDiagnoseModel) {
      res.status(400).json({ error: "API Judge 模式必须显式指定 model" }); return;
    }
    const rounds = Number(maxRounds);
    const maxSessions = Number(rawMaxSessions);
    let diagnoseIntent: string;
    try {
      diagnoseIntent = requiresDiagnose ? normalizeDiagnoseIntent(rawDiagnoseIntent) : "";
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    if (taskType === "full" && (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 100)) {
      res.status(400).json({ error: "maxRounds 必须是 1 到 100 的整数" }); return;
    }
    if (requiresDiagnose && (!Number.isSafeInteger(maxSessions) || maxSessions < 1 || maxSessions > 1000)) {
      res.status(400).json({ error: "maxSessions 必须是 1 到 1000 的整数" }); return;
    }
    if (
      improvementIdRaw
      && (!/^\d+$/.test(improvementIdRaw) || !Number.isSafeInteger(Number(improvementId)) || Number(improvementId) <= 0)
    ) {
      res.status(400).json({ error: "improvementId 必须是正整数" }); return;
    }
    if (improvementRequestId && improvementId === null) {
      res.status(400).json({ error: "improvementRequestId 必须与 improvementId 一起提供" }); return;
    }
    let stageExtensions: FrozenTaskStageExtensions;
    try {
      const actorId = resolveRequestUserId(req) ?? String(userId);
      const spaces = rawStageExtensions == null ? [] : await deps.hostSpaces?.listAccessibleSpaces({ identity: {
        userId: actorId, authorization: req.header("Authorization"), cookie: req.header("Cookie"),
        referer: req.header("Referer") || undefined,
        origin: req.header("Origin") || undefined,
      } }) ?? [];
      stageExtensions = await resolveFrozenStageExtensions(
        rawStageExtensions,
        actorId,
        stageSkillRepo,
        Boolean(targetSkillAssetId),
        spaces,
      );
    } catch (error) {
      res.status((error as { status?: number })?.status === 403 ? 403 : 422)
        .json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    for (const stage of ["diagnose", "hardening", "plan", "optimize"] as const) {
      if (!stageSelection[stage] && Object.values(stageExtensions[stage] ?? {})
        .some((binding) => binding?.enabled === true)) {
        res.status(422).json({ error: `${findOfficialStage(stage)?.name ?? stage}已关闭，不能启用该 Stage 的自定义实现` }); return;
      }
    }
    if ((targetSkillAssetId || hasEnabledStageExtensions(stageExtensions)) && requiresDiagnose
      && judgeBackend === "api" && stageExtensions.diagnose?.replace?.enabled !== true) {
      res.status(422).json({
        error: "启用 Stage 扩展或 Skill 候选隔离时，诊断暂只支持 Agent Judge；也可使用诊断整体替换实现",
      }); return;
    }
    if (await rejectUnsupportedBotEngine(repo, res, String(userId), String(botId), String(botEnv ?? ""))) return;
    const targetRuntime = await repo.resolveEvolveBotRuntime(String(userId), String(botId), String(botEnv ?? ""));
    const serviceRuntimeSelected = targetRuntime?.botType?.toLowerCase() === "service";
    if (requiresDiagnose && serviceRuntimeSelected) sessionSourceMode = "service_export";
    if (sessionIds.length && sessionSourceMode !== "local") {
      res.status(400).json({ error: "非空 sessionIds 当前仅支持 local；所选服务态 Bot 使用 service_export" }); return;
    }
    if (requiresDiagnose && sessionSourceMode === "service_export"
      && !serviceRuntimeSelected && !targetRuntime?.hasServiceBot) {
      res.status(422).json({
        code: "SERVICE_SESSION_SOURCE_UNAVAILABLE",
        error: "所选草稿 Bot 没有可导出的服务态 Session",
      });
      return;
    }
    if (requiresDiagnose && judgeBackend === "api"
      && targetRuntime?.provider?.toLowerCase() === "arca") {
      res.status(422).json({
        code: "ARCA_API_JUDGE_UNSUPPORTED",
        error: "ARCA 模式只支持 Agent Judge，不支持传入 API Key",
      });
      return;
    }
    let improvementActorUserId: string | null = null;
    if (improvementId !== null) {
      if (taskType !== "diagnose") {
        res.status(400).json({ error: "改进项当前只能用于发起诊断任务" }); return;
      }
      if (!improvementRequestId) {
        res.status(400).json({ error: "从改进项发起诊断时 improvementRequestId 为必填项" }); return;
      }
      if (improvementRequestId.length > 128) {
        res.status(400).json({ error: "请求幂等键过长" }); return;
      }
      if (!improvementRepo) {
        res.status(503).json({ error: "改进项服务不可用" }); return;
      }
      improvementActorUserId = resolveRequestUserId(req);
      if (!improvementActorUserId) {
        res.status(401).json({ error: "无法识别当前登录用户" }); return;
      }
      const improvement = await improvementRepo.findItem(improvementActorUserId, improvementId);
      if (!improvement) {
        res.status(404).json({ error: "改进项不存在" }); return;
      }
      const botOwnerUserId = improvement.bot_owner_user_id || improvement.owner_user_id;
      if (String(userId) !== botOwnerUserId) {
        res.status(403).json({ error: "进化任务用户空间必须与改进项的 Bot Owner 一致" }); return;
      }
      if (improvement.bot_id !== String(botId)) {
        res.status(422).json({ error: "目标 Bot 与改进项不一致" }); return;
      }
      const existingLink = await improvementRepo.findEvolveLinkByRequest(improvementId, improvementRequestId);
      if (existingLink) {
        const existingTask = await repo.findTask(existingLink.evolve_task_id);
        if (!existingTask) {
          res.status(409).json({ error: "改进项已关联进化任务，但任务记录不存在" }); return;
        }
        res.json({
          ...publicTask(
            existingTask as unknown as Record<string, unknown>,
            await repo.listSteps(existingTask.task_id),
          ),
          idempotent: true,
        });
        return;
      }
      const improvementStatus = improvement.status.toUpperCase();
      if (improvementStatus !== "ACTIVE") {
        const message = improvementStatus === "IN_PROGRESS"
          ? "改进项已在处理中，请查看已有进化任务"
          : improvementStatus === "ARCHIVED"
            ? "改进项已废弃，请先恢复处理"
            : improvementStatus === "RESOLVED"
              ? "改进项已处理完成，无需再次发起诊断"
              : `改进项当前状态不允许发起诊断: ${improvementStatus}`;
        res.status(409).json({ code: "IMPROVEMENT_STATE_CONFLICT", error: message }); return;
      }
    }
    const rsiTaskId: string | undefined = res.locals.rsiTaskId;
    const taskId = rsiTaskId ?? evolveTaskId();
    const stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const enabledNodeKeys = (["diagnose", "hardening", "plan", "optimize"] as const)
      .filter((stage) => stageSelection[stage]);
    let nodeCommands: NodeCommandYamls;
    try {
      nodeCommands = parseNodeCommandYamls(
        nodeCommandYamls,
        enabledNodeKeys,
      );
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    if (apiKey && Object.values(nodeCommandYamls ?? {}).some((value) => typeof value === "string" && value.includes(apiKey))) {
      res.status(400).json({ error: "YAML 中不能写入真实 API Key，请使用 {{api_key}} 占位符" }); return;
    }
    if (requiresDiagnose && (startDate || endDate) && (!startDate || !endDate || String(startDate) > String(endDate))) {
      res.status(400).json({ error: "开始和结束日期必须同时提供，且开始日期不能晚于结束日期" }); return;
    }
    const dispatchMode = await repo.resolveBotDispatchMode(String(userId), String(botId), String(botEnv ?? ""));
    const diagnoseTemplate = nodeCommands.diagnose ?? defaultNodeCommand("diagnose");
    let targetSkill: FrozenSkillTarget | undefined;
    if (targetSkillAssetId) {
      if (!skillAssetRepo || !hostLocalSkills || !skillPackages.canWrite) {
        res.status(503).json({ error: "Skill 进化所需的 宿主或版本存储服务不可用" }); return;
      }
      try {
        targetSkill = await freezeSkillTarget({
          taskId,
          ownerUserId: String(userId),
          botId: String(botId),
          botEnv: botEnv || undefined,
          assetId: targetSkillAssetId,
          skillAssetRepo,
          hostLocalSkills,
          hostSpaces: deps.hostSpaces,
          skillPackages,
          identity: {
            userId: resolveRequestUserId(req) ?? String(userId),
            authorization: req.header("Authorization") || undefined,
            cookie: req.header("Cookie") || undefined,
            referer: req.header("Referer") || undefined,
            origin: req.header("Origin") || undefined,
          },
        });
      } catch (error) {
        res.status(Number((error as { status?: unknown })?.status) || 502).json({
          error: `无法从宿主 读取待进化 Skill: ${error instanceof Error ? error.message : String(error)}`,
        }); return;
      }
    }
    let presentation;
    try {
      presentation = resolveTaskHostPresentation(deps.hostExtensions ?? [], { targetSkill, stageExtensions });
    } catch (error) {
      res.status(409).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    let referenceMaterials;
    if (materialUploadId !== undefined) {
      try { referenceMaterials = await materials.bind(resolveRequestUserId(req)!, materialUploadId, taskId); }
      catch (error) { res.status(Number((error as { status?: number }).status) || 503).json({ error: (error as Error).message }); return; }
    }
    const config = {
      ...(referenceMaterials ? { reference_materials: referenceMaterials } : {}),
      flow: freezeEvolutionFlow(flow, stageSelection),
      ...(presentation ? { presentation } : {}),
      ...(taskType === "full" ? { inputMode } : {}),
      ...(requiresModel ? { model: diagnoseModel } : {}),
      ...(requiresDiagnose ? { diagnoseIntent, maxSessions, judgeBackend } : {}),
      ...(requiresDiagnose ? { sessionSource: {
        mode: sessionSourceMode,
        ...(rawSessionIds === undefined ? {} : { session_ids: sessionIds }),
      } } : {}),
      ...(sessionFilter ? { sessionFilter } : {}),
      maxRounds: rounds,
      ...((taskType === "full" || taskType === "hardening") && goal ? { goal } : {}),
      ...(requiresDiagnose && startDate ? { startDate: String(startDate) } : {}),
      ...(requiresDiagnose && endDate ? { endDate: String(endDate) } : {}),
      nodeCommands: {
        ...(requiresDiagnose ? { diagnose: diagnoseTemplate } : {}),
        ...(stageSelection.hardening ? { hardening: nodeCommands.hardening ?? defaultNodeCommand("hardening") } : {}),
        ...(stageSelection.plan ? { plan: nodeCommands.plan ?? defaultNodeCommand("plan") } : {}),
        ...(stageSelection.optimize ? { optimize: nodeCommands.optimize ?? defaultNodeCommand("optimize") } : {}),
      },
      dispatchMode, forceMessage, runtimeMaintenance, clawwebUrl, openclawExecutionMode, botEnv: String(botEnv ?? ""), ...(dispatchMode === "run" ? { lifecycleStage: "draft" } : {}),
      ...(hasEnabledStageExtensions(stageExtensions) ? { stageExtensions } : {}),
      ...(targetSkill ? { targetSkill } : {}),
    };
    const delegation: Delegation | undefined = rsiTaskId ? res.locals.rsiDelegate : undefined;
    if (delegation) Object.assign(config, { rsiDelegate: delegation });
    try {
      await repo.createTask({
        taskId, taskType, userId: String(userId), botId: String(botId),
        taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null,
        configJson: JSON.stringify(teamclawTaskConfig(req, config)), createdBy: improvementActorUserId ?? String(req.header("X-User-Id") || userId),
        auditActorId: improvementActorUserId ?? resolveRequestUserId(req) ?? String(userId),
      });
    } catch (error) {
      // The task primary key serializes concurrent requests; only the creator dispatches.
      const existing = rsiTaskId ? await repo.findTask(rsiTaskId) : null;
      if (!existing) throw error;
      const previous = JSON.parse(existing.config_json);
      if (existing.created_by !== req.header("X-User-Id") || existing.task_name !== taskName || existing.bot_id !== botId || existing.user_id !== userId
          || existing.task_type !== taskType || previous.goal !== config.goal || previous.maxRounds !== rounds) {
        res.status(409).json({ error: "Conflicting RSI task inputs" }); return;
      }
      res.json(publicTask(existing as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
      return;
    }
    if (improvementId !== null && improvementRequestId && improvementActorUserId && improvementRepo) {
      try {
        await improvementRepo.linkEvolveTask({
          improvementId,
          ownerUserId: improvementActorUserId,
          evolveTaskId: taskId,
          requestId: improvementRequestId,
          createdBy: improvementActorUserId,
        });
      } catch (error) {
        await repo.deleteTask(taskId);
        if (isInsightBoundaryError(error) && error.code === "IMPROVEMENT_STATE_CONFLICT") {
          const existingLink = await improvementRepo.findEvolveLinkByRequest(
            improvementId,
            improvementRequestId,
          );
          const existingTask = existingLink
            ? await repo.findTask(existingLink.evolve_task_id)
            : null;
          if (existingTask) {
            res.json({
              ...publicTask(
                existingTask as unknown as Record<string, unknown>,
                await repo.listSteps(existingTask.task_id),
              ),
              idempotent: true,
            });
            return;
          }
          res.status(409).json({ code: error.code, error: error.message }); return;
        }
        throw error;
      }
    }
    const task = await repo.findTask(taskId);
    if (!task || (!stageSkillRepo && (targetSkill || hasEnabledStageExtensions(stageExtensions)))) {
      await repo.deleteTask(taskId);
      res.status(503).json({ error: "Stage 执行服务不可用" }); return;
    }
    const initialStage = flow.firstStage(stageSelection);
    const start = async () => {
      try {
        if (targetSkill) {
          await createSkillLifecycleStep(req, repo, dispatch, task, "prepare", true, targetRuntime);
        } else {
          await scheduleStageCut(req, repo, dispatch, stageSkillRepo, task, initialStage, "start", {
            initial: true,
            runtime: targetRuntime,
            ...(judgeBackend === "api" ? { diagnoseApiKey: apiKey } : {}),
          });
        }
      } catch (error) {
        await repo.updateTaskState({
          taskId,
          status: "failed",
          errorMessage: error instanceof Error ? error.message : String(error),
        });
      }
    };
    if (delegation) {
      res.status(201).json(publicTask(task as unknown as Record<string, unknown>, []));
      observe(repo, task, delegation, start);
      return;
    }
    await start();
    const created = await repo.findTask(taskId);
    res.status(201).json(publicTask(
      created as unknown as Record<string, unknown>,
      await repo.listSteps(taskId),
    ));
  }));

  router.post("/stage-skills/:implementationId/integration-tests", asyncHandler(async (req, res) => {
    if (!repo || !stageSkillRepo) {
      res.status(503).json({ error: "Stage 集成测试服务不可用" }); return;
    }
    const owner = resolveRequestUserId(req);
    const implementation = await stageSkillRepo.findImplementation(String(req.params.implementationId));
    const botId = String(req.body?.botId ?? "").trim();
    if (!owner || !implementation || implementation.owner_user_id !== owner
      || implementation.status === "deleted") {
      res.status(404).json({ error: "Stage Skill 不存在" }); return;
    }
    if (!botId || !isRecord(req.body?.caseInput)) {
      res.status(400).json({ error: "请选择测试 Bot，并按当前 Stage 输入填写测试 Case" }); return;
    }
    if (req.body.targetSkillAssetId != null || req.body.caseInput.target_skill != null) {
      res.status(400).json({ error: "Stage 集成测试不绑定待进化 Skill，请刷新页面后重试" }); return;
    }
    if (["resources", "testSkillFixture", "stageTest"].some((key) =>
      Object.hasOwn(req.body, key) || Object.hasOwn(req.body.caseInput, key))) {
      res.status(400).json({ error: "Stage 测试 fixture 资源只能由平台提供" }); return;
    }
    const stage = findOfficialStage(implementation.stage_key);
    if (!stage) { res.status(409).json({ error: "Stage 定义不存在" }); return; }
    const development = await stageSkillRepo.findDevelopment(implementation.stage_skill_id);
    if (development && (development.owner_user_id !== owner
      || development.stage_key !== implementation.stage_key
      || development.extension_mode !== implementation.extension_mode)) {
      res.status(409).json({ error: "Stage 实现与开发记录不一致" }); return;
    }
    const caseInput: Record<string, unknown> = {
      ...req.body.caseInput,
      ...(implementation.stage_key === "diagnose"
        && !isRecord(req.body.caseInput.session_source)
        ? { session_source: { mode: "local" } }
        : {}),
    };
    try {
      planBusinessContract(implementation.static_validation_json, implementation.stage_key, implementation.extension_mode);
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const requiresSkillTestCandidate = development?.flow_key === "skill_evolution" && implementation.stage_key === "optimize";
    const fixtureVersion = requiresSkillTestCandidate ? 2 : selectStageTestFixtureVersion(
      development?.flow_key, implementation.stage_key, implementation.extension_mode,
    );
    if (implementation.stage_key === "optimize") {
      const plan = findOfficialStage("plan")!;
      const planError = validateJsonSchema(plan.resultSchema, caseInput.plan_result);
      if (planError) {
        res.status(400).json({ error: `测试 Plan 结果不符合协议：${planError}` }); return;
      }
    }
    const inputError = validateJsonSchema(stage.inputSchema, {
      ...caseInput,
      ...(fixtureVersion !== undefined ? { target_skill: stageTestFixturePreviewInput(fixtureVersion) } : {}),
      task: {
        task_id: "stage-test-preview",
        task_type: "stage_test",
        target_bot_id: botId,
      },
    });
    if (inputError) {
      res.status(400).json({ error: `测试 Case 不符合当前 Stage 输入协议：${inputError}` }); return;
    }
    if (isRecord(caseInput.session_source)) {
      const source = caseInput.session_source;
      try {
        const sessionIds = normalizeSessionIds(source.session_ids, source.mode, implementation.stage_key === "diagnose");
        if (Object.hasOwn(source, "session_ids")) caseInput.session_source = { ...source, session_ids: sessionIds };
      } catch (error) {
        res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
      }
    }
    const taskId = evolveTaskId();
    const botEnv = String(req.body?.botEnv ?? "");
    let fixture: FrozenStageTestFixture | undefined;
    if (fixtureVersion !== undefined) {
      if (!skillPackages.canWrite) {
        res.status(503).json({ error: "Stage 测试 fixture 存储不可用" }); return;
      }
      fixture = await freezeStageTestFixture(taskId, skillPackages, fixtureVersion);
    }
    const stageSelection: FrozenStageSelection = {
      diagnose: implementation.stage_key === "diagnose",
      hardening: implementation.stage_key === "hardening",
      plan: implementation.stage_key === "plan",
      optimize: implementation.stage_key === "optimize",
    };
    const planResult = isRecord(caseInput.plan_result) ? caseInput.plan_result : null;
    const benchDomains = requiresSkillTestCandidate
      ? { trainBenchDomainId: `stage_test_${taskId}_train`, testBenchDomainId: `stage_test_${taskId}_test` }
      : planResult && isRecord(planResult.benchDomains) ? planResult.benchDomains : null;
    const testSkill = requiresSkillTestCandidate && fixture ? stageTestFixtureInput(taskId, fixture, skillPackages) : undefined;
    const testTarget: FrozenSkillTarget | undefined = testSkill && fixture ? {
      assetId: testSkill.asset_id, skillId: testSkill.skill_id, name: testSkill.name,
      baseline: { ref: fixture.ref, sha256: fixture.sha256 },
      candidate: { ref: skillPackages.ref(`skills/tasks/${taskId}/candidate/package.zip`) },
    } : undefined;
    const config: ExtendedTaskConfig = {
      stageTest: {
        implementationId: implementation.implementation_id,
        stage: implementation.stage_key,
        mode: implementation.extension_mode,
        ...(development?.flow_key ? { flow: development.flow_key as EvolutionFlowKey } : {}),
        ...(fixture && !requiresSkillTestCandidate ? { fixture } : {}),
        ...(requiresSkillTestCandidate ? { inputFixture: "optimize-v1" as const } : {}),
      },
      stageSelection,
      ...(testTarget ? { targetSkill: testTarget } : {}),
      stageExtensions: {
        [implementation.stage_key]: {
          [implementation.extension_mode]: {
            enabled: true,
            implementationId: implementation.implementation_id,
          },
        },
      },
      caseInput,
      botEnv,
      // Freeze the platform's Optimize command for this new test, as full
      // tasks already do. Omitting it silently selects a different runtime
      // model default; never rewrite an existing task or its recorded steps.
      ...(stageSelection.optimize ? {
        nodeCommands: { optimize: defaultNodeCommand("optimize") },
      } : {}),
      diagnoseIntent: String(caseInput.diagnose_goal ?? ""),
      sessionSource: isRecord(caseInput.session_source) ? caseInput.session_source : { mode: "local" },
      goal: String(caseInput.goal ?? ""),
      maxSessions: 10,
      maxRounds: 1,
      judgeBackend: "subagent",
      ...(modelConfig.defaultModel ? { model: modelConfig.defaultModel } : {}),
      dispatchMode: await repo.resolveBotDispatchMode(owner, botId, botEnv),
      runtimeMaintenance: false,
      clawwebUrl: getClawWebPublicBaseUrl(),
      ...(benchDomains ? {
        trainBenchDomainId: String(benchDomains.trainBenchDomainId ?? ""),
        testBenchDomainId: String(benchDomains.testBenchDomainId ?? ""),
      } : {}),
    };
    await repo.createTask({
      taskId,
      taskType: "stage_test",
      taskName: `${implementation.display_name} 集成测试`,
      userId: owner,
      botId,
      configJson: JSON.stringify(config),
      createdBy: owner,
    });
    if (implementation.stage_key === "plan" && implementation.extension_mode !== "replace"
      && isRecord(caseInput.diagnose_result)) {
      const fixture = await repo.createStep({
        stepId: id("STEP"), taskId, stepType: "diagnose", stepNo: 1,
        command: "stage-test supplied Diagnose result",
      });
      await repo.updateStepStatus(fixture.step_id, {
        status: "succeeded", summary: "使用测试 Case 提供的 Diagnose 结果",
        output: caseInput.diagnose_result,
      });
    }
    if (implementation.stage_key === "optimize" && planResult) {
      const fixture = await repo.createStep({
        stepId: id("STEP"), taskId, stepType: "plan", stepNo: 1,
        command: "stage-test supplied Plan result",
      });
      await repo.updateStepStatus(fixture.step_id, {
        status: "succeeded", summary: "使用测试 Case 提供的 Plan 结果",
        output: planResult,
      });
    }
    await stageSkillRepo.updateIntegrationTest(implementation.implementation_id, taskId, "testing");
    const task = await repo.findTask(taskId);
    if (!task) throw new Error("Stage 集成测试任务创建失败");
    const runtime = await repo.resolveEvolveBotRuntime(owner, botId, botEnv);
    try {
      const step = testTarget
        ? await createSkillLifecycleStep(req, repo, dispatch, task, "prepare", true, runtime)
        : await scheduleStageCut(
          req,
          repo,
          dispatch,
          stageSkillRepo,
          task,
          implementation.stage_key,
          "start",
          { initial: true, roundNo: implementation.stage_key === "optimize" ? 1 : null, runtime },
        );
      if (!step) throw new Error("Stage 集成测试没有可执行步骤");
      res.status(201).json({
        taskId,
        stepId: "step_id" in step ? step.step_id : step.stepId,
      });
    } catch (error) {
      await stageSkillRepo.updateIntegrationTest(implementation.implementation_id, taskId, "test_failed");
      await repo.updateTaskState({
        taskId,
        status: "failed",
        errorMessage: error instanceof Error ? error.message : String(error),
      });
      res.status(502).json({
        error: `Stage 集成测试启动失败: ${error instanceof Error ? error.message : String(error)}`,
        taskId,
      });
    }
  }));

  router.post("/optimizations", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const {
      taskName, remark, userId, botId, botEnv, sourceDiagnosisTaskIds, maxRounds = 3, nodeCommandYamls,
      model,
      forceMessage: rawForceMessage, runtimeMaintenance: rawRuntimeMaintenance,
      openclawExecutionMode: rawOpenClawExecutionMode,
    } = req.body ?? {};
    const sourceIds = Array.isArray(sourceDiagnosisTaskIds)
      ? [...new Set(sourceDiagnosisTaskIds.map(String).filter(Boolean))]
      : [];
    const rounds = Number(maxRounds);
    const forceMessage = rawForceMessage === true;
    let openclawExecutionMode: "local" | "gateway";
    try { openclawExecutionMode = resolveOpenClawExecutionMode(rawOpenClawExecutionMode); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    let nodeCommands: NodeCommandYamls;
    try {
      nodeCommands = parseNodeCommandYamls(nodeCommandYamls, [...taskNodeKeys("optimize")]);
    } catch (error) {
      res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    if (!String(taskName ?? "").trim() || !userId || !botId) {
      res.status(400).json({ error: "taskName、userId、botId 为必填项" }); return;
    }
    if (String(taskName).trim().length > 128 || String(remark ?? "").length > 1000) {
      res.status(400).json({ error: "任务名称不能超过128字，备注不能超过1000字" }); return;
    }
    if (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 100) {
      res.status(400).json({ error: "maxRounds 必须是 1 到 100 的整数" }); return;
    }
    if (!sourceIds.length) {
      res.status(400).json({ error: "诊断进化必须选择一个已完成 Plan 的诊断任务" }); return;
    }
    let selectedModel = String(model ?? "").trim() || modelConfig.defaultModel;
    try { selectedModel = safeBenchCommandValue("model", selectedModel); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    if (await rejectUnsupportedBotEngine(repo, res, String(userId), String(botId), String(botEnv ?? ""))) return;
    let primaryBenchDomains: BenchDomains | null = null;
    for (const [index, sourceTaskId] of sourceIds.entries()) {
      const sourceTask = await repo.findTask(sourceTaskId);
      if (!sourceTask || sourceTask.user_id !== String(userId) || sourceTask.bot_id !== String(botId)) {
        res.status(422).json({ error: `诊断任务不存在或进化对象不一致: ${sourceTaskId}` }); return;
      }
      const sourceSteps = await repo.listSteps(sourceTaskId);
      if (!sourceSteps.some((item) => item.step_type === "diagnose" && item.status === "succeeded")
        || !sourceSteps.some((item) => item.step_type === "plan" && item.status === "succeeded")) {
        res.status(422).json({ error: `诊断任务尚未产出成功的 diagnose 和 plan: ${sourceTaskId}` }); return;
      }
      if (index === 0) {
        const plan = sourceSteps.filter((item) => item.step_type === "plan" && item.status === "succeeded").at(-1);
        const domains = (parseJson(plan?.output_json ?? null) as { benchDomains?: BenchDomains } | null)?.benchDomains;
        if (!domains?.trainBenchDomainId || !domains.testBenchDomainId) {
          res.status(422).json({ error: `主诊断任务 Plan 未上报完整 benchDomains: ${sourceTaskId}` }); return;
        }
        primaryBenchDomains = domains;
      }
    }
    const taskId = evolveTaskId();
    const clawwebUrl = getClawWebPublicBaseUrl();
    const dispatchMode = await repo.resolveBotDispatchMode(String(userId), String(botId), String(botEnv ?? ""));
    const optimizeTemplate = nodeCommands.optimize ?? defaultNodeCommand("optimize");
    await repo.createTask({
      taskId, taskType: "optimize", userId: String(userId), botId: String(botId),
      taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null,
      configJson: JSON.stringify(teamclawTaskConfig(req, {
        sourceDiagnosisTaskIds: sourceIds,
        trainBenchDomainId: primaryBenchDomains?.trainBenchDomainId,
        testBenchDomainId: primaryBenchDomains?.testBenchDomainId,
        model: selectedModel, maxRounds: rounds, dispatchMode, forceMessage, runtimeMaintenance: rawRuntimeMaintenance !== false, clawwebUrl, openclawExecutionMode, botEnv: String(botEnv ?? ""),
        nodeCommands: { optimize: optimizeTemplate },
      })),
      createdBy: String(req.header("X-User-Id") || userId),
    });
    const task = await repo.findTask(taskId);
    if (!task) { res.status(500).json({ error: "创建优化任务失败" }); return; }
    await createOptimizeStep(req, repo, dispatch, task, 1, true);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.post("/bench-optimizations", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !benchDomainRepo || !benchTemplateRepo) {
      res.status(503).json({ error: "Bench 或 Evolve 数据库不可用" }); return;
    }
    const {
      taskName, remark, userId, botId, botEnv, objective, trainBenchDomainId, testBenchDomainId,
      model, maxRounds = 3, nodeCommandYamls, forceMessage: rawForceMessage, runtimeMaintenance: rawRuntimeMaintenance,
      openclawExecutionMode: rawOpenClawExecutionMode,
    } = req.body ?? {};
    const ownerUserId = String(userId ?? "").trim();
    const trainDomainId = String(trainBenchDomainId ?? "").trim();
    const testDomainId = String(testBenchDomainId ?? "").trim();
    const rounds = Number(maxRounds);
    const objectiveText = String(objective ?? "").trim();
    let openclawExecutionMode: "local" | "gateway";
    try { openclawExecutionMode = resolveOpenClawExecutionMode(rawOpenClawExecutionMode); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    if (!String(taskName ?? "").trim() || !ownerUserId || !botId || !objectiveText || !trainDomainId || !testDomainId) {
      res.status(400).json({ error: "taskName、userId、botId、objective、trainBenchDomainId、testBenchDomainId 为必填项" }); return;
    }
    if (Buffer.byteLength(objectiveText, "utf8") > 4096) {
      res.status(400).json({ error: "objective 不能超过 4 KiB" }); return;
    }
    if (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 100) {
      res.status(400).json({ error: "maxRounds 必须是 1 到 100 的整数" }); return;
    }
    let selectedModel = String(model ?? "").trim() || modelConfig.defaultModel;
    try { selectedModel = safeBenchCommandValue("model", selectedModel); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const actorUserId = resolveRequestUserId(req);
    if (!actorUserId) { res.status(401).json({ error: "无法识别当前登录用户" }); return; }
    if (actorUserId !== ownerUserId && !teamclawScope(req)) {
      res.status(403).json({ error: "Bench 进化只能在当前登录用户空间发起" }); return;
    }
    if (await rejectUnsupportedBotEngine(repo, res, ownerUserId, String(botId), String(botEnv ?? ""))) return;
    const trainOwner = teamclawScope(req) ? String(req.body.trainBenchOwnerUserId ?? ownerUserId) : ownerUserId;
    const testOwner = teamclawScope(req) ? String(req.body.testBenchOwnerUserId ?? ownerUserId) : ownerUserId;
    const pinnedDomains: Record<string, Array<{ templateName: string; templateVersion: number }>> = {};
    for (const [domainOwner, domainId] of [[trainOwner,trainDomainId],[testOwner,testDomainId]]) {
      const domain = await benchDomainRepo.findByOwnerAndDomainId(domainOwner, domainId);
      if (!domain || domain.status !== "active") {
        res.status(422).json({ error: `Bench Domain 不存在、无权访问或已归档: ${domainId}` }); return;
      }
      const templates = (await benchTemplateRepo.listAll({ ownerUserId: domainOwner, domainId }))
        .filter((item) => item.status === "published" && item.published_version != null);
      if (!templates.length) {
        res.status(422).json({ error: `Bench Domain 没有已发布模板: ${domainId}` }); return;
      }
      pinnedDomains[teamclawScope(req) ? JSON.stringify([domainOwner,domainId]) : domainId] = templates.map((item) => ({
        templateName: item.template_name, templateVersion: Number(item.published_version),
      }));
    }
    let nodeCommands: NodeCommandYamls;
    try { nodeCommands = parseNodeCommandYamls(nodeCommandYamls, [...taskNodeKeys("bench_optimize")]); }
    catch (error) { res.status(400).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const taskId = evolveTaskId();
    const stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const dispatchMode = await repo.resolveBotDispatchMode(ownerUserId, String(botId), String(botEnv ?? ""));
    const forceMessage = rawForceMessage === true;
    const runtimeMaintenance = rawRuntimeMaintenance !== false;
    const commandTemplate = nodeCommands.bench_plan ?? defaultNodeCommand("bench_plan");
    const optimizeTemplate = nodeCommands.optimize ?? defaultNodeCommand("optimize");
    const commandSystemArgs: Array<[string, string | number]> = [
      ["task-id", taskId], ["step-id", stepId], ["owner-id", ownerUserId],
      ["train-domain-id", trainDomainId], ["test-domain-id", testDomainId],
      ["clawweb-url", clawwebUrl],
      ["openclaw-execution-mode", openclawExecutionMode],
    ];
    if (selectedModel && !readNodeCommandOption(commandTemplate, "model")) {
      commandSystemArgs.push(["model", selectedModel]);
    }
    const command = renderCommand(commandTemplate, {
      train_bench_domain_id: trainDomainId, test_bench_domain_id: testDomainId,
    }, commandSystemArgs);
    await repo.createTask({
      taskId, taskType: "bench_optimize", userId: ownerUserId, botId: String(botId),
      taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null,
      configJson: JSON.stringify(teamclawTaskConfig(req, {
        objective: objectiveText, ownerUserId, trainBenchDomainId: trainDomainId, testBenchDomainId: testDomainId,
        pinnedBenchDomains: pinnedDomains, ...(teamclawScope(req) ? {trainBenchOwnerUserId:trainOwner, testBenchOwnerUserId:testOwner} : {}), model: selectedModel, maxRounds: rounds,
        nodeCommands: {
          bench_plan: commandTemplate,
          optimize: optimizeTemplate,
        },
        dispatchMode, forceMessage, runtimeMaintenance, clawwebUrl, openclawExecutionMode, botEnv: String(botEnv ?? ""),
      })),
      createdBy: actorUserId,
    });
    const step = await repo.createStep({ stepId, taskId, stepType: "bench_plan", stepNo: 1, command });
    const runtime = await repo.resolveEvolveBotRuntime(ownerUserId, String(botId), String(botEnv ?? ""));
    await startInitialEvolveStep({
      repo, dispatch,
      task: { task_id: taskId, user_id: ownerUserId, bot_id: String(botId) },
      businessStep: step, runtime, clawwebUrl,
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      businessDispatch: {
        taskId, stepId, stepType: "bench_plan", userId: ownerUserId,
        botId: String(botId), command, mode: dispatchMode,
        callbackUrl: botCallbackUrl(req, taskId, stepId), runtime, forceMessage, runtimeMaintenance,
      },
    });
    const task = await repo.findTask(taskId);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.post("/packs", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const { taskName, remark, userId, botId, botEnv, forceMessage: rawForceMessage } = req.body ?? {};
    const actor = resolveRequestUserId(req);
    if (!taskName || !userId || !botId) { res.status(400).json({ error: "taskName、userId、botId 为必填项" }); return; }
    if (!actor || (actor !== String(userId) && !teamclawScope(req))) { res.status(403).json({ error: "只能为自己的 Bot 创建 Pack" }); return; }
    if (await rejectUnsupportedBotEngine(repo, res, String(userId), String(botId), String(botEnv ?? ""))) return;
    const taskId = evolveTaskId(), stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const dispatchMode = await repo.resolveBotDispatchMode(String(userId), String(botId), String(botEnv ?? ""));
    const forceMessage = rawForceMessage === true;
    const command = `/clawevolve-pack --mode pack --task-id ${taskId} --step-id ${stepId} --clawweb-url ${clawwebUrl}`;
    await repo.createTask({ taskId, taskType: "pack", userId: String(userId), botId: String(botId), taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null, configJson: JSON.stringify(teamclawTaskConfig(req, { dispatchMode, forceMessage, runtimeMaintenance: false, clawwebUrl, botEnv: String(botEnv ?? "") })), createdBy: actor });
    const step = await repo.createStep({ stepId, taskId, stepType: "pack", stepNo: 1, command });
    const runtime = await repo.resolveEvolveBotRuntime(String(userId), String(botId), String(botEnv ?? ""));
    await startInitialEvolveStep({
      repo, dispatch,
      task: { task_id: taskId, user_id: String(userId), bot_id: String(botId) },
      businessStep: step, runtime, clawwebUrl,
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      businessDispatch: {
        taskId, stepId, stepType: "pack", userId: String(userId), botId: String(botId),
        command, mode: dispatchMode, callbackUrl: botCallbackUrl(req, taskId, stepId), runtime, forceMessage, runtimeMaintenance: false,
      },
    });
    const task = await repo.findTask(taskId);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.post("/pack-restores", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const { taskName, remark, userId, botId, botEnv, packId, sourceTaskId, sourceKind, sourceRound, forceMessage: rawForceMessage } = req.body ?? {};
    const actor = resolveRequestUserId(req);
    const requestedPackId = String(packId ?? "").trim();
    const requestedSourceTaskId = String(sourceTaskId ?? "").trim();
    const requestedSourceKind = String(sourceKind ?? "").trim();
    if (!taskName || !userId || !botId || (!requestedPackId && !requestedSourceTaskId)) {
      res.status(400).json({ error: "恢复参数不合法" }); return;
    }
    if (!actor || (actor !== String(userId) && !teamclawScope(req))) { res.status(403).json({ error: "只能恢复自己的 Bot" }); return; }
    let registeredPack: EvolvePackRow | null | undefined;
    if (requestedPackId) {
      registeredPack = await repo.findPack(requestedPackId);
    } else {
      if (!new Set(["baseline", "snapshot", "round"]).has(requestedSourceKind)) {
        res.status(400).json({ error: "恢复参数不合法" }); return;
      }
      const requestedRound = requestedSourceKind === "round" ? Number(sourceRound) : 0;
      if (requestedSourceKind === "round" && (!Number.isSafeInteger(requestedRound) || requestedRound < 1)) {
        res.status(400).json({ error: "sourceRound 必须是正整数" }); return;
      }
      registeredPack = (await repo.listPacks(String(userId), String(botId))).find((pack) =>
        pack.source_task_id === requestedSourceTaskId && pack.source_kind === requestedSourceKind
          && pack.source_round === requestedRound);
    }
    if (!registeredPack || registeredPack.status !== "available") {
      res.status(422).json({ error: "Pack 未登记或不可用" }); return;
    }
    if (registeredPack.user_id !== String(userId) || registeredPack.bot_id !== String(botId)) {
      res.status(422).json({ error: "Pack 登记信息与恢复请求不一致" }); return;
    }
    if ((requestedSourceTaskId && registeredPack.source_task_id !== requestedSourceTaskId)
      || (requestedSourceKind && registeredPack.source_kind !== requestedSourceKind)
      || (sourceRound !== undefined && registeredPack.source_round !== Number(sourceRound))) {
      res.status(422).json({ error: "Pack 登记信息与恢复请求不一致" }); return;
    }
    const effectiveSourceTaskId = registeredPack.source_task_id;
    const effectiveSourceKind = registeredPack.source_kind;
    const effectiveSourceRound = registeredPack.source_round;
    const source = await repo.findTask(effectiveSourceTaskId);
    const sourceConfig = source
      ? ((parseJson(source.config_json) as { botEnv?: string } | null) ?? {})
      : {};
    const targetBotEnv = String(botEnv ?? sourceConfig.botEnv ?? "");
    const activeRestore = await repo.findActiveRestoreTask(String(userId), String(botId));
    if (activeRestore) {
      res.status(409).json({ code: "RESTORE_ALREADY_RUNNING", error: "该 Bot 已有恢复任务运行中", taskId: activeRestore.task_id }); return;
    }
    const selected = {
      stepId: registeredPack.source_step_id,
      artifact: {
        kind: effectiveSourceKind === "baseline" ? "baseline_pack" : "pack",
        ref: registeredPack.artifact_ref, size: Number(registeredPack.artifact_size),
        sha256: registeredPack.artifact_sha256, contentType: registeredPack.artifact_content_type,
      },
    };
    try { validatePackArtifact(selected.artifact); } catch (validationError) { res.status(422).json({ error: validationError instanceof Error ? validationError.message : String(validationError) }); return; }
    if (await rejectUnsupportedBotEngine(repo, res, String(userId), String(botId), targetBotEnv)) return;
    const taskId = evolveTaskId(), stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const dispatchMode = await repo.resolveBotDispatchMode(String(userId), String(botId), targetBotEnv); const forceMessage = rawForceMessage === true;
    const command = `/clawevolve-pack --mode restore --task-id ${taskId} --step-id ${stepId} --source-task-id ${effectiveSourceTaskId} --source-kind ${effectiveSourceKind}${effectiveSourceKind === "round" ? ` --source-round ${effectiveSourceRound}` : ""} --clawweb-url ${clawwebUrl}`;
    await repo.createTask({ taskId, taskType: "pack_restore", userId: String(userId), botId: String(botId), taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null, configJson: JSON.stringify(teamclawTaskConfig(req, { packId: registeredPack.pack_id, sourceTaskId: effectiveSourceTaskId, sourceStepId: selected.stepId, sourceKind: effectiveSourceKind, sourceRound: effectiveSourceKind === "round" ? effectiveSourceRound : null, artifact: selected.artifact, dispatchMode, forceMessage, runtimeMaintenance: false, clawwebUrl, botEnv: targetBotEnv })), createdBy: actor });
    const step = await repo.createStep({ stepId, taskId, stepType: "restore", stepNo: 1, command });
    const runtime = await repo.resolveEvolveBotRuntime(String(userId), String(botId), targetBotEnv);
    await startInitialEvolveStep({
      repo, dispatch,
      task: { task_id: taskId, user_id: String(userId), bot_id: String(botId) },
      businessStep: step, runtime, clawwebUrl,
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      businessDispatch: {
        taskId, stepId, stepType: "restore", userId: String(userId), botId: String(botId),
        command, mode: dispatchMode, callbackUrl: botCallbackUrl(req, taskId, stepId), runtime, forceMessage, runtimeMaintenance: false,
      },
    });
    const task = await repo.findTask(taskId);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.post("/runtime-cleanups", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const { taskName, remark, userId, botId, botEnv, forceCleanup: rawForceCleanup } = req.body ?? {};
    const actor = resolveRequestUserId(req);
    const ownerUserId = String(userId ?? "").trim();
    const targetBotId = String(botId ?? "").trim();
    const targetBotEnv = String(botEnv ?? "").trim();
    const forceCleanup = rawForceCleanup === true;
    if (!String(taskName ?? "").trim() || !ownerUserId || !targetBotId) {
      res.status(400).json({ error: "taskName、userId、botId 为必填项" }); return;
    }
    if (!actor || actor !== ownerUserId) {
      res.status(403).json({ error: "只能清理自己的 Bot 进化运行记录" }); return;
    }
    if (String(taskName).trim().length > 128 || String(remark ?? "").length > 1000) {
      res.status(400).json({ error: "任务名称不能超过128字，备注不能超过1000字" }); return;
    }
    if (await rejectUnsupportedBotEngine(repo, res, ownerUserId, targetBotId, targetBotEnv)) return;

    // COSEC: only the trusted openversion composition can skip the activity guard.
    // Manual confirmation is still required because active evolution sessions may be removed.
    const openCleanup = deps.version === "openversion";
    if (openCleanup && !forceCleanup) {
      res.status(422).json({ error: "请确认手动清理：不重启 Gateway、不检查运行任务，可能中断正在进行的进化任务" });
      return;
    }
    const activeTasks = openCleanup ? [] : (await repo.listActiveBotEvolveTasks(ownerUserId, targetBotId))
      .filter((task) => !targetBotEnv || taskBotEnv(task) === targetBotEnv);
    if (activeTasks.length && !forceCleanup) {
      res.status(409).json({
        code: "EVOLVE_TASKS_STILL_RUNNING",
        error: "该 Bot 仍有进化任务运行中，请先停止任务；也可以确认后强制清理",
        activeTasks: activeTasks.map((task) => ({ taskId: task.task_id, taskName: task.task_name, status: task.status })),
      });
      return;
    }

    const taskId = evolveTaskId();
    const stepId = id("STEP");
    const clawwebUrl = getClawWebPublicBaseUrl();
    const dispatchMode = await repo.resolveBotDispatchMode(ownerUserId, targetBotId, targetBotEnv);
    const command = `/clawevolve-runtime-cleanup --task-id ${taskId} --step-id ${stepId} --clawweb-url ${clawwebUrl}${forceCleanup ? " --force-cleanup" : ""}`;
    await repo.createTask({
      taskId, taskType: "runtime_cleanup", userId: ownerUserId, botId: targetBotId,
      taskName: String(taskName).trim(), remark: String(remark ?? "").trim() || null,
      configJson: JSON.stringify({
        scope: "bot_history", forceCleanup, dispatchMode, runtimeMaintenance: false,
        ...(openCleanup ? { version: "openversion", gatewayRestart: false, activeTaskCheck: false } : {}),
        clawwebUrl, botEnv: targetBotEnv,
      }),
      createdBy: actor,
    });
    const step = await repo.createStep({
      stepId, taskId, stepType: "runtime_cleanup", stepNo: 1, command,
    });
    const runtime = await repo.resolveEvolveBotRuntime(ownerUserId, targetBotId, targetBotEnv);
    await startInitialEvolveStep({
      repo, dispatch,
      task: { task_id: taskId, user_id: ownerUserId, bot_id: targetBotId },
      businessStep: step, runtime, clawwebUrl,
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      businessDispatch: {
        taskId, stepId, stepType: "runtime_cleanup", userId: ownerUserId, botId: targetBotId,
        command, mode: dispatchMode, callbackUrl: botCallbackUrl(req, taskId, stepId),
        runtime, runtimeMaintenance: false,
      },
    });
    const task = await repo.findTask(taskId);
    res.status(201).json(publicTask(task as unknown as Record<string, unknown>, await repo.listSteps(taskId)));
  }));

  router.get("/packs", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const actor = resolveRequestUserId(req); const botId = String(req.query.botId ?? "").trim();
    if (!actor) { res.status(401).json({ error: "无法识别当前用户" }); return; }
    const scope = String(req.query.scope ?? "mine") === "all" ? "all" : "mine";
    if (scope === "all" && !req.isClawEvolveAdmin && !teamclawScope(req)) { res.status(403).json({ error: "Forbidden", message: "ClawEvolve 管理员权限不足" }); return; }
    const ownerUserId = String(req.query.ownerUserId ?? "").trim();
    const packs = await repo.listPacks(teamclawScope(req) ? null : scope === "all" ? (ownerUserId || null) : actor, botId || undefined, teamclawScope(req)?.bots);
    const applicationCounts = await repo.countPackApplications(packs, teamclawScope(req)?.bots);
    res.json({ items: packs.map((pack) => ({
      packId: pack.pack_id, taskId: pack.source_task_id, stepId: pack.source_step_id,
      userId: pack.user_id, botId: pack.bot_id,
      sourceKind: pack.source_kind, sourceRound: pack.source_round || null,
      createdAt: pack.gmt_create, status: pack.status,
      artifact: { ref: pack.artifact_ref, size: Number(pack.artifact_size), sha256: pack.artifact_sha256, contentType: pack.artifact_content_type },
      applicationCount: applicationCounts[pack.pack_id] ?? 0,
    })) });
  }));

  router.get("/versions", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const actor = resolveRequestUserId(req);
    const botId = String(req.query.botId ?? "").trim();
    if (!actor) { res.status(401).json({ error: "无法识别当前用户" }); return; }
    const scope = String(req.query.scope ?? "mine") === "all" ? "all" : "mine";
    if (scope === "all" && !req.isClawEvolveAdmin && !teamclawScope(req)) {
      res.status(403).json({ error: "Forbidden", message: "ClawEvolve 管理员权限不足" }); return;
    }
    const ownerUserId = String(req.query.ownerUserId ?? "").trim();
    const visibleOwner = teamclawScope(req) ? null : scope === "all" ? (ownerUserId || null) : actor;
    const [packs, optimizeSteps] = await Promise.all([
      repo.listPacks(visibleOwner, botId || undefined, teamclawScope(req)?.bots, teamclawScope(req) ? String(req.query.taskId ?? "") || undefined : undefined),
      repo.listCompletedOptimizeVersions(visibleOwner, botId || undefined, teamclawScope(req)?.bots, teamclawScope(req) ? String(req.query.taskId ?? "") || undefined : undefined),
    ]);
    const roundPackByStep = new Map(packs
      .filter((pack) => pack.source_kind === "round")
      .map((pack) => [`${pack.source_task_id}:${pack.source_step_id}:${pack.source_round}`, pack]));
    const consumedPackIds = new Set<string>();
    const items: Array<Record<string, unknown>> = optimizeSteps.map((step) => {
      const output = parseJson(step.output_json) as Record<string, unknown> | null;
      const packOutput = isRecord(output?.pack) ? output.pack : null;
      const outputArtifact = isRecord(packOutput?.artifact) ? packOutput.artifact : null;
      const registeredPack = roundPackByStep.get(`${step.task_id}:${step.step_id}:${Number(step.round_no ?? 0)}`);
      if (registeredPack) consumedPackIds.add(registeredPack.pack_id);
      const benchDecision = nonEmptyString(output?.benchDecision) ? String(output?.benchDecision) : null;
      const reportedPackAvailable = Boolean(packOutput?.status === "available" && nonEmptyString(outputArtifact?.ref));
      const packAvailable = Boolean(registeredPack?.artifact_ref);
      const explicitAccepted = typeof output?.accepted === "boolean" ? output.accepted : null;
      const promotionStatus = nonEmptyString(output?.promotionStatus) ? String(output?.promotionStatus) : null;
      // Reports created before accepted/promotionStatus were additive fields
      // can be identified safely: upload-clawweb runs only after complete, so
      // a succeeded Step with passed Bench and a registered Pack represents a
      // completed historical promotion. New reports always use explicit facts.
      const accepted = explicitAccepted ?? (benchDecision === "passed" && packAvailable ? true : null);
      const stateSource = explicitAccepted === null ? "legacy_inferred" : "skill_output";
      const acceptanceStatus = accepted === true && packAvailable
        ? "accepted"
        : accepted === true ? "accepted_unregistered"
          : benchDecision === "passed" && promotionStatus === "failed" ? "promotion_failed"
            : benchDecision === "passed" ? "passed_not_promoted"
              : benchDecision === "not_improved" ? "rejected"
                : reportedPackAvailable ? "unregistered" : "unknown";
      const scoreComparison = isRecord(output?.scoreComparison) ? output.scoreComparison : null;
      const diff = isRecord(output?.diff) ? output.diff : null;
      const spec = isRecord(output?.spec) ? output.spec : null;
      const reviewStatus = nonEmptyString(output?.reviewStatus) ? String(output?.reviewStatus) : null;
      let diffArtifactAvailable = false;
      if (diff?.artifact) {
        try {
          parseEvolveArtifactRef(diff.artifact, {
            taskId: step.task_id, round: Number(step.round_no ?? 0), kind: "diff",
          });
          diffArtifactAvailable = true;
        } catch {
          // Historical or incomplete artifact metadata remains reviewable via summary/files only.
        }
      }
      return {
        versionId: `ROUND:${step.task_id}:${step.step_id}`,
        kind: "round",
        acceptanceStatus,
        userId: step.owner_user_id,
        botId: step.source_bot_id,
        taskId: step.task_id,
        taskName: step.source_task_name,
        taskType: step.source_task_type,
        stepId: step.step_id,
        round: Number(step.round_no ?? 0),
        createdAt: step.completed_at ?? step.gmt_modified,
        benchDecision,
        accepted,
        promotionStatus,
        stateSource,
        reviewStatus,
        scoreComparison: scoreComparison ? {
          name: scoreComparison.name ?? null,
          baseline: scoreComparison.baseline ?? null,
          candidate: scoreComparison.candidate ?? null,
          delta: scoreComparison.delta ?? null,
        } : null,
        specVersion: spec && nonEmptyString(spec.version) ? spec.version : null,
        diff: diff ? {
          summary: nonEmptyString(diff.summary) ? diff.summary : null,
          files: Array.isArray(diff.files) ? diff.files : [],
          available: Boolean(diffArtifactAvailable || diff.summary || (Array.isArray(diff.files) && diff.files.length)),
          artifactAvailable: diffArtifactAvailable,
        } : null,
        reportedPack: packOutput ? {
          status: nonEmptyString(packOutput.status) ? packOutput.status : null,
          artifact: outputArtifact && nonEmptyString(outputArtifact.ref) ? {
            ref: outputArtifact.ref,
            size: Number(outputArtifact.size ?? 0),
            sha256: outputArtifact.sha256,
          } : null,
        } : null,
        pack: registeredPack ? {
          packId: registeredPack.pack_id,
          status: registeredPack.status,
          artifact: {
            ref: registeredPack.artifact_ref,
            size: Number(registeredPack.artifact_size),
            sha256: registeredPack.artifact_sha256,
          },
        } : null,
      };
    });
    for (const pack of packs) {
      if (consumedPackIds.has(pack.pack_id)) continue;
      items.push({
        versionId: `PACK:${pack.pack_id}`,
        kind: pack.source_kind === "baseline" ? "initial" : pack.source_kind,
        acceptanceStatus: pack.source_kind === "round" ? "unknown" : "unassessed",
        userId: pack.user_id,
        botId: pack.bot_id,
        taskId: pack.source_task_id,
        taskName: null,
        taskType: pack.source_kind === "snapshot" ? "pack" : null,
        stepId: pack.source_step_id,
        round: pack.source_round || null,
        createdAt: pack.gmt_create,
        benchDecision: null,
        reviewStatus: null,
        scoreComparison: null,
        specVersion: null,
        diff: null,
        reportedPack: null,
        pack: {
          packId: pack.pack_id,
          status: pack.status,
          artifact: {
            ref: pack.artifact_ref,
            size: Number(pack.artifact_size),
            sha256: pack.artifact_sha256,
          },
        },
      });
    }
    const timestamp = (value: unknown) => {
      if (typeof value === "number") return value;
      const numeric = Number(value);
      if (Number.isFinite(numeric)) return numeric;
      const parsed = Date.parse(String(value ?? ""));
      return Number.isFinite(parsed) ? parsed : 0;
    };
    items.sort((left, right) => timestamp(right.createdAt) - timestamp(left.createdAt));
    res.json({ items });
  }));

  router.get("/admin/owners", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    if (!req.isClawEvolveAdmin) { res.status(403).json({ error: "Forbidden", message: "ClawEvolve 管理员权限不足" }); return; }
    res.json({ ownerUserIds: await repo.listEvolveOwnerUserIds(await deps.resolveRepairActor?.(req)) });
  }));

  router.get("/packs/:packId", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const actor = resolveRequestUserId(req); const pack = await repo.findPack(String(req.params.packId));
    if (!pack || !actor || (pack.user_id !== actor && !req.isClawEvolveAdmin && !teamclawScope(req))) { res.status(404).json({ error: "Pack 不存在" }); return; }
    const sourceTask = await repo.findTask(pack.source_task_id);
    const applications = (await repo.listPackApplications(pack)).filter(task => !teamclawScope(req) || matchesSpaceBot(teamclawScope(req)!,task));
    res.json({
      pack: {
        packId: pack.pack_id, userId: pack.user_id, botId: pack.bot_id,
        taskId: pack.source_task_id, stepId: pack.source_step_id,
        sourceKind: pack.source_kind, sourceRound: pack.source_round || null,
        createdAt: pack.gmt_create, status: pack.status,
        artifact: { ref: pack.artifact_ref, size: Number(pack.artifact_size), sha256: pack.artifact_sha256, contentType: pack.artifact_content_type },
      },
      sourceTask: sourceTask ? publicTask(sourceTask as unknown as Record<string, unknown>) : null,
      applications: await Promise.all(applications.map(async (task) => publicTask(
        task as unknown as Record<string, unknown>, await repo.listSteps(task.task_id),
      ))),
    });
  }));

  router.get("/tasks", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const scope = String(req.query.scope ?? "mine") === "all" ? "all" : "mine";
    const page = Math.max(1, Number.parseInt(String(req.query.page ?? "1"), 10) || 1);
    const pageSize = Math.min(50, Math.max(1, Number.parseInt(String(req.query.pageSize ?? "20"), 10) || 20));
    const categories: Record<string, string[]> = {
      diagnosis: ["diagnose", "bench", "session_analysis", "session_export"],
      optimization: ["hardening", "optimize", "bench_optimize"],
      repair: ["runtime_repair"],
      deployment: ["apply", "pack", "pack_restore", "runtime_cleanup"],
      full: ["full"],
    };
    const statusGroups: Record<string, string[]> = {
      running: ["pending", "accepted", "dispatched", "running", "waiting_approval", "waiting_acceptance", "waiting_context"],
      success: ["completed", "succeeded"],
      failed: ["failed", "canceled"],
    };
    const requestedCategory = String(req.query.category ?? "all");
    const category = requestedCategory === "all" || Object.hasOwn(categories, requestedCategory)
      ? requestedCategory
      : "all";
    if (scope === "all" && !req.isClawEvolveAdmin && !teamclawScope(req)) {
      res.status(403).json({ error: "Forbidden", message: "ClawEvolve 管理员权限不足" }); return;
    }
    const actor = resolveRequestUserId(req);
    if (!actor) { res.status(401).json({ error: "Unauthorized" }); return; }
    let taskTypes = categories[category];
    if (teamclawScope(req)) taskTypes = ["diagnose","bench","bench_optimize","optimize","full"].filter(t=>!taskTypes||taskTypes.includes(t));
    if (req.query.taskTypes !== undefined) {
      const allowed = new Set(["diagnose", "bench", "bench_optimize", "optimize", "full"]);
      const raw = req.query.taskTypes;
      const requested = typeof raw === "string" ? raw.split(",").map((type) => type.trim()) : [];
      if (!requested.length || requested.some((type) => !allowed.has(type))) {
        res.status(400).json({ error: "taskTypes 参数不合法" }); return;
      }
      taskTypes = [...new Set(requested)].filter((type) => !taskTypes || taskTypes.includes(type));
    }
    if (req.query.targetType !== undefined && req.query.targetType !== "bot") {
      res.status(400).json({ error: "targetType 参数不合法" }); return;
    }
    const status = String(req.query.status ?? "all");
    const localVisibility = deps.localTaskVisibilityOnly === true && !teamclawScope(req) && scope === "mine";
    // Use the same verified principal as the Repair detail route, independently of Evolve roles.
    const repairActor = (!taskTypes || taskTypes.includes("runtime_repair"))
      ? await deps.resolveRepairActor?.(req) : null;
    const result = await repo.listTasksPage({
      repairOwnerUserId: scope === "all" && repairActor?.isAdmin ? undefined : repairActor?.userId,
      createdBy: teamclawScope(req) ? null : scope === "all" ? null : actor,
      skillTeamSpaceIds: category !== "repair" && !teamclawScope(req) && scope === "mine" && req.query.targetType !== "bot"
        ? localVisibility ? [] : await teamSpaceIds(req) : undefined,
      authorizedBots: teamclawScope(req)?.bots,
      ownerUserId: scope === "all" ? String(req.query.ownerUserId ?? "").trim() || null : null,
      page,
      pageSize,
      taskTypes,
      targetType: req.query.targetType === "bot" ? "bot" : undefined,
      excludedTaskTypes: ['workflow_repair', 'repair', ...(repairActor?.userId ? [] : ['runtime_repair'])],
      statuses: statusGroups[status],
      query: String(req.query.query ?? ""),
    });
    res.json({ ...(localVisibility ? { spaceExpansion: "disabled-in-dev" } : {}), tasks: await Promise.all(result.rows.map(async (row) => withTaskSource(
      publicTask(row as unknown as Record<string, unknown>, await repo.listSteps(row.task_id)),
      row,
      taskSourceService,
    ))), ...(res.locals.rsiTaskLookup ? { rsiIdempotentCreate: true } : {}), page, pageSize, total: result.total, totalPages: Math.max(1, Math.ceil(result.total / pageSize)), scope: teamclawScope(req) ? "space" : scope, canViewAll: !teamclawScope(req) && req.isClawEvolveAdmin === true });
  }));

  router.use("/tasks/:taskId", asyncHandler(async (req, res, next) => {
    if (!repo) { next(); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (task && ['repair', 'runtime_repair', 'workflow_repair'].includes(task.task_type)) {
      res.status(404).json({ error: "任务不存在" }); return;
    }
    if (task && isSkillTask(task)) {
      const allowed = req.path.startsWith("/log-archives")
        ? await canManageTaskLogs(req, task)
        : req.method === "GET" || req.method === "HEAD"
          ? await canReadTask(req, task) : await canManageTask(req, task);
      if (!allowed) { res.status(403).json({ error: "没有访问或操作该 Skill 任务的权限" }); return; }
    }
    next();
  }));

  router.get("/tasks/:taskId", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task || ["session_analysis", "session_export"].includes(task.task_type)) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canReadTask(req, task)) { res.status(403).json({ code: "TASK_NOT_SHARED", error: "权限不足，请联系任务 Owner 开启分享" }); return; }
    const initialPack = (await repo.listPacks(task.user_id, task.bot_id)).find((pack) =>
      pack.source_task_id === task.task_id && pack.source_kind === "baseline" && pack.status === "available");
    const canManageSkillTask = isSkillTask(task) && await canManageTask(req, task);
    const taskView = publicTask(
        task as unknown as Record<string, unknown>,
        await repo.listSteps(task.task_id),
        true,
        canManageSkillTask,
      );
    const view = await withTaskSource(
      taskView,
      task,
      taskSourceService,
    );
    const extensionRuns = stageSkillRepo ? await stageSkillRepo.listExtensionRuns(task.task_id) : [];
    // Read-only projection of the frozen native selection; no extension run is created.
    const coreByStep = new Map(taskView.steps?.map((step) => [step.stepId, coreStageBinding(task, step.stepType)]));
    const implementationIds = new Set(extensionRuns.map((run) => run.implementation_id));
    for (const binding of coreByStep.values()) if (binding) implementationIds.add(binding.implementationId);
    const implementations = new Map(await Promise.all([...implementationIds]
      .map(async (implementationId) => [implementationId, await stageSkillRepo?.findImplementation(implementationId)] as const)));
    const extensionByStep = new Map(extensionRuns.map((run) => [run.step_id, run]));
    res.json({
      ...view,
      ...(isSkillTask(task) ? {
        canManage: canManageSkillTask,
        canApplySkill: Boolean(hostLocalSkills) && canManageSkillTask && task.status === "waiting_acceptance" && await repo.canApplySkillToBot(
          resolveRequestUserId(req)!, task.user_id, task.bot_id,
          (parseJson(task.config_json) as ExtendedTaskConfig | null)?.targetSkill?.botEnv ?? taskBotEnv(task),
        ),
      } : {}),
      steps: taskView.steps?.map((step) => {
        const run = extensionByStep.get(step.stepId);
        const frozen = run ? taskExtensions(task, run.stage_key)[run.extension_mode] : undefined;
        const core = coreByStep.get(step.stepId);
        return { ...step, coreImplementation: core ? {
          stage: step.stepType, mode: "replace", implementationId: core.implementationId,
          displayName: implementations.get(core.implementationId)?.display_name ?? core.displayName ?? null,
        } : null, stageExtension: step.stepType === "stage_extension" && run ? {
          stage: run.stage_key,
          mode: run.extension_mode,
          implementationId: run.implementation_id,
          displayName: implementations.get(run.implementation_id)?.display_name
            ?? (frozen?.implementationId === run.implementation_id ? frozen.displayName : undefined) ?? null,
        } : null };
      }),
      interactions: stageSkillRepo ? (await stageSkillRepo.listInteractions(task.task_id)).map((item) => ({
        interactionId: item.interaction_id,
        stepId: item.step_id,
        attempt: item.attempt_no,
        status: item.status,
        question: parseJson(item.request_json),
        answer: parseJson(item.response_json),
        createdAt: item.gmt_create,
        updatedAt: item.gmt_modified,
      })) : [],
      initialPack: initialPack ? {
        packId: initialPack.pack_id,
        taskId: initialPack.source_task_id,
        stepId: initialPack.source_step_id,
        sourceKind: initialPack.source_kind,
        status: initialPack.status,
        artifact: {
          ref: initialPack.artifact_ref,
          size: Number(initialPack.artifact_size),
          sha256: initialPack.artifact_sha256,
          contentType: initialPack.artifact_content_type,
        },
      } : null,
    });
  }));

  router.post("/tasks/:taskId/steps/:stepId/interactions/:interactionId/files/upload-url", asyncHandler(async (req, res) => {
    if (!repo || !stageSkillRepo) { res.status(503).json({ error: "Stage 交互服务不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    const step = await repo.findStep(String(req.params.stepId));
    const interaction = await stageSkillRepo.findInteraction(String(req.params.interactionId));
    if (!task || !step || step.task_id !== task.task_id || !interaction
      || interaction.task_id !== task.task_id || interaction.step_id !== step.step_id) {
      res.status(404).json({ error: "待上传反馈的问题不存在" }); return;
    }
    if (!await canManageTask(req, task)) { res.status(403).json({ error: "只有任务创建人可以上传反馈" }); return; }
    if (step.status !== "waiting_context" || interaction.status !== "waiting") {
      res.status(409).json({ error: "当前 Stage 不在等待反馈" }); return;
    }
    const question = parseJson(interaction.request_json);
    if (!isRecord(question) || question.kind !== "loop_feedback" || !isRecord(question.accepts)
      || !Array.isArray(question.accepts.files)) {
      res.status(409).json({ error: "当前交互不接受反馈文件" }); return;
    }
    try {
      const name = safeFeedbackFilename(req.body?.name);
      const extension = name.includes(".") ? `.${name.split(".").at(-1)!.toLowerCase()}` : "";
      if (!question.accepts.files.includes(extension)) throw new Error("该文件类型不在 Stage 声明的范围内");
      const size = Number(req.body?.size);
      const sha256 = String(req.body?.sha256 ?? "").toLowerCase();
      const contentType = String(req.body?.contentType ?? "application/octet-stream").trim();
      if (!Number.isSafeInteger(size) || size < 0 || size > 20 * 1024 * 1024) throw new Error("文件不能超过 20 MiB");
      if (!/^[0-9a-f]{64}$/.test(sha256)) throw new Error("文件 sha256 不合法");
      if (!contentType || contentType.length > 255) throw new Error("文件 Content-Type 不合法");
      const objectKey = `${loopFeedbackObjectPrefix(task.task_id, interaction.interaction_id)}${randomUUID()}${extension}`;
      const headers = { "Content-Type": contentType };
      const url = await artifactUrlStore.createSignedUrl(
        objectKey, "PUT", EVOLVE_ARTIFACT_URL_TTL_SECONDS, headers,
      );
      res.json({
        method: "PUT", url, headers,
        artifact: {
          name, content_type: contentType, size, sha256,
          ref: `oss://${getArtifactBucket()}/${objectKey}`,
        },
      });
    } catch (uploadError) {
      res.status(422).json({ error: uploadError instanceof Error ? uploadError.message : String(uploadError) });
    }
  }));

  router.get("/tasks/:taskId/steps/:stepId/interactions/:interactionId/files/:fileIndex/download-url", asyncHandler(async (req, res) => {
    if (!repo || !stageSkillRepo) { res.status(503).json({ error: "Stage 交互服务不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    const step = await repo.findStep(String(req.params.stepId));
    const interaction = await stageSkillRepo.findInteraction(String(req.params.interactionId));
    if (!task || !step || step.task_id !== task.task_id || !interaction
      || interaction.task_id !== task.task_id || interaction.step_id !== step.step_id) {
      res.status(404).json({ error: "反馈附件不存在" }); return;
    }
    if (!await canReadTask(req, task)) { res.status(403).json({ error: "无权查看反馈附件" }); return; }
    const answer = parseJson(interaction.response_json);
    const files = isRecord(answer) && answer.action === "continue" && isRecord(answer.feedback)
      && Array.isArray(answer.feedback.files) ? answer.feedback.files : [];
    const index = Number(req.params.fileIndex);
    const file = Number.isSafeInteger(index) && index >= 0 ? files[index] : null;
    if (!isRecord(file)) { res.status(404).json({ error: "反馈附件不存在" }); return; }
    try {
      const name = safeFeedbackFilename(file.name);
      const objectKey = objectKeyFromEvolveRef(String(file.ref ?? ""));
      if (!objectKey.startsWith(loopFeedbackObjectPrefix(task.task_id, interaction.interaction_id))) {
        throw new Error("反馈附件不属于当前交互");
      }
      const url = await artifactUrlStore.createSignedUrl(objectKey, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS);
      res.json({ url, filename: name, size: Number(file.size ?? 0) });
    } catch (downloadError) {
      res.status(422).json({ error: downloadError instanceof Error ? downloadError.message : String(downloadError) });
    }
  }));

  router.post("/tasks/:taskId/steps/:stepId/interactions/:interactionId/answer", asyncHandler(async (req, res) => {
    if (!repo || !stageSkillRepo) { res.status(503).json({ error: "Stage 交互服务不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    const step = await repo.findStep(String(req.params.stepId));
    const interaction = await stageSkillRepo.findInteraction(String(req.params.interactionId));
    if (!task || !step || step.task_id !== task.task_id || !interaction
      || interaction.task_id !== task.task_id || interaction.step_id !== step.step_id) {
      res.status(404).json({ error: "待回答问题不存在" }); return;
    }
    if (!await canManageTask(req, task)) { res.status(403).json({ error: "只有任务创建人可以回答" }); return; }
    if (TERMINAL_TASK_STATUSES.has(task.status)) {
      res.status(409).json({ error: "任务已结束，不能继续回答" }); return;
    }
    if (step.status !== "waiting_context" || interaction.status !== "waiting") {
      res.status(409).json({ error: "当前问题已回答或 Stage 不在等待中" }); return;
    }
    const answer = req.body?.answer;
    if (answer == null || (typeof answer === "string" && !answer.trim())
      || (typeof answer !== "string" && !isRecord(answer))) {
      res.status(400).json({ error: "请提交文本答案或表单字段" }); return;
    }
    const request = parseJson(interaction.request_json);
    if (isRecord(request) && request.kind === "loop_feedback") {
      const loopError = await stageFeedbackLoopError(stageSkillRepo, step);
      if (loopError) { res.status(422).json({ error: loopError }); return; }
      let validatedAnswer: StageLoopFeedbackAnswer;
      try {
        validatedAnswer = validateStageLoopFeedbackAnswer(request as StageLoopFeedbackQuestion, req.body?.answer);
        if (validatedAnswer.action === "continue") {
          const prefix = loopFeedbackObjectPrefix(task.task_id, interaction.interaction_id);
          for (const file of validatedAnswer.feedback.files) {
            if (!objectKeyFromEvolveRef(file.ref).startsWith(prefix)) {
              throw new Error("反馈文件不属于当前交互");
            }
          }
        }
      } catch (validationError) {
        res.status(400).json({ error: validationError instanceof Error ? validationError.message : String(validationError) }); return;
      }
      const rawResult = parseJson(step.output_json);
      if (!isRecord(rawResult)) { res.status(409).json({ error: "当前 Stage 的上一轮有效结果不存在" }); return; }
      const lineage = stageLoopLineage(step) ?? {
        root_step_id: step.step_id,
        round: 1,
        previous_step_id: null,
      };
      if (!await stageSkillRepo.answerInteraction(interaction.interaction_id, validatedAnswer)) {
        res.status(409).json({ error: "问题已经被回答" }); return;
      }
      if (validatedAnswer.action === "continue") {
        await repo.updateStepStatus(step.step_id, { status: "succeeded", output: rawResult,
          summary: summaryForLoopResult(step.summary), ext: { loop: lineage } });
        const next = await createNextStageLoopStep(
          req, repo, dispatch, stageSkillRepo, task, step, lineage,
        );
        res.status(201).json({
          ok: true, taskId: task.task_id, stepId: step.step_id,
          interactionId: interaction.interaction_id,
          nextStep: { stepId: next.step_id, stepType: next.step_type, roundNo: next.round_no },
        });
        return;
      }
      let completed;
      try {
        completed = await managedStageResult(repo, stageSkillRepo, task, step, rawResult);
      } catch (completionError) {
        res.status(422).json({ error: completionError instanceof Error ? completionError.message : String(completionError) }); return;
      }
      await repo.updateStepStatus(step.step_id, {
        status: "succeeded", output: completed.output, summary: summaryForLoopResult(step.summary), ext: { loop: lineage },
      });
      const next = await advanceManagedStage(
        req, repo, dispatch, stageSkillRepo, task, step,
        completed.stage, completed.phase, completed.output, improvementRepo,
      );
      res.json({
        ok: true, taskId: task.task_id, stepId: step.step_id,
        interactionId: interaction.interaction_id, nextStep: next,
      });
      return;
    }
    let validatedAnswer: unknown;
    try {
      const parsed = parseStageSkillResult({ hitl: true, question: request });
      if (parsed.kind !== "waiting") throw new Error("待回答问题无效");
      validatedAnswer = validateStageInteractionAnswer(parsed.question, answer);
    } catch (validationError) {
      res.status(400).json({ error: validationError instanceof Error ? validationError.message : String(validationError) }); return;
    }
    if (!await stageSkillRepo.answerInteraction(interaction.interaction_id, validatedAnswer)) {
      res.status(409).json({ error: "问题已经被回答" }); return;
    }
    if (!await repo.resumeWaitingStep(step.step_id)) {
      res.status(409).json({ error: "Stage 已不在等待状态" }); return;
    }
    const resumedStep = await repo.findStep(step.step_id);
    if (!resumedStep) { res.status(409).json({ error: "Stage 不存在" }); return; }
    await dispatchCreatedStep(req, repo, dispatch, task, resumedStep, {
      messageId: `${step.step_id}:hitl:${interaction.interaction_id}`,
    });
    res.json({
      ok: true,
      taskId: task.task_id,
      stepId: step.step_id,
      interactionId: interaction.interaction_id,
      status: (await repo.findStep(step.step_id))?.status,
    });
  }));

  router.get("/tasks/:taskId/skill-diff", asyncHandler(async (req, res) => {
    if (!repo || !artifactStore) { res.status(503).json({ error: "Skill 版本文件存储不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canReadTask(req, task)) { res.status(403).json({ error: "没有查看该任务的权限" }); return; }
    const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
    const target = config.targetSkill;
    if (!target) { res.status(404).json({ error: "该任务不是 Skill 进化任务" }); return; }
    if (!target.candidate.artifact) {
      res.status(409).json({ error: "候选 Skill 尚未生成" }); return;
    }
    const [baseline, candidate] = await Promise.all([
      skillPackages.read(target.baseline.ref),
      skillPackages.read(target.candidate.artifact.ref),
    ]);
    res.json({
      target: { assetId: target.assetId, skillId: target.skillId, name: target.name },
      baseline: { sha256: target.baseline.sha256 },
      candidate: { sha256: target.candidate.artifact.sha256 },
      ...await skillPackageDiff(baseline.content, candidate.content),
    });
  }));

  router.post("/tasks/:taskId/skill-decision", asyncHandler(async (req, res) => {
    if (!repo || !skillAssetRepo || !hostLocalSkills) {
      res.status(503).json({ error: "Skill 版本服务不可用" }); return;
    }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canManageTask(req, task)) { res.status(403).json({ error: "只有任务创建人可以确认版本" }); return; }
    if (task.task_type === "stage_test") {
      res.status(409).json({ error: "Stage 集成测试不能确认或应用 Skill 版本" }); return;
    }
    const decision = String(req.body?.decision ?? "");
    if (decision !== "accept" && decision !== "reject") {
      res.status(400).json({ error: "decision 只能是 accept 或 reject" }); return;
    }
    const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
    if (task.status !== 'waiting_acceptance') {
      const prior = config.skillDecision as { decision?: string; versionId?: string; version?: string } | undefined;
      if (task.status === 'completed' && prior?.decision === decision) {
        res.json({ taskId: task.task_id, status: 'completed', decision, duplicate: true,
          ...(prior.versionId ? { version: { versionId: prior.versionId, version: prior.version } } : {}) }); return;
      }
      res.status(409).json({ error: `任务当前不在版本确认阶段: ${task.status}` }); return;
    }
    const actorId = resolveRequestUserId(req) ?? task.created_by;
    const requestKey = String(req.header('Idempotency-Key') ?? 'legacy').trim();
    if (!requestKey || requestKey.length > 128) { res.status(400).json({ error: 'Idempotency-Key 长度须为 1–128 个字符' }); return; }
    const target = config.targetSkill;
    if (!target?.candidate.artifact) {
      res.status(409).json({ error: "任务缺少已冻结的候选 Skill 包" }); return;
    }
    if (decision === "reject") {
      if (!await repo.recordSkillDecision({ taskId: task.task_id, decision, actorId, expectedConfigJson: task.config_json })) {
        res.status(409).json({ code: 'SKILL_DECISION_CONFLICT', error: '候选版本已接受、已应用或确认状态已改变，不能拒绝' }); return;
      }
      res.json({ taskId: task.task_id, status: "completed", decision });
      return;
    }
    if (!await repo.canApplySkillToBot(actorId, task.user_id, task.bot_id, target.botEnv ?? taskBotEnv(task))) {
      res.status(403).json({ code: "SKILL_APPLY_FORBIDDEN", error: "仅源 Bot 的 Owner 或协作者可应用候选版本" }); return;
    }
    const asset = await skillAssetRepo.findAsset(target.assetId);
    if (!asset || asset.owner_user_id !== (target.ownerUserId ?? task.user_id) || asset.bot_id !== task.bot_id
      || asset.external_skill_id !== target.skillId
      || (asset.bot_env && asset.bot_env !== (target.botEnv ?? config.botEnv))) {
      res.status(409).json({ error: "待更新的 宿主 Skill 与任务冻结目标不一致" }); return;
    }
    if (asset.space_id && !canReadSpaceRecord(asset, actorId, await deps.hostSpaces?.listAccessibleSpaces({ identity: {
      userId: actorId, authorization: req.header("Authorization"), cookie: req.header("Cookie"),
      referer: req.header("Referer") || undefined,
      origin: req.header("Origin") || undefined,
    } }) ?? [])) {
      res.status(403).json({ error: "当前用户已无权访问该 Skill 所属空间" }); return;
    }
    const stored = await skillPackages.read(target.candidate.ref);
    const sha256 = createHash("sha256").update(stored.content).digest("hex");
    if (stored.content.byteLength !== target.candidate.artifact.size
      || sha256 !== target.candidate.artifact.sha256) {
      res.status(409).json({ error: "候选 Skill 包与 Agent 上报的摘要不一致" }); return;
    }
    // Durable logical decision before the external OpenAPI upload. A retry uses the same
    // candidate and key; success is not claimed until the host and version storage agree.
    if (!await repo.recordSkillDecision({ taskId: task.task_id, decision, actorId,
      expectedConfigJson: task.config_json, candidateSha256: sha256 })) {
      res.status(409).json({ code: 'SKILL_DECISION_CONFLICT', error: '候选版本确认状态已改变，请刷新任务' }); return;
    }
    const recordedVersion = await skillAssetRepo.findVersionBySourceTask(asset.asset_id, task.task_id);
    if (recordedVersion) {
      const live = await hostLocalSkills.exportLocalSkill({
        botId: task.bot_id,
        botEnv: asset.bot_env ?? target.botEnv ?? (String(config.botEnv ?? "").trim() || undefined),
        skillId: target.skillId,
        ownerUserId: asset.owner_user_id,
        identity: {
          userId: actorId,
          authorization: req.header("Authorization") || undefined,
          cookie: req.header("Cookie") || undefined,
          referer: req.header("Referer") || undefined,
          origin: req.header("Origin") || undefined,
        },
      });
      if (!await skillPackagesEquivalent(live.packageBytes, stored.content)) {
        await repo.recordSkillOperation(task.task_id, { status: 'waiting_acceptance', outcome: 'conflict',
          actorType: 'user', actorId, detail: { statusCode: 409 } });
        res.status(409).json({
          code: "SKILL_VERSION_CONFLICT",
          error: "待进化 Skill 在本次版本写入后又被其他操作修改，请重新发起任务",
        });
        return;
      }
      const nextConfig = {
        ...config,
        skillDecision: {
          decision,
          decidedAt: new Date().toISOString(),
          versionId: recordedVersion.version_id,
          version: `v${recordedVersion.version_no}`,
          hostPackageSha256: live.sha256,
        },
      };
      await repo.updateTaskState({ taskId: task.task_id, status: "completed", config: nextConfig });
      res.json({
        taskId: task.task_id,
        status: "completed",
        decision,
        duplicate: true,
        version: { versionId: recordedVersion.version_id, version: `v${recordedVersion.version_no}` },
      });
      return;
    }
    let applied;
    try {
      applied = await applySkillVersion({
        repo: skillAssetRepo, host: hostLocalSkills, operationId: `task:${task.task_id}`,
        readPackage: async ref => (await skillPackages.read(ref)).content,
        replace: {
          botId: task.bot_id, botEnv: asset.bot_env ?? target.botEnv ?? (String(config.botEnv ?? "").trim() || undefined),
          skillId: target.skillId, ownerUserId: asset.owner_user_id,
          expectedSha256: target.baseline.sha256,
          identity: { userId: actorId, authorization: req.header("Authorization") || undefined,
            cookie: req.header("Cookie") || undefined, referer: req.header("Referer") || undefined,
            origin: req.header("Origin") || undefined },
        },
        version: { kind: "task", data: {
          versionId: `SKVER-${randomUUID().slice(0, 12).toUpperCase()}`, assetId: asset.asset_id,
          packageRef: target.candidate.ref, packageSha256: `sha256:${sha256}`, sourceTaskId: task.task_id,
          baselinePackageRef: target.baseline.ref, baselinePackageSha256: target.baseline.sha256,
          appliedBy: actorId,
        } },
      });
    } catch (error) {
      const statusCode = Number((error as { status?: unknown })?.status) || 502;
      if (statusCode !== 409 && (error as { skillApplicationPhase?: string })?.skillApplicationPhase !== "host") throw error;
      await repo.recordSkillOperation(task.task_id, { status: 'waiting_acceptance',
        outcome: statusCode === 409 ? 'conflict' : 'version_apply_failed', actorType: 'user', actorId,
        detail: { statusCode } });
      res.status(statusCode).json({
        code: statusCode === 409 ? "SKILL_VERSION_CONFLICT" : "HOST_SKILL_UPDATE_FAILED",
        error: error instanceof Error ? error.message : String(error),
      });
      return;
    }
    const { version } = applied;
    const nextConfig = {
      ...config,
      skillDecision: {
        decision,
        decidedAt: new Date().toISOString(),
        versionId: version.version_id,
        version: `v${version.version_no}`,
        hostPackageSha256: applied.sha256,
      },
    };
    await repo.updateTaskState({ taskId: task.task_id, status: "completed", config: nextConfig });
    res.json({
      taskId: task.task_id,
      status: "completed",
      decision,
      version: { versionId: version.version_id, version: `v${version.version_no}` },
    });
  }));

  router.get("/tasks/:taskId/log-archives", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canManageTaskLogs(req, task)) { res.status(403).json({ error: "只有任务 Owner 或管理员可获取日志" }); return; }
    const sessions = aisSessionLogArchives(task, await repo.listSteps(task.task_id), getArtifactBucket());
    res.json({ items: [...sessions, ...(await repo.listTaskLogArchives(task.task_id)).map(taskLogArchiveView)] });
  }));

  router.post("/tasks/:taskId/log-archives", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canManageTaskLogs(req, task)) { res.status(403).json({ error: "只有任务 Owner 或管理员可获取日志" }); return; }
    let active;
    try {
      active = await repo.findActiveTaskLogArchive(task.task_id);
    } catch (error) {
      console.error("[evolve-task-log] archive storage unavailable", {
        taskId: task.task_id,
        error: error instanceof Error ? error.message : String(error),
      });
      res.status(503).json({
        code: "TASK_LOG_STORAGE_UNAVAILABLE",
        error: "日志归档存储不可用，请确认 ClawWeb 数据库已完成日志归档表升级",
      });
      return;
    }
    if (active) { res.status(202).json({ archive: taskLogArchiveView(active), reused: true }); return; }
    const actor = resolveRequestUserId(req)!;
    const archiveId = id("LOG");
    let archive;
    try {
      archive = await repo.createTaskLogArchive({ archiveId, taskId: task.task_id, requestedBy: actor });
    } catch (error) {
      let concurrent = null;
      try {
        concurrent = await repo.findActiveTaskLogArchive(task.task_id);
      } catch (lookupError) {
        console.error("[evolve-task-log] active archive lookup failed", {
          taskId: task.task_id,
          error: lookupError instanceof Error ? lookupError.message : String(lookupError),
        });
      }
      if (concurrent) { res.status(202).json({ archive: taskLogArchiveView(concurrent), reused: true }); return; }
      console.error("[evolve-task-log] archive storage unavailable", {
        taskId: task.task_id,
        error: error instanceof Error ? error.message : String(error),
      });
      res.status(503).json({
        code: "TASK_LOG_STORAGE_UNAVAILABLE",
        error: "日志归档存储不可用，请确认 ClawWeb 数据库已完成日志归档表升级",
      });
      return;
    }
    try {
      const runtime = await repo.resolveEvolveBotRuntime(task.user_id, task.bot_id, taskBotEnv(task));
      if (!runtime) throw new Error("未找到目标 Bot 的运行环境");
      const baseUrl = getClawWebPublicBaseUrl().replace(/\/$/, "");
      const result = await dispatchTaskLogArchive({
        taskId: task.task_id, archiveId, userId: task.user_id, botId: task.bot_id, runtime,
        clawwebUrl: baseUrl,
        callbackUrl: `${baseUrl}/api/evolve/internal/tasks/${encodeURIComponent(task.task_id)}/log-archives/${encodeURIComponent(archiveId)}/bot-callback`,
      });
      await repo.markTaskLogArchiveDispatched({
        taskId: task.task_id, archiveId,
        transport: result.platformResponse.evolve_dispatch?.transport ?? "unknown",
        runId: result.runId, sessionId: result.sessionId, platformResponse: result.platformResponse,
      });
    } catch (error) {
      await repo.reportTaskLogArchive({
        taskId: task.task_id, archiveId, status: "failed", errorCode: "TASK_LOG_DISPATCH_FAILED",
        errorMessage: error instanceof Error ? error.message : String(error),
      });
    }
    const current = await repo.findTaskLogArchive(task.task_id, archiveId);
    res.status(202).json({ archive: taskLogArchiveView(current ?? archive), reused: false });
  }));

  router.get("/tasks/:taskId/log-archives/:archiveId/download-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canManageTaskLogs(req, task)) { res.status(403).json({ error: "只有任务 Owner 或管理员可下载日志" }); return; }
    if (String(req.params.archiveId).startsWith("AIS-")) {
      const archive = aisSessionLogArchives(task, await repo.listSteps(task.task_id), getArtifactBucket())
        .find(item => item.archiveId === req.params.archiveId);
      if (!archive) { res.status(404).json({ error: "Agent 会话归档尚不可下载" }); return; }
      const objectKey = archive.artifact.ref.slice(`oss://${getArtifactBucket()}/`.length);
      const filename = `${task.task_id}-${archive.archiveId}-openclaw-sessions.tar.gz`;
      const url = await artifactUrlStore.createSignedUrl(objectKey, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS, {},
        { "response-content-disposition": `attachment; filename="${filename}"` });
      res.set("Cache-Control", "no-store").json({ url, filename, expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS });
      return;
    }
    const archive = await repo.findTaskLogArchive(task.task_id, String(req.params.archiveId));
    if (!archive || archive.status !== "succeeded" || !archive.artifact_ref) {
      res.status(404).json({ error: "日志归档尚不可下载" }); return;
    }
    const location = taskLogArchiveLocation(task.task_id, archive.archive_id);
    if (archive.artifact_ref !== location.ref) { res.status(409).json({ error: "日志归档引用与登记位置不一致" }); return; }
    const filename = `${task.task_id}-${archive.archive_id}-logs.tar.gz`;
    const url = await artifactUrlStore.createSignedUrl(
      location.objectKey, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS, {},
      { "response-content-disposition": `attachment; filename="${filename}"` },
    );
    res.json({ url, filename, expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS });
  }));

  router.patch("/tasks/:taskId/share", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (!task) { res.status(404).json({ error: "任务不存在" }); return; }
    if (!await canManageTask(req, task)) { res.status(403).json({ error: "只有任务 Owner 或管理员可修改分享设置" }); return; }
    if (typeof req.body?.shared !== "boolean") { res.status(400).json({ error: "shared 必须为布尔值" }); return; }
    const config = (parseJson(task.config_json) as Record<string, unknown> | null) ?? {};
    await repo.updateTaskConfig(task.task_id, { ...config, shared: req.body.shared });
    res.json({ taskId: task.task_id, shared: req.body.shared });
  }));

  router.post("/tasks/:taskId/steps/:stepId/retry", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const stepId = String(req.params.stepId);
    const task = await repo.findTask(taskId);
    const failedStep = await repo.findStep(stepId);
    if (!task || !failedStep || failedStep.task_id !== taskId) {
      res.status(404).json({ error: "任务或 Step 不存在" }); return;
    }
    if ((parseJson(task.config_json) as { applicationMode?: string } | null)?.applicationMode === 'issue_group_repair') {
      res.status(409).json({ error: 'group_repair_reconfirmation_required', message: '请回到问题组重新核对最新候选建议后发起修复' }); return;
    }
    if (!new Set(["failed", "canceled"]).has(failedStep.status)) {
      res.status(409).json({ error: `只有失败或已取消的 Step 可以继续执行: ${failedStep.status}` }); return;
    }
    const steps = await repo.listSteps(taskId);
    const pendingBusinessAfterInitFailure = failedStep.step_type === "skill_init"
      && steps.filter((item) => item.step_id !== stepId)
        .every((item) => (item.status === "created" && item.step_type !== "skill_init")
          || (TERMINAL_STATUSES.has(item.status) && item.step_type === "skill_init"));
    if (steps.at(-1)?.step_id !== stepId && !pendingBusinessAfterInitFailure) {
      res.status(409).json({ error: "只能继续执行任务的最后一个失败节点" }); return;
    }
    if (steps.some((item) => !TERMINAL_STATUSES.has(item.status)
      && !(pendingBusinessAfterInitFailure && item.status === "created" && item.step_type !== "skill_init"))) {
      res.status(409).json({ error: "任务中已有正在执行的 Step" }); return;
    }

    const config = (parseJson(task.config_json) as {
      dispatchMode?: "message" | "run"; nodeCommands?: NodeCommandYamls;
      input?: { type?: string };
      model?: string;
      diagnoseIntent?: string;
      maxSessions?: number;
      sessionSource?: { mode?: "local" | "service_export"; session_ids?: unknown };
      sessionFilter?: { mode: "explicit"; sessionIdentifiers: string[] };
      startDate?: string; endDate?: string;
      trainBenchDomainId?: string; testBenchDomainId?: string;
      ownerUserId?: string;
      forceMessage?: boolean;
      runtimeMaintenance?: boolean;
      clawwebUrl?: string;
      botEnv?: string;
    } | null) ?? {};
    const runtime = await repo.resolveEvolveBotRuntime(task.user_id, task.bot_id, String(config.botEnv ?? ""));
    const dispatchMode = config.dispatchMode
      ?? await repo.resolveBotDispatchMode(task.user_id, task.bot_id, String(config.botEnv ?? ""));
    const forceMessage = config.forceMessage === true;
    if (failedStep.step_type === "skill_init") {
      const pendingBusiness = steps.find((item) => item.status === "created" && item.step_type !== "skill_init");
      if (!pendingBusiness) {
        res.status(409).json({ error: "Skill 初始化失败后没有待执行的业务节点" }); return;
      }
      await repo.prepareTaskRetry(taskId, config, resolveRequestUserId(req) ?? undefined);
      const result = await startInitialEvolveStep({
        repo, dispatch, task, businessStep: pendingBusiness, runtime,
        clawwebUrl: config.clawwebUrl ?? getClawWebPublicBaseUrl(),
        callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
        initStepNo: Math.max(...steps.map((item) => item.step_no)) + 1,
        businessDispatch: {
          taskId, stepId: pendingBusiness.step_id, stepType: pendingBusiness.step_type,
          userId: task.user_id, botId: task.bot_id, command: pendingBusiness.command,
          mode: dispatchMode, callbackUrl: botCallbackUrl(req, taskId, pendingBusiness.step_id),
          runtime, forceMessage, runtimeMaintenance: config.runtimeMaintenance !== false,
          ...(pendingBusiness.step_type === "optimize" && pendingBusiness.round_no != null ? {
            optimizeArgs: {
              round: pendingBusiness.round_no,
              trainBenchDomainId: config.trainBenchDomainId,
              testBenchDomainId: config.testBenchDomainId,
            },
          } : {}),
        },
      });
      const dispatchedBusiness = result.businessStep ?? await repo.findStep(pendingBusiness.step_id);
      if (!dispatchedBusiness) { res.status(409).json({ error: "待执行的业务节点不存在" }); return; }
      res.status(201).json({ step: stepView(dispatchedBusiness) });
      return;
    }
    const newStepId = id("STEP");
    const failedExt = parseJson(failedStep.ext_json);
    const retryExt: Record<string, unknown> = isRecord(failedExt) ? { ...failedExt } : {};
    delete retryExt.report_delivery; // Delivery receipts belong to the original Step.
    if (stageSkillRepo && coreStageBinding(task, failedStep.step_type)) {
      const answeredStepIds = new Set((await stageSkillRepo.listInteractions(taskId))
        .filter((interaction) => {
          if (interaction.status !== "answered" || !interaction.response_json) return false;
          const request = parseJson(interaction.request_json);
          return !isRecord(request) || request.kind !== "loop_feedback";
        })
        .map((interaction) => interaction.step_id));
      const failedLoop = stageLoopLineage(failedStep);
      const sameLogicalStage = (candidate: EvolveStepRow) => {
        if (candidate.step_type !== failedStep.step_type || candidate.step_no > failedStep.step_no
          || candidate.round_no !== failedStep.round_no) return false;
        const candidateLoop = stageLoopLineage(candidate);
        return failedLoop == null
          ? candidateLoop == null
          : candidateLoop != null && candidateLoop.root_step_id === failedLoop.root_step_id
            && candidateLoop.round === failedLoop.round;
      };
      const logicalAttempts = steps.filter(sameLogicalStage).sort((a, b) => a.step_no - b.step_no);
      let resumeSource: EvolveStepRow | null = failedStep;
      const preservesAnsweredInput = (candidate: EvolveStepRow) => new Set([
        "DISPATCH_FAILED", "STAGE_CORE_EXECUTION_FAILED",
      ]).has(String(candidate.error_code ?? ""));
      while (resumeSource && !preservesAnsweredInput(resumeSource)) {
        const isCanceledWithoutProgress = resumeSource.status === "canceled"
          && resumeSource.output_json == null && !answeredStepIds.has(resumeSource.step_id);
        if (!isCanceledWithoutProgress) {
          resumeSource = null;
          break;
        }
        const sourceIndex = logicalAttempts.findIndex((candidate) => candidate.step_id === resumeSource?.step_id);
        resumeSource = sourceIndex > 0 ? logicalAttempts[sourceIndex - 1] : null;
      }
      const inheritedHumanInputStepIds = resumeSource ? stageRetryLineage(resumeSource)?.human_input_step_ids ?? [] : [];
      const humanInputStepIds = resumeSource
        ? [...new Set([
          ...inheritedHumanInputStepIds,
          ...(answeredStepIds.has(resumeSource.step_id) ? [resumeSource.step_id] : []),
        ])]
        : [];
      if (humanInputStepIds.length > 0) {
        retryExt.retry = {
          previous_step_id: failedStep.step_id,
          human_input_step_ids: humanInputStepIds,
        } satisfies StageRetryLineage;
      }
    }
    const retryStepExt = Object.keys(retryExt).length > 0 ? retryExt : undefined;
    if (failedStep.step_type === "stage_extension") {
      if (!stageSkillRepo) { res.status(503).json({ error: "Stage Skill 服务不可用" }); return; }
      const frozenRun = await stageSkillRepo.findExtensionRun(failedStep.step_id);
      if (!frozenRun || frozenRun.task_id !== taskId) {
        res.status(409).json({ error: "原 Stage Skill 冻结绑定不存在，无法安全重试" }); return;
      }
      const retryStep = await repo.createStep({
        stepId: newStepId,
        taskId,
        stepType: "stage_extension",
        stepNo: Math.max(...steps.map((item) => item.step_no)) + 1,
        roundNo: failedStep.round_no,
        command: referenceMaterialsCommand(task, stageRuntimeCommand(taskId, newStepId, "execute")),
        ext: retryStepExt,
      });
      await stageSkillRepo.createExtensionRun({
        stepId: newStepId,
        taskId,
        stage: frozenRun.stage_key,
        mode: frozenRun.extension_mode,
        implementationId: frozenRun.implementation_id,
        ...(frozenRun.initial_input_json == null ? {} : { initialInput: parseJson(frozenRun.initial_input_json) }),
      });
      await repo.prepareTaskRetry(taskId, config, resolveRequestUserId(req) ?? undefined);
      await dispatchCreatedStep(req, repo, dispatch, task, retryStep, { runtime });
      const refreshed = await repo.findStep(newStepId);
      res.status(201).json({ step: stepView(refreshed ?? retryStep) });
      return;
    }
    let publicCommand: string;
    let dispatchCommand: string;
    let diagnoseJudgeBackend: "subagent" | "api" | undefined;
    let diagnoseApiKey = "";
    if (failedStep.step_type === "diagnose") {
      try { normalizeSessionIds(config.sessionSource?.session_ids, config.sessionSource?.mode ?? "local"); }
      catch (error) {
        res.status(409).json({ error: `冻结 Session 范围无法安全重试：${error instanceof Error ? error.message : String(error)}` }); return;
      }
      const serviceRuntimeSelected = runtime?.botType?.toLowerCase() === "service";
      if (config.sessionSource?.mode === "service_export"
        && !serviceRuntimeSelected && !runtime?.hasServiceBot) {
        res.status(422).json({
          code: "SERVICE_SESSION_SOURCE_UNAVAILABLE",
          error: "所选草稿 Bot 没有可导出的服务态 Session",
        });
        return;
      }
      diagnoseJudgeBackend = readDiagnoseJudgeBackend(failedStep.command);
      diagnoseApiKey = String(req.body?.apiKey ?? "").trim();
      if (diagnoseJudgeBackend === "api"
        && runtime?.provider?.toLowerCase() === "arca") {
        res.status(422).json({
          code: "ARCA_API_JUDGE_UNSUPPORTED",
          error: "ARCA 模式只支持 Agent Judge，不支持传入 API Key",
        });
        return;
      }
      if (diagnoseJudgeBackend === "api" && !diagnoseApiKey) {
        res.status(400).json({ error: "重新执行 API Judge Diagnose 必须提供 apiKey" }); return;
      }
      const template = config.nodeCommands?.diagnose;
      if (template) {
        const systemArgs: Array<[string, string | number]> = [
          ["judge-backend", diagnoseJudgeBackend],
          ["max-sessions", config.maxSessions ?? 10],
          ["task-id", taskId], ["step-id", newStepId],
          ["clawweb-url", config.clawwebUrl ?? getClawWebPublicBaseUrl()],
          ["source-bot-id", task.bot_id],
        ];
        if (config.model && !readNodeCommandOption(template, "model")) {
          systemArgs.push(["model", safeBenchCommandValue("model", config.model)]);
        }
        if (config.sessionSource?.mode === "service_export") {
          systemArgs.push(
            ["source", "service_export"],
            ["source-user-id", task.user_id],
            ["source-download-network", "office"],
          );
        }
        const commonValues = {
          model: config.model ?? "",
          diagnose_intent: quoteCommandArgument(diagnoseIntentWithDates(
            config.diagnoseIntent ? normalizeDiagnoseIntent(config.diagnoseIntent) : "",
            config.startDate, config.endDate,
          )),
          start_date: config.startDate ?? "",
          end_date: config.endDate ?? "",
        };
        publicCommand = renderCommand(template, { ...commonValues, api_key: "******" }, [
          ...systemArgs,
          ...diagnoseSessionFilterSystemArgs(config.sessionFilter),
        ]);
        dispatchCommand = renderCommand(template, {
          ...commonValues,
          api_key: diagnoseJudgeBackend === "api" ? diagnoseApiKey : "******",
        }, [
          ...systemArgs,
          ...diagnoseSessionFilterSystemArgs(config.sessionFilter),
        ]);
        if (diagnoseJudgeBackend === "subagent") {
          publicCommand = withoutDiagnoseApiKey(publicCommand);
          dispatchCommand = withoutDiagnoseApiKey(dispatchCommand);
        }
      } else {
        publicCommand = failedStep.command.replace(/--step[_-]id(?:\s+|=)[^\s]+/i, `--step-id ${newStepId}`);
        dispatchCommand = diagnoseJudgeBackend === "api"
          ? publicCommand.replace(/--api-key(?:\s+|=)\*+/i, `--api-key ${diagnoseApiKey}`)
          : publicCommand;
        if (publicCommand === failedStep.command
          || (diagnoseJudgeBackend === "api" && dispatchCommand === publicCommand)) {
          res.status(409).json({ error: "原 Diagnose 命令缺少可替换参数，无法安全重试" }); return;
        }
      }
      try {
        // Template retries reconstruct the command; copied commands already
        // retain the original material protocol requirement.
        publicCommand = withFrozenSessionIds(publicCommand, config.sessionSource);
        dispatchCommand = withFrozenSessionIds(dispatchCommand, config.sessionSource);
        if (template) {
          publicCommand = referenceMaterialsCommand(task, publicCommand);
          dispatchCommand = referenceMaterialsCommand(task, dispatchCommand);
        }
      } catch (error) {
        res.status(409).json({ error: `冻结 Session 范围无法安全重试：${error instanceof Error ? error.message : String(error)}` }); return;
      }
    } else {
      const replaced = failedStep.command.replace(
        /--step[_-]id(?:\s+|=)[^\s]+/i,
        `--step-id ${newStepId}`,
      );
      if (replaced === failedStep.command) {
        res.status(409).json({ error: "原节点命令缺少 step_id，无法生成重试命令" }); return;
      }
      publicCommand = replaced;
      dispatchCommand = replaced;
      if (failedStep.step_type === "optimize" && !/--owner[_-]id(?:\s|=)/i.test(dispatchCommand)) {
        const ownerUserId = config.ownerUserId ?? task.user_id;
        const ownerArg = ` --owner-id ${safeBenchCommandValue("ownerId", ownerUserId)}`;
        publicCommand += ownerArg;
        dispatchCommand += ownerArg;
      }
    }

    if (!/--clawweb[_-]url(?:\s|=)/i.test(dispatchCommand)) {
      const clawwebArg = ` --clawweb-url ${config.clawwebUrl ?? getClawWebPublicBaseUrl()}`;
      publicCommand += clawwebArg;
      dispatchCommand += clawwebArg;
    }

    const retryStep = await repo.createStep({
      stepId: newStepId,
      taskId,
      stepType: failedStep.step_type,
      stepNo: Math.max(...steps.map((item) => item.step_no)) + 1,
      roundNo: failedStep.round_no,
      command: publicCommand,
      ext: retryStepExt,
    });
    await repo.prepareTaskRetry(taskId, config, resolveRequestUserId(req) ?? undefined);
    const transport = resolveEvolveTransport({
      stepType: retryStep.step_type,
      runtime,
      forceMessage,
      agentMessageOnly: coreStageRequiresAgentMessage(task, retryStep.step_type),
    });
    const selectedCommand = retryStep.step_type === "diagnose" && transport === "baas_execute_command"
      && diagnoseJudgeBackend === "api"
      ? withoutDiagnoseApiKey(publicCommand)
      : dispatchCommand;
    await startInitialEvolveStep({
      repo, dispatch, task, businessStep: retryStep, runtime,
      clawwebUrl: config.clawwebUrl ?? getClawWebPublicBaseUrl(),
      callbackUrl: (createdStepId) => botCallbackUrl(req, taskId, createdStepId),
      initStepNo: Math.max(...steps.map((item) => item.step_no)) + 2,
      businessDispatch: {
        taskId, stepId: newStepId, stepType: retryStep.step_type,
        userId: task.user_id, botId: task.bot_id, command: selectedCommand, mode: dispatchMode,
        callbackUrl: botCallbackUrl(req, taskId, newStepId),
        runtime,
        forceMessage,
        agentMessageOnly: coreStageRequiresAgentMessage(task, retryStep.step_type),
        ...(retryStep.step_type === "diagnose" && transport === "baas_execute_command"
          && diagnoseJudgeBackend === "api" ? {
          secrets: { diagnoseApiKey },
        } : {}),
        ...(retryStep.step_type === "optimize" && retryStep.round_no != null ? {
          optimizeArgs: {
            round: retryStep.round_no,
            trainBenchDomainId: config.trainBenchDomainId,
            testBenchDomainId: config.testBenchDomainId,
          },
        } : {}),
      },
    });
    const refreshed = await repo.findStep(newStepId);
    res.status(201).json({ step: refreshed ? stepView(refreshed) : stepView(retryStep) });
  }));

  router.post("/tasks/:taskId/steps/:stepId/cancel", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const stepId = String(req.params.stepId);
    const task = await repo.findTask(taskId);
    const step = await repo.findStep(stepId);
    if (!task || !step || step.task_id !== taskId) {
      res.status(404).json({ error: "任务或 Step 不存在" }); return;
    }
    if (!new Set(["created", "dispatched", "running", "waiting_context"]).has(step.status)) {
      res.status(409).json({ error: `当前 Step 状态不允许停止: ${step.status}` }); return;
    }
    const steps = await repo.listSteps(taskId);
    const waitingForInitializer = step.status === "created" && step.step_type !== "skill_init"
      && steps.some((item) => item.step_type === "skill_init" && !TERMINAL_STATUSES.has(item.status));
    if (waitingForInitializer) {
      res.status(409).json({ error: "业务节点正在等待 Skill 初始化，不能单独停止" }); return;
    }
    const cancelableInitializer = step.step_type === "skill_init"
      && steps.filter((item) => item.step_id !== stepId)
        .every((item) => item.status === "created" && item.step_type !== "skill_init");
    if (steps.at(-1)?.step_id !== stepId && !cancelableInitializer) {
      res.status(409).json({ error: "只能停止任务的当前运行节点" }); return;
    }
    const reason = String(req.body?.reason ?? "用户手动停止").trim().slice(0, 500) || "用户手动停止";
    const cancellation = await stopCurrent(repo,task,step,reason,resolveRequestUserId(req) ?? undefined);
    const canceled = await repo.findStep(stepId);
    res.json({ step: canceled ? stepView(canceled) : stepView(step), cancellation });
  }));

  router.use("/internal/tasks/:taskId", asyncHandler(async (req, res, next) => {
    if (!repo) { next(); return; }
    const task = await repo.findTask(String(req.params.taskId));
    if (task?.task_type === "runtime_repair") {
      // Only the auxiliary AIS execution may use Evolve's archive and status transport.
      const match = req.method === "POST" && /^\/steps\/([^/]+)\/(report|artifacts\/upload-url)$/.exec(req.path);
      const step = match && (match[2] === "report" || req.body?.executor === "ais")
        ? await repo.findStep(match[1]) : null;
      if (!step || step.task_id !== task.task_id || step.step_type !== "agent_execution"
        || !aisContractForStep(parseJson(task.config_json), parseJson(step.ext_json), step.step_id)?.aisBase.statusHandler) {
        res.status(404).json({ error: "任务不存在" }); return;
      }
    }
    if (task?.task_type === "workflow_repair" || task?.task_type === "repair") {
      res.status(404).json({ error: "任务不存在" }); return;
    }
    next();
  }));

  router.post("/internal/tasks/:taskId/log-archives/:archiveId/bot-callback", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const archive = await repo.findTaskLogArchive(String(req.params.taskId), String(req.params.archiveId));
    if (!archive) { res.status(404).json({ error: "日志归档不存在" }); return; }
    // Transport callbacks are audit-only. Collector reports are the archive state authority.
    res.json({ ok: true });
  }));

  router.post("/internal/tasks/:taskId/log-archives/:archiveId/upload-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const archive = await repo.findTaskLogArchive(taskId, String(req.params.archiveId));
    if (!archive) { res.status(404).json({ error: "日志归档不存在" }); return; }
    if (!['dispatching', 'running'].includes(archive.status)) { res.status(409).json({ error: "终态日志归档不再签发上传 URL" }); return; }
    const { size, sha256, contentType } = req.body ?? {};
    if (!Number.isSafeInteger(size) || Number(size) < 0 || Number(size) > 2 * 1024 * 1024 * 1024
      || !/^[0-9a-f]{64}$/.test(String(sha256 ?? "")) || contentType !== "application/gzip") {
      res.status(400).json({ error: "日志归档元信息不合法" }); return;
    }
    const location = taskLogArchiveLocation(taskId, archive.archive_id);
    const headers: Record<string, string> = { "Content-Type": location.contentType };
    const url = await artifactUrlStore.createSignedUrl(location.objectKey, "PUT", EVOLVE_ARTIFACT_URL_TTL_SECONDS, headers);
    res.json({ method: "PUT", url, headers, expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      artifact: { kind: location.artifactKind, ref: location.ref, size, sha256, contentType: location.contentType } });
  }));

  router.post("/internal/tasks/:taskId/log-archives/:archiveId/report", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const archiveId = String(req.params.archiveId);
    const archive = await repo.findTaskLogArchive(taskId, archiveId);
    if (!archive) { res.status(404).json({ error: "日志归档不存在" }); return; }
    const status = String(req.body?.status ?? "");
    if (!new Set(["running", "succeeded", "failed"]).has(status)) { res.status(400).json({ error: "status 不合法" }); return; }
    let artifact: { ref: string; size: number; sha256: string; contentType: string } | null = null;
    if (status === "succeeded") {
      const raw = req.body?.artifact;
      const location = taskLogArchiveLocation(taskId, archiveId);
      if (!isRecord(raw) || raw.ref !== location.ref || !Number.isSafeInteger(raw.size)
        || !/^[0-9a-f]{64}$/.test(String(raw.sha256 ?? "")) || raw.contentType !== location.contentType) {
        res.status(422).json({ error: "日志归档 Artifact 不合法" }); return;
      }
      artifact = { ref: String(raw.ref), size: Number(raw.size), sha256: String(raw.sha256), contentType: String(raw.contentType) };
    }
    await repo.reportTaskLogArchive({
      taskId, archiveId, status: status as 'running' | 'succeeded' | 'failed', artifact,
      metadata: req.body?.metadata,
      errorCode: isRecord(req.body?.error) ? String(req.body.error.code ?? "") : null,
      errorMessage: isRecord(req.body?.error) ? String(req.body.error.message ?? "").slice(0, 4000) : null,
    });
    res.json({ ok: true });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/claim", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const stepId = String(req.params.stepId);
    const claimed = await repo.claimDispatchedStep(taskId, stepId);
    if (claimed) {
      res.json({ ok: true, taskId, stepId, status: "running" });
      return;
    }
    const step = await repo.findStep(stepId);
    if (!step || step.task_id !== taskId) {
      res.status(404).json({ code: "STEP_NOT_FOUND", error: "Step 不存在" });
      return;
    }
    res.status(409).json({
      ok: false,
      code: "STEP_NOT_DISPATCHABLE",
      status: step.status,
      error: `Step 当前状态不允许启动: ${step.status}`,
    });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/bot-callback", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const stepId = String(req.params.stepId);
    const step = await repo.findStep(stepId);
    if (!step) { res.status(404).json({ error: "step 不存在" }); return; }
    if (req.params.taskId && step.task_id !== String(req.params.taskId)) {
      res.status(404).json({ error: "step 不属于指定 task" }); return;
    }
    const { run_id: runId, bot_id: callbackBotId, status: rawStatus, result, error, metadata } = req.body ?? {};
    if (!runId || !rawStatus) { res.status(400).json({ error: "run_id、status 为必填项" }); return; }
    const normalized = String(rawStatus).toUpperCase();
    const botResponse = parseJson(step.bot_response_json) as {
      evolve_dispatch?: { provider?: string; transport?: string; runner_mode?: string };
    } | null;
    const directMessageRunner = botResponse?.evolve_dispatch?.transport === "message"
      && botResponse.evolve_dispatch.runner_mode === "direct";
    const runnerStart = directMessageRunner
      ? parseDirectRunnerCallback(result, metadata, { taskId: step.task_id, stepId })
      : null;
    const initHasStarted = step.step_type === "skill_init" && step.status !== "dispatched";
    if ((normalized === "FAILED" || normalized === "ERROR") && !initHasStarted && !directMessageRunner) {
      if (!TERMINAL_STATUSES.has(step.status)) {
        const errorMessage = typeof error === "string" ? error : JSON.stringify(error ?? "Bot run failed");
        await repo.updateStepStatus(stepId, {
          status: "failed", errorCode: "BOT_RUN_FAILED", errorMessage, retryable: true,
        });
      }
    }
    if (directMessageRunner && (normalized === "FAILED" || normalized === "ERROR")) {
      console.warn("[clawweb][evolve][message-runner] Bot Callback failed after Message acceptance; Handler report remains authoritative", {
        taskId: step.task_id,
        stepId,
        runId,
        callbackStatus: normalized,
        callbackError: typeof error === "string" ? error.slice(0, 500) : error ?? null,
      });
    }
    if (directMessageRunner && normalized === "COMPLETED" && !runnerStart) {
      console.warn("[clawweb][evolve][message-runner] Bot Callback completed without a valid Runner start result; Handler report remains authoritative", {
        taskId: step.task_id,
        stepId,
        runId,
      });
    }
    res.json({
      ok: true,
      stepId,
      transportStatus: normalized,
      message: "Bot Callback 只记录传输结果；业务状态和 Output 由 Step /report 上报",
      runnerStart: runnerStart ? {
        status: runnerStart.status,
        taskId: runnerStart.task_id,
        stepId: runnerStart.step_id,
        pid: Number(runnerStart.pid),
      } : null,
      bot: { runId, botId: callbackBotId ?? null, result: result ?? null, metadata: metadata ?? null },
    });
  }));

  router.get("/internal/tasks/:taskId/steps/:stepId/input", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const step = await repo.findStep(String(req.params.stepId));
    if (!step) { res.status(404).json({ error: "step 不存在" }); return; }
    if (req.params.taskId && step.task_id !== String(req.params.taskId)) {
      res.status(404).json({ error: "step 不属于指定 task" }); return;
    }
    const task = await repo.findTask(step.task_id);
    if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
    if (step.step_type === "skill_prepare" || step.step_type === "skill_finalize") {
      const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
      const target = config.targetSkill;
      if (!target) { res.status(409).json({ error: "Skill 生命周期 Step 缺少冻结目标" }); return; }
      if (step.step_type === "skill_prepare") {
        const workspacePath = candidateWorkspacePath(task.task_id);
        const packageUrl = await skillPackages.sign(
          target.baseline.ref,
          "GET",
          EVOLVE_ARTIFACT_URL_TTL_SECONDS,
        );
        res.json({
          protocolVersion: "clawevolve.skill-candidate/v1",
          action: "prepare",
          task: { taskId: task.task_id, targetBotId: task.bot_id },
          sourceWorkspace: "/home/admin/.openclaw/workspace",
          candidateWorkspace: workspacePath,
          targetSkill: {
            skillId: target.skillId,
            path: expectedCandidateSkillPath(task.task_id, target.name),
            baselineSha256: target.baseline.sha256,
            package: { method: "GET", url: packageUrl },
          },
          report: { url: `/api/evolve/internal/tasks/${task.task_id}/steps/${step.step_id}/report` },
        });
        return;
      }
      const prepared = requirePreparedSkillCandidate(target);
      const uploadUrl = await skillPackages.sign(
        target.candidate.ref,
        "PUT",
        EVOLVE_ARTIFACT_URL_TTL_SECONDS,
        { "Content-Type": "application/zip" },
      );
      res.json({
        protocolVersion: "clawevolve.skill-candidate/v1",
        action: "finalize",
        task: { taskId: task.task_id, targetBotId: task.bot_id },
        candidateWorkspace: prepared.workspacePath,
        targetSkill: { skillId: target.skillId, path: prepared.skillPath },
        candidatePackage: {
          ref: target.candidate.ref,
          method: "PUT",
          url: uploadUrl,
          headers: { "Content-Type": "application/zip" },
        },
        report: { url: `/api/evolve/internal/tasks/${task.task_id}/steps/${step.step_id}/report` },
      });
      return;
    }
    const coreBinding = coreStageBinding(task, step.step_type);
    if (step.step_type === "stage_extension" || (coreBinding && req.query.view !== "native")) {
      if (!stageSkillRepo) { res.status(503).json({ error: "Stage Skill 服务不可用" }); return; }
      const run = coreBinding ? {
        implementation_id: coreBinding.implementationId,
        stage_key: step.step_type as StageKey,
        extension_mode: "replace" as const,
        initial_input_json: null,
      } : await stageSkillRepo.findExtensionRun(step.step_id);
      const implementation = run
        ? await stageSkillRepo.findImplementation(run.implementation_id)
        : null;
      if (!run || !implementation || !matchesFrozenStageOwner(task, run.stage_key, run.extension_mode, implementation)
        || implementation.stage_key !== run.stage_key
        || implementation.extension_mode !== run.extension_mode) {
        res.status(409).json({ error: "Stage Skill 冻结绑定不存在或不一致" }); return;
      }
      const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
      const fixture = config.stageTest?.fixture;
      let resources: { testSkillFixture: Omit<FrozenStageTestFixture, "ref"> & {
        package: { method: "GET"; url: string };
      } } | undefined;
      if (fixture) {
        if (task.task_type !== "stage_test" || config.stageTest?.implementationId !== run.implementation_id
          || config.stageTest.stage !== run.stage_key || config.stageTest.mode !== run.extension_mode
          || !usesStageTestFixture(config.stageTest.flow, run.stage_key, run.extension_mode)) {
          res.status(409).json({ error: "Stage 测试 fixture 绑定不一致" }); return;
        }
        try { stageTestFixtureInput(task.task_id, fixture, skillPackages); }
        catch { res.status(409).json({ error: "Stage 测试 fixture 与冻结的任务资源不一致" }); return; }
        resources = { testSkillFixture: {
          kind: fixture.kind, fixtureId: fixture.fixtureId, version: fixture.version,
          taskId: task.task_id, sha256: fixture.sha256,
          package: { method: "GET", url: await skillPackages.sign(
            fixture.ref, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS,
          ) },
        } };
      }
      const packageUrl = await skillPackages.sign(
        implementation.package_ref,
        "GET",
        EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      );
      const rawInitialInput = parseJson(run.initial_input_json);
      const stageInput = await stageRuntimeInput(
        repo,
        stageSkillRepo,
        task,
        step,
        run.stage_key,
        run.extension_mode,
        rawInitialInput,
        skillPackages,
      );
      const stageDefinition = findOfficialStage(run.stage_key);
      const inputError = stageDefinition
        ? validateJsonSchema(stageRuntimeInputSchema(stageDefinition, run.extension_mode), stageInput)
        : "Stage 定义不存在";
      if (inputError) {
        res.status(422).json({ error: `Stage 输入不符合协议：${inputError}` }); return;
      }
      const deliveredStageInput = await signedLoopStageInput(stageInput, artifactUrlStore);
      let executionContract: string | undefined;
      try {
        executionContract = planBusinessContract(implementation.static_validation_json, run.stage_key, run.extension_mode);
      } catch (error) {
        res.status(409).json({ error: error instanceof Error ? error.message : String(error) }); return;
      }
      res.json({
        protocolVersion: "clawevolve.stage-runtime/v1",
        task: { taskId: task.task_id, taskType: task.task_type, targetBotId: task.bot_id,
          ...(executionContract ? { ownerUserId: task.user_id } : {}) },
        stage: {
          key: run.stage_key,
          name: findOfficialStage(run.stage_key)?.name ?? run.stage_key,
          mode: run.extension_mode,
          round: step.round_no,
        },
        implementation: {
          implementationId: implementation.implementation_id,
          version: `v${implementation.version_no}`,
          entrypoint: resolveStageImplementationEntrypoint(implementation.static_validation_json),
          packageSha256: implementation.package_sha256,
          ...(executionContract ? { executionContract } : {}),
          package: { method: "GET", url: packageUrl },
        },
        input: deliveredStageInput,
        ...(resources ? { resources } : {}),
        report: { url: `/api/evolve/internal/tasks/${task.task_id}/steps/${step.step_id}/report` },
      });
      return;
    }
    if (step.step_type === "plan" && isInsightImprovementTask(task)) {
      if (!taskSourceService) {
        res.status(503).json({ code: "PLAN_SOURCE_INPUT_UNAVAILABLE", error: "Task Source 服务不可用" }); return;
      }
      const source = await taskSourceService.findView(task.task_id);
      if (!source) {
        res.status(409).json({ code: "PLAN_SOURCE_INPUT_UNAVAILABLE", error: "Task Source 不存在" }); return;
      }
      try {
        const planSource = await taskSourceService.resolvePlanSource(task.task_id);
        res.json({
          protocolVersion: "1.2",
          task: {
            taskId: task.task_id,
            taskType: task.task_type,
            config: parseJson(task.config_json),
          },
          target: { userId: task.user_id, botId: task.bot_id },
          step: {
            stepId: step.step_id,
            stepType: step.step_type,
            stepNo: step.step_no,
            roundNo: step.round_no,
          },
          inputs: { planSource },
          report: { url: `/api/evolve/internal/tasks/${task.task_id}/steps/${step.step_id}/report` },
        });
      } catch (error) {
        const failure: InsightBoundaryError = isInsightBoundaryError(error)
          ? error
          : Object.assign(
            new Error(error instanceof Error ? error.message : String(error)),
            { code: "PLAN_SOURCE_INPUT_UNAVAILABLE", stage: "interface", retryable: true },
          );
        res.status(failure.retryable ? 503 : 422).json({
          code: failure.code,
          error: failure.message,
          stage: failure.stage,
          retryable: failure.retryable,
        });
      }
      return;
    }
    let previous: EvolveStepRow[];
    try {
      previous = await repo.resolveInputSteps(step);
    } catch (error) {
      res.status(409).json({ error: error instanceof Error ? error.message : String(error) });
      return;
    }
    const taskConfig = (parseJson(task.config_json) as Record<string, unknown> | null) ?? {};
    const deliveredMaterials = taskConfig.reference_materials ? await materials.stepInput(taskConfig.reference_materials, task.task_id) : null;
    const planDiagnose = previous.filter((item) => item.step_type === "diagnose" && item.status === "succeeded").at(-1);
    const sourceTaskIds = step.step_type === "optimize"
      ? ((taskConfig.sourceDiagnosisTaskIds as string[] | undefined) ?? [task.task_id])
      : [];
    const diagnosisInputs = step.step_type === "optimize"
      ? await Promise.all(sourceTaskIds.map(async (sourceTaskId, index) => {
        const sourceTask = await repo.findTask(sourceTaskId);
        if (!sourceTask || sourceTask.user_id !== task.user_id || sourceTask.bot_id !== task.bot_id) {
          return { taskId: sourceTaskId, role: index === 0 ? "primary" : "additional", diagnose: null, plan: null };
        }
        const sourceSteps = await repo.listSteps(sourceTaskId);
        const diagnose = sourceSteps.filter((item) => item.step_type === "diagnose" && item.status === "succeeded").at(-1);
        const plan = await logicalStageProducer(repo, stageSkillRepo, sourceTaskId, "plan",
          sourceTaskId === task.task_id ? step.step_no : Number.MAX_SAFE_INTEGER);
        return {
          taskId: sourceTaskId,
          role: index === 0 ? "primary" : "additional",
          diagnose: diagnose ? { stepId: diagnose.step_id, output: parseJson(diagnose.output_json) } : null,
          plan,
        };
      }))
      : undefined;
    res.json({
      protocolVersion: "1.0",
      ...(deliveredMaterials ? { reference_materials: deliveredMaterials } : {}),
      ...(step.step_type === "hardening" && stageSkillRepo ? {
        businessInput: await signedLoopStageInput(
          await stageRuntimeInput(repo, stageSkillRepo, task, step, "hardening", "replace", null, skillPackages),
          artifactUrlStore,
        ),
      } : {}),
      task: {
        taskId: task.task_id, taskType: task.task_type,
        config: parseJson(task.config_json),
      },
      target: { userId: task.user_id, botId: task.bot_id },
      step: {
        stepId: step.step_id, stepType: step.step_type,
        stepNo: step.step_no, roundNo: step.round_no,
      },
      inputs: step.step_type === "plan"
        ? {
          diagnose: planDiagnose
            ? { stepId: planDiagnose.step_id, output: parseJson(planDiagnose.output_json) }
            : null,
        }
        : step.step_type === "optimize"
          ? {
            diagnoses: diagnosisInputs,
            previousRounds: previous
              .filter((item) => item.step_type === "optimize" && item.status === "succeeded")
              .map((item) => ({ stepId: item.step_id, roundNo: item.round_no, output: parseJson(item.output_json) })),
          }
          : {},
      report: { url: `/api/evolve/internal/tasks/${task.task_id}/steps/${step.step_id}/report` },
    });
  }));

  router.get("/internal/tasks/:taskId/steps/:stepId/output", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const step = await repo.findStep(String(req.params.stepId));
    if (!step) { res.status(404).json({ error: "step 不存在" }); return; }
    if (req.params.taskId && step.task_id !== String(req.params.taskId)) {
      res.status(404).json({ error: "step 不属于指定 task" }); return;
    }
    if (step.status !== "succeeded") {
      res.status(409).json({ error: `step 尚未成功: ${step.status}` }); return;
    }
    res.json({
      step: stepView(step),
      output: parseJson(step.output_json),
    });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/artifacts/upload-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const step = await repo.findStep(String(req.params.stepId));
    const task = step ? await repo.findTask(taskId) : null;
    if (!step || !task || step.task_id !== taskId) { res.status(404).json({ error: "Step 不属于指定 Task" }); return; }
    if (TERMINAL_STATUSES.has(step.status)) { res.status(409).json({ error: "终态 Step 不再签发上传 URL" }); return; }
    if (req.body?.executor === "ais") {
      const aisContract = aisContractForStep(parseJson(task.config_json), parseJson(step.ext_json), step.step_id);
      if (!aisContract || aisContract.stepId !== step.step_id) {
        res.status(409).json({ error: "当前 Step 不属于有效的 AIS Base attempt" }); return;
      }
      let request;
      try {
        request = validateAisArtifactRequest(aisContract, req.body?.artifactName, req.body ?? {});
      } catch (error) {
        res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return;
      }
      const headers = { "Content-Type": request.spec.contentType };
      const url = await aisArtifactUrlStore.createSignedUrl(
        request.spec.objectKey, "PUT", EVOLVE_ARTIFACT_URL_TTL_SECONDS, headers,
      );
      res.json({
        schemaVersion: "clawevolve.ais-artifact-url.v1",
        method: "PUT", url, headers,
        expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS,
        objectKey: request.spec.objectKey,
        artifact: {
          name: request.name, objectKey: request.spec.objectKey,
          size: request.size, sha256: request.sha256, contentType: request.spec.contentType,
        },
      });
      return;
    }
    const { kind, round, size, sha256, contentType } = req.body ?? {};
    if (!Number.isSafeInteger(size) || Number(size) < 0 || !/^[0-9a-f]{64}$/.test(String(sha256 ?? ""))) {
      res.status(400).json({ error: "Artifact size 或 sha256 不合法" }); return;
    }
    let location;
    try {
      location = uploadArtifactLocation(taskId, kind, round);
      const isSnapshot = String(kind).startsWith("snapshot-");
      const isBaseline = String(kind).startsWith("baseline-");
      const isRound = String(kind).startsWith("round-");
      if ((isSnapshot && step.step_type !== "pack")
        || ((isBaseline || isRound) && step.step_type !== "optimize")) {
        throw new Error("当前 Step 不允许上传该类型 Artifact");
      }
      if (isBaseline && Number(step.round_no || 0) !== 1) throw new Error("Baseline Artifact 只能由第 1 轮 Optimize Step 上传");
      if (isRound && Number(round) !== Number(step.round_no || 0)) throw new Error("Artifact round 与当前 Step 不一致");
      if (String(contentType) !== location.contentType) throw new Error("Artifact Content-Type 不合法");
    } catch (error) {
      res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const headers: Record<string, string> = {};
    const url = await artifactUrlStore.createSignedUrl(
      location.objectKey, "PUT", EVOLVE_ARTIFACT_URL_TTL_SECONDS, headers,
    );
    res.json({
      schemaVersion: "clawevolve.artifact-url.v1",
      method: "PUT", url, headers,
      expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      expiresAt: new Date(Date.now() + EVOLVE_ARTIFACT_URL_TTL_SECONDS * 1000).toISOString(),
      artifact: {
        kind: location.artifactKind, ref: location.ref,
        size: Number(size), sha256: String(sha256), contentType: location.contentType,
      },
    });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/artifacts/restore-download-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const step = await repo.findStep(String(req.params.stepId));
    const task = step ? await repo.findTask(taskId) : null;
    if (!step || !task || step.task_id !== taskId || step.step_type !== "restore") {
      res.status(404).json({ error: "Restore Step 不存在" }); return;
    }
    if (TERMINAL_STATUSES.has(step.status)) { res.status(409).json({ error: "终态 Restore Step 不再签发下载 URL" }); return; }
    const config = parseJson(task.config_json) as Record<string, unknown> | null;
    const frozenArtifact = isRecord(config?.artifact) ? config.artifact : null;
    if (!config || !frozenArtifact) { res.status(409).json({ error: "Restore Task 缺少冻结 Artifact" }); return; }
    const kind = String(req.body?.kind ?? "");
    let objectKey: string;
    try {
      validatePackArtifact(frozenArtifact);
      objectKey = kind === "manifest"
        ? restoreManifestLocation(String(config.sourceTaskId), config.sourceKind, config.sourceRound).objectKey
        : kind === "artifact"
          ? objectKeyFromFrozenPack(frozenArtifact.ref, String(config.sourceTaskId))
          : (() => { throw new Error("下载类型只能是 manifest 或 artifact"); })();
    } catch (error) {
      res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const url = await artifactUrlStore.createSignedUrl(objectKey, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS);
    res.json({
      schemaVersion: "clawevolve.artifact-url.v1",
      method: "GET", url, headers: {},
      expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      expiresAt: new Date(Date.now() + EVOLVE_ARTIFACT_URL_TTL_SECONDS * 1000).toISOString(),
      source: {
        sourceTaskId: config.sourceTaskId, sourceStepId: config.sourceStepId,
        sourceKind: config.sourceKind, sourceRound: config.sourceRound,
      },
      ...(kind === "artifact" ? { artifact: frozenArtifact } : {}),
    });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/artifacts/accepted-download-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const step = await repo.findStep(String(req.params.stepId));
    if (!step || step.task_id !== taskId || step.step_type !== "optimize" || TERMINAL_STATUSES.has(step.status)) {
      res.status(404).json({ error: "运行中的 Optimize Step 不存在" }); return;
    }
    const sourceRound = Number(req.body?.sourceRound);
    if (!Number.isSafeInteger(sourceRound) || sourceRound < 1 || sourceRound >= Number(step.round_no || 0)) {
      res.status(422).json({ error: "sourceRound 必须早于当前 Optimize Round" }); return;
    }
    const sourceStep = (await repo.listSteps(taskId)).find((item) =>
      item.step_type === "optimize" && item.status === "succeeded" && Number(item.round_no) === sourceRound);
    const sourceOutput = sourceStep ? parseJson(sourceStep.output_json) as Record<string, unknown> | null : null;
    const pack = isRecord(sourceOutput?.pack) ? sourceOutput.pack : null;
    if (!sourceStep || !pack || pack.status !== "available" || !isRecord(pack.artifact)) {
      res.status(404).json({ error: "来源 Round 没有已登记的 accepted Pack" }); return;
    }
    let artifact;
    try {
      artifact = parseEvolveArtifactRef(pack.artifact, { taskId, round: sourceRound, kind: "pack" }).artifact;
    } catch (error) { res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return; }
    const objectKey = objectKeyFromFrozenPack(artifact.ref, taskId);
    const url = await artifactUrlStore.createSignedUrl(objectKey, "GET", EVOLVE_ARTIFACT_URL_TTL_SECONDS);
    res.json({ schemaVersion: "clawevolve.artifact-url.v1", method: "GET", url, headers: {}, expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS, artifact, sourceRound });
  }));

  router.get("/tasks/:taskId/steps/:stepId/diff", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const task = await repo.findTask(String(req.params.taskId));
    const step = await repo.findStep(String(req.params.stepId));
    if (!task || !step || step.task_id !== task.task_id || step.step_type !== "optimize") {
      res.status(404).json({ error: "Optimize Step 不存在" }); return;
    }
    const output = parseJson(step.output_json) as Record<string, unknown> | null;
    const diff = output?.diff as Record<string, unknown> | undefined;
    let parsed;
    try {
      parsed = parseEvolveArtifactRef(diff?.artifact, {
        taskId: task.task_id, round: Number(step.round_no || 0), kind: "diff",
      });
    } catch (error) {
      res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const object = await artifactStore.getObject(parsed.objectKey);
    if (object.content.byteLength > 2 * 1024 * 1024) { res.status(413).json({ error: "Diff 超过 2 MiB 展示上限" }); return; }
    if (object.content.byteLength !== parsed.artifact.size
      || (await import("node:crypto")).createHash("sha256").update(object.content).digest("hex") !== parsed.artifact.sha256) {
      res.status(409).json({ error: "Diff 内容与登记摘要不一致" }); return;
    }
    res.setHeader("Content-Type", "text/x-diff; charset=utf-8");
    res.send(object.content);
  }));

  router.get("/tasks/:taskId/steps/:stepId/pack-download-url", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const taskId = String(req.params.taskId);
    const sourceKind = String(req.query.sourceKind ?? "");
    const task = await repo.findTask(taskId);
    const step = await repo.findStep(String(req.params.stepId));
    if (!task || !step || step.task_id !== taskId || step.status !== "succeeded") {
      res.status(404).json({ error: "Pack 不存在" }); return;
    }
    if (!new Set(["baseline", "snapshot", "round"]).has(sourceKind)) {
      res.status(400).json({ error: "sourceKind 不合法" }); return;
    }
    const sourceRound = sourceKind === "round" ? Number(step.round_no || 0) : 0;
    const registeredPack = (await repo.listPacks(task.user_id, task.bot_id)).find((pack) =>
      pack.source_task_id === taskId && pack.source_step_id === step.step_id
        && pack.source_kind === sourceKind && pack.source_round === sourceRound
        && pack.status === "available");
    if (!registeredPack) { res.status(404).json({ error: "Pack 未登记或不可用" }); return; }
    let artifact;
    try {
      artifact = validatePackArtifact({
        kind: sourceKind === "baseline" ? "baseline_pack" : "pack",
        ref: registeredPack.artifact_ref, size: Number(registeredPack.artifact_size),
        sha256: registeredPack.artifact_sha256, contentType: registeredPack.artifact_content_type,
      });
      const round = Number(step.round_no || 0);
      const expectedSuffix = sourceKind === "baseline"
        ? "/baseline/artifact_v0.zip"
        : sourceKind === "snapshot"
          ? "/snapshots/artifact.zip"
          : `/rounds/round-${String(round).padStart(3, "0")}/artifacts/artifact_v${round}.zip`;
      if (artifact.ref !== `oss://${getArtifactBucket()}/evolution/${taskId}${expectedSuffix}`) {
        throw new Error("Pack 引用与来源不一致");
      }
    } catch (error) {
      res.status(422).json({ error: error instanceof Error ? error.message : String(error) }); return;
    }
    const objectKey = objectKeyFromFrozenPack(artifact.ref, taskId);
    const filename = sourceKind === "baseline" ? `${taskId}-${step.step_id}-baseline.zip`
      : sourceKind === "snapshot" ? `${taskId}-${step.step_id}-snapshot.zip`
        : `${taskId}-${step.step_id}-round-${step.round_no}.zip`;
    const url = await artifactUrlStore.createSignedUrl(
      objectKey,
      "GET",
      EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      {},
      { "response-content-disposition": `attachment; filename="${filename}"` },
    );
    res.json({
      schemaVersion: "clawevolve.pack-download.v1", url,
      filename,
      expiresInSeconds: EVOLVE_ARTIFACT_URL_TTL_SECONDS,
      artifact,
    });
  }));

  // Read-only protocol preflight. Uses the exact parser used by report, before
  // the business Agent is released. It never advances Steps or creates HITL.
  router.post("/internal/tasks/:taskId/steps/:stepId/validate-output", asyncHandler(async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const step = await repo.findStep(String(req.params.stepId));
    if (!step || step.task_id !== String(req.params.taskId)) {
      res.status(404).json({ error: "step 不属于指定 task" }); return;
    }
    const task = await repo.findTask(step.task_id);
    if (!task || TERMINAL_TASK_STATUSES.has(task.status) || TERMINAL_STATUSES.has(step.status)) {
      res.status(409).json({ error: "任务或 Stage 已结束" }); return;
    }
    if (step.step_type !== "stage_extension" && step.step_type !== "hardening" && !coreStageBinding(task, step.step_type)) {
      res.status(409).json({ error: "当前 Stage 未选择业务 Skill" }); return;
    }
    let parsed;
    try {
      parsed = parseStageSkillResult(req.body?.output);
    } catch (error) {
      res.status(422).json({ code: "STAGE_OUTPUT_CONTRACT_INVALID", error: error instanceof Error ? error.message : String(error) }); return;
    }
    if (parsed.kind === "completed" && parsed.loopRequest) {
      if (!stageSkillRepo) { res.status(503).json({ error: "Stage Skill 服务不可用" }); return; }
      // Storage failures must not spend the Agent's protocol correction turn.
      const error = await stageFeedbackLoopError(stageSkillRepo, step);
      if (error) { res.status(422).json({ code: "STAGE_OUTPUT_CONTRACT_INVALID", error }); return; }
    }
    res.json({ ok: true });
  }));

  router.post("/internal/tasks/:taskId/steps/:stepId/report", asyncHandler(withStepReportDelivery(repo, async (req, res) => {
    if (!repo) { res.status(503).json({ error: "数据库不可用" }); return; }
    const stepId = String(req.params.stepId);
    const step = await repo.findStep(stepId);
    if (!step) { res.status(404).json({ error: "step 不存在" }); return; }
    if (req.params.taskId && step.task_id !== String(req.params.taskId)) {
      res.status(404).json({ error: "step 不属于指定 task" }); return;
    }
    const aisTask = await repo.findTask(step.task_id);
    const aisContract = aisTask ? aisContractForStep(parseJson(aisTask.config_json), parseJson(step.ext_json), stepId) : null;
    if (aisContract) {
      const status = String(req.body?.status ?? "").toLowerCase();
      if (aisContract.stepId !== stepId) {
        res.status(409).json({ error: "旧 AIS attempt 不可回调当前任务" }); return;
      }
      if (!["running", "succeeded", "failed"].includes(status)) {
        res.status(400).json({ error: "status 必须为 running/succeeded/failed" }); return;
      }
      const output = req.body?.output;
      if (output != null && !isRecord(output)) {
        res.status(400).json({ error: "output 必须为对象" }); return;
      }
      try {
        if (status === "succeeded") validateAisOutput(step.task_id, aisContract, output, false);
        if (status === "failed" && output != null) validateAisOutput(step.task_id, aisContract, output, true);
      } catch (validationError) {
        res.status(422).json({ error: validationError instanceof Error ? validationError.message : String(validationError) }); return;
      }
      const failure = isRecord(req.body?.error) ? req.body.error : {};
      const normalized = {
        status: status as "running" | "succeeded" | "failed",
        summary: typeof req.body?.summary === "string" ? req.body.summary : undefined,
        ...(output ? { output } : {}),
        ...(status === "failed" ? {
          errorCode: typeof failure.code === "string" ? failure.code : "AIS_EXECUTION_FAILED",
          errorMessage: typeof failure.message === "string" ? failure.message : "AIS 执行失败",
          retryable: failure.retryable !== false,
        } : {}),
      };
      const handlerName = aisContract.aisBase.statusHandler;
      if (handlerName !== undefined) {
        if (typeof handlerName !== "string" || !handlerName || !aisTask) {
          res.status(422).json({ error: "AIS 状态处理配置无效" }); return;
        }
        const handler = deps.aisStatusHandlers && Object.hasOwn(deps.aisStatusHandlers, handlerName)
          ? deps.aisStatusHandlers[handlerName] : undefined;
        if (!handler) {
          res.status(503).json({ error: "AIS 状态处理器不可用" }); return;
        }
        const handled = await handler({ task: aisTask, step, report: normalized });
        if (!handled.applied) { res.status(409).json({ error: "AIS execution 状态已改变" }); return; }
        res.json({ ok: true, duplicate: handled.duplicate === true, taskId: step.task_id, stepId, status });
        return;
      }
      if (TERMINAL_STATUSES.has(step.status)) {
        const sameOutput = output === undefined || JSON.stringify(output) === JSON.stringify(parseJson(step.output_json));
        const sameSummary = normalized.summary === undefined || normalized.summary === (step.summary ?? "");
        const sameError = status !== "failed" || (normalized.errorCode === (step.error_code ?? "")
          && normalized.errorMessage === (step.error_message ?? "")
          && normalized.retryable === Boolean(step.retryable));
        if (step.status === status && sameOutput && sameSummary && sameError) {
          res.json({ ok: true, duplicate: true, taskId: step.task_id, stepId, status }); return;
        }
        res.status(409).json({ error: `Step 已处于终态: ${step.status}` }); return;
      }
      const applied = await repo.applyAisStatus(step.task_id, stepId, normalized);
      if (!applied) { res.status(409).json({ error: "Step 状态已改变" }); return; }
      res.json({ ok: true, duplicate: false, taskId: step.task_id, stepId, status });
      return;
    }
    if (step.step_type === "run_analysis" || step.step_type === "suggestion_apply") {
      res.status(410).json({
        error: "task_guard_managed_callback_required",
        message: "Task Guard steps must use the signed managed callback",
      });
      return;
    }
    const userId = resolveRequestUserId(req);
    const { status, summary, error, output: reportedOutput } = req.body ?? {};
    let output = reportedOutput;
    let loopRequest: StageLoopRequest | undefined;
    let loopRawResult: Record<string, unknown> | undefined;
    if (!status) { res.status(400).json({ error: "status 为必填项" }); return; }
    if (step.step_type === "hardening" && aisTask?.task_type === "hardening" && status === "hardening_progress") {
      const { attempt, diagnosis } = req.body.progress ?? {};
      if (!Number.isSafeInteger(attempt) || attempt < 0 ||
          (diagnosis !== undefined && (typeof diagnosis !== "string" || !diagnosis.trim() || diagnosis.length > 2000))) {
        res.status(400).json({ error: "加固进度无效" }); return;
      }
      const recorded = await repo.recordHardeningProgress(step.task_id, stepId, attempt, diagnosis?.trim());
      res.json({ ok: true, recorded }); return;
    }
    if (!ALLOWED_STATUSES.has(String(status))) { res.status(400).json({ error: `不支持的状态: ${status}` }); return; }
    const reportTask = await repo.findTask(step.task_id);
    const reportCoreBinding = reportTask ? coreStageBinding(reportTask, step.step_type) : null;
    const managedStageExecution = step.step_type === "stage_extension" || step.step_type === "hardening" || Boolean(reportCoreBinding);
    if (managedStageExecution
      && !TERMINAL_STATUSES.has(step.status)) {
      if (!reportTask || TERMINAL_TASK_STATUSES.has(reportTask.status)) {
        res.status(409).json({ error: "任务已结束，不能继续执行 Stage" }); return;
      }
    }
    if (managedStageExecution && status !== "running"
      && status !== "failed" && status !== "canceled") {
      if (!stageSkillRepo) { res.status(503).json({ error: "Stage Skill 服务不可用" }); return; }
      let parsedResult;
      try {
        parsedResult = parseStageSkillResult(step.step_type === "hardening" && isRecord(reportedOutput)
          && !("hitl" in reportedOutput) && !("question" in reportedOutput) && !("result" in reportedOutput)
          ? { hitl: false, result: reportedOutput } : reportedOutput);
      } catch (parseError) {
        res.status(422).json({ error: parseError instanceof Error ? parseError.message : String(parseError) }); return;
      }
      if (parsedResult.kind === "waiting") {
        if (TERMINAL_STATUSES.has(step.status)) {
          res.status(409).json({ error: "Stage 已结束，不能再请求用户补充信息" }); return;
        }
        if (await stageSkillRepo.findWaitingInteraction(step.task_id, step.step_id)) {
          res.status(409).json({ error: "当前 Stage 已在等待用户回答" }); return;
        }
        let businessResume: { request_id: string; question_sha256: string } | undefined;
        try {
          const extensionRun = step.step_type === "stage_extension"
            ? await stageSkillRepo.findExtensionRun(step.step_id)
            : null;
          const implementationId = extensionRun?.implementation_id ?? reportCoreBinding?.implementationId;
          const implementation = implementationId
            ? await stageSkillRepo.findImplementation(implementationId)
            : null;
          const stageKey = extensionRun?.stage_key ?? step.step_type;
          const extensionMode = extensionRun?.extension_mode ?? "replace";
          if (!implementation && step.step_type !== "hardening") throw new Error("Stage Skill 冻结绑定不存在");
          if ((reportCoreBinding && req.body?.progress?.business_resume !== undefined)
            || (implementation && planBusinessContract(implementation.static_validation_json, stageKey, extensionMode))) {
            businessResume = planBusinessResume(req.body?.progress?.business_resume);
          }
        } catch (resumeError) {
          res.status(422).json({ error: resumeError instanceof Error ? resumeError.message : String(resumeError) }); return;
        }
        const interaction = await stageSkillRepo.createInteraction({
          interactionId: `HITL-${randomUUID().slice(0, 12).toUpperCase()}`,
          taskId: step.task_id,
          stepId: step.step_id,
          request: { ...parsedResult.question, ...(businessResume ? { business_resume: businessResume } : {}) },
        });
        await repo.updateStepStatus(step.step_id, {
          status: "waiting_context",
          summary: summary == null ? "等待用户补充信息" : String(summary),
          output: { hitl: true, question: parsedResult.question },
        });
        await repo.recordSkillOperation(step.task_id, {
          status: 'waiting_user_input', outcome: null,
          waitingInteractionId: interaction.interaction_id,
          summary: summary == null ? '等待用户补充信息' : String(summary),
        });
        res.json({
          ok: true,
          stepId,
          status: "waiting_context",
          interaction: {
            interactionId: interaction.interaction_id,
            attempt: interaction.attempt_no,
            question: parsedResult.question,
          },
          nextStep: null,
        });
        return;
      }
      if (status !== "succeeded") {
        res.status(422).json({ error: "hitl=false 时 status 必须是 succeeded" }); return;
      }
      if (parsedResult.loopRequest) {
        const loopError = await stageFeedbackLoopError(stageSkillRepo, step);
        if (loopError) { res.status(422).json({ error: loopError }); return; }
      }
      loopRequest = parsedResult.loopRequest;
      loopRawResult = parsedResult.result;
      if (reportCoreBinding || step.step_type === "hardening") {
        output = parsedResult.result;
      } else {
      const run = await stageSkillRepo.findExtensionRun(step.step_id);
      if (!run) { res.status(409).json({ error: "Stage Skill 运行记录不存在" }); return; }
      const stageDefinition = findOfficialStage(run.stage_key);
      if (!stageDefinition) { res.status(409).json({ error: "Stage Contract 不存在" }); return; }
      let completion;
      try {
        completion = completeStageExtension({
          stage: stageDefinition,
          mode: run.extension_mode,
          result: parsedResult.result,
          builtinOutput: run.extension_mode === "postprocess"
            ? await logicalStageOutput(
              repo,
              stageSkillRepo,
              step.task_id,
              run.stage_key,
              step.step_no,
              step.round_no,
            )
            : null,
        });
      } catch (completionError) {
        res.status(422).json({
          error: completionError instanceof Error ? completionError.message : String(completionError),
        }); return;
      }
      if (run.stage_key === "plan" && run.extension_mode !== "preprocess") {
        if (!benchTemplateRepo) { res.status(503).json({ error: "Bench Template 数据库不可用" }); return; }
        const task = await repo.findTask(step.task_id);
        if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
        const value = completion.kind === "stage_output" ? completion.output : parsedResult.result;
        const domains = value.benchDomains as Record<string, unknown>;
        const items = ((value.benchCases as Record<string, unknown>).items as Array<Record<string, unknown>>);
        for (const item of items) {
          const template = item.template as Record<string, unknown>;
          const expectedDomainId = item.split === "train"
            ? String(domains.trainBenchDomainId) : String(domains.testBenchDomainId);
          const ownerUserId = String(template.ownerUserId);
          const domainId = String(template.domainId);
          const templateName = String(template.templateName);
          const published = await benchTemplateRepo.findByOwnerDomainAndName(ownerUserId, domainId, templateName);
          if (!published || published.status !== "published" || published.published_version == null
            || ownerUserId !== task.user_id || domainId !== expectedDomainId
            || (template.version != null && Number(template.version) !== published.published_version)) {
            res.status(422).json({
              code: "PLAN_TEMPLATE_MISMATCH",
              error: "Plan Bench Case 引用的模板未发布或与冻结 owner/domain/version 不一致",
              ownerUserId, domainId, templateName,
            }); return;
          }
        }
      }
      output = completion.kind === "stage_output" ? completion.output : completion.receipt;
      }
    }
    if (status === "succeeded" && step.step_type === "hardening" && isRecord(output)) {
      const outputError = validateStepOutput("hardening", output);
      if (outputError) { res.status(422).json({ error: outputError }); return; }
      const task = await repo.findTask(step.task_id);
      try {
        const target = task ? preparedStageSkillTarget(task) : null;
        if (!target) throw new Error("Hardening 缺少冻结目标 Skill");
        validateHardeningChangedFiles(target.skillPath, output.changed_files);
      } catch (boundaryError) {
        res.status(422).json({ error: boundaryError instanceof Error ? boundaryError.message : String(boundaryError) }); return;
      }
    }
    if (status === "succeeded" && step.step_type === "skill_prepare") {
      const task = await repo.findTask(step.task_id);
      const config = task ? parseJson(task.config_json) as ExtendedTaskConfig | null : null;
      if (!task || !config?.targetSkill || !isRecord(output)) {
        res.status(409).json({ error: "候选准备上下文不存在" }); return;
      }
      try {
        const targetSkill = recordPreparedSkillCandidate({
          taskId: task.task_id,
          stepId: step.step_id,
          target: config.targetSkill,
          output,
        });
        await repo.updateTaskConfig(task.task_id, { ...config, targetSkill });
      } catch (prepareError) {
        res.status(422).json({
          error: prepareError instanceof Error ? prepareError.message : String(prepareError),
        }); return;
      }
    }
    if (status === "succeeded" && step.step_type === "skill_finalize") {
      const task = await repo.findTask(step.task_id);
      const config = task ? parseJson(task.config_json) as ExtendedTaskConfig | null : null;
      const artifact = isRecord(output) && isRecord(output.artifact) ? output.artifact : null;
      if (!config?.targetSkill || !artifact
        || artifact.ref !== config.targetSkill.candidate.ref
        || !Number.isSafeInteger(Number(artifact.size)) || Number(artifact.size) <= 0
        || !/^[0-9a-f]{64}$/.test(String(artifact.sha256 ?? ""))
        || artifact.contentType !== "application/zip") {
        res.status(422).json({ error: "候选 Skill 包结果与本次任务的冻结上传位置不一致" }); return;
      }
    }
    if (step.status === "canceled" && step.step_type === "optimize") {
      res.json({
        ok: true, duplicate: true, ignored: true, revised: false,
        stepId, status: step.status, reportedStatus: String(status), nextStep: null,
      });
      return;
    }
    if (status === "running" && step.step_type === "optimize" && isRecord(output?.baselineArtifact)) {
      try {
        const baseline = output.baselineArtifact;
        if (baseline.status !== "available" || !isRecord(baseline.artifact)) {
          throw new Error("Optimize 初始 Pack 必须为 available");
        }
        const artifact = validatePackArtifact(baseline.artifact);
        if (artifact.kind !== "baseline_pack"
          || artifact.ref !== `oss://${getArtifactBucket()}/evolution/${step.task_id}/baseline/artifact_v0.zip`) {
          throw new Error("Optimize 初始 Pack 路径与当前 Task 不一致");
        }
        const packTask = await repo.findTask(step.task_id);
        if (!packTask) throw new Error("step 关联任务不存在");
        await registerStepPacks(repo, packTask, step, output);
      } catch (packError) {
        console.warn("[clawweb][evolve][optimize-report] initial Pack registration warning", {
          taskId: step.task_id,
          stepId: step.step_id,
          warning: packError instanceof Error ? packError.message : String(packError),
        });
      }
    }
    if (!loopRequest && status === "succeeded" && step.step_type === "optimize"
      && !(TERMINAL_STATUSES.has(step.status) && output === undefined)) {
      const warnings: OptimizeReportWarning[] = [];
      try {
        warnings.push(...await collectOptimizeReportWarnings(repo, benchRunRepo, step, output));
      } catch (warningError) {
        addOptimizeWarning(
          warnings,
          "OPTIMIZE_WARNING_COLLECTION_FAILED",
          "ClawWeb 未能完成 Optimize 结果辅助检查；不影响本轮上报和调度",
          { error: warningError instanceof Error ? warningError.message : String(warningError) },
        );
      }
      output = {
        ...(isRecord(output) ? output : { reportedOutput: output }),
        clawwebWarnings: warnings,
      };
      for (const warning of warnings) {
        console.warn("[clawweb][evolve][optimize-report]", {
          taskId: step.task_id, stepId: step.step_id, roundNo: step.round_no, ...warning,
        });
      }
      const packTask = await repo.findTask(step.task_id);
      if (!packTask) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      try {
        await registerStepPacks(repo, packTask, step, output);
      } catch (packError) {
        addOptimizeWarning(
          warnings,
          "OPTIMIZE_PACK_REGISTRATION_WARNING",
          "Optimize Pack 登记失败；不影响本轮上报和下一轮调度",
          { error: packError instanceof Error ? packError.message : String(packError) },
        );
        output = { ...(output as Record<string, unknown>), clawwebWarnings: warnings };
      }
    }
    if (status === "succeeded" && step.step_type === "pack") {
      const outputError = validateStepOutput(step.step_type, output);
      if (outputError) { res.status(422).json({ error: outputError }); return; }
      const pack = (output as Record<string, unknown>).pack as Record<string, unknown>;
      if (pack.status !== "available" || !isRecord(pack.artifact)) { res.status(422).json({ error: "Pack 必须为 available" }); return; }
      try {
        const artifact = validatePackArtifact(pack.artifact);
        if (artifact.ref !== `oss://${getArtifactBucket()}/evolution/${step.task_id}/snapshots/artifact.zip`) throw new Error("Pack 路径与当前 Task 不一致");
      } catch (packError) { res.status(422).json({ error: packError instanceof Error ? packError.message : String(packError) }); return; }
    }
    if (status === "succeeded" && step.step_type === "restore") {
      const outputError = validateStepOutput(step.step_type, output);
      if (outputError) { res.status(422).json({ error: outputError }); return; }
      const task = await repo.findTask(step.task_id); const config = task ? parseJson(task.config_json) as Record<string, unknown> | null : null;
      const restore = (output as Record<string, unknown>).restore as Record<string, unknown>;
      const reportedArtifact = isRecord(restore.artifact) ? restore.artifact : {};
      const frozenArtifact = isRecord(config?.artifact) ? config.artifact : {};
      const artifactMatches = ["ref", "size", "sha256", "contentType"].every((key) => reportedArtifact[key] === frozenArtifact[key]);
      const normalizedSourceRound = Number(config?.sourceRound ?? 0);
      if (!config || restore.status !== "succeeded" || restore.sourceTaskId !== config.sourceTaskId
        || restore.sourceKind !== config.sourceKind || Number(restore.sourceRound ?? 0) !== normalizedSourceRound
        || !artifactMatches) {
        res.status(422).json({ error: "Restore 结果与冻结来源不一致" }); return;
      }
    }
    if (step.status === "canceled") {
      res.json({
        ok: true, duplicate: true, ignored: true, revised: false,
        stepId, status: step.status, reportedStatus: String(status), nextStep: null,
      });
      return;
    }
    if (status === "succeeded" && step.step_type === "bench") {
      const outputError = validateStepOutput(step.step_type, output);
      if (outputError) { res.status(422).json({ error: outputError }); return; }
      if (!benchRunRepo) { res.status(503).json({ error: "Bench Run 数据库不可用" }); return; }
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const config = (parseJson(task.config_json) as { bench?: { ownerUserId?: string; domainId?: string } } | null) ?? {};
      const benchRunId = String((output as Record<string, unknown>).benchRunId);
      const run = await benchRunRepo.findByBenchRunId(benchRunId);
      if (!run) { res.status(422).json({ error: "Bench Run 不存在" }); return; }
      const reportedDomainId = (output as Record<string, unknown>).domainId;
      const expectedTemplateOwnerId = String(config.bench?.ownerUserId ?? "").trim();
      const actualRunOwnerId = dbText(run.owner_user_id).trim();
      const expectedDomainId = String(config.bench?.domainId ?? "").trim();
      const actualRunDomainId = dbText(run.domain_id).trim();
      console.info("[clawweb][evolve][bench-report] validating Bench Run ownership", {
        taskId: task.task_id,
        stepId: step.step_id,
        benchRunId,
        taskUserId: task.user_id,
        expectedTemplateOwnerId,
        expectedTemplateOwnerType: typeof config.bench?.ownerUserId,
        runOwnerUserId: run.owner_user_id,
        runOwnerUserIdType: typeof run.owner_user_id,
        taskDomainId: config.bench?.domainId ?? null,
        runDomainId: run.domain_id,
        reportedDomainId: reportedDomainId == null ? null : String(reportedDomainId),
        runStatus: run.status,
      });
      if (!expectedTemplateOwnerId || actualRunOwnerId !== expectedTemplateOwnerId) {
        console.warn("[clawweb][evolve][bench-report] Bench Run owner mismatch", {
          taskId: task.task_id,
          stepId: step.step_id,
          benchRunId,
          expectedTemplateOwnerId,
          actualRunOwnerUserId: actualRunOwnerId,
          expectedTemplateOwnerType: typeof config.bench?.ownerUserId,
          actualRunOwnerType: typeof run.owner_user_id,
        });
        res.status(422).json({
          code: "BENCH_RUN_OWNER_MISMATCH",
          error: `Bench Run owner 校验失败: expected=${expectedTemplateOwnerId || "<missing>"}, actual=${actualRunOwnerId || "<missing>"}`,
          expectedOwnerId: expectedTemplateOwnerId,
          actualOwnerId: actualRunOwnerId,
          expectedType: typeof config.bench?.ownerUserId,
          actualType: typeof run.owner_user_id,
          benchRunId,
          taskId: task.task_id,
          stepId: step.step_id,
        }); return;
      }
      if (!expectedDomainId || actualRunDomainId !== expectedDomainId) {
        console.warn("[clawweb][evolve][bench-report] Bench Run domain mismatch", {
          taskId: task.task_id,
          stepId: step.step_id,
          benchRunId,
          expectedTaskDomainId: expectedDomainId,
          actualRunDomainId,
          reportedDomainId: reportedDomainId == null ? null : String(reportedDomainId),
        });
        res.status(422).json({
          code: "BENCH_RUN_DOMAIN_MISMATCH",
          error: `Bench Run Domain 不一致: expected=${expectedDomainId || "<missing>"}, actual=${actualRunDomainId || "<missing>"}`,
          expectedDomainId,
          actualRunDomainId,
          benchRunId,
          taskId: task.task_id,
          stepId: step.step_id,
        }); return;
      }
      if (run.status !== "succeeded") {
        res.status(422).json({ error: `Bench Run 尚未成功: ${run.status}` }); return;
      }
      const runConfig = (parseJson(run.run_config_json) as { evolveTaskId?: string; evolveStepId?: string } | null) ?? {};
      if (runConfig.evolveTaskId !== task.task_id || runConfig.evolveStepId !== step.step_id) {
        res.status(422).json({ error: "Bench Run 的 Evolve Task/Step 引用不一致" }); return;
      }
      const reportedMetrics = isRecord((output as Record<string, unknown>).metrics)
        ? (output as Record<string, unknown>).metrics as Record<string, unknown>
        : {};
      output = {
        ...(output as Record<string, unknown>),
        domainId: run.domain_id,
        detailUrl: `/evolve/bench/runs/${encodeURIComponent(run.bench_run_id)}`,
        metrics: {
          ...reportedMetrics,
          score: run.score,
          maxScore: run.max_score,
          scoreRatio: run.score != null && run.max_score ? run.score / run.max_score : null,
          passRate: run.pass_rate,
        },
      };
    }
    if (TERMINAL_STATUSES.has(step.status)) {
      if (step.status === status) {
        if (status === "succeeded" && step.step_type === "skill_init") {
          const task = await repo.findTask(step.task_id);
          if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
          const next = await dispatchPendingBusinessStep({
            repo, dispatch, task,
            callbackUrl: (createdStepId) => botCallbackUrl(req, task.task_id, createdStepId),
          });
          res.json({
            ok: true, duplicate: true, revised: false,
            stepId, status: step.status,
            nextStep: next ? { stepId: next.step_id, stepType: next.step_type, roundNo: next.round_no } : null,
          });
          return;
        }
        if (status === "succeeded" && step.step_type === "bench_plan") {
          const task = await repo.findTask(step.task_id);
          if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
          const nextStep = await createBenchEvolutionOptimizeStep(req, repo, dispatch, task);
          res.json({ ok: true, duplicate: true, revised: false, stepId, status: step.status, nextStep });
          return;
        }
        if (status === "succeeded" && output !== undefined && step.step_type !== "optimize") {
          const outputError = validateStepOutput(step.step_type, output);
          if (outputError) { res.status(422).json({ error: outputError }); return; }
        }
        if (status === "succeeded" && output !== undefined && step.step_type === "pack") {
          const packTask = await repo.findTask(step.task_id);
          if (!packTask) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
          await registerStepPacks(repo, packTask, step, output);
        }
        const summaryChanged = summary !== undefined && String(summary) !== (step.summary ?? "");
        const outputChanged = output !== undefined
          && JSON.stringify(output) !== JSON.stringify(parseJson(step.output_json));
        if (status === "succeeded" && (summaryChanged || outputChanged)) {
          const revised = await repo.reviseSucceededStep(stepId, {
            summary: summary === undefined ? undefined : String(summary),
            output: output === undefined ? undefined : output as Record<string, unknown>,
            expectedStep: step.step_type === "diagnose" ? step : undefined,
          });
          if (revised === false && step.step_type === "diagnose") {
            res.status(409).json({ error: "诊断报告已被并发更新，请按已冻结结果重报" }); return;
          }
          if (step.step_type !== "optimize") {
            res.json({
              ok: true, duplicate: false, revised: true,
              stepId, status: step.status, nextStep: null,
            });
            return;
          }
        }
        if (status === "succeeded" && step.step_type === "optimize") {
          const effectiveOutput = output === undefined ? parseJson(step.output_json) : output;
          const nextStep = await advanceOptimizeTask(req, repo, dispatch, step, effectiveOutput, improvementRepo);
          res.json({
            ok: true, duplicate: true, revised: summaryChanged || outputChanged,
            stepId, status: step.status, nextStep,
          });
          return;
        }
        res.json({ ok: true, duplicate: true, revised: false, stepId, status: step.status, nextStep: null }); return;
      }
      res.status(409).json({ error: `step 已处于终态: ${step.status}` }); return;
    }
    if (status === "succeeded" && step.step_type !== "optimize") {
      const outputError = validateStepOutput(step.step_type, output);
      if (outputError) { res.status(422).json({ error: outputError }); return; }
    }
    if (status === "succeeded" && step.step_type === "plan") {
      if (!benchTemplateRepo) { res.status(503).json({ error: "Bench Template 数据库不可用" }); return; }
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const value = output as Record<string, unknown>;
      const domains = value.benchDomains as Record<string, unknown>;
      const items = ((value.benchCases as Record<string, unknown>).items as Array<Record<string, unknown>>);
      for (const item of items) {
        const template = item.template as Record<string, unknown>;
        const expectedDomainId = item.split === "train"
          ? String(domains.trainBenchDomainId) : String(domains.testBenchDomainId);
        const ownerUserId = String(template.ownerUserId);
        const domainId = String(template.domainId);
        const templateName = String(template.templateName);
        const published = await benchTemplateRepo.findByOwnerDomainAndName(ownerUserId, domainId, templateName);
        if (!published || published.status !== "published" || published.published_version == null
          || ownerUserId !== task.user_id || domainId !== expectedDomainId
          || (template.version != null && Number(template.version) !== published.published_version)) {
          res.status(422).json({
            code: "PLAN_TEMPLATE_MISMATCH",
            error: "Plan Bench Case 引用的模板未发布或与冻结 owner/domain/version 不一致",
            ownerUserId, domainId, templateName,
          }); return;
        }
      }
    }
    if (status === "succeeded" && step.step_type === "bench_plan") {
      if (!benchRunRepo) { res.status(503).json({ error: "Bench Run 数据库不可用" }); return; }
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const config = (parseJson(task.config_json) as {
        ownerUserId?: string; trainBenchDomainId?: string; testBenchDomainId?: string; trainBenchOwnerUserId?: string; testBenchOwnerUserId?: string;
      } | null) ?? {};
      const baseline = (output as { baseline: {
        train: { benchRunId: string; domainId: string; ownerUserId: string; producerStepId: string };
        test: { benchRunId: string; domainId: string; ownerUserId: string; producerStepId: string };
      } }).baseline;
      if (baseline.train.benchRunId === baseline.test.benchRunId) {
        res.status(422).json({ error: "Train/Test Baseline 必须使用不同的 Bench Run" }); return;
      }
      for (const [role, reported, expectedDomainId] of [
        ["train", baseline.train, config.trainBenchDomainId],
        ["test", baseline.test, config.testBenchDomainId],
      ] as const) {
        const run = await benchRunRepo.findByBenchRunId(reported.benchRunId);
        const runConfig = run ? (parseJson(run.run_config_json) as {
          evolveTaskId?: string; evolveStepId?: string; role?: string; templates?: unknown;
        } | null) : null;
        const expectedOwnerId = role === "train" ? config.trainBenchOwnerUserId ?? config.ownerUserId : config.testBenchOwnerUserId ?? config.ownerUserId;
        const actualOwnerId = dbText(run?.owner_user_id).trim();
        const actualDomainId = dbText(run?.domain_id).trim();
        if (!run || run.status !== "succeeded" || actualOwnerId !== String(expectedOwnerId ?? "").trim()
          || actualDomainId !== expectedDomainId || reported.domainId !== expectedDomainId
          || reported.ownerUserId !== actualOwnerId || reported.producerStepId !== step.step_id
          || runConfig?.evolveTaskId !== task.task_id || runConfig?.evolveStepId !== step.step_id
          || runConfig?.role !== `baseline_${role}`) {
          res.status(422).json({
            code: "BENCH_PLAN_RUN_MISMATCH",
            error: `${role} Baseline Bench Run 与冻结的 owner/domain 或终态不一致`,
            benchRunId: reported.benchRunId, expectedOwnerId,
            expectedDomainId, actualOwnerId, actualDomainId,
            actualStatus: run?.status,
          }); return;
        }
      }
    }

    if (loopRequest) {
      if (!stageSkillRepo || !reportTask || !loopRawResult) {
        res.status(409).json({ error: "Stage Loop 上下文不存在" }); return;
      }
      if (await stageSkillRepo.findWaitingInteraction(step.task_id, step.step_id)) {
        res.status(409).json({ error: "当前 Stage 已在等待用户反馈" }); return;
      }
      const lineage = stageLoopLineage(step) ?? {
        root_step_id: step.step_id,
        round: 1,
        previous_step_id: null,
      };
      const interaction = await stageSkillRepo.createInteraction({
        interactionId: `LOOP-${randomUUID().slice(0, 12).toUpperCase()}`,
        taskId: step.task_id,
        stepId: step.step_id,
        request: loopQuestion(loopRequest),
      });
      await repo.updateStepStatus(step.step_id, {
        status: "waiting_context",
        summary: summary == null ? "等待用户反馈" : String(summary),
        output: loopRawResult,
        ext: { loop: lineage },
      });
      await repo.recordSkillOperation(step.task_id, {
        status: "waiting_user_input", outcome: null,
        waitingInteractionId: interaction.interaction_id,
        summary: summary == null ? "等待用户反馈" : String(summary),
      });
      res.json({
        ok: true,
        stepId,
        status: "waiting_context",
        interaction: {
          interactionId: interaction.interaction_id,
          attempt: interaction.attempt_no,
          question: loopQuestion(loopRequest),
        },
        nextStep: null,
      });
      return;
    }

    let finalizedTaskState: { status: string; config: Record<string, unknown>; result?: string } | undefined;
    if (status === 'succeeded' && isRecord(output) && diagnoseHasNoCases(output)
      && (step.step_type === 'diagnose' || step.step_type === 'stage_extension')) {
      const finalTask = await repo.findTask(step.task_id);
      const finalConfig = (parseJson(finalTask?.config_json ?? null) as ExtendedTaskConfig | null) ?? {};
      if (finalTask && finalTask.task_type !== 'stage_test' && finalConfig.targetSkill) {
        const run = step.step_type === 'stage_extension' ? await stageSkillRepo?.findExtensionRun(step.step_id) : null;
        const phase = step.step_type === 'diagnose' ? 'builtin'
          : run?.stage_key === 'diagnose' && run.extension_mode !== 'preprocess' ? run.extension_mode : null;
        if (phase && nextStageExecution(taskExtensions(finalTask, 'diagnose'), phase).kind === 'complete') {
          finalizedTaskState = { status: 'completed', config: finalConfig, result: 'no_cases' };
        }
      }
    }
    if (status === 'succeeded' && step.step_type === 'skill_finalize') {
      const finalTask = await repo.findTask(step.task_id);
      const finalConfig = (parseJson(finalTask?.config_json ?? null) as ExtendedTaskConfig | null) ?? {};
      if (finalTask?.task_type !== 'stage_test' && finalConfig.targetSkill && isRecord(output) && isRecord(output.artifact)) {
        finalizedTaskState = { status: 'waiting_acceptance', config: { ...finalConfig,
          targetSkill: { ...finalConfig.targetSkill, candidate: { ...finalConfig.targetSkill.candidate, artifact: output.artifact } } } };
      }
    }
    const reportWritten = await repo.updateStepStatus(stepId, {
      status: String(status), summary: summary == null ? undefined : String(summary),
      output: status === "succeeded" ? output as Record<string, unknown> : undefined,
      errorCode: error?.code == null ? undefined : String(error.code),
      errorMessage: error?.message == null ? undefined : String(error.message),
      retryable: error?.retryable == null ? undefined : Boolean(error.retryable),
      taskState: finalizedTaskState,
      expectedStep: step.step_type === "diagnose" ? step : undefined,
    });
    if (reportWritten === false && step.step_type === "diagnose") {
      const current = await repo.findStep(stepId);
      const sameOutput = output === undefined || JSON.stringify(output) === current?.output_json;
      if (current && current.status === status && sameOutput
        && (summary === undefined || String(summary) === (current.summary ?? ""))) {
        // The winning report alone advances orchestration; a racing replay
        // must not rewrite its frozen Source or dispatch a second model task.
        res.json({ ok: true, duplicate: true, revised: false, stepId, status, nextStep: null }); return;
      }
      res.status(409).json({ error: "诊断报告已被并发更新，请按已冻结结果重报" }); return;
    }
    if (finalizedTaskState?.result === 'no_cases') {
      // The report, task termination and audit committed together. Replays do
      // not enter orchestration, dispatch a model task or manufacture history.
      res.json({ ok: true, duplicate: false, stepId, status, taskStatus: 'completed', nextStep: null, reason: 'diagnose_no_cases' });
      return;
    }
    if (status !== "succeeded") {
      const failedTask = await repo.findTask(step.task_id);
      const failedConfig = failedTask
        ? parseJson(failedTask.config_json) as ExtendedTaskConfig | null
        : null;
      if (failedTask?.task_type === "stage_test" && failedConfig?.stageTest && stageSkillRepo) {
        await stageSkillRepo.updateIntegrationTest(
          failedConfig.stageTest.implementationId,
          failedTask.task_id,
          "test_failed",
        );
      }
    }
    if (status !== "succeeded" && stageSkillRepo
      && (step.step_type === "skill_prepare" || step.step_type === "skill_finalize")) {
      const task = await repo.findTask(step.task_id);
      if (task?.task_type === "stage_test") {
        const run = (await stageSkillRepo.listExtensionRuns(task.task_id)).at(-1);
        if (run) await stageSkillRepo.updateIntegrationTest(run.implementation_id, task.task_id, "test_failed");
      }
    }
    if (step.step_type === "stage_extension" && stageSkillRepo) {
      const run = await stageSkillRepo.findExtensionRun(step.step_id);
      const task = await repo.findTask(step.task_id);
      if (status === "succeeded" && run && task && isRecord(output)) {
        const next = await scheduleStageCut(
          req,
          repo,
          dispatch,
          stageSkillRepo,
          task,
          run.stage_key,
          run.extension_mode,
          { roundNo: step.round_no },
        );
        if (next) {
          res.json({ ok: true, duplicate: false, stepId, status, nextStep: next });
          return;
        }
        const finalStep = await repo.findStep(step.step_id) ?? step;
        const nextStage = await finishLogicalStage(
          req,
          repo,
          dispatch,
          stageSkillRepo,
          task,
          run.stage_key,
          finalStep,
          output,
          improvementRepo,
        );
        res.json({
          ok: true, duplicate: false, stepId, status, nextStep: nextStage,
          ...(run.stage_key === "diagnose" && diagnoseHasNoCases(output)
            ? { reason: "diagnose_no_cases" } : {}),
        });
        return;
      }
    }
    if (status === "succeeded" && step.step_type === "skill_prepare") {
      const task = await repo.findTask(step.task_id);
      if (!task || !stageSkillRepo) { res.status(409).json({ error: "Skill 候选任务上下文不存在" }); return; }
      const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
      const selection = taskStageSelection(config);
      const flow = config.flow
        ? resolveFrozenEvolutionFlow(config.flow)
        : resolveEvolutionFlow(Boolean(config.targetSkill));
      const initialStage = flow.firstStage(selection);
      const next = await scheduleStageCut(req, repo, dispatch, stageSkillRepo, task, initialStage, "start");
      res.json({ ok: true, duplicate: false, stepId, status, nextStep: next });
      return;
    }
    if (status === "succeeded" && step.step_type === "skill_finalize") {
      const task = await repo.findTask(step.task_id);
      if (!task || !isRecord(output) || !isRecord(output.artifact)) {
        res.status(409).json({ error: "候选 Skill 交付上下文不存在" }); return;
      }
      const config = (parseJson(task.config_json) as ExtendedTaskConfig | null) ?? {};
      const target = config.targetSkill;
      if (!target) { res.status(409).json({ error: "任务没有待确认的 Skill" }); return; }
      const nextConfig: ExtendedTaskConfig = {
        ...config,
        targetSkill: {
          ...target,
          candidate: { ...target.candidate, artifact: output.artifact },
        } as FrozenSkillTarget,
      };
      if (task.task_type === "stage_test") {
        if (!config.stageTest || !stageSkillRepo) {
          res.status(409).json({ error: "集成测试缺少 Stage Skill 绑定" }); return;
        }
        await stageSkillRepo.updateIntegrationTest(
          config.stageTest.implementationId,
          task.task_id,
          "test_passed",
        );
        await repo.updateTaskState({ taskId: task.task_id, status: "completed", config: nextConfig });
        res.json({ ok: true, duplicate: false, stepId, status, taskStatus: "completed", nextStep: null });
        return;
      }
      // Finalize report, frozen candidate and audit event were committed together above.
      res.json({ ok: true, duplicate: false, stepId, status, taskStatus: "waiting_acceptance", nextStep: null });
      return;
    }
    if (status === "succeeded" && step.step_type === "skill_init") {
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const next = await dispatchPendingBusinessStep({
        repo, dispatch, task,
        callbackUrl: (createdStepId) => botCallbackUrl(req, task.task_id, createdStepId),
      });
      res.json({
        ok: true, duplicate: false, stepId, status,
        nextStep: next ? { stepId: next.step_id, stepType: next.step_type, roundNo: next.round_no } : null,
      });
      return;
    }
    if (status === "succeeded" && step.step_type === "pack") {
      const packTask = await repo.findTask(step.task_id);
      if (!packTask) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      await registerStepPacks(repo, packTask, step, output);
    }

    const reportedErrorCode = error?.code == null ? "" : String(error.code);
    const isPlanSourceFailure = ["PLAN_SOURCE_", "EVIDENCE_", "SOURCE_"]
      .some((prefix) => reportedErrorCode.startsWith(prefix));
    if (status === "failed" && step.step_type === "plan" && taskSourceService && isPlanSourceFailure) {
      const task = await repo.findTask(step.task_id);
      if (task && isInsightImprovementTask(task)) {
        await taskSourceService.markRuntimeFailure(
          step.task_id,
          reportedErrorCode,
          error?.message == null ? "Plan Source 解析失败" : String(error.message),
        );
      }
    }

    if (status === "succeeded" && stageSkillRepo
      && (step.step_type === "diagnose" || step.step_type === "hardening"
        || step.step_type === "plan" || step.step_type === "optimize")) {
      const task = await repo.findTask(step.task_id);
      const config = task ? parseJson(task.config_json) as ExtendedTaskConfig | null : null;
      if (task && (config?.flow || config?.stageSelection || config?.targetSkill
        || hasEnabledStageExtensions(config?.stageExtensions)) && isRecord(output)) {
        const stage = step.step_type as StageKey;
        const next = await scheduleStageCut(
          req,
          repo,
          dispatch,
          stageSkillRepo,
          task,
          stage,
          "builtin",
          { roundNo: step.round_no },
        );
        if (next) {
          res.json({ ok: true, duplicate: false, stepId, status, nextStep: next });
          return;
        }
        const finalStep = await repo.findStep(step.step_id) ?? step;
        const nextStage = await finishLogicalStage(
          req,
          repo,
          dispatch,
          stageSkillRepo,
          task,
          stage,
          finalStep,
          output,
          improvementRepo,
        );
        res.json({
          ok: true, duplicate: false, stepId, status, nextStep: nextStage,
          ...(stage === "diagnose" && diagnoseHasNoCases(output)
            ? { reason: "diagnose_no_cases" } : {}),
        });
        return;
      }
    }

    if (status === "succeeded" && step.step_type === "diagnose") {
      const diagnoseCases = (output as { cases?: { items?: unknown[] } }).cases?.items;
      if (Array.isArray(diagnoseCases) && diagnoseCases.length === 0) {
        await repo.completeTask(step.task_id);
        res.json({
          ok: true,
          duplicate: false,
          stepId,
          status,
          nextStep: null,
          reason: "diagnose_no_cases",
        });
        return;
      }
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const nextStep = await createPlanStep(req, repo, dispatch, task);
      res.json({
        ok: true, duplicate: false, stepId: stepId, status,
        nextStep,
      });
      return;
    }
    if (status === "succeeded" && step.step_type === "plan") {
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      if (task.task_type === "full") {
        const domains = (output as { benchDomains: { trainBenchDomainId: string; testBenchDomainId: string } }).benchDomains;
        const config = {
          ...((parseJson(task.config_json) as Record<string, unknown> | null) ?? {}),
          trainBenchDomainId: domains.trainBenchDomainId,
          testBenchDomainId: domains.testBenchDomainId,
          maxRounds: Number((parseJson(task.config_json) as Record<string, unknown> | null)?.maxRounds ?? 3),
        };
        await repo.updateTaskConfig(task.task_id, config);
        const updatedTask = await repo.findTask(task.task_id);
        if (!updatedTask) { res.status(409).json({ error: "任务不存在" }); return; }
        const nextStep = await createOptimizeStep(req, repo, dispatch, updatedTask, 1);
        res.json({ ok: true, duplicate: false, stepId, status, nextStep });
        return;
      }
      await repo.completeTask(step.task_id);
    }
    if (status === "succeeded" && step.step_type === "bench_plan") {
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const nextStep = await createBenchEvolutionOptimizeStep(req, repo, dispatch, task);
      res.json({ ok: true, duplicate: false, stepId, status, nextStep });
      return;
    }
    if (status === "succeeded" && step.step_type === "bench") {
      await repo.completeTask(step.task_id);
    }
    if (status === "succeeded" && (step.step_type === "pack" || step.step_type === "restore" || step.step_type === "runtime_cleanup")) {
      await repo.completeTask(step.task_id);
    }
    if (status === "succeeded" && step.step_type === "optimize") {
      const nextStep = await advanceOptimizeTask(req, repo, dispatch, step, output, improvementRepo);
      res.json({ ok: true, duplicate: false, stepId, status, nextStep });
      return;
    }

    if ((status === "succeeded" || status === "failed") && step.step_type === "run_analysis") {
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step 关联任务不存在" }); return; }
      const taskConfig = parseJson(task.config_json) as Record<string, unknown> | null;
      const flowId = String(taskConfig?.flowId ?? "");
      try {
        if (status === "succeeded" && flowId) {
          await repo.completeFlowAnalysis(flowId);
        } else if (flowId) {
          await repo.failFlowAnalysis(flowId);
        }
      } catch (e) {
        console.warn("[clawweb][evolve][run-analysis-report] 更新 flow_runs 分析状态失败", { flowId, error: e instanceof Error ? e.message : String(e) });
      }
      await repo.completeTask(step.task_id);
      res.json({ ok: true, duplicate: false, stepId, status, nextStep: null, flowId });
      return;
    }

    if ((status === "succeeded" || status === "failed") && step.step_type === "suggestion_apply") {
      const task = await repo.findTask(step.task_id);
      if (!task) { res.status(409).json({ error: "step \u5173\u8054\u4efb\u52a1\u4e0d\u5b58\u5728" }); return; }
      const config = parseJson(task.config_json) as Record<string, unknown> | null;
      const suggestionIds = Array.isArray(config?.suggestionIds)
        ? config.suggestionIds.map(String).filter(Boolean)
        : [String(config?.suggestionId ?? "")].filter(Boolean);
      const suggestionId = suggestionIds[0] ?? "";
      const workflowId = String(config?.workflowId ?? "");
      const succeeded = status === "succeeded";
      const note = summary == null ? undefined : String(summary);
      const updatedSuggestions: EvolveSuggestionRow[] = [];
      for (const currentSuggestionId of suggestionIds) {
        try {
          const actor = userId ?? task.created_by ?? "system";
          const updated = succeeded
            ? await repo.markSuggestionAppliedUnverified(currentSuggestionId, {
              actor,
              note: note ?? "Bot 已完成工作流修改，尚未验证业务效果",
            })
            : await repo.updateSuggestionStatus(currentSuggestionId, "failed", {
              action: "failed",
              actor,
              note: note ?? String(error?.message ?? "Bot 应用建议失败"),
              timestamp: new Date().toISOString(),
            });
          if (updated) updatedSuggestions.push(updated);
        } catch (e) {
          console.warn("[clawweb][evolve][suggestion-apply-report] \u66f4\u65b0 suggestion \u72b6\u6001\u5931\u8d25", { suggestionId: currentSuggestionId, error: e instanceof Error ? e.message : String(e) });
        }
        try {
          await repo.recordSuggestionOutcome({
            suggestionId: currentSuggestionId,
            workflowId,
            nodeId: null,
            action: "suggestion_apply",
            applied: succeeded,
            succeeded,
            verdict: succeeded ? "application_succeeded" : "application_failed",
            note: note ?? (succeeded ? undefined : String(error?.message ?? "")),
            sourceTaskId: task.task_id,
            sourceStepId: step.step_id,
            createdBy: userId ?? task.created_by,
          });
        } catch (e) {
          console.warn("[clawweb][evolve][suggestion-apply-report] \u8bb0\u5f55 outcome \u5931\u8d25", { taskId: task.task_id, stepId, suggestionId: currentSuggestionId, error: e instanceof Error ? e.message : String(e) });
        }
      }
      await repo.completeTask(step.task_id);
      res.json({
        ok: true, duplicate: false, stepId, status, nextStep: null,
        suggestionId,
        suggestionIds,
        suggestionStatus: updatedSuggestions[0]?.status,
        suggestionStatuses: updatedSuggestions.map((item) => ({ suggestionId: String(item.id), status: item.status })),
      });
      return;
    }
    res.json({ ok: true, duplicate: false, stepId: stepId, status, nextStep: null });
  })));

  // Workflow-evolution knowledge endpoints. Mounted AFTER the legacy task-creating
  // POST /diagnoses so that legacy callers keep their route unchanged while new
  // GET/POST/PATCH /lessons and GET/diagnoses/:id/promote endpoints are available.

  router.get("/runs/eligible-bots", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !botWorkflowPermissionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Evolve repository 未配置" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const workflowId = textOrNull(req.query.workflowId);
    if (!workflowId) { res.status(400).json({ error: "workflowId 为必填项" }); return; }
    const bots = await repo.listEligibleBotsForAnalyze(userId, workflowId);
    res.json({ bots });
  }));

  router.get("/runs/:flowId/analysis-result", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !workflowEvolutionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Workflow Evolution repository 未配置" });
      return;
    }
    const flowId = String(req.params.flowId ?? "").trim();
    if (!flowId) { res.status(400).json({ error: "flowId 为必填项" }); return; }
    const workflowId = await repo.getWorkflowIdByFlowId(flowId);
    if (!workflowId) { res.status(404).json({ error: "未找到该 flow 对应的工作流" }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, workflowId, "view")) return;
    // workflow-access.md: the analysis result discloses its run's diagnostics, so a
    // Bot-restricted run viewer may only read it when the run itself is readable
    // (flow_runs.origin_bot_id "botId:ownerId").
    const runViewRestriction = await resolveRunViewRestriction(req, res, botWorkflowPermissionRepo, workflowId);
    if (!runViewRestriction) return;
    // An analysis covers a run set and cites evidence across it. A Bot-restricted
    // viewer must be readable on every covered run — checking only the requested
    // flow would leak the diagnostic markers and evidence of the other runs the
    // analysis includes (workflow-access.md).
    const runVisibility = new Map<string, boolean>();
    const canReadRun = async (id: string): Promise<boolean> => {
      if (runViewRestriction.restricted !== true) return true;
      const cached = runVisibility.get(id);
      if (cached !== undefined) return cached;
      const run = await repo!.getFlowRun(id);
      const readable = !!run && knowledgeRunViewScopeCanRead(runViewRestriction.scope, run.origin_bot_id);
      runVisibility.set(id, readable);
      return readable;
    };
    if (!await canReadRun(flowId)) {
      res.status(403).json({ error: "Forbidden", message: "No run view permission for this flow" });
      return;
    }

    const requestedAnalysisId = textOrNull(req.query.analysisId);
    const analysis = requestedAnalysisId
      ? await workflowEvolutionRepo.findAnalysisRunForFlow(requestedAnalysisId, flowId)
      : await workflowEvolutionRepo.findLatestAnalysisRunByFlow(flowId);
    if (!analysis || (analysis.workflow_id != null && analysis.workflow_id !== workflowId)) {
      if (requestedAnalysisId) {
        res.status(404).json({ error: "未找到该运行对应的分析结果" });
        return;
      }
      res.json({ analysis: null });
      return;
    }

    // The analysis is a run set, not one run: enforce visibility on every declared
    // covered flow before returning any of it (fail-closed for a mixed set).
    if (runViewRestriction.restricted) {
      for (const coveredFlowId of analysisDeclaredFlowIds(analysis)) {
        if (!await canReadRun(coveredFlowId)) {
          res.status(403).json({ error: "Forbidden", message: "No run view permission for this analysis" });
          return;
        }
      }
    }

    const base = {
      analysisId: analysis.analysis_id,
      flowId,
      workflowId: analysis.workflow_id ?? workflowId,
      status: analysis.status,
      evidenceStatus: analysis.evidence_status,
      requestedAtMs: analysis.requested_at_ms,
      completedAtMs: analysis.completed_at_ms,
      errorCode: analysis.error_code,
      facts: [] as string[],
      inferences: [] as string[],
      unknowns: [] as string[],
      diagnoses: [] as Array<Record<string, unknown>>,
    };
    if (analysis.status !== "completed" || !analysis.result_json) {
      res.json({ analysis: base });
      return;
    }

    let result;
    try {
      result = validateWorkflowEvolutionAnalysisResult(JSON.parse(analysis.result_json));
      if (result.analysisId !== analysis.analysis_id) throw new Error("analysis result identity mismatch");
    } catch (error) {
      res.status(500).json({
        code: "ANALYSIS_RESULT_INVALID",
        error: "分析结果格式无效",
        message: error instanceof Error ? error.message : String(error),
      });
      return;
    }
    const citedIds = result.diagnoses.flatMap((diagnosis) => diagnosis.evidenceEventIds);
    const evidenceRows = await workflowEvolutionRepo.listEvidenceByEventIds(citedIds);
    // The diagnoses and their cited evidence must also fall inside readable runs;
    // a result that mentions any unreadable run stays hidden in full.
    if (runViewRestriction.restricted) {
      const coveredFlows = new Set([...analysisDeclaredFlowIds(analysis), ...result.diagnoses.flatMap((diagnosis) => diagnosis.flowIds)]);
      for (const coveredFlowId of coveredFlows) {
        if (!await canReadRun(coveredFlowId)) {
          res.status(403).json({ error: "Forbidden", message: "No run view permission for this analysis" });
          return;
        }
      }
      for (const evidenceRow of evidenceRows) {
        if (!await canReadRun(evidenceRow.flow_id)) {
          res.status(403).json({ error: "Forbidden", message: "No run view permission for this analysis evidence" });
          return;
        }
      }
    }
    const evidenceById = new Map(evidenceRows.map((row) => [row.event_id, row]));
    res.json({
      analysis: {
        ...base,
        facts: result.facts,
        inferences: result.inferences,
        unknowns: result.unknowns,
        diagnoses: result.diagnoses.map((diagnosis) => ({
          ...diagnosis,
          sourceEvidence: presentEvidence(diagnosis.evidenceEventIds, evidenceById),
        })),
      },
    });
  }));

  router.get("/runs/:flowId/analysis-progress", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !workflowEvolutionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Workflow Evolution repository 未配置" });
      return;
    }
    const flowId = String(req.params.flowId ?? "").trim();
    if (!flowId) { res.status(400).json({ error: "flowId 为必填项" }); return; }
    const analysis = await workflowEvolutionRepo.findLatestAnalysisRunByFlow(flowId);
    if (!analysis) {
      res.json({ analysisId: null, status: null, progress: null });
      return;
    }
    if (!analysis.task_id || !analysis.step_id) {
      res.json({ analysisId: analysis.analysis_id, status: analysis.status, progress: null });
      return;
    }
    const [task, step] = await Promise.all([
      repo.findTask(analysis.task_id),
      repo.findStep(analysis.step_id),
    ]);
    if (!task || !step || step.task_id !== task.task_id || step.step_type !== "run_analysis") {
      res.status(409).json({ error: "分析任务绑定无效" });
      return;
    }
    if (!await canReadTask(req, task)) { res.status(403).json({ error: "无权查看该分析任务" }); return; }
    const output = parseJson(step.output_json) as { analysisProgress?: unknown } | null;
    res.json({
      analysisId: analysis.analysis_id,
      status: analysis.status,
      taskId: analysis.task_id,
      stepId: analysis.step_id,
      progress: isRecord(output?.analysisProgress) ? output.analysisProgress : null,
    });
  }));

  router.post("/runs/:flowId/analyze", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !botWorkflowPermissionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Evolve repository 未配置" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const flowId = String(req.params.flowId ?? "").trim();
    if (!flowId) { res.status(400).json({ error: "flowId 为必填项" }); return; }
    if (runAnalysisStarter) {
      const requestBody = (req.body ?? {}) as Record<string, unknown>;
      try {
        const result = await runAnalysisStarter.start({
          flowId,
          userId,
          botId: String(requestBody.botId ?? "").trim() || undefined,
          botEnv: requestBody.botEnv ? String(requestBody.botEnv) : undefined,
          force: requestBody.force === true,
        });
        res.json(result);
      } catch (error) {
        if (error instanceof RunAnalysisStartError) {
          const payload = error.statusCode === 502
            ? { error: "消息派发失败", message: error.message, ...error.details }
            : { code: error.code, error: error.message, ...error.details };
          res.status(error.statusCode).json(payload);
          return;
        }
        throw error;
      }
      return;
    }
    const workflowId = await repo.getWorkflowIdByFlowId(flowId);
    if (!workflowId) { res.status(404).json({ error: "未找到该 flow 对应的工作流" }); return; }

    // Guard against duplicate in-flight analysis tasks for the same run.
    const existingTask = await repo.findRunningRunAnalysisTask(flowId);
    const runAnalysisTimeoutMs = 30 * 60 * 1000;
    const dispatchedStallMs = 5 * 60 * 1000;
    if (existingTask) {
      const createdAt = typeof existingTask.gmt_create === "number"
        ? existingTask.gmt_create * 1000
        : new Date(existingTask.gmt_create).getTime();
      const stuckMs = Date.now() - createdAt;
      const inFlightStatuses = ["created", "dispatching", "pending", "running", "analyzing"];

      // Allow retry only if the old task is not stuck.
      if (existingTask.status === "dispatched" && stuckMs < dispatchedStallMs) {
        res.json({ ok: true, taskId: existingTask.task_id, stepId: existingTask.step_id, status: existingTask.status, duplicate: true });
        return;
      }
      if (inFlightStatuses.includes(existingTask.status) && stuckMs < runAnalysisTimeoutMs) {
        res.json({ ok: true, taskId: existingTask.task_id, stepId: existingTask.step_id, status: existingTask.status, duplicate: true });
        return;
      }

      // Old task is stuck; mark it failed so the guard does not block the new one.
      await repo.updateStepStatus(existingTask.step_id, {
        status: "failed",
        errorCode: "RUN_ANALYSIS_TIMEOUT",
        errorMessage: stuckMs >= runAnalysisTimeoutMs
          ? "Analysis task timed out; user re-triggered"
          : "User re-triggered analysis; previous dispatched task canceled",
      });
    }

    // Load run metadata so we can prefer the originating bot.
    const run = await repo.getFlowRun(flowId);
    const originBotIdRaw = run?.origin_bot_id ?? null;
    const originBotId = originBotIdRaw ? String(originBotIdRaw).split(":")[0].trim() : null;

    const body = (req.body ?? {}) as Record<string, unknown>;
    let botId = String(body.botId ?? "").trim();
    let botEnv = body.botEnv ? String(body.botEnv) : undefined;
    const force = body.force === true;
    const eligible = await repo.listEligibleBotsForAnalyze(userId, workflowId);

    function isEligible(id: string, env?: string) {
      return eligible.some((b) => b.botId === id && (env == null || b.env === env));
    }

    if (!botId && originBotId && isEligible(originBotId)) {
      // Prefer the bot that actually ran this flow.
      botId = originBotId;
      botEnv = undefined; // env will be resolved from ac_bots if not provided
    }

    if (!botId) {
      // Auto-select the first eligible OpenClaw bot so the UI can trigger analysis with one click.
      for (const b of eligible) {
        const candRuntime = await repo.resolveEvolveBotRuntime(userId, b.botId, b.env ?? undefined);
        if (candRuntime && (!candRuntime.activeEngine || candRuntime.activeEngine.toLowerCase() === "openclaw")) {
          botId = b.botId;
          botEnv = b.env ?? undefined;
          break;
        }
      }
    }
    if (!botId) { res.status(400).json({ error: "botId 为必填项，且未找到可用的 OpenClaw Bot" }); return; }
    if (!eligible.some((b) => b.botId === botId && (botEnv == null || b.env === botEnv))) {
      res.status(403).json({ error: "所选 Bot 没有该 workflow 的分析/执行权限" });
      return;
    }
    const runtime = await repo.resolveEvolveBotRuntime(userId, botId, botEnv);
    if (!runtime) { res.status(404).json({ error: "无法解析 Bot 运行时" }); return; }
    if (runtime.activeEngine && runtime.activeEngine.toLowerCase() !== "openclaw") {
      res.status(422).json({
        code: "EVOLVE_ENGINE_UNSUPPORTED",
        error: `当前分析任务仅支持 OpenClaw 引擎，所选 Bot 为 ${runtime.activeEngine}`,
        activeEngine: runtime.activeEngine,
      });
      return;
    }
    const taskId = evolveTaskId();
    const stepId = `${taskId}-step-analyze`;
    const analysisId = `AN-${randomUUID().replaceAll("-", "").slice(0, 20).toUpperCase()}`;
    const taskName = `运行日志分析：${flowId}`;
    const baseUrl = getClawWebPublicBaseUrl();
    const callbackUrl = `${baseUrl}/api/evolve/internal/tasks/${encodeURIComponent(taskId)}/steps/${encodeURIComponent(stepId)}/bot-callback`;
    const message = buildRunAnalysisMessage({ analysisId, flowId });
    const shortCommand = `[run-analysis] ${flowId}`;
    const started = await repo.startFlowAnalysis(flowId);
    if (!started) {
      // The flow is already marked analyzing by another concurrent task.
      const latest = await repo.findRunningRunAnalysisTask(flowId);
      if (latest) {
        res.json({ ok: true, taskId: latest.task_id, stepId: latest.step_id, status: latest.status, duplicate: true });
        return;
      }
      res.status(409).json({ error: "该运行正在分析中或已分析完成" });
      return;
    }
    if (!workflowEvolutionRepo) {
      await repo.failFlowAnalysis(flowId);
      res.status(503).json({ error: "Evolution analysis repository 未配置" });
      return;
    }
    try {
      await workflowEvolutionRepo.createAnalysisRun({
        analysisId,
        requestKey: digestCanonicalJson({ analysisId, flowId, workflowId }),
        scopeType: "single_run",
        scope: { flowIds: [flowId] },
        flowId,
        workflowId,
        analysisVersion: WORKFLOW_EVOLUTION_ANALYSIS_VERSION,
        requestedBy: userId,
        requestedAtMs: Date.now(),
        taskId,
        stepId,
      });
    } catch (error) {
      await repo.failFlowAnalysis(flowId);
      res.status(503).json({
        error: "Evolution analysis storage unavailable",
        message: error instanceof Error ? error.message : String(error),
      });
      return;
    }
    await repo.createTaskWithStep({
      task: {
        taskId, taskType: "run_analysis", userId, botId, taskName,
        configJson: JSON.stringify({ analysisId, flowId, workflowId, botId, botEnv: botEnv ?? null, force }),
        createdBy: userId,
      },
      step: { stepId, stepType: "run_analysis", stepNo: 1, command: shortCommand },
    });
    try {
      const dispatchResult = await dispatch({
        taskId, stepPk: 0, stepId, stepType: "run_analysis",
        userId, botId, command: message, mode: "message",
        callbackUrl, runtime, forceMessage: true,
      });
      await repo.markDispatched(stepId, dispatchResult.runId, dispatchResult.sessionId, dispatchResult.platformResponse);
    } catch (dispatchError) {
      console.error(`[clawweb][evolve][run-analysis] dispatch failed for flow ${flowId}`, dispatchError instanceof Error ? dispatchError.message : String(dispatchError));
      await repo.updateStepStatus(stepId, {
        status: "failed",
        errorCode: "DISPATCH_FAILED",
        errorMessage: dispatchError instanceof Error ? dispatchError.message : String(dispatchError),
      });
      await repo.failFlowAnalysis(flowId);
      await workflowEvolutionRepo.failAnalysisRun(analysisId, "DISPATCH_FAILED", Date.now()).catch(() => undefined);
      res.status(502).json({ error: "消息派发失败", message: dispatchError instanceof Error ? dispatchError.message : String(dispatchError) });
      return;
    }
    const diagnosisCount = await repo.countDiagnosesByFlow(flowId);
    const suggestionCount = 0; // suggestion 目前按 workflow 聚合，未按 flow 精确计数
    res.json({ ok: true, analysisId, flowId, status: "analyzing" as const, diagnosisCount, suggestionCount });
  }));

  router.post("/runs/:flowId/reset-analysis", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) { res.status(503).json({ error: "服务不可用" }); return; }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const flowId = String(req.params.flowId ?? "").trim();
    if (!flowId) { res.status(400).json({ error: "flowId 为必填项" }); return; }
    const workflowId = await repo.getWorkflowIdByFlowId(flowId);
    if (!workflowId) { res.status(404).json({ error: "未找到该 flow 对应的工作流" }); return; }
    const eligible = await repo.listEligibleBotsForAnalyze(userId, workflowId);
    if (eligible.length === 0) { res.status(403).json({ error: "无权重置该运行的分析状态" }); return; }
    const canceled = await repo.resetFlowAnalysis(flowId);
    res.json({ ok: true, flowId, canceled });
  }));

  router.get("/suggestions/apply-tasks", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) {
      res.status(503).json({ error: "服务不可用", message: "Evolve repository 未配置" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const raw = req.query.suggestionIds;
    const suggestionIds: string[] = [];
    if (Array.isArray(raw)) {
      for (const item of raw) {
        const s = String(item ?? "").trim();
        if (s) suggestionIds.push(s);
      }
    } else if (typeof raw === "string" && raw.trim()) {
      for (const s of raw.split(",")) {
        const trimmed = s.trim();
        if (trimmed) suggestionIds.push(trimmed); }
    }
    if (suggestionIds.length === 0) { res.status(400).json({ error: "suggestionIds 为必填项" }); return; }
    for (const suggestionId of suggestionIds) {
      const suggestion = await repo.findSuggestionById(suggestionId);
      if (!suggestion) { res.status(404).json({ error: "Suggestion not found" }); return; }
      if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, suggestion.workflow_id, "view")) return;
    }
    const tasks = await repo.listSuggestionApplyTasks(suggestionIds);
    res.json({ tasks });
  }));


  router.get("/suggestions/:suggestionId/eligible-bots", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !botWorkflowPermissionRepo) {
      res.status(503).json({ error: "\u670d\u52a1\u4e0d\u53ef\u7528", message: "Evolve repository \u672a\u914d\u7f6e" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "\u672a\u767b\u5f55" }); return; }
    const suggestion = await repo.findSuggestionById(String(req.params.suggestionId));
    if (!suggestion) { res.status(404).json({ error: "Suggestion not found" }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, suggestion.workflow_id, "edit")) return;
    const bots = await repo.listEligibleBotsForSuggestion(userId, suggestion.workflow_id);
    res.json({ bots });
  }));

  const dispatchSuggestionApplication = async (
    res: Response,
    userId: string,
    suggestions: EvolveSuggestionRow[],
    body: Record<string, unknown>,
    repairSelection?: RepairSelection,
  ): Promise<{ taskId: string; stepId: string; status: string; reportUrl: string; suggestionIds: string[] } | null> => {
    if (!repo) return null;
    const workflowId = repairSelection?.workflowId ?? suggestions[0]?.workflow_id;
    const botId = String(body.botId ?? "").trim();
    const botEnv = body.botEnv ? String(body.botEnv) : undefined;
    if (!workflowId || (!repairSelection && suggestions.length === 0)) { res.status(400).json({ error: "suggestionIds 为必填项" }); return null; }
    if (!botId) { res.status(400).json({ error: "botId 为必填项" }); return null; }
    const eligible = await repo.listEligibleBotsForSuggestion(userId, workflowId);
    if (!eligible.some((b) => b.botId === botId && (botEnv == null || b.env === botEnv))) {
      res.status(403).json({ error: "所选 Bot 没有该 workflow 的编辑权限" });
      return null;
    }

    const suggestionIds = suggestions.map((suggestion) => String(suggestion.id));
    const existingTasks = suggestionIds.length ? await repo.listSuggestionApplyTasks(suggestionIds) : [];
    const activeTask = existingTasks.find((task) =>
      ["created", "pending", "dispatching", "dispatched", "running", "applying"].includes(task.status));
    if (activeTask) {
      res.status(409).json({
        error: "suggestion_application_active",
        message: `建议已有进行中的应用任务 ${activeTask.taskId}`,
        taskId: activeTask.taskId,
      });
      return null;
    }
    const runtime = await repo.resolveEvolveBotRuntime(userId, botId, botEnv);
    if (!runtime) { res.status(404).json({ error: "无法解析 Bot 运行时" }); return null; }
    if (runtime.activeEngine && runtime.activeEngine.toLowerCase() !== "openclaw") {
      res.status(422).json({
        code: "EVOLVE_ENGINE_UNSUPPORTED",
        error: `当前进化流程仅支持 OpenClaw 引擎，所选 Bot 为 ${runtime.activeEngine}`,
        activeEngine: runtime.activeEngine,
      });
      return null;
    }

    const validatedProposals: Array<ReturnType<typeof validateWorkflowPatchProposal>> = [];
    for (const suggestion of suggestions) {
      if (!suggestion.proposal_json) continue;
      try {
        const proposal = validateWorkflowPatchProposal(JSON.parse(suggestion.proposal_json));
        if (proposal.workflowId !== workflowId || digestCanonicalJson(proposal) !== suggestion.proposal_digest) {
          res.status(400).json({ error: "proposal_digest_mismatch", message: `建议 ${suggestion.id} 的 typed proposal 不完整或已被修改` });
          return null;
        }
        validatedProposals.push(proposal);
      } catch (error) {
        res.status(400).json({
          error: "proposal_invalid",
          message: error instanceof Error ? error.message : String(error),
        });
        return null;
      }
    }
    if (validatedProposals.length > 0) {
      if (!db) {
        res.status(503).json({ error: "workflow_spec_unavailable", message: "无法读取当前 Workflow 配置" });
        return null;
      }
      const current = (await db.query<{ spec_json: unknown }>(
        "SELECT spec_json FROM workflow_specs WHERE workflow_id = ? LIMIT 1",
        [workflowId],
      ))[0];
      let currentSpec: unknown;
      try {
        currentSpec = JSON.parse(dbText(current?.spec_json));
      } catch {
        res.status(409).json({ error: "workflow_spec_unavailable", message: "当前 Workflow 配置不存在或无法解析" });
        return null;
      }
      const currentSpecDigest = digestCanonicalJson(currentSpec);
      if (validatedProposals.some((proposal) => proposal.baseSpecDigest !== currentSpecDigest)) {
        res.status(409).json({
          error: "workflow_spec_changed",
          message: "分析后 Workflow 已发生变化，请重新分析或更新修复要求后再应用",
        });
        return null;
      }
    }

    const defaultSpec = repairSelection ? '处理所选问题组建议；先读取当前 YAML，冲突无法确定时停止部署并逐项说明。' : suggestions
      .map((suggestion) => suggestion.fix_spec?.trim() || `${suggestion.failure_signature}（未提供具体修复说明）`)
      .join("\n");
    const applicationSpec = typeof body.applicationSpec === "string" ? body.applicationSpec.trim() : defaultSpec;
    if (!applicationSpec || applicationSpec.length > 20_000) {
      res.status(400).json({ error: "applicationSpec_invalid", message: "本次修复要求不能为空且不能超过 20000 字" });
      return null;
    }
    const edited = applicationSpec !== defaultSpec;
    const taskId = evolveTaskId();
    const stepId = `${taskId}-step-apply`;
    const taskName = repairSelection ? `问题组修复：${repairSelection.candidates.length} 条建议` : suggestions.length === 1
      ? `应用建议：${suggestions[0].failure_signature.slice(0, 40)}`
      : `批量应用 ${suggestions.length} 条工作流建议`;
    const baseUrl = getClawWebPublicBaseUrl();
    const reportUrl = `${baseUrl}/api/evolve/internal/tasks/${encodeURIComponent(taskId)}/steps/${encodeURIComponent(stepId)}/report`;
    const claimToken = randomBytes(32).toString("base64url");
    const claimTokenDigest = createHash("sha256").update(claimToken).digest("hex");
    const proposals = suggestions
      .map((suggestion) => suggestion.proposal_json ? JSON.parse(suggestion.proposal_json) as Record<string, unknown> : null)
      .filter((proposal): proposal is Record<string, unknown> => proposal != null);
    const proposal = proposals.length === 1
      ? proposals[0]
      : proposals.length > 1
        ? { schemaVersion: "workflow-patch-batch/v1", workflowId, proposals }
        : undefined;
    const suggestionRevisions = suggestions.map((suggestion) => ({
      suggestionId: String(suggestion.id),
      proposalDigest: suggestion.proposal_digest ?? null,
      proposal: suggestion.proposal_json ? JSON.parse(suggestion.proposal_json) as Record<string, unknown> : null,
    }));
    const priorTasks = suggestions.length === 1 ? existingTasks : [];
    const previousTask = priorTasks.find((task) => task.proposal
      && ["succeeded", "completed", "applied_unverified"].includes(task.status)
      && task.proposalDigest !== suggestions[0].proposal_digest);
    const previousProposal = previousTask?.proposal ?? undefined;
    const proposalDelta = previousProposal && proposal ? diffSuggestionProposals(previousProposal, proposal) : undefined;
    const diagnosisContext = await buildSuggestionDiagnosisContext(suggestions, workflowEvolutionRepo, repo);
    const message = buildSuggestionApplyMessage({
      taskId,
      stepId,
      workflowId,
      applicationSpec,
      proposal: edited ? undefined : proposal,
      claimToken,
    });
    const shortCommand = suggestions.length === 1
      ? `[suggestion-apply] ${suggestions[0].fix_kind ?? "unknown"} · ${suggestions[0].failure_signature.slice(0, 80)}`
      : `[suggestion-apply] batch · ${suggestions.length} suggestions`;

    await repo.createTaskWithStep({
      ...(repairSelection ? { exclusiveWorkflowId: workflowId } : {}),
      task: {
        taskId, taskType: "suggestion_apply", userId, botId, taskName,
        ...(repairSelection ? { remark: `group-repair:${workflowId}` } : {}),
        configJson: JSON.stringify({
          suggestionId: suggestionIds[0],
          suggestionIds,
          workflowId,
          botId,
          botEnv: botEnv ?? null,
          applicationMode: repairSelection ? 'issue_group_repair' : "task_guard_orchestrated",
          claimTokenDigest,
          suggestionRevisions,
          applicationInput: {
            ...(repairSelection ? { repairSelection } : {}),
            workflowId,
            spec: applicationSpec,
            edited,
            originalProposal: proposal ?? null,
            ...(!edited && proposal ? { proposal } : {}),
            ...(previousProposal ? { previousProposal } : {}),
            ...(proposalDelta ? { proposalDelta } : {}),
            ...(diagnosisContext ? { diagnosisContext } : {}),
            deploy: true,
          },
        }),
        createdBy: userId,
      },
      step: { stepId, stepType: "suggestion_apply", stepNo: 1, command: shortCommand },
    });
    const progressStartedAt = Date.now();
    await repo.updateStepStatus(stepId, {
      status: "dispatching",
      summary: "任务正在派发",
      output: {
        applicationProgress: {
          phase: "task_received",
          message: "任务正在派发",
          elapsedMs: 0,
          updatedAtMs: progressStartedAt,
          history: [{
            phase: "task_received",
            message: "任务正在派发",
            updatedAtMs: progressStartedAt,
          }],
        },
      },
    });
    for (const suggestion of suggestions) {
      await repo.updateSuggestionStatus(suggestion.id, "applying", {
        action: "applying",
        actor: userId,
        note: `应用任务 ${taskId} 正在派发`,
        timestamp: new Date().toISOString(),
      });
      await repo.updateDiagnosesSuggestionStatus(workflowId, suggestion.failure_signature, String(suggestion.id), "applying");
    }
    let dispatchResult;
    try {
      dispatchResult = await dispatch({
        taskId, stepPk: 0, stepId, stepType: "suggestion_apply",
        userId, botId, command: message, mode: "message",
        runtime, forceMessage: true,
      });
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      await repo.markDispatchFailed(stepId, errorMessage);
      for (const suggestion of suggestions) {
        await repo.updateSuggestionStatus(suggestion.id, "failed", {
          action: "failed",
          actor: userId,
          note: `Bot 应用任务派发失败：${errorMessage}`,
          timestamp: new Date().toISOString(),
        });
        await repo.updateDiagnosesSuggestionStatus(workflowId, suggestion.failure_signature, String(suggestion.id), "failed");
      }
      throw error;
    }
    await repo.markDispatched(stepId, dispatchResult.runId, dispatchResult.sessionId, dispatchResult.platformResponse);
    return { taskId, stepId, status: "running", reportUrl, suggestionIds };
  };

  router.get('/group-repairs', asyncHandler(async (req: Request, res: Response) => {
    if (!db || !repo || !botWorkflowPermissionRepo) { res.status(503).json({ error: 'service_unavailable' }); return; }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: 'unauthorized' }); return; }
    const workflowId = typeof req.query.workflowId === 'string' ? req.query.workflowId : '';
    const signature = typeof req.query.signature === 'string' ? req.query.signature : '';
    if (!workflowId || !signature) { res.status(400).json({ error: 'invalid_group' }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, workflowId, 'edit')) return;
    // workflow-access.md: repair candidates and group digests disclose run-derived
    // proposals, so a Bot-restricted editor only reads their scoped rebuild.
    const groupRepairRestriction = await resolveRunViewRestriction(req, res, botWorkflowPermissionRepo, workflowId);
    if (!groupRepairRestriction) return;
    // Historical group-repair selections freeze run-derived candidates and flow
    // ids; a Bot-restricted editor only reads the selections inside their runs.
    const readableRepairFlows = groupRepairRestriction.restricted
      ? await readableRunFlowIds(db, workflowId, groupRepairRestriction.scope)
      : undefined;
    const group = (await new IssueAggregationRepository(db).list(workflowId, ISSUE_AGGREGATION_INPUT_V2, undefined,
      undefined, groupRepairRestriction.restricted ? groupRepairRestriction.scope : undefined)).find(group => group.signature === signature);
    const rows = await db.query<{ task_id: string; config_json: string; status: string; output_json: string | null; summary: string | null }>(
      `SELECT t.task_id, t.config_json, s.status, s.output_json, s.summary FROM ce_tasks t JOIN ce_steps s ON s.task_id = t.task_id
       WHERE t.remark = ? ORDER BY t.id DESC LIMIT 50`, [`group-repair:${workflowId}`]);
    const tasks = rows.flatMap(row => {
      const config = JSON.parse(row.config_json);
      const selection = config.applicationInput?.repairSelection;
      if (selection?.signature !== signature) return [];
      if (readableRepairFlows && !repairSelectionFullyReadable(selection, readableRepairFlows)) return [];
      const output = JSON.parse(row.output_json ?? 'null');
      return [{ taskId: row.task_id, status: row.status, summary: row.summary, selection,
        progress: output?.applicationProgress, outcomes: output?.repairOutcomes ?? [], deployResult: output?.deployResult }];
    });
    res.json({ capability: 'issue-group-repair/v1', inputDigest: group?.inputDigest ?? null, candidates: group ? repairCandidates(group) : [],
      uncovered: group?.sources.filter(source => !source.proposal).length ?? 0,
      bots: await repo.listEligibleBotsForSuggestion(userId, workflowId), tasks });
  }));

  router.post('/group-repairs', asyncHandler(async (req: Request, res: Response) => {
    if (!db || !repo || !botWorkflowPermissionRepo) { res.status(503).json({ error: 'service_unavailable' }); return; }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: 'unauthorized' }); return; }
    const body = req.body ?? {};
    if (typeof body.workflowId !== 'string' || typeof body.signature !== 'string') { res.status(400).json({ error: 'invalid_group' }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, body.workflowId, 'edit')) return;
    // workflow-access.md: validate the digest against the caller's own scoped
    // rebuild — the digest frozen by GET /group-repairs — so a Bot-restricted
    // editor is not held to an unscoped group they can never reproduce.
    const groupRepairRestriction = await resolveRunViewRestriction(req, res, botWorkflowPermissionRepo, body.workflowId);
    if (!groupRepairRestriction) return;
    const group = (await new IssueAggregationRepository(db).list(body.workflowId, ISSUE_AGGREGATION_INPUT_V2, undefined,
      undefined, groupRepairRestriction.restricted ? groupRepairRestriction.scope : undefined)).find(group => group.signature === body.signature);
    if (!group) { res.status(409).json({ error: 'group_changed' }); return; }
    let selection: RepairSelection;
    try { selection = selectRepairCandidates(group, body.inputDigest, body.candidateIds); }
    catch (error) { res.status(409).json({ error: error instanceof Error ? error.message : 'invalid_selection' }); return; }
    try {
      const result = await dispatchSuggestionApplication(res, userId, [], body, selection);
      if (result) res.json({ ok: true, ...result });
    } catch (error) {
      if (error instanceof Error && ['group_repair_active', 'workflow_spec_unavailable', 'selection_too_large'].includes(error.message)) { res.status(409).json({ error: error.message }); return; }
      throw error;
    }
  }));

  router.post("/suggestions/apply-batch", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !botWorkflowPermissionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Evolve repository 未配置" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const body = (req.body ?? {}) as Record<string, unknown>;
    const rawIds = Array.isArray(body.suggestionIds) ? body.suggestionIds : [];
    const suggestionIds = Array.from(new Set(rawIds.map(String).map((id) => id.trim()).filter(Boolean)));
    if (suggestionIds.length === 0) { res.status(400).json({ error: "suggestionIds 为必填项" }); return; }
    if (suggestionIds.length > 20) { res.status(400).json({ error: "单次最多应用 20 条建议" }); return; }
    const suggestions: EvolveSuggestionRow[] = [];
    for (const suggestionId of suggestionIds) {
      const suggestion = await repo.findSuggestionById(suggestionId);
      if (!suggestion) { res.status(404).json({ error: `Suggestion not found: ${suggestionId}` }); return; }
      suggestions.push(suggestion);
    }
    const workflowId = suggestions[0].workflow_id;
    if (suggestions.some((suggestion) => suggestion.workflow_id !== workflowId)) {
      res.status(400).json({ error: "批量应用仅支持同一 workflow 的建议" });
      return;
    }
    const invalid = suggestions.find((suggestion) => !["pending", "adopted", "failed"].includes(suggestion.status));
    if (invalid) {
      res.status(409).json({ error: `建议 ${invalid.id} 当前状态为 ${invalid.status}，不能发起应用` });
      return;
    }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, workflowId, "edit")) return;
    const result = await dispatchSuggestionApplication(res, userId, suggestions, body);
    if (result) res.json({ ok: true, ...result });
  }));

  router.post("/suggestions/:suggestionId/apply", asyncHandler(async (req: Request, res: Response) => {
    if (!repo || !botWorkflowPermissionRepo) {
      res.status(503).json({ error: "服务不可用", message: "Evolve repository 未配置" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "未登录" }); return; }
    const suggestion = await repo.findSuggestionById(String(req.params.suggestionId));
    if (!suggestion) { res.status(404).json({ error: "Suggestion not found" }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, suggestion.workflow_id, "edit")) return;
    if (!["pending", "adopted", "failed"].includes(suggestion.status)) {
      res.status(409).json({ error: `当前建议状态为 ${suggestion.status}，不能发起应用` });
      return;
    }
    const result = await dispatchSuggestionApplication(res, userId, [suggestion], (req.body ?? {}) as Record<string, unknown>);
    if (result) res.json({ ok: true, ...result });
  }));


  router.post("/suggestions/:suggestionId/action", asyncHandler(async (req: Request, res: Response) => {
    if (!repo) {
      res.status(503).json({ error: "\u670d\u52a1\u4e0d\u53ef\u7528", message: "Evolve repository \u672a\u914d\u7f6e" });
      return;
    }
    const userId = resolveRequestUserId(req);
    if (!userId) { res.status(401).json({ error: "\u672a\u767b\u5f55" }); return; }
    const suggestion = await repo.findSuggestionById(String(req.params.suggestionId));
    if (!suggestion) { res.status(404).json({ error: "Suggestion not found" }); return; }
    if (!await requireWorkflowAccess(req, res, botWorkflowPermissionRepo, suggestion.workflow_id, "edit")) return;
    const body = (req.body ?? {}) as Record<string, unknown>;
    const action = String(body.action ?? "").trim();
    if (!action || !["adopt", "adopted", "reject", "rejected", "bench", "benched", "verify", "verified", "ineffective"].includes(action)) {
      res.status(400).json({ error: "Bad Request", message: "action must be one of adopt, reject, bench, verify, ineffective" });
      return;
    }
    const statusMap: Record<string, string> = { adopt: "adopted", adopted: "adopted", reject: "rejected", rejected: "rejected", bench: "benched", benched: "benched", verify: "verified", verified: "verified", ineffective: "ineffective" };
    const nextStatus = statusMap[action];
    const actor = userId || (typeof body.actor === "string" ? body.actor : "system");
    const note = typeof body.note === "string" ? body.note : null;
    const updated = nextStatus === "verified" || nextStatus === "ineffective"
      ? await repo.markSuggestionVerification(suggestion.id, nextStatus, { actor, note })
      : await repo.updateSuggestionStatus(suggestion.id, nextStatus, {
        action, actor, note, timestamp: new Date().toISOString(),
      });
    if (!updated) {
      res.status(500).json({ error: "Internal Server Error", message: "\u66f4\u65b0 suggestion \u72b6\u6001\u5931\u8d25" });
      return;
    }
    await repo.updateDiagnosesSuggestionStatus(suggestion.workflow_id, suggestion.failure_signature, String(suggestion.id), nextStatus);
    const recorded = await repo.recordSuggestionAction({
      workflowId: suggestion.workflow_id,
      signature: suggestion.failure_signature,
      action: nextStatus,
      nodeId: suggestion.node_id,
      fixKind: suggestion.fix_kind,
      note,
      createdBy: actor,
    });
    res.json({ suggestion: updated, action: recorded });
  }));

  router.use(createEvolveKnowledgeRouter(
    db ?? (repo as unknown as { db: IDatabase }).db,
    repo,
    botWorkflowPermissionRepo,
  ));

  return router;
}
