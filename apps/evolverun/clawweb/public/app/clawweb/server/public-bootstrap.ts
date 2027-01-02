import { localCompressionHost } from "./compression-host.js";
import { createRunRecoveryRuntime, type RunRecoveryHost } from './run-recovery-runtime.js';
import { createCallbackCompensationRuntime, type CallbackCompensationHost } from './callback-compensation-runtime.js';
import express, { type RequestHandler } from "express";
import { ipKeyGenerator, rateLimit } from "express-rate-limit";
import { withWorkflowBackgroundContext } from '@avernet/clawweb-shared/server/services/workflow-background-log';
import compression from "compression";
import cookieParser from "cookie-parser";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createClawevolveModule } from "@avernet/clawevolve";
import { createInsightRuntime, createInsightManagementRuntime, createInsightRouter, createSessionRecoveryRouter, type SessionRecoveryRuntime } from "@avernet/clawinsight";
import { createApprovalRouter } from "@avernet/workflow/server/routes/approval";
import { createApprovalWorkbenchRouter } from "@avernet/workflow/server/routes/approval-workbench";
import { createApprovalTodoAdminRouter } from "@avernet/workflow/server/routes/approval-todo-admin";
import { createApprovalTodoAdminStore } from "@avernet/workflow/server/repositories/approval-todo-admin-store";
import { createApprovalWorkbenchStore } from "@avernet/workflow/server/repositories/approval-workbench-store";
import { createNodeResultSaveBlockHandler, createNodeResultSaveDispatchHandler, createNodeResultSaveFailedHandler, NODE_RESULT_SAVE_BLOCK_PATH, NODE_RESULT_SAVE_DISPATCH_PATH, NODE_RESULT_SAVE_FAILED_PATH } from "@avernet/workflow/server/routes/internal/node-result-save-block";
import { createInternalRunsRouter } from "@avernet/workflow/server/routes/internal/runs";
import { createInternalScheduledTriggersRouter } from "@avernet/workflow/server/routes/internal/scheduled-triggers";
import { ScheduledTriggerRepository } from "@avernet/workflow/server/repositories/scheduled-trigger-repository";
import { createInternalWorkflowLaunchRouter, type ResolveWorkflowLaunchHost } from "@avernet/workflow/server/routes/internal/workflow-launch";
import type { WorkflowLaunchProtocol } from "@avernet/workflow/server/contracts/workflow-launch";
import { WorkflowLaunchService } from "@avernet/workflow/server/services/workflow-launch";
import { createInternalBotWorkflowPermissionsRouter } from "@avernet/workflow/server/routes/internal/bot-workflow-permissions";
import { createInternalWorkflowReadsRouter } from "@avernet/workflow/server/routes/internal/workflow-reads";
import { createReadyPollPolicyProvider } from "@avernet/workflow/server/config/approval-ready-poll-provider";
import { createInternalApprovalCardsRouter } from "@avernet/workflow/server/routes/internal/approval-cards";
import { ApprovalCardRepository } from "@avernet/workflow/server/repositories/approval-card-repository";
import {
  createCompressionRouter,
  createRunsRouter,
  createWorkflowsRouter,
  createWorkflowBindingManagementRouter,
  createGuardianRsiInternalRouter,
  createGuardianRsiRouter,
  createGuardianRsiExperimentRouter,
  GuardianRsiRepository,
} from "@avernet/workflow/server";
import { createAutoHealRouter } from "@avernet/workflow/server/routes/auto-heal";
import { createSubworkflowObservabilityRouter } from "@avernet/workflow/server/routes/subworkflow-observability";
import { createSubworkflowAuthorizer } from "@avernet/workflow/server/routes/subworkflow-authorization";
import { createPackVersionRouter } from "@avernet/workflow/server/routes/pack-version";
import { createWorkflowUnifiedSaveRouter, unifiedSaveHostGuard } from "@avernet/workflow/server/routes/workflow-unified-save";
import { createWorkflowDraftDeleteHandler } from "@avernet/workflow/server/routes/workflow-management-delete";
import { createWorkflowCloneRouter } from "@avernet/workflow/server/routes/workflow-clone";
import { WorkflowCloneService } from "@avernet/workflow/server/services/workflow-clone-service";
import { WorkflowUnifiedSaveService, type WorkflowPackWriteAuthorization } from "@avernet/workflow/server/services/workflow-unified-save-service";
import type { AuthorizeSnapshotDeploy } from "@avernet/workflow/server/services/auto-heal-deploy-service";
import type { ClawFlowsGitConfig } from "@avernet/workflow/server/services/clawflows-git-client";
import { createEditorDraftCasRouter } from "@avernet/workflow/server/routes/editor-draft-cas";
import { EditorDraftCasService } from "@avernet/workflow/server/services/editor-draft-cas-service";
import { readActivePackVersionFromRemote, readPackOperationFromRemote, reconcilePackOperationFromRemote } from "@avernet/workflow/server/services/pack-version-remote";
import { createPackScriptsRouter } from "@avernet/workflow/server/routes/pack-scripts";
import { createExecutableWorkflowsRouter } from "@avernet/workflow/server/routes/workflows-executable";
import { readPackScriptsFromRemote } from "@avernet/workflow/server/services/pack-script-read-service";
import { NodeStatsRepository } from "@avernet/workflow/server/repositories/node-stats-repository";
import { createWorkflowNodeStatsRouter, type WorkflowOverviewPrincipalResolver } from "@avernet/workflow/server/routes/workflow-node-stats";
import { createWorkflowVersionComparisonService } from "@avernet/workflow/server/services/workflow-version-comparison-service";
import { createWorkflowVersionSourceService } from "@avernet/workflow/server/services/workflow-version-source-service";
import { WorkflowSpecRepository } from "@avernet/workflow/server/repositories/workflow-spec-repository";
import { WorkflowDeployHistoryRepository } from "@avernet/workflow/server/repositories/workflow-deploy-history-repository";
import { FlowRunRepository } from "@avernet/workflow/server/repositories/flow-run-repository";
import { CompressionRepository } from "@avernet/workflow/server/repositories/compression-repository";
import { NodeExecutionRepository } from "@avernet/workflow/server/repositories/node-execution-repository";
import { FlowEventRepository } from "@avernet/workflow/server/repositories/event-repository";
import { MetricsRepository } from "@avernet/workflow/server/repositories/metrics-repository";
import { AlertRepository } from "@avernet/workflow/server/repositories/alert-repository";
import { FlowControlRepository } from "@avernet/workflow/server/repositories/flow-control-repository";
import { ExecutionStepLogRepository } from "@avernet/workflow/server/repositories/execution-step-log-repository";
import { RunSubworkflowsRepository } from "@avernet/workflow/server/repositories/run-subworkflows-repository";
import { RunSubworkflowsService } from "@avernet/workflow/server/services/run-subworkflows-service";
import { FacadeBindingRepository } from "@avernet/workflow/server/repositories/facade-binding-repository";
import { AppConfigRepository } from "@avernet/workflow/server/repositories/app-config-repository";
import { createAutoAnalysisSettings } from "@avernet/workflow/server/services/task-guard/auto-analysis-settings";
import {
  closeDatabase,
  initDatabase,
  resolveAdminConfigFrom,
  resolveDynamicAdminConfig,
  resolveAutoHealConfig,
  resolveSignatureConfig,
  resolveInsightSsoConfig,
  resolveFlowControlConfig,
} from "@avernet/clawweb-shared/server/db";
import { createHmac, timingSafeEqual } from "node:crypto";
import { adminAuthMiddleware, getRequestCookie } from "@avernet/clawweb-shared/server/middleware/admin-auth";
import { AdminUserRepository } from "@avernet/clawweb-shared/server/repositories/admin-user-repository";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { getClawWebPublicBaseUrl } from "@avernet/clawweb-shared/server/env";
import type { ClawWebBootstrap } from "./bootstrap.js";
import { closeHttpServer } from "./shutdown.js";
import { mountStaticFrontend } from "./static-frontend.js";
import { createAuthMeHandler, resolveAuthMeIdentity } from "./auth-me.js";
import { createWorkflowRepairRuntime } from "./repair-workbench-runtime.js";
import { AistudioService, resolveAistudioConfig } from "@avernet/clawinsight/server/services/aistudio-service";
import { createRepairAisExecution, resolveRepairAisConfiguration } from "./repair-ais-execution.js";
import { createWorkflowAiDraftRuntime } from "./workflow-ai-draft-runtime.js";
import { createWorkflowAiDraftBaasExecution } from "./workflow-ai-draft-baas-execution.js";
import { createRequiredInternalEngineSignature } from "@avernet/clawweb-shared/server/middleware/internal-engine-signature";
import { createInternalEngineAuth } from "./internal-engine-auth.js";
import { createAuditedRetryCanary, type AuditedRetryCanary } from "@avernet/workflow/server/routes/internal/audited-retry-canary";
import { createAutoHealTriggerRun } from "./auto-heal-trigger-run.js";
import { createAIStudioTrainRuntime, captureAIStudioRawBody, type AIStudioTrainPublicAuth } from "./aistudio-train-runtime.js";

