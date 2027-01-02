import { createTeamclawRouter } from "./routes/teamclaw.js";
import type { TeamclawBotDirectory } from "./services/evolve/teamclaw-scope.js";
import { SkillPackageStorage, type SkillPackageStorageOptions } from "./services/object-storage/skill-package-storage.js";
import { resolveEvolveHostCapabilities } from "./services/evolve/host-capabilities.js";
import type { Router } from "express";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { BotDirectory } from "@avernet/clawweb-shared/server/services/bot-directory";
import type { EvolveRepository } from "./repositories/evolve-repository.js";
import { ExactRunAnalysisRepository } from "./repositories/exact-run-analysis-repository.js";
import { BenchDomainRepository } from "./repositories/bench-domain-repository.js";
import { BenchTemplateRepository } from "./repositories/bench-template-repository.js";
import { BenchRunRepository } from "./repositories/bench-run-repository.js";
import { BenchTemplateVersionRepository } from "./repositories/bench-template-version-repository.js";
import { BenchTaskResultRepository } from "./repositories/bench-task-result-repository.js";
import { BenchArtifactRepository } from "./repositories/bench-artifact-repository.js";
import { BenchTagRepository } from "./repositories/bench-tag-repository.js";
import { SqlCompressionQueue } from "./repositories/compression-queue.js";
import { compressionCommands } from "./services/compression-jobs.js";
import { createCompressionCommandsRouter, type CompressionLaunchHost } from "./routes/compression-commands.js";
import { ContextCompressionBenchRepository } from "./repositories/context-compression-bench-repository.js";
import { AppConfigRepository } from "./repositories/app-config-repository.js";
import { createAppConfigRouter } from "./routes/app-config.js";
import { StageSkillRepository } from "./repositories/stage-skill-repository.js";
import { SkillAssetRepository } from "./repositories/skill-asset-repository.js";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { createEvolveRouter, type EvolveRouterDeps } from "./routes/evolve.js";
import {
  createInternalEvolveRouter,
  type InternalEvolveWorkflowRuntime,
} from "./routes/internal/evolve.js";
import { createInternalTaskGuardRouter } from "./routes/internal/task-guard.js";
import { registerGeneratedBenchDomainRoute, type GeneratedBenchBotSpaceResolver } from "./routes/generated-bench-domain.js";
import { Router as createRouter } from "express";
import { createBenchRouter } from "./routes/bench.js";
import { createContextCompressionBenchRouter } from "./routes/context-compression-bench.js";
import { createStageSkillsRouter } from "./routes/stage-skills.js";
import { createSkillAssetsRouter } from "./routes/skill-assets.js";
import { dispatchEvolveCommand, cancelEvolveExecution, dispatchEvolveTaskLogArchive, type EvolveDispatchInput } from "./services/evolve-dispatcher.js";
import { configureArtifactBucket, type ObjectStore } from "./services/object-storage/oss-object-store.js";
import { startRunAnalysisTimeoutSweeper } from "./services/evolve/run-analysis-timeout.js";
import { startSuggestionApplyTimeoutSweeper } from "./services/evolve/suggestion-apply-timeout.js";
import { configureClawWebPublicBaseUrl } from "./env.js";
import type { ClawInsightInternalApi } from "./internal/module-api.js";
import type { BotSkillGateway } from "./contracts/bot-skill-gateway.js";
import type { SpaceDirectory } from "./contracts/space-directory.js";
import { createEvolveSpacesRouter } from "./routes/evolve-spaces.js";
import type { EvolveExtension } from "./contracts/evolve-extension.js";
import { createSkillTaskDefaultsRouter } from "./routes/skill-task-defaults.js";
import { spaceAccessErrorHandler } from "./services/evolve/space-access.js";
import { normalizeEvolveModelConfig, type EvolveModelConfig } from "./model-config.js";