/** Non-browser clients may omit Origin, but must still send the CSRF header. */
const packWriteGuard: RequestHandler = (req, res, next) => {
  const origin = req.get("origin");
  if (req.method === "GET" || req.method === "HEAD") {
    if ((origin && origin !== `${req.protocol}://${req.get("host")}`) || req.get("sec-fetch-site") === "cross-site") {
      res.status(403).json({ error: "Forbidden", code: "CSRF_REJECTED" }); return;
    }
    next(); return;
  }
  if (req.get("x-pack-version-csrf") !== "1" || (origin && origin !== `${req.protocol}://${req.get("host")}`)
    || req.get("sec-fetch-site") === "cross-site") {
    res.status(403).json({ error: "Forbidden", code: "CSRF_REJECTED" }); return;
  }
  next();
};

/** Explicitly trusted server composition. Do not derive identity, Git config or
 * Pack authorization from unverified headers/cookies or request body. The host
 * must coordinate every other writer and protect all shared/unlisted Pack paths.
 * Candidate bundles contain complete Git history and must never leave the host.
 * The host/ingress must enforce per-principal rate limits and bounded in-flight
 * authentication and saves, retaining slots until background work actually ends.
 */
export type UnifiedSaveHost = Readonly<{
  resolveVerifiedPrincipal(request: express.Request): Promise<{ actorId: string } | null>;
  resolveRepository(workflowId: string, actorId: string): Promise<{
    repositoryId: string; config: ClawFlowsGitConfig;
  } | null>;
  /** Optional additional restriction; workflow edit and DB-bound Pack checks always apply. */
  canWriteExactCandidate?(candidate: WorkflowPackWriteAuthorization): Promise<boolean>;
}>;