export type ClawevolveModuleOptions = {
  /** Trusted composition-root selection; defaults to internalversion. */
  version?: "openversion" | "internalversion";
  db: IDatabase;
  compressionLaunch?: CompressionLaunchHost;
  /** Optional reader for trace and observation queries in run archives. */
  getLogDb?: () => Pick<IDatabase, "query">;
  /** Optional read-only Bot metadata connection for local Singlebox. */
  botDb?: Pick<IDatabase, "query">;
  dispatch?: EvolveRouterDeps["dispatch"];
  /** Host-selected routing; public execution does not infer topology from deployment environment names. */
  resolveExecutionOptions?: (input: Pick<EvolveDispatchInput, "runtime">) =>
    Pick<EvolveDispatchInput, "transport" | "runnerEnvironment">;
  dispatchTaskLogArchive?: EvolveRouterDeps["dispatchTaskLogArchive"];
  cancelExecution?: EvolveRouterDeps["cancelExecution"];
  artifactStore?: ObjectStore;
  artifactUrlStore?: Pick<ObjectStore, "createSignedUrl">;
  /** Signing store whose endpoint is reachable from AIS containers. */
  aisArtifactUrlStore?: Pick<ObjectStore, "createSignedUrl">;
  aisStatusHandlers?: EvolveRouterDeps["aisStatusHandlers"];
  artifactBucket?: string;
  skillPackageStorage?: SkillPackageStorageOptions;
  clawInsight?: ClawInsightInternalApi;
  taskSourceService?: EvolveRouterDeps["taskSourceService"];
  resolveRepairActor?: EvolveRouterDeps["resolveRepairActor"];
  publicBaseUrl?: string;
  trustedPublicOrigins?: readonly string[];
  workflowRuntime?: InternalEvolveWorkflowRuntime;
  hostLocalSkills?: BotSkillGateway;
  hostSpaces?: SpaceDirectory;
  /** Host opt-in for local development: omit team membership expansion in the legacy task list. */
  localTaskVisibilityOnly?: boolean;
  hostTeamclawBots?: TeamclawBotDirectory;
  hostTeamclawSpaces?: SpaceDirectory;
  /** Host Bot roster for the documented browser view-union: exact Bot grants of the
   * Bots it returns are inherited additively. Hosts without it retain direct grants. */
  hostBotDirectory?: Pick<BotDirectory, "listBots">;
  resolveGeneratedBenchBotSpace?: GeneratedBenchBotSpaceResolver;
  hostExtensions?: readonly EvolveExtension[];
  /** Host-owned model catalog. Public code intentionally defines no provider defaults. */
  modelConfig?: EvolveModelConfig;
};

export type ClawevolveModule = {
  dispatch: NonNullable<EvolveRouterDeps["dispatch"]>;
  publicRouter: Router;
  internalRouter: Router;
  taskGuardRouter: Router;
  benchRouter: Router;
  repositories: {
    evolve: EvolveRepository;
    benchDomain: BenchDomainRepository;
    benchTemplate: BenchTemplateRepository;
    benchTemplateVersion: BenchTemplateVersionRepository;
    benchRun: BenchRunRepository;
    benchTaskResult: BenchTaskResultRepository;
    contextCompressionBench: ContextCompressionBenchRepository;
  };
  start(): Promise<void>;
  stop(): Promise<void>;
};

/**
 * The single composition root for both embedded ClawWeb and Singlebox modes.
 * Environment-specific transports, evidence, and artifact storage are injected;
 * the domain routes and repositories are identical in both modes.
 */