export function createClawWebBootstrap(options: {
  /** No enrollment or identity inference from the browser, dev defaults or unsigned request metadata. */
  resolveWorkflowLaunchHost?: ResolveWorkflowLaunchHost;
  /** Trusted route readiness only. Do not advertise registration until legacy
   * starts and serving-process lifecycle are fenced by the integrated host. */
  launchProtocol?: WorkflowLaunchProtocol;
  /** Dedicated single-tenant scheduler only. Never grant this via a browser request. */
  enableSignedScheduler?: boolean;
  sessionRecovery?: SessionRecoveryRuntime;
  unifiedSave?: UnifiedSaveHost;
  /** Server-only ACL for Editor deployment; it does not supply identity or grant Pack writes. */
  authorizeSnapshotDeploy?: AuthorizeSnapshotDeploy;
  aistudioTrain?: AIStudioTrainPublicAuth;
  callbackCompensation?: CallbackCompensationHost;
  runRecovery?: RunRecoveryHost;
  /** Server-verified browser identity for live overview statistics; never a display cookie. */
  resolveVerifiedWorkflowOverviewPrincipal?: WorkflowOverviewPrincipalResolver;
  auditedRetryCanary?: AuditedRetryCanary;
  /** Optional deployment-supplied verified administrator and exact public origin for TraceComp writes. */
  compressionLaunch?: import("@avernet/clawevolve").ClawevolveModuleOptions["compressionLaunch"];
  /** Verify the session and admin role server-side. Without a verifier, todo administration is denied even in dev. */
  resolveVerifiedTodoAdminPrincipal?: (request: express.Request) => Promise<{ userId: string; isAdmin: boolean } | null>;
  /**
   * Server-verified browser principal for Insight Center reads/writes
   * (`/api/insight/v1/...`). Wired through to `createInsightRouter` as its
   * `resolvePrincipal`: when present it is the authoritative identity for
   * owner-scoped Insight access (inclusive of the admin gate), superseding
   * the unsigned `IAM_TOKEN` cookie and the `adminAuthMiddleware`-derived
   * `req.isAdmin`. A deployment that terminates SSO at an edge supplies a real
   * SSO signature verifier here so a logged-in browser session carrying only
   * the SSO cookie is served instead of rejected (the original `/overview`
   * 401 regression). When omitted, the public runner wires a built-in default
   * that resolves identity from the ingress-trusted `X-Staff-Id` / `staff_id` /
   * `X-User-Id` headers (and the loopback `dev` `staff_id` cookie) — never the
   * unsigned token — with `isAdmin` taken from the dynamic admin roster keyed on
   * that trusted identity, so the default startup path is not unauthenticated.
   */
  resolveVerifiedInsightPrincipal?: (request: express.Request) => Promise<{ userId: string; isAdmin: boolean } | null>;
} = {}): ClawWebBootstrap {
  return {
    async start(context) {
      const port = Number.parseInt(process.env.PORT ?? "3001", 10);
      const aisConfig = resolveAistudioConfig();
      const repairConfig = await resolveRepairAisConfiguration(aisConfig.token,
        process.env.CLAWWEB_REPAIR_AIS_SNAPSHOT_ID, process.env.CLAWWEB_REPAIR_CLAWFLOWS_GIT_DIR);
      const aiDraftExecution = createWorkflowAiDraftBaasExecution();
      const { db } = await initDatabase();
      if (db.dbType === "noop") throw new Error("Public ClawWeb requires an available database");
      const insight = createInsightRuntime(db);
      const compressionLaunch = options.compressionLaunch ?? localCompressionHost(context, process.env.TRACECOMP_DEV_ORIGIN);
      const clawevolve = createClawevolveModule({ db, compressionLaunch });
      await clawevolve.start();
      const adminUserRepo = new AdminUserRepository(db);
      const fallbackAdminConfig = resolveAdminConfigFrom(context.config);
      // Seed the configured admin lists into the dynamic roster, then read the enabled one back:
      // runtime grants survive, and YAML stays authoritative for whatever it declares.
      let adminConfig;
      try {
        adminConfig = await resolveDynamicAdminConfig(db, fallbackAdminConfig);
      } catch (err) {
        console.warn(
          `[clawweb] Failed to seed dynamic admin config: ${err instanceof Error ? err.message : String(err)}`,
        );
        adminConfig = fallbackAdminConfig;
      }
      const app = express();
      // Space/Bot ACLs require verified host directories, not the public dev identity.
      app.get("/api/workflows/space-accessible", (_request, response) => {
        response.set("Cache-Control", "no-store").status(401).json({ error: "Authentication required" });
      });
      // This host has no verified principal for scoped run data (including loopback dev cookies).
      app.get("/api/workflows/:workflowId/abnormal-runs", (_request, response) => {
        response.set("Cache-Control", "no-store").status(401).json({ error: "Authentication required" });
      });
      const callbackCompensation = createCallbackCompensationRuntime(db, context.environment, options.callbackCompensation);
      callbackCompensation.mountSecurity(app);
      const runRecovery = createRunRecoveryRuntime(db, context.environment, options.runRecovery ?? options.callbackCompensation);
      runRecovery.mountSecurity(app);
      app.use(compression());
      // This adapter consumes the raw body itself. Mount before *any* body parser;
      // parsing here first would defeat its duplicate-key and bounded-body checks.
      const configuredHost = options.unifiedSave;
      const candidatePolicy = configuredHost?.canWriteExactCandidate;
      const unifiedSaveHost = configuredHost
        && typeof configuredHost.resolveVerifiedPrincipal === 'function'
        && typeof configuredHost.resolveRepository === 'function'
        && (!('canWriteExactCandidate' in configuredHost) || typeof candidatePolicy === 'function')
        ? configuredHost : undefined;
      const unifiedPermissions = new BotWorkflowPermissionRepository(db);
      const unifiedDraft = new EditorDraftCasService(db, unifiedPermissions);
      app.use(/^\/api\/workflows\/[^/]+\/unified-save\/?$/i, unifiedSaveHostGuard(), packWriteGuard);
      app.use("/api/workflows", createWorkflowUnifiedSaveRouter({
        // Disabled means no external identity/ACL or repository lookup at all.
        resolvePrincipal: request => unifiedSaveHost ? unifiedSaveHost.resolveVerifiedPrincipal(request) : Promise.resolve(null),
        resolveAuthorizedService: async (workflowId, principal) => {
          if (!unifiedSaveHost) return null;
          const canEdit = (id: string, actor: string) => unifiedPermissions.hasEditPermission(id, actor);
          if (!await canEdit(workflowId, principal.actorId)) return null;
          const draft = await unifiedDraft.read(workflowId, principal.actorId);
          const repository = await unifiedSaveHost.resolveRepository(workflowId, principal.actorId);
          if (!repository) return null;
          const service = new WorkflowUnifiedSaveService({ draft: unifiedDraft, canEdit,
            ...(candidatePolicy ? { canWritePack: (candidate: WorkflowPackWriteAuthorization) => candidatePolicy.call(unifiedSaveHost, candidate) } : {}),
            repositoryId: repository.repositoryId, config: { ...repository.config } });
          return { packId: draft.packId ?? workflowId, repositoryId: repository.repositoryId, service };
        },
      }));
      app.use(express.json({ limit: "10mb", verify: captureAIStudioRawBody }));
      app.use(cookieParser());
      app.use(adminAuthMiddleware({ config: fallbackAdminConfig, repository: adminUserRepo }));
      app.get("/api/auth/me", createAuthMeHandler({ environment: context.environment }));
      app.get("/health", (_request, response) => {
        response.json({
          status: "ok",
          db: db.dbType,
          clawevolveImplementation: "avernet",
          profile: context.profile,
          environment: context.environment,
        });
      });
      app.use("/api/evolve", clawevolve.publicRouter);
      const guardianRsiRepo = new GuardianRsiRepository(db);
      const repairExecution = repairConfig
        ? createRepairAisExecution(db, new AistudioService(aisConfig), repairConfig.gitStore, repairConfig.snapshotId, getClawWebPublicBaseUrl())
        : undefined;
      const botPermRepo = new BotWorkflowPermissionRepository(db);
      app.use("/api/workflows", createGuardianRsiRouter(guardianRsiRepo, botPermRepo));
      app.use("/api/workflows", createGuardianRsiExperimentRouter(guardianRsiRepo, botPermRepo));
      const deployHistoryRepo = new WorkflowDeployHistoryRepository(db);
      const workflowSpecRepo = new WorkflowSpecRepository(db, deployHistoryRepo);
      const publicBaseUrl = getClawWebPublicBaseUrl();
      const aistudioTrain = createAIStudioTrainRuntime(db, {
        ...options.aistudioTrain, publicOrigin: publicBaseUrl,
        publicKeyB64: resolveSignatureConfig().publicKeyB64,
      });
      app.use("/api/internal/aistudio-train-watches", aistudioTrain.internalRouter);
      app.use("/api/internal/events", aistudioTrain.auditRouter);
      app.use("/api/runs", aistudioTrain.publicRouter);
      console.info('[workflow-notification] ' + JSON.stringify({ event: 'provider_configured', environment: context.environment,
        senderConfigured: !!insight.notificationSender, publicBaseUrlConfigured: !!publicBaseUrl }));
      const repairRuntime = createWorkflowRepairRuntime(db, {
        environment: context.environment,
        principal: async request => {
          const identity = resolveAuthMeIdentity(request, { environment: context.environment });
          if (!identity) return null;
          return { actorId: identity.userId, isAdmin: identity.userId === "dev_local"
            || await adminUserRepo.hasRole([identity.userId, identity.userName], "admin") };
        },
        execution: repairExecution,
        notifications: {
          settings: createAutoAnalysisSettings({ repo: new AppConfigRepository(db) }),
          ports: {
            owner: async workflowId => {
              const row = await workflowSpecRepo.findSummaryByWorkflowId(workflowId);
              return row?.resolved_owner_id?.trim() || row?.owner_id?.trim() || null;
            },
            canEdit: (workflowId, actorId) => botPermRepo.hasEditPermission(workflowId, actorId),
            async notify(notice) {
              if (!insight.notificationSender || !publicBaseUrl) {
                console.warn('[workflow-notification] ' + JSON.stringify({ event: 'provider_unavailable', noticeId: notice.key,
                  workflowId: notice.workflowId, reason: !insight.notificationSender ? 'NOTIFICATION_SENDER_MISSING' : 'NOTIFICATION_PUBLIC_URL_MISSING' }));
                return { status: 'retryable' };
              }
              try {
                const link = new URL(notice.path, publicBaseUrl).toString();
                const sent = await insight.notificationSender.sendNotification({ recipientUserId: notice.recipientId,
                  title: notice.title, text: `${notice.text}\n\n[查看工作流并处理](${link})` });
                return { status: 'sent', ...(sent.processQueryKey ? { receipt: sent.processQueryKey } : {}) };
              } catch (error) {
                const message = error instanceof Error ? error.message : '';
                const httpStatus = message.match(/HTTP (400|401|403|404|422|429)\b/)?.[1];
                const missingConfiguration = message.includes('not configured');
                console.warn('[workflow-notification] ' + JSON.stringify({ event: 'provider_failed', noticeId: notice.key,
                  workflowId: notice.workflowId, httpStatus: httpStatus ?? null,
                  reason: missingConfiguration ? 'NOTIFICATION_PROVIDER_NOT_CONFIGURED' : httpStatus ? 'NOTIFICATION_HTTP_REJECTED' : 'NOTIFICATION_TRANSPORT_UNKNOWN' }));
                // Preserve unknown transport outcomes; the legacy sender has no idempotency key.
                return { status: missingConfiguration || httpStatus ? 'retryable' : 'uncertain' };
              }
            },
          },
        },
      });
      app.use("/api/workflow-repairs", repairRuntime.router);
      const aiDraftRuntime = createWorkflowAiDraftRuntime(db, {
        ...(publicBaseUrl ? { publicOrigin: publicBaseUrl } : {}),
        canEdit: (workflowId, actorId) => actorId === "dev_local" && context.environment === "dev"
          ? Promise.resolve(true) : botPermRepo.hasEditPermission(workflowId, actorId),
        principal: async request => {
          const identity = resolveAuthMeIdentity(request, { environment: context.environment });
          return identity?.userId === "dev_local" ? { actorId: "dev_local" } : null;
        },
        ...(aiDraftExecution ? { execution: aiDraftExecution } : { unavailableReason: "AUTO_HEAL_BAAS_NOT_CONFIGURED" }),
      });
      app.use("/api/workflows", aiDraftRuntime.router);
      let repairPollBusy = false;
      const repairPoll = setInterval(() => {
        if (repairPollBusy) return;
        repairPollBusy = true;
        void withWorkflowBackgroundContext({ trigger: 'timer', environment: context.environment }, () => repairRuntime.monitor.reconcile()).catch(() => {
          console.warn('[clawweb] Workflow Repair reconciliation failed; will retry');
        }).finally(() => { repairPollBusy = false; });
      }, 15_000);
      repairPoll?.unref();
      app.use("/api/bench", clawevolve.benchRouter);
      app.use("/api/insight/v1", createSessionRecoveryRouter(options.sessionRecovery));
      app.use("/api/insight/v1", createInsightManagementRuntime(db).router);
      // The default startup path (cli.ts calls `createClawWebBootstrap()` with no
      // options) must still serve a logged-in user, so the public runner wires a
      // built-in Insight principal verifier unless the deployment supplies its own.
      // Identity is resolved in order of decreasing trust:
      //   1. Ingress-trusted headers a deployment's SSO-terminating edge injects on
      //      the backend (`X-Staff-Id` / `staff_id` / `X-User-Id`) — only the edge
      //      can set them, so they are the highest-trust channel and are never
      //      overridden by a cookie.
      //   2. The SSO consent cookie (`IAM_TOKEN` / `_CHIPS-IAM_TOKEN`), verified
      //      server-side — but ONLY when the deployment provisions an HMAC secret
      //      (`CLAWWEB_INSIGHT_SSO_SECRET` / `insight.ssoHmacSecret`). The public
      //      runner has no IAM/SSO signature verifier of its own, and the cookie is
      //      request-controlled, so without the secret its unsigned base64 payload
      //      is NOT trusted (a cookie-only request stays 401, matching the baseline,
      //      and a forged `sno`/`sub` set to a rostered admin cannot open the
      //      wildcard `ownerUserId=*` scope). With the secret, the verifier checks
      //      the HS256 signature (constant-time), the `exp` claim, and the
      //      `sno`/`sub` payload types — a valid SSO session is served (200) and a
      //      forged / expired / malformed one is rejected (401, never 500). A
      //      deployment with a non-HMAC SSO verifier wires `resolveVerifiedInsightPrincipal`.
      //   3. A strictly-limited loopback `dev` fallback (the `staff_id` dev cookie,
      //      then `dev_local`) so local development without an edge keeps the
      //      baseline 200 — never reachable from a non-loopback host.
      // The admin gate is always resolved from the dynamic admin roster keyed on
      // the trusted identity, never the `adminAuthMiddleware`-derived `req.isAdmin`.
      // The loopback dev permission boundary matches `adminAuthMiddleware`: an
      // explicitly identified dev session (`X-Staff-Id` / `staff_id` / verified SSO
      // cookie equal to the dev user) is an admin on a loopback `dev` host, exactly
      // as the baseline `isLocalDevAdmin` rule granted; a server-assigned `dev_local`
      // fallback (no caller identity) keeps the roster boundary, not the dev bypass.
      // The wildcard `*` and blank are rejected as an identity (defense in depth).
      const WILDCARD_USER_ID = "*";
      const DEV_USER_ID = "dev_local";
      const isLoopbackHost = (request: express.Request): boolean => {
        const host = (request.get("host") ?? "").toLowerCase();
        return /^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/.test(host);
      };
      const ssoSecret = resolveInsightSsoConfig().hmacSecret;
      const ssoSecretKey = ssoSecret ? Buffer.from(ssoSecret, "utf8") : null;
      // The admin gate is resolved inside `resolveDefaultInsightPrincipal` from a
      // single, unified candidate set split by the role each identity plays (data
      // ownership vs. admin authorization), so the two concerns stay distinct and
      // the gate neither widens nor narrows the baseline `adminAuthMiddleware` →
      // `collectIdentityCandidates` roster match. See that function for the exact
      // channel split.
      // A provisioned HMAC secret whose value does not match the IAM signing key
      // would otherwise silently produce 401 for every authenticated Insight
      // request — the verifier returns null, the caller is unauthenticated, and
      // no signal distinguishes "no cookie presented" from "cookie did not
      // verify". Emit a single one-time warning on the first verification failure
      // so operators can confirm the configured secret / signing algorithm; it
      // never logs the cookie, signature, or secret, and fires at most once per
      // process so a noisy attacker cannot flood the log.
      let ssoVerifyFailureWarned = false;
      const warnSsoVerifyFailureOnce = (): void => {
        if (ssoVerifyFailureWarned) return;
        ssoVerifyFailureWarned = true;
        console.warn(
          "[clawweb] Insight SSO cookie was presented but failed server-side verification (HS256 signature, alg, exp, nbf, or payload shape). If authenticated Insight requests still return 401, verify CLAWWEB_INSIGHT_SSO_SECRET matches the IAM signing key and the token is HS256-signed. This warning is emitted at most once per process.",
        );
      };
      // The default startup path (no `resolveVerifiedInsightPrincipal`) has no built-in
      // IAM signature verifier, so a non-`dev` session reaching Insight carrying ONLY the
      // SSO `IAM_TOKEN` cookie — the exact incident form — is intentionally fail-closed
      // (401): trusting the unsigned base64 `sno` would let any caller forge an identity
      // (or forge an admin `sno`/`sub` to reach the global `ownerUserId=*` scope). This is
      // a one-time-per-process *delivery-chain* advisory — the public runner surfaces that,
      // off `dev`, recovery requires a deployment to provision a secret (env
      // `CLAWWEB_INSIGHT_SSO_SECRET` / YAML `insight.ssoHmacSecret`) for HS256 verification,
      // or wire `createClawWebBootstrap({ resolveVerifiedInsightPrincipal })` with a real
      // SSO verifier. It fires only when a cookie is actually presented (header-only /
      // no-cookie requests never warn), never logs the cookie, and is unreachable when a
      // deployment already wires a custom verifier (this default principal is bypassed
      // then) or provisions a secret (`warnSsoVerifyFailureOnce` covers that path).
      let noVerifierAdvised = false;
      const adviseNoVerifierOnce = (): void => {
        if (noVerifierAdvised) return;
        noVerifierAdvised = true;
        console.warn(
          "[clawweb] Insight SSO cookie was presented but no verifier is provisioned (CLAWWEB_INSIGHT_SSO_SECRET / insight.ssoHmacSecret unset, and createClawWebBootstrap was called without resolveVerifiedInsightPrincipal). The public runner has no IAM signature verifier, so a non-loopback session carrying only the IAM_TOKEN cookie stays 401 (fail-closed) — the unsigned base64 payload is never trusted. To recover such session, provision CLAWWEB_INSIGHT_SSO_SECRET (config insight.ssoHmacSecret, HS256 shared with the IAM signing key) or pass resolveVerifiedInsightPrincipal to createClawWebBootstrap. This warning is emitted at most once per process.",
        );
      };
      const resolveVerifiedSsoCookieIdentity = (
        request: express.Request,
      ): { userId: string; sub?: string } | null => {
        if (!ssoSecretKey) return null;
        const cookie = getRequestCookie(request, "IAM_TOKEN") ?? getRequestCookie(request, "_CHIPS-IAM_TOKEN");
        if (!cookie) return null;
        const identity = verifyInsightSsoCookie(cookie, ssoSecretKey);
        if (!identity) warnSsoVerifyFailureOnce();
        return identity;
      };
      // Verify a presented SSO cookie against a provisioned HMAC secret. Returns
      // the trusted `sno` (and a `sub` admin-roster candidate) only when the HS256
      // signature matches (constant-time), the header and payload are plain JSON
      // objects (a `null` / array / scalar segment is rejected, not a 500), the
      // `exp` claim is absent or a finite not-yet-past number (a non-numeric `exp`
      // such as a string is rejected, never bypassing the expiry check; the closed
      // `<= now` boundary rejects a token whose `exp` equals the current second),
      // the `nbf` claim is absent or a finite already-effective number (a future
      // / non-numeric `nbf` is rejected so a correctly-signed but not-yet-valid
      // token cannot read data early), and the `sno`/`sub` types are well-formed;
      // a forged / expired / not-yet-valid / malformed token returns `null` so the
      // caller is unauthenticated (401), never a 500.
      const verifyInsightSsoCookie = (
        cookie: string,
        secretKey: Buffer,
      ): { userId: string; sub?: string } | null => {
        const [header, body, signature] = cookie.split(".");
        if (!header || !body || !signature) return null;
        // The JWT segments are request-controlled input: a malicious cookie may
        // base64url-decode to JSON `null`, a number, an array, etc. Validate the
        // decoded value is a plain object before touching its fields, so a
        // malformed header (e.g. JSON `null`) is rejected as unauthenticated (401)
        // rather than throwing `TypeError` on `.alg` and surfacing as a 500.
        let headerJson: unknown;
        try {
          headerJson = JSON.parse(Buffer.from(header, "base64url").toString("utf8"));
        } catch {
          return null;
        }
        if (typeof headerJson !== "object" || headerJson === null || Array.isArray(headerJson)) return null;
        if ((headerJson as Record<string, unknown>).alg !== "HS256") return null;
        const expected = createHmac("sha256", secretKey).update(`${header}.${body}`).digest("base64url");
        const signatureBuf = Buffer.from(signature);
        const expectedBuf = Buffer.from(expected);
        if (signatureBuf.length !== expectedBuf.length || !timingSafeEqual(signatureBuf, expectedBuf)) return null;
        let payload: unknown;
        try {
          payload = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
        } catch {
          return null;
        }
        if (typeof payload !== "object" || payload === null || Array.isArray(payload)) return null;
        const claims = payload as Record<string, unknown>;
        // Strict time-claim validation. `exp` (expires) and `nbf` (not-before) are
        // JWT NumericDate values (RFC 7519 §2): a token MUST NOT be accepted on or
        // after `exp` ("the time on or after which the JWT MUST NOT be accepted")
        // and MUST NOT be accepted before `nbf` ("the time before which the JWT
        // MUST NOT be accepted"). The comparisons use the closed boundary that
        // matches the spec: `exp <= now` rejects a token whose `exp` equals the
        // current second (it has already expired at that second, so the prior
        // `< now` check wrongly admitted an expiring token for one second), and
        // `nbf > now` rejects a not-yet-valid token. Reading the clock once for both
        // checks keeps them consistent (an `nbf` equal to `exp` cannot slip through a
        // clock skew between the two reads). A non-numeric `exp`/`nbf` (e.g. a
        // string) is malformed and rejected — a correctly-signed token carrying
        // `exp`/`nbf` as a string must not bypass the time check. A token without
        // `exp` is not rejected on expiry (a non-expiring session stays valid); a
        // token without `nbf` has no before-bound.
        const now = Math.floor(Date.now() / 1000);
        if (claims.exp !== undefined) {
          if (typeof claims.exp !== "number" || !Number.isFinite(claims.exp as number)) return null;
          if ((claims.exp as number) <= now) return null;
        }
        if (claims.nbf !== undefined) {
          if (typeof claims.nbf !== "number" || !Number.isFinite(claims.nbf as number)) return null;
          if ((claims.nbf as number) > now) return null;
        }
        if (typeof claims.sno !== "string") return null;
        const userId = claims.sno.trim();
        if (!userId || userId === WILDCARD_USER_ID) return null;
        const sub = typeof claims.sub === "string" ? claims.sub.trim() : undefined;
        if (!sub || sub === WILDCARD_USER_ID) return { userId };
        return { userId, sub };
      };
      const resolveDefaultInsightPrincipal = async (request: express.Request): Promise<{ userId: string; isAdmin: boolean } | null> => {
        // Resolve the trusted identity values this request presents, then split
        // them by the role each plays. Data-ownership identity (whose data the
        // caller asks for) follows the baseline `resolveUserId` precedence order:
        //   `X-Staff-Id` header → `staff_id` header → `X-User-Id` header → the
        //   `staff_id` cookie → a verified SSO `sno` → the loopback `dev` fallback.
        // Admin-authorization identity is a *narrower* channel set, the baseline
        //   `adminAuthMiddleware` → `collectIdentityCandidates` roster match: the
        //   `X-User-Id` header (the account / direct override), the `staff_id`
        //   *cookie*, and the IAM_TOKEN `sno`/`sub`. The baseline admin gate granted
        //   admin when ANY such candidate matched the roster.
        // The two concerns must stay distinct: `X-Staff-Id` (a work id) and the
        //   `staff_id` *header* are baseline identity channels but are NOT baseline
        //   admin channels — the baseline never collects them for the admin gate.
        //   The prior rounds let a rostered account delivered through them elevate
        //   a caller to admin (a privilege regression vs. the baseline, flagged in
        //   review), and conversely dropped a co-present verified SSO account when a
        //   header principal was selected (a 401 regression). The fix unifies the
        //   admin candidate sources so the gate neither widens nor narrows the
        //   baseline: roster candidates are the baseline admin channels only, and
        //   are consulted in full whenever the request presents them — independent
        //   of which channel supplied the owner principal.
        const isPresent = (value: string | undefined): value is string =>
          value !== undefined && value !== "" && value !== WILDCARD_USER_ID;
        const headerValues = [
          request.header("X-Staff-Id"),
          request.header("staff_id"),
          request.header("X-User-Id"),
        ].map((value) => value?.trim());
        const headerCandidates = headerValues.filter(isPresent);
        const headerUserId = headerCandidates[0];
        // `staff_id` cookie is a trusted-internal identity channel inside the `dev`
        // deployment's trust boundary (the baseline `resolveUserId` consulted
        // `cookies.staff_id` regardless of host); production never trusts the
        // unsigned `staff_id` cookie alone and authenticates through the verified
        // SSO cookie (HMAC) or an ingress-set identity header. Gate it to `dev` so
        // it cannot open an admin path in production.
        const cookieStaffId = context.environment === "dev" ? getRequestCookie(request, "staff_id")?.trim() : undefined;
        const cookieStaffIdTrusted =
          cookieStaffId && cookieStaffId !== WILDCARD_USER_ID ? cookieStaffId : undefined;
        // A deployment-provisioned HMAC secret enables server-side verification of
        // the `IAM_TOKEN` cookie: a valid SSO session is served (200) and a forged
        // / expired / not-yet-valid / malformed one is rejected (401, never 500).
        // Without the secret the unsigned cookie is not consulted at all. The
        // verified `sno`/`sub` are trusted admin candidates (only the genuine SSO
        // user can produce such a cookie, so there is no pairing attack against it).
        const ssoIdentity = resolveVerifiedSsoCookieIdentity(request);
        // Admin roster candidates — the baseline admin channels actually present,
        // never the `X-Staff-Id` or `staff_id` *header*. Consulted in full regardless
        // of which channel supplied the owner principal, so a co-present verified SSO
        // account (e.g. a rostered admin whose signed cookie arrives alongside an
        // edge-injected `X-Staff-Id` work id) still resolves admin, while a value
        // delivered only through `X-Staff-Id` can never elevate a caller — a rostered
        // account through `X-Staff-Id` alone matches the baseline reject.
        const adminRosterCandidates: string[] = [];
        if (isPresent(headerValues[2])) adminRosterCandidates.push(headerValues[2]);
        if (cookieStaffIdTrusted) adminRosterCandidates.push(cookieStaffIdTrusted);
        if (ssoIdentity) {
          adminRosterCandidates.push(ssoIdentity.userId);
          if (ssoIdentity.sub) adminRosterCandidates.push(ssoIdentity.sub);
        }
        // Loopback `dev` identity-bypass — the baseline `isLocalDevAdmin` rule: a
        // loopback `dev` request is an admin when the dev user id reaches it through
        // one of the SAME identity channels the baseline `adminAuthMiddleware` →
        // `collectIdentityCandidates` collects for the admin gate (the `X-User-Id`
        // header, the `staff_id` *cookie*, and the verified SSO `sno`/`sub`),
        // regardless of the roster. The baseline never collects the `X-Staff-Id`
        // *header* or the `staff_id` *header* for admin, so the dev bypass must not
        // either: a request that delivers `dev_local` ONLY through those
        // owner-identity headers (e.g. `X-Staff-Id: dev_local`, or
        // `staff_id: dev_local` as a header — even paired with an unrelated work id
        // like `X-Staff-Id: 100001`) does NOT trigger the dev bypass and is not
        // elevated to admin, matching the baseline reject (`ownerUserId=*` and the
        // admin write endpoints 401). Only the loopback `dev` boundary is reachable
        // from the local developer; a non-loopback or production host never grants it.
        const devBypassCandidates = adminRosterCandidates;
        const resolveAdminStatus = async (): Promise<boolean> => {
          if (context.environment === "dev" && isLoopbackHost(request) && devBypassCandidates.includes(DEV_USER_ID)) {
            return true;
          }
          return adminUserRepo.hasRole(adminRosterCandidates, "admin");
        };
        if (headerUserId) {
          return { userId: headerUserId, isAdmin: await resolveAdminStatus() };
        }
        // An explicit-but-invalid identity header (the wildcard `*` or blank) is
        // NOT a no-identity local-dev request: rejecting it (rather than falling
        // back to `dev_local`) keeps a forged scope from silently becoming the dev
        // admin, matching the baseline route where `X-Staff-Id: *` is a 401.
        if (headerValues.some((value) => value !== undefined && value !== "")) return null;
        if (ssoIdentity) {
          return { userId: ssoIdentity.userId, isAdmin: await resolveAdminStatus() };
        }
        // A trusted-internal `dev` identity preserved across hosts: a logged-in
        // internal dev reaching a shared dev box or tunnel by its own (non-loopback)
        // hostname and carrying only a valid `staff_id` cookie stays authenticated
        // (200) instead of regressing to 401. The `environment` boundary — not the
        // request `host` — scopes this trusted channel; production authenticates
        // through the verified SSO cookie (HMAC) or an ingress-set identity header.
        if (cookieStaffIdTrusted) {
          return { userId: cookieStaffIdTrusted, isAdmin: await resolveAdminStatus() };
        }
        // Loopback `dev` keeps the baseline local-development fallback: a loopback
        // request with NO caller identity falls back to the server-assigned
        // `dev_local` user so local development without an edge/SSO cookie keeps the
        // baseline 200 on the dev user's own scope. But unlike a request that
        // *delivers* `dev_local` through an admin channel, an identity-less request
        // presents NO admin candidate, so the baseline `adminAuthMiddleware` →
        // `collectIdentityCandidates` collects an empty roster-candidate list and
        // resolves `req.isAdmin = false` (its `isLocalDevAdmin` rule requires
        // `candidates.includes(devUserId)` — a value the caller must actually carry,
        // not merely a roster entry that happens to match the server-assigned id).
        // The anonymous fallback must match: `isAdmin` is fixed to `false` so a
        // roster that happens to contain `dev_local` cannot elevate an anonymous
        // loopback request to admin (which would otherwise reach the global
        // `ownerUserId=*` scope and the admin write endpoints), restoring the
        // baseline permission boundary where no-identity requests are never admin.
        // A non-loopback `dev` request with no explicit identity stays 401.
        if (context.environment === "dev" && isLoopbackHost(request)) {
          return { userId: "dev_local", isAdmin: false };
        }
        // Off `dev`, a request reaching here is unauthenticated by every trusted
        // channel. When it presented an SSO `IAM_TOKEN` cookie, that is the exact
        // incident form (a logged-in browser session, non-loopback, no ingress-set
        // identity header) — surface the one-time delivery-chain advisory so an
        // operator sees that recovery needs a provisioned secret / a wired verifier
        // (see `adviseNoVerifierOnce`). Header-only and no-cookie requests never warn.
        if (
          !ssoSecretKey &&
          context.environment !== "dev" &&
          (getRequestCookie(request, "IAM_TOKEN") ?? getRequestCookie(request, "_CHIPS-IAM_TOKEN"))
        ) {
          adviseNoVerifierOnce();
        }
        return null;
      };
      const resolveInsightPrincipal = options.resolveVerifiedInsightPrincipal ?? resolveDefaultInsightPrincipal;
      app.use("/api/insight/v1", createInsightRouter(insight.service, { resolvePrincipal: resolveInsightPrincipal }));
      // Keep browser approval identity separate from authenticated engine delivery/ACKs.
      const ordinaryPublicKeyB64 = resolveSignatureConfig().publicKeyB64;
      const engineAuth = createInternalEngineAuth({ environment: context.environment, publicKeyB64: ordinaryPublicKeyB64 });
      // Count in-flight requests and 401/403 responses against one shared quota.
      // Key by the socket peer; forwarded addresses are not trusted here.
      const internalEngineRateLimit = rateLimit({
        windowMs: 60_000,
        limit: 120,
        keyGenerator: req => ipKeyGenerator(req.socket.remoteAddress ?? "unknown"),
        skipSuccessfulRequests: true,
        requestWasSuccessful: (_req, res) => res.statusCode !== 401 && res.statusCode !== 403,
        standardHeaders: "draft-7",
        legacyHeaders: false,
        handler: (_req, res) => {
          res.set("Cache-Control", "private, no-store");
          res.status(429).json({
            success: false,
            error: "Too Many Requests",
            message: "Internal engine request limit exceeded. Retry after the indicated delay.",
          });
        },
      });
      // Guardian RSI receives engine-originated repair episodes. Keep it behind the
      // same shared internal-engine quota as the other signed engine endpoints.
      app.use("/api/internal/workflows/guardian-rsi", internalEngineRateLimit,
        createGuardianRsiInternalRouter(guardianRsiRepo));
      const approvalCardRepo = new ApprovalCardRepository(db);
      // Mount first so the current-card session path and workbench search/detail
      // cannot be shadowed by the legacy approval router.
      app.use("/api/approval/todo-admin", createApprovalTodoAdminRouter(createApprovalTodoAdminStore(db),
        options.resolveVerifiedTodoAdminPrincipal ?? (async () => null), { publicBaseUrl }));
      app.use("/api/approval", createApprovalWorkbenchRouter(createApprovalWorkbenchStore(db), async request => {
        const identity = resolveAuthMeIdentity(request, { environment: context.environment });
        if (!identity) return null;
        // Identity comes from the restricted dev-session helper; admin status is
        // checked only for that trusted user, never from request headers or cookies
        // trusted solely by adminAuthMiddleware.
        const isAdmin = identity.userId === "dev_local"
          || await adminUserRepo.hasRole([identity.userId, identity.userName], "admin");
        return { userId: identity.userId, isAdmin };
      }, { publicBaseUrl }));
      app.use("/api/approval", createApprovalRouter(db, {
        publicBaseUrl,
        resolveSessionIdentity: async (request) => {
          const identity = resolveAuthMeIdentity(request, { environment: context.environment });
          return identity
            ? { ok: true, userId: identity.userId }
            : { ok: false, error: "未登录或登录状态已失效" };
        },
      }));
      const readyPollPolicy = createReadyPollPolicyProvider(new AppConfigRepository(db));
      app.use("/api/approval-cards", internalEngineRateLimit, engineAuth, createInternalApprovalCardsRouter(approvalCardRepo, readyPollPolicy.current));

      // AutoHeal fallbacks only; the router resolves DB overrides on each save/deploy.
      const autoHealConfig = resolveAutoHealConfig();
      const autoHealGitConfig = {
        remoteUrl: autoHealConfig.clawflowsRemoteUrl,
        username: autoHealConfig.gitUsername,
        email: autoHealConfig.gitAuthorEmail,
        token: autoHealConfig.gitToken,
      };
      const autoHealAuthor = {
        name: autoHealConfig.gitAuthorName,
        email: autoHealConfig.gitAuthorEmail,
      };
      const flowRunRepo = new FlowRunRepository(db);
      const compressionRepo = new CompressionRepository(db);
      const nodeExecRepo = new NodeExecutionRepository(db);
      const eventRepo = new FlowEventRepository(db);
      const metricsRepo = new MetricsRepository(db);
      const alertRepo = new AlertRepository(db);
      const flowControlRepo = new FlowControlRepository(db);
      const execStepLogRepo = new ExecutionStepLogRepository(db);
      app.use("/api", createCompressionRouter(compressionRepo, {
        permissionRepo: botPermRepo,
        resolveWorkflowId: async flowId => (await flowRunRepo.findByFlowId(flowId))?.workflow_id ?? null,
      }));
      const auditedRetry = await createAuditedRetryCanary(db, options.auditedRetryCanary, ordinaryPublicKeyB64);
      const requireSignature = createRequiredInternalEngineSignature(ordinaryPublicKeyB64);
      const runsRouter = createInternalRunsRouter(flowRunRepo, nodeExecRepo, resolveFlowControlConfig(), {}, undefined,
        auditedRetry?.delivery, auditedRetry?.audit, auditedRetry?.nodes, auditedRetry?.closeout,
        options.resolveWorkflowLaunchHost ? { resolveHost: options.resolveWorkflowLaunchHost, requireSignature } : undefined);
      // Expose only the fenced result-save operations, not the legacy node writers.
      app.put(`/api/internal/node-executions${NODE_RESULT_SAVE_BLOCK_PATH}`, internalEngineRateLimit, requireSignature, createNodeResultSaveBlockHandler(nodeExecRepo));
      app.put(`/api/internal/node-executions${NODE_RESULT_SAVE_DISPATCH_PATH}`, internalEngineRateLimit, requireSignature, createNodeResultSaveDispatchHandler(nodeExecRepo));
      app.put(`/api/internal/node-executions${NODE_RESULT_SAVE_FAILED_PATH}`, internalEngineRateLimit, requireSignature, createNodeResultSaveFailedHandler(nodeExecRepo));
      app.use('/api/internal/runs', internalEngineRateLimit, engineAuth, ...(auditedRetry ? [auditedRetry.capabilities] : []), runsRouter);
      if (options.enableSignedScheduler === true) {
        app.use("/api/internal/scheduled-triggers", internalEngineRateLimit, requireSignature,
          createInternalScheduledTriggersRouter({ scheduledTriggerRepo: new ScheduledTriggerRepository(db) }));
      }
      app.use("/api/internal/workflow-launch", internalEngineRateLimit, requireSignature,
        createInternalWorkflowLaunchRouter(new WorkflowLaunchService(db), options.resolveWorkflowLaunchHost));
      app.use("/api/internal/bot-workflow-permissions", internalEngineRateLimit, engineAuth, createInternalBotWorkflowPermissionsRouter(botPermRepo,
        options.launchProtocol));
      app.use("/api/internal/reads", internalEngineRateLimit, engineAuth,
        createInternalWorkflowReadsRouter(new WorkflowSpecRepository(db, deployHistoryRepo), botPermRepo));
      const facadeRepo = new FacadeBindingRepository(db);
      // Public Host has no trusted user/directory adapter for this discovery service.
      app.use("/api/workflows", createExecutableWorkflowsRouter({
        service: null,
        resolvePrincipal: null,
      }));
      // The public development identity can come from an unverified cookie.
      // Do not expose scripts until a verified principal and Pack ACL exist.
      app.use("/api/workflows", createPackScriptsRouter({
        enabled: false,
        resolvePrincipal: async () => null,
        botPermRepo,
        workflowSpecRepo,
        supportsVersionedSnapshots: true,
        supportsVersionedPackResolution: true,
        readSnapshot: (workflowId, packId, version) => readPackScriptsFromRemote({
          db, gitConfig: autoHealGitConfig, gitAuthor: autoHealAuthor, workflowId, packId, version,
        }),
      }));
      const resolvePackPrincipal = async (request: express.Request) => {
        const identity = resolveAuthMeIdentity(request, { environment: context.environment });
        // Local cookies may select arbitrary names, so only the fixed local developer
        // identity is eligible for these sensitive public-host operations.
        return identity?.userId === "dev_local" ? { actorId: "dev_local" } : null;
      };
      const packContext = { db, gitConfig: autoHealGitConfig, gitAuthor: autoHealAuthor };
      // Snapshot reads require the same verified local principal and edit ACL as
      // journal recovery. File writes remain unavailable on the public host.
      app.use(/^\/api\/workflows\/[^/]+\/(?:editor-draft|pack-version|pack-operations\/[^/]+(?:\/reconcile)?)\/?$/i, packWriteGuard);
      const editorDraftCas = new EditorDraftCasService(db, botPermRepo);
      app.use("/api/workflows", createEditorDraftCasRouter({
        resolvePrincipal: resolvePackPrincipal,
        read: (workflowId, actorId) => editorDraftCas.read(workflowId, actorId),
        save: input => editorDraftCas.save(input),
      }));
      app.use("/api/workflows", createPackVersionRouter({
        resolvePrincipal: resolvePackPrincipal,
        botPermRepo, workflowSpecRepo,
        readActiveSnapshot: (workflowId, version) => readActivePackVersionFromRemote({ ...packContext, workflowId, version }),
        readSnapshot: (workflowId, packId, version) => readPackScriptsFromRemote({
          ...packContext, workflowId, packId, version, includeVersionFiles: true,
        }),
        readOperation: (requestId, workflowId, actorId) => readPackOperationFromRemote({ ...packContext, requestId, workflowId, actorId }),
        reconcileOperation: (requestId, workflowId, actorId) => reconcilePackOperationFromRemote({ ...packContext, requestId, workflowId, actorId }),
      }));
      app.use("/api/workflows", createWorkflowCloneRouter(new WorkflowCloneService({
        db,
        workflowSpecRepo,
        facadeRepo,
        gitConfig: autoHealGitConfig,
        gitAuthor: autoHealAuthor,
      })));
      callbackCompensation.mountRoutes(app);
      runRecovery.mountRoutes(app);
      // The public runner has no verified identity for binding management.
      app.use("/api/workflows", createWorkflowBindingManagementRouter(botPermRepo, deployHistoryRepo, null));
      // Explicit draft discard must never fall through to the legacy catalog DELETE.
      app.delete("/api/workflows/:workflowId", (req, res, next) => {
        if (req.query.retainPack === undefined) return next("route");
        return packWriteGuard(req, res, next);
      }, createWorkflowDraftDeleteHandler(db, botPermRepo, async request => {
        const principal = await resolvePackPrincipal(request);
        return principal ? { ...principal, isAdmin: false } : null;
      }));
      app.use("/api/workflows", createWorkflowsRouter(
        workflowSpecRepo,
        null,
        botPermRepo,
        null,
        deployHistoryRepo,
        null,
        createWorkflowVersionSourceService(db),
      ));
      app.use("/api/workflows", createWorkflowNodeStatsRouter(
        {
          repository: new NodeStatsRepository(db),
          permissions: botPermRepo,
          resolveVerifiedPrincipal: options.resolveVerifiedWorkflowOverviewPrincipal ?? (async () => null),
        },
        null, createWorkflowVersionComparisonService(db), botPermRepo,
      ));
      // The public host only has a verified local-development identity. Production
      // hosts must inject their own verified principal instead of trusting headers.
      const authorizeSubworkflows = createSubworkflowAuthorizer(async request => {
        const identity = resolveAuthMeIdentity(request, { environment: context.environment });
        if (!identity) return null;
        return { actorId: identity.userId, isAdmin: identity.userId === "dev_local"
          || await adminUserRepo.hasRole([identity.userId, identity.userName], "admin") };
      }, botPermRepo);
      app.use("/api/runs", createSubworkflowObservabilityRouter(db, authorizeSubworkflows));
      app.use("/api/runs", createRunsRouter(
        flowRunRepo,
        nodeExecRepo,
        eventRepo,
        metricsRepo,
        alertRepo,
        flowControlRepo,
        botPermRepo,
        workflowSpecRepo,
        execStepLogRepo,
        facadeRepo,
        new RunSubworkflowsService(new RunSubworkflowsRepository(db), botPermRepo),
        { executionRecordConfigRepo: new AppConfigRepository(db), runRecovery: runRecovery.options },
      ));
      app.use(["/api/auto-heal/save", "/api/auto-heal/unified-save", "/api/auto-heal/editor-save-first-draft", "/api/auto-heal/deploy", "/api/auto-heal/editor-deploy"], packWriteGuard);
      app.use("/api/auto-heal", createAutoHealRouter({
        resolvePrincipal: resolvePackPrincipal,
        authorizeSnapshotDeploy: options.authorizeSnapshotDeploy,
        db,
        flowRunRepo,
        workflowSpecRepo,
        deployHistoryRepo,
        botPermRepo,
        gitConfig: autoHealGitConfig,
        gitAuthor: autoHealAuthor,
        triggerRun: createAutoHealTriggerRun(flowRunRepo),
        facadeRepo,
      }));

      const staticDir = resolve(dirname(fileURLToPath(import.meta.url)), "../web");
      mountStaticFrontend(app, staticDir);
      callbackCompensation.start();
      runRecovery.start();
      const server = app.listen(port, "127.0.0.1", () => {
        console.info(`[clawweb] Public runner listening on http://127.0.0.1:${port}`);
      });
      readyPollPolicy.start();
      return {
        stop: async () => {
          if (repairPoll) clearInterval(repairPoll);
          readyPollPolicy.stop();
          await closeHttpServer(server);
          await callbackCompensation.stop();
          await runRecovery.stop();
          await clawevolve.stop();
          await closeDatabase();
        },
      };
    },
  };
}