export function createClawevolveModule(options: ClawevolveModuleOptions): ClawevolveModule {
  const { db } = options;
  if (db.dbType === "noop") throw new Error("Clawevolve requires an available database");
  configureClawWebPublicBaseUrl(options.publicBaseUrl, options.trustedPublicOrigins);
  configureArtifactBucket(options.artifactBucket);

  const skillPackages = new SkillPackageStorage(options.skillPackageStorage, options.artifactStore, options.artifactUrlStore);
  const evolve = new ExactRunAnalysisRepository(db, options.botDb);
  const clawInsight = options.clawInsight ?? null;
  const improvement = clawInsight?.improvementRepository ?? null;
  const benchDomain = new BenchDomainRepository(db);
  const benchTemplate = new BenchTemplateRepository(db);
  const benchRun = new BenchRunRepository(db);
  const benchTemplateVersion = new BenchTemplateVersionRepository(db);
  const benchTaskResult = new BenchTaskResultRepository(db);
  const benchArtifact = new BenchArtifactRepository(db);
  const benchTag = new BenchTagRepository(db);
  const contextCompressionBench = new ContextCompressionBenchRepository(db);
  const stageSkill = new StageSkillRepository(db);
  const appConfig = new AppConfigRepository(db);
  const skillAsset = new SkillAssetRepository(db, options.botDb);
  const botWorkflowPermission = new BotWorkflowPermissionRepository(db, options.hostBotDirectory);
  const taskSourceService = options.taskSourceService ?? null;
  const dispatch = options.dispatch ?? ((input) => dispatchEvolveCommand({ ...input, ...options.resolveExecutionOptions?.(input) }, {
    artifactStore: options.artifactStore, artifactUrlStore: options.artifactUrlStore,
  }));
  const modelConfig = normalizeEvolveModelConfig(options.modelConfig);

  const capabilities = resolveEvolveHostCapabilities(options);
  const publicRouter = createEvolveRouter(evolve, {
    version: options.version,
    capabilities,
    db,
    dispatch,
    dispatchTaskLogArchive: options.dispatchTaskLogArchive ?? ((input) => dispatchEvolveTaskLogArchive({
      ...input, ...options.resolveExecutionOptions?.(input),
    })),
    cancelExecution: options.cancelExecution ?? ((input) => cancelEvolveExecution({
      ...input, ...options.resolveExecutionOptions?.(input),
    })),
    improvementRepo: improvement,
    taskSourceService,
    resolveRepairActor: options.resolveRepairActor,
    benchDomainRepo: benchDomain,
    benchTemplateRepo: benchTemplate,
    benchRunRepo: benchRun,
    artifactStore: options.artifactStore,
    skillPackages,
    artifactUrlStore: options.artifactUrlStore,
    aisArtifactUrlStore: options.aisArtifactUrlStore,
    aisStatusHandlers: options.aisStatusHandlers,
    botWorkflowPermissionRepo: botWorkflowPermission,
    hostLocalSkills: options.hostLocalSkills ?? null,
    hostSpaces: options.hostSpaces,
    localTaskVisibilityOnly: options.localTaskVisibilityOnly,
    hostExtensions: options.hostExtensions,
    stageSkillRepo: stageSkill,
    skillAssetRepo: skillAsset,
    modelConfig,
  });
  publicRouter.use(createStageSkillsRouter({
    repo: stageSkill,
    artifactStore: options.artifactStore,
    skillPackages,
    hostSpaces: options.hostSpaces,
  }));
  publicRouter.use(createSkillAssetsRouter({
    repo: skillAsset,
    hostLocalSkills: options.hostLocalSkills ?? null,
    artifactStore: options.artifactStore,
    skillPackages,
    hostSpaces: options.hostSpaces,
  }));
  publicRouter.use(createEvolveSpacesRouter(options.hostSpaces));
  publicRouter.use("/app-config", createAppConfigRouter(appConfig));
  publicRouter.use(createSkillTaskDefaultsRouter({ skills: skillAsset, stages: stageSkill, config: appConfig,
    spaces: options.hostSpaces, hostExtensions: options.hostExtensions }));
  publicRouter.use(spaceAccessErrorHandler);

  const internalRouter = createInternalEvolveRouter({
    db,
    getLogDb: options.getLogDb,
    evolveRepo: evolve,
    workflowRuntime: options.workflowRuntime,
  });
  const taskGuardRouter = createInternalTaskGuardRouter(evolve);
  const benchRouter = createRouter();
  registerGeneratedBenchDomainRoute(benchRouter, {
    tasks: evolve, domains: benchDomain, resolveBotSpace: options.resolveGeneratedBenchBotSpace,
  });
  benchRouter.use(spaceAccessErrorHandler);
  benchRouter.use(createBenchRouter(
    benchDomain,
    benchTemplate,
    benchTemplateVersion,
    benchRun,
    benchTaskResult,
    db,
    benchArtifact,
    benchTag,
  ));
  benchRouter.use("/compression", createCompressionCommandsRouter(compressionCommands(new SqlCompressionQueue(db)), options.compressionLaunch));
  benchRouter.use(createContextCompressionBenchRouter(contextCompressionBench));

  let runAnalysisTimeoutTimer: NodeJS.Timeout | null = null;
  let suggestionApplyTimeoutTimer: NodeJS.Timeout | null = null;

  return {
    dispatch,
    publicRouter: createRouter()
      .use("/teamclaw", createTeamclawRouter({kind:"evolve",legacy:publicRouter,spaces:options.hostTeamclawSpaces ?? options.hostSpaces,bots:options.hostTeamclawBots,tasks:evolve,domains:benchDomain,runs:benchRun}))
      .use(publicRouter),
    internalRouter,
    taskGuardRouter,
    benchRouter: createRouter()
      .use("/teamclaw", createTeamclawRouter({kind:"bench",legacy:benchRouter,spaces:options.hostTeamclawSpaces ?? options.hostSpaces,bots:options.hostTeamclawBots,tasks:evolve,domains:benchDomain,runs:benchRun}))
      .use(benchRouter),
    repositories: {
      evolve,
      benchDomain,
      benchTemplate,
      benchTemplateVersion,
      benchRun,
      benchTaskResult,
      contextCompressionBench,
    },
    async start() {
      if (runAnalysisTimeoutTimer || suggestionApplyTimeoutTimer) return;
      runAnalysisTimeoutTimer = startRunAnalysisTimeoutSweeper(evolve);
      suggestionApplyTimeoutTimer = startSuggestionApplyTimeoutSweeper(evolve);
    },
    async stop() {
      if (runAnalysisTimeoutTimer) clearInterval(runAnalysisTimeoutTimer);
      if (suggestionApplyTimeoutTimer) clearInterval(suggestionApplyTimeoutTimer);
      runAnalysisTimeoutTimer = null;
      suggestionApplyTimeoutTimer = null;
    },
  };
}
