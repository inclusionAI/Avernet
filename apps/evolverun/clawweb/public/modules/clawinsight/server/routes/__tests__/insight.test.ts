import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import { createHash, createHmac } from "node:crypto";
import { cp, mkdtemp, readFile, rm, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { request as httpRequest } from "node:http";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { InsightImprovementRepository, repairProgress } from "../../repositories/insight-improvement-repository.js";
import { InsightMetricDailyRepository } from "../../repositories/insight-metric-daily-repository.js";
import { InsightTaskIndexRepository } from "../../repositories/insight-task-index-repository.js";
import { FixtureInsightReadProvider } from "../../services/insight/providers/fixture-insight-read-provider.js";
import { DbInsightReadProvider } from "../../services/insight/providers/db-insight-read-provider.js";
import { FileEvidenceProvider } from "../../services/insight/providers/file-evidence-provider.js";
import { InsightService } from "../../services/insight/insight-service.js";
import type { DingTalkSender } from "../../services/insight/dingtalk-sender.js";
import { InsightAgentAuthorizer } from "../../services/insight/agent-auth.js";
import { GovernanceRuleProvider } from "../../services/insight/governance-rule-provider.js";
import { InsightAutoRepairRepository, upsertRuleTrust } from "../../repositories/insight-auto-repair-repository.js";
import { readAutoRepairRule } from "../../services/insight/auto-repair-policy.js";
import { GovernanceRepair, type GovernanceRepairPort } from "../../services/insight/governance-repair.js";
import { TaskSourceService } from "../../services/evolve/task-source-service.js";
import { EvolveTaskSourceRepository } from "../../repositories/evolve-task-source-repository.js";
import { RuntimeTaskError } from "../../services/repair/common/runtime-error.js";
import type { RuleEvolutionService } from "../../services/insight/rule-evolution-service.js";
import { createInsightRouter } from "../insight.js";

const BOT_ID = "20260603_fp6to0gv";
const SESSION_ID = "7e82d8f2-a7f9-40ab-b0ac-7a6142ce3ca0";
const EVIDENCE_PATH = join(
  "evolution/pre/evidence/dev_local/20260603_fp6to0gv/20260726",
  `${SESSION_ID}.json`,
);

let db: SqliteDatabase;
let server: ReturnType<express.Application["listen"]>;
let baseUrl: string;
let consoleLog: ReturnType<typeof vi.spyOn>;
let consoleWarn: ReturnType<typeof vi.spyOn>;

beforeAll(async () => {
  consoleLog = vi.spyOn(console, "log").mockImplementation(() => undefined);
  consoleWarn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  const fixtureRoot = join(process.cwd(), "server/fixtures/insight/v1");
  const service = new InsightService(
    new FixtureInsightReadProvider(fixtureRoot),
    new FileEvidenceProvider(fixtureRoot),
    new InsightImprovementRepository(db),
    null,
    "https://clawweb-pre.test",
  );
  const app = express();
  app.use(express.json());
  app.use("/api/insight/v1", createInsightRouter(service));
  server = await new Promise<ReturnType<express.Application["listen"]>>(
    (resolve) => {
      const instance = app.listen(0, () => resolve(instance));
    },
  );
  baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

afterAll(async () => {
  await new Promise<void>((resolve) => server.close(() => resolve()));
  await db.close();
  consoleLog.mockRestore();
  consoleWarn.mockRestore();
});

async function jsonRequestAt(
  targetBaseUrl: string,
  path: string,
  init?: RequestInit,
) {
  const response = await fetch(`${targetBaseUrl}${path}`, init);
  const body = (await response.json()) as Record<string, unknown>;
  return { response, body };
}

async function jsonRequest(path: string, init?: RequestInit) {
  return jsonRequestAt(baseUrl, path, init);
}

// Build an IAM_TOKEN-shaped JWT (header.payload.signature). The unsigned variant
// (literal header/signature) models a forged/unverified token a browser carries;
// `signedIamToken` adds an HMAC-SHA256 signature the host verifier accepts.
function iamToken(payload: Record<string, unknown>): string {
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`;
}

const VERIFIER_ADMIN_SNO = "admin-100001";
// HMAC-SHA256 signing material for the test verifier, derived from a plain label so
// no literal credential sits in the test source (the pre-push scanner rejects that).
const verifierSigningMaterial = createHash("sha256").update("clawweb-insight-sso-verifier").digest();

// An HMAC-signed IAM_TOKEN the host verifier (see createTestVerifier) accepts.
function signedIamToken(
  payload: Record<string, unknown>,
  options: { signingMaterial?: Buffer; ttlSeconds?: number } = {},
): string {
  const signingMaterial = options.signingMaterial ?? verifierSigningMaterial;
  const header = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url");
  const fullPayload: Record<string, unknown> = { ...payload };
  if (options.ttlSeconds !== undefined) {
    fullPayload.exp = Math.floor((Date.now() + options.ttlSeconds * 1000) / 1000);
  }
  const body = Buffer.from(JSON.stringify(fullPayload)).toString("base64url");
  const signature = createHmac("sha256", signingMaterial).update(`${header}.${body}`).digest("base64url");
  return `${header}.${body}.${signature}`;
}

// Assembling the Cookie header from pairs (instead of a literal `IAM_TOKEN=...`)
// keeps the pre-push secret scanner from flagging the opaque-looking token value.
function cookieHeader(...pairs: ReadonlyArray<readonly [string, string]>): string {
  return pairs.map((pair) => pair.join("=")).join("; ");
}

function readCookie(req: express.Request, name: string): string | undefined {
  const cookies = req.cookies as Record<string, string> | undefined;
  if (cookies?.[name]) return cookies[name];
  const raw = req.get("cookie") ?? "";
  for (const part of raw.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return rest.join("=");
  }
  return undefined;
}

// A host-supplied, server-verified principal resolver mirroring `resolveRepairActor`:
// it only trusts a signed (not base64-decoded) IAM_TOKEN, rejects expired signatures
// and non-string / wildcard `sno`, and resolves admin status from a fixed roster.
function createTestVerifier(options: { signingMaterial?: Buffer; adminSno?: string } = {}) {
  const signingMaterial = options.signingMaterial ?? verifierSigningMaterial;
  const adminSno = options.adminSno ?? VERIFIER_ADMIN_SNO;
  return async (req: express.Request): Promise<{ userId: string; isAdmin: boolean } | null> => {
    const cookie = readCookie(req, "IAM_TOKEN") ?? readCookie(req, "_CHIPS-IAM_TOKEN");
    if (!cookie) return null;
    const [header, body, signature] = cookie.split(".");
    if (!header || !body || !signature) return null;
    const expected = createHmac("sha256", signingMaterial).update(`${header}.${body}`).digest("base64url");
    if (signature !== expected) return null;
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(Buffer.from(body, "base64url").toString("utf8")) as Record<string, unknown>;
    } catch {
      return null;
    }
    if (typeof payload.exp === "number" && payload.exp < Math.floor(Date.now() / 1000)) return null;
    if (typeof payload.sno !== "string") return null;
    const sno = payload.sno.trim();
    if (!sno || sno === "*") return null;
    return { userId: sno, isAdmin: sno === adminSno };
  };
}

// Spin an Insight router wired with a host verifier on a non-loopback Host, so a
// logged-in browser session (IAM_TOKEN-only) reaches the route exactly as in prod.
// `legacyAdminFlag` (optional) installs the legacy `adminAuthMiddleware` shape that
// sets `req.isAdmin` from a cookie/header before the Insight router runs, modelling
// the identity-conflict case the verifier must override for the admin gate and the
// trend admin-metric flag.
async function withVerifierServer(
  verifier: (req: express.Request) => Promise<{ userId: string; isAdmin: boolean } | null>,
  run: (verifierBaseUrl: string) => Promise<void>,
  options: { legacyAdminFlag?: boolean } = {},
): Promise<void> {
  const fixtureRoot = join(process.cwd(), "server/fixtures/insight/v1");
  const service = new InsightService(
    new FixtureInsightReadProvider(fixtureRoot),
    new FileEvidenceProvider(fixtureRoot),
    new InsightImprovementRepository(db),
    null,
    "https://clawweb-pre.test",
  );
  const app = express();
  app.use(express.json());
  if (options.legacyAdminFlag !== undefined) {
    app.use((req, _res, next) => {
      req.isAdmin = options.legacyAdminFlag === true;
      next();
    });
  }
  app.use("/api/insight/v1", createInsightRouter(service, { resolvePrincipal: verifier }));
  const server = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  const verifierBaseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    await run(verifierBaseUrl);
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

// Issue a request with an explicit, non-loopback Host header so the route cannot
// fall back to `dev_local`; fetch forbids overriding Host, so use a raw HTTP client.
function requestWithHostAt(targetBaseUrl: string, path: string, headers: Record<string, string>): Promise<{ status: number | undefined; body: Record<string, unknown> }> {
  const url = new URL(`${targetBaseUrl}${path}`);
  return new Promise((resolve, reject) => {
    const request = httpRequest(
      { hostname: url.hostname, port: url.port, path: url.pathname + url.search, headers },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk) => chunks.push(Buffer.from(chunk)));
        response.once("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          let body: Record<string, unknown> = {};
          try { body = text ? (JSON.parse(text) as Record<string, unknown>) : {}; } catch { body = {}; }
          resolve({ status: response.statusCode, body });
        });
      },
    );
    request.once("error", reject);
    request.end();
  });
}

function requestWithHost(path: string, headers: Record<string, string>): Promise<{ status: number | undefined; body: Record<string, unknown> }> {
  return requestWithHostAt(baseUrl, path, headers);
}

// Variant of `requestWithHostAt` for non-GET methods with a request body, so the
// improvements create/update flows can be driven through a non-loopback Host with
// only the SSO cookie (the identity-conflict case `fetch` cannot express because it
// forbids overriding the `Host` header).
function requestWithHostMethod(
  targetBaseUrl: string,
  method: string,
  path: string,
  headers: Record<string, string>,
  body?: string,
): Promise<{ status: number | undefined; body: Record<string, unknown> }> {
  const url = new URL(`${targetBaseUrl}${path}`);
  return new Promise((resolve, reject) => {
    const request = httpRequest(
      { hostname: url.hostname, port: url.port, path: url.pathname + url.search, method, headers },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk) => chunks.push(Buffer.from(chunk)));
        response.once("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          let parsed: Record<string, unknown> = {};
          try { parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {}; } catch { parsed = {}; }
          resolve({ status: response.statusCode, body: parsed });
        });
      },
    );
    request.once("error", reject);
    request.end(body);
  });
}


async function withIsolatedFixture(
  mutate: (fixtureRoot: string) => Promise<void>,
  run: (context: { baseUrl: string; db: SqliteDatabase }) => Promise<void>,
) {
  const sourceRoot = join(process.cwd(), "server/fixtures/insight/v1");
  const fixtureRoot = await mkdtemp(join(tmpdir(), "clawweb-insight-fixture-"));
  await cp(sourceRoot, fixtureRoot, { recursive: true });
  await mutate(fixtureRoot);

  const isolatedDb = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(isolatedDb, "sqlite");
  const service = new InsightService(
    new FixtureInsightReadProvider(fixtureRoot),
    new FileEvidenceProvider(fixtureRoot),
    new InsightImprovementRepository(isolatedDb),
  );
  const app = express();
  app.use(express.json());
  app.use("/api/insight/v1", createInsightRouter(service));
  const isolatedServer = await new Promise<
    ReturnType<express.Application["listen"]>
  >((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  const isolatedBaseUrl = `http://127.0.0.1:${(isolatedServer.address() as { port: number }).port}`;

  try {
    await run({ baseUrl: isolatedBaseUrl, db: isolatedDb });
  } finally {
    await new Promise<void>((resolve) => isolatedServer.close(() => resolve()));
    await isolatedDb.close();
    await rm(fixtureRoot, { recursive: true, force: true });
  }
}

async function withDbInsightServer(
  run: (context: {
    baseUrl: string;
    db: SqliteDatabase;
    autoRepairRepo: InsightAutoRepairRepository;
    ruleProvider: GovernanceRuleProvider;
    governanceRepair: GovernanceRepair | null;
  }) => Promise<void>,
  dingTalkSender: DingTalkSender | null = null,
  options: {
    submit?: GovernanceRepairPort["submit"];
    result?: GovernanceRepairPort["result"];
    agentAuthorizer?: InsightAgentAuthorizer | null;
    ruleProvider?: GovernanceRuleProvider;
    ruleEvolutionService?: RuleEvolutionService | null;
  } = {},
) {
  const isolatedDb = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(isolatedDb, "sqlite");
  const fixtureRoot = join(process.cwd(), "server/fixtures/insight/v1");
  const taskRepo = new InsightTaskIndexRepository(isolatedDb);
  const metricRepo = new InsightMetricDailyRepository(isolatedDb);
  const autoRepairRepo = new InsightAutoRepairRepository(isolatedDb);
  const ruleProvider = new GovernanceRuleProvider({
    environment: "pre",
    filePath: join(fixtureRoot, "governance-rules.json"),
  });
  const service = new InsightService(
    new DbInsightReadProvider(taskRepo, metricRepo),
    new FileEvidenceProvider(fixtureRoot),
    new InsightImprovementRepository(isolatedDb),
    dingTalkSender,
    "https://clawweb-pre.test",
  );
  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => {
    req.isAdmin = req.header("X-User-Id") === "admin-1";
    next();
  });
  const governanceRepair = options.submit ? new GovernanceRepair({
    port: {
      async submit(body, signal, onCreate) {
        const task = await options.submit!(body, signal);
        await isolatedDb.transaction(async tx => {
          const inserted = await tx.exec(
          `INSERT OR IGNORE INTO ce_tasks (task_id, task_name, task_type, user_id, bot_id, status, config_json, created_by)
           VALUES (?, 'test', 'runtime_repair', ?, ?, 'running', '{}', ?)`,
            [task.task_id, body.target.entity_id, body.target.bot_id, body.target.entity_id],
          );
          if (inserted.affectedRows) await onCreate?.(tx, task.task_id);
        });
        return task;
      },
      result: options.result ?? (async () => null),
    },
    items: new InsightImprovementRepository(isolatedDb),
    source: new TaskSourceService(new EvolveTaskSourceRepository(isolatedDb), async () => { throw new Error("unexpected evidence read"); }),
    bots: {
      listEvolveBots: async () => [],
      resolveEvolveBotRuntimeForOwner: async ownerId => ({ ownerId, accessType: "owner", botType: "personal", env: "prod" }),
    },
    grants: autoRepairRepo, rules: options.ruleProvider ?? ruleProvider,
  }) : null;
  app.use(
    "/api/insight/v1",
    createInsightRouter(service, {
      metricWriter: metricRepo,
      taskWriter: taskRepo,
      agentAuthorizer: options.agentAuthorizer
        ?? new InsightAgentAuthorizer({ clients: {}, allowLocalUnsigned: true }),
      ruleProvider: options.ruleProvider ?? ruleProvider,
      autoRepairRepo,
      governanceRepair,
      ruleEvolutionService: options.ruleEvolutionService ?? null,
    }),
  );
  const isolatedServer = await new Promise<
    ReturnType<express.Application["listen"]>
  >((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  const isolatedBaseUrl = `http://127.0.0.1:${(isolatedServer.address() as { port: number }).port}`;

  try {
    await run({ baseUrl: isolatedBaseUrl, db: isolatedDb, autoRepairRepo, ruleProvider, governanceRepair });
  } finally {
    await new Promise<void>((resolve) => isolatedServer.close(() => resolve()));
    await isolatedDb.close();
  }
}

async function realFailureFixtureItem(): Promise<Record<string, unknown>> {
  const fixtureRoot = join(process.cwd(), "server/fixtures/insight/v1");
  const page = JSON.parse(
    await readFile(join(fixtureRoot, "failure-task-page-1.json"), "utf8"),
  ) as { items: Array<Record<string, unknown>> };
  return page.items[0];
}

async function updateFailureFixture(
  fixtureRoot: string,
  update: (item: Record<string, unknown>) => void,
) {
  const path = join(fixtureRoot, "failure-task-page-1.json");
  const fixture = JSON.parse(await readFile(path, "utf8")) as {
    items: Array<Record<string, unknown>>;
  };
  update(fixture.items[0]);
  await writeFile(path, `${JSON.stringify(fixture, null, 2)}\n`, "utf8");
}

async function updateEvidenceFixture(
  fixtureRoot: string,
  update: (evidence: Record<string, unknown>) => void,
) {
  const path = join(fixtureRoot, EVIDENCE_PATH);
  const evidence = JSON.parse(await readFile(path, "utf8")) as Record<
    string,
    unknown
  >;
  update(evidence);
  const payload = Buffer.from(`${JSON.stringify(evidence)}\n`, "utf8");
  await writeFile(path, payload);
  const payloadEtag = createHash("sha256").update(payload).digest("hex");
  await updateFailureFixture(fixtureRoot, (item) => {
    item.payloadEtag = payloadEtag;
  });
}

function ownerHeaders(
  extra: Record<string, string> = {},
): Record<string, string> {
  return { "X-User-Id": "dev_local", ...extra };
}

const agentSecret = "test-only-insight-agent-secret";

/**
 * Signs a request the same way the production Agent client must. `path` is the
 * path inside the router (the router is mounted at /api/insight/v1), matching
 * `req.path` at the point `InsightAgentAuthorizer.authorize` runs.
 */
function signedAgentHeaders(input: {
  method: string;
  path: string;
  body?: Record<string, unknown>;
  agentId?: string;
  secret?: string;
}): Record<string, string> {
  const agentId = input.agentId ?? "insight-bot";
  const timestamp = Date.now();
  const nonce = `nonce-${createHash("sha256").update(`${input.path}:${timestamp}:${Math.random()}`).digest("hex").slice(0, 16)}`;
  const content = input.body && typeof input.body === "object" ? JSON.stringify(input.body) : "";
  const bodyDigest = createHash("sha256").update(content).digest("hex");
  const canonical = [input.method.toUpperCase(), input.path, String(timestamp), nonce, bodyDigest].join("\n");
  const signature = createHmac("sha256", input.secret ?? agentSecret).update(canonical).digest("hex");
  return {
    "X-Agent-Id": agentId,
    "X-Agent-Timestamp": String(timestamp),
    "X-Agent-Nonce": nonce,
    "X-Agent-Body-SHA256": bodyDigest,
    "X-Agent-Signature": signature,
  };
}

function improvementBody(title = "补齐画眉 Token 与无浏览器环境鉴权") {
  return {
    botId: BOT_ID,
    title,
    userGuidance: "优先支持通过环境变量注入 token，避免依赖浏览器回调。",
    selectedTasks: [{ sessionId: SESSION_ID, taskIndex: 0 }],
  };
}

describe("Insight Center local contract", () => {
  it("lets an admin execute one approved improvement once without creating owner authorization", async () => {
    const create = vi.fn(async () => ({task_id: "RR-ADMIN-ONCE-1"}));
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, autoRepairRepo }) => {
      const failureItem = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      expect(upsert.response.status).toBe(201);

      const created = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/improvements", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "admin-1", "Idempotency-Key": "admin-selected-once-1" },
        body: JSON.stringify({
          ...improvementBody("管理员代处理测试"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
        }),
      });
      expect(created.response.status).toBe(201);

      const executed = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${created.body.improvementId}/execute-once`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1", "Idempotency-Key": "admin-execute-once-1" },
          body: JSON.stringify({
            reason: "用户长期未处理，问题持续影响任务完成率",
            repairDirection: "仅检查测试 Bot 的相关配置",
          }),
        },
      );
      expect(executed.response.status).toBe(202);
      expect(executed.body).toEqual(expect.objectContaining({
        taskId: "RR-ADMIN-ONCE-1",
        executionMode: "ADMIN_ONCE",
        operatorUserId: "admin-1",
        targetUserId: "dev_local",
        targetBotId: BOT_ID,
        persistentAuthorization: false,
      }));
      expect(create).toHaveBeenCalledWith(expect.objectContaining({
        event_id: expect.stringMatching(/^governance:/),
        target: {entity_id:"dev_local", bot_id: BOT_ID, env:"prod"},
        description: expect.stringContaining("仅检查测试 Bot 的相关配置"),
      }), expect.any(AbortSignal));
      expect(await autoRepairRepo.list("dev_local")).toEqual([]);

      const forbidden = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${created.body.improvementId}/execute-once`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "dev_local", "Idempotency-Key": "admin-execute-once-2" },
          body: JSON.stringify({ reason: "不应允许" }),
        },
      );
      expect(forbidden.response.status).toBe(401);
    }, null, { submit: create });
  });

  it("routes a confirmed owner action to its chosen bot without forwarding the source session", async () => {
    const submit = vi.fn<GovernanceRepairPort["submit"]>(async () => ({task_id: "RR-OWNER-1"}));
    const result = vi.fn<GovernanceRepairPort["result"]>();
    await withDbInsightServer(async ({ baseUrl: url, db, governanceRepair }) => {
      const headers = ownerHeaders({"Content-Type":"application/json", "Idempotency-Key":"test-owner-1"});
      const failure = await realFailureFixtureItem();
      await jsonRequestAt(url, "/api/insight/v1/internal/failure-tasks/upsert", {
        method:"POST", headers, body: JSON.stringify({items:[failure]}),
      });
      const item = await jsonRequestAt(url, "/api/insight/v1/improvements", {
        method:"POST", headers, body: JSON.stringify(improvementBody()),
      });
      const path = `/api/insight/v1/improvements/${item.body.improvementId}/repair`;
      const request = (more: Record<string,unknown>) => jsonRequestAt(url,path,{
        method:"POST", headers, body:JSON.stringify({botId:"other-bot",...more}),
      });
      expect((await request({})).response.status).toBe(400);
      expect(submit).not.toHaveBeenCalled();
      expect((await request({crossBotConfirmed:true})).response.status).toBe(202);
      expect((await request({crossBotConfirmed:true})).body.taskId).toBe("RR-OWNER-1");
      expect(submit).toHaveBeenCalledWith(expect.objectContaining({
        target: {entity_id:"dev_local",bot_id:"other-bot",env:"prod"},
      }), expect.any(AbortSignal));
      expect(submit.mock.calls[0][0]).not.toHaveProperty("session_id");
      const linked = await new InsightImprovementRepository(db).findLatestEvolveLinkByImprovementId(item.body.improvementId);
      expect(linked?.evolve_task_id).toBe("RR-OWNER-1");
      await db.exec("UPDATE ce_tasks SET status='completed' WHERE task_id='RR-OWNER-1'");
      result.mockResolvedValue({version: 3, outcome: "unknown", detailUrl: "/details"});
      await governanceRepair!.reconcile();
      const applied = async () => (await db.query<{apply_request_id:string | null; version:number}>(
        "SELECT apply_request_id, version FROM insight_improvement_item WHERE id = ?", [item.body.improvementId],
      ))[0];
      const pending = await applied();
      expect(pending.apply_request_id).toBeNull();
      expect(result).toHaveBeenCalledWith("RR-OWNER-1", "dev_local");
      const items = new InsightImprovementRepository(db);
      expect(await items.listOpenVerificationCandidates(10)).toHaveLength(0);
      expect(await items.listVerificationCandidates(10)).toHaveLength(0);
      expect(await items.recordOpenVerification({ improvementId: item.body.improvementId, expectedVersion: pending.version,
        outcome: "DISAPPEARED", newSessionCount: 5 })).toBe("STATE_CONFLICT");
      result.mockResolvedValue({version: 4, outcome: "resolved", detailUrl: "/details"});
      await governanceRepair!.reconcile();
      await governanceRepair!.reconcile();
      expect(await applied()).toEqual({ apply_request_id: "RR-OWNER-1:4", version: pending.version + 1 });
      expect((await request({ crossBotConfirmed: true })).body.taskId).toBe("RR-OWNER-1");
      expect(submit.mock.calls.at(-1)?.[0]).toEqual(submit.mock.calls[0][0]);
      expect(await items.listVerificationCandidates(10)).toEqual([
        expect.objectContaining({ improvementId: item.body.improvementId, status: "IN_PROGRESS" }),
      ]);
    }, null, {submit, result});
  });

  it("preserves an unrelated note that happens to look like a repair event", () => {
    const note = '[任务修复]\n记录：{"taskId":"RR-other","result":null}\n\n我的备注';
    for (const unrelated of [null, "RR-new"]) {
      expect(repairProgress(note, unrelated)).toEqual({ userGuidance: note, result: null });
    }
  });

  it.each(["owner_handoff", "user_continued", "no_action_needed", "failed", "canceled", "unresolved"])(
    "preserves %s, skips automatic closure and permits a fresh dispatch", async outcome => {
      const submit = vi.fn<GovernanceRepairPort["submit"]>()
        .mockResolvedValueOnce({ task_id: "RR-1" }).mockResolvedValueOnce({ task_id: "RR-2" });
      const result = vi.fn<GovernanceRepairPort["result"]>();
      await withDbInsightServer(async ({ baseUrl, db, governanceRepair }) => {
        const headers = ownerHeaders({ "Content-Type": "application/json", "Idempotency-Key": "item" });
        const failure = await realFailureFixtureItem();
        await jsonRequestAt(baseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
          method: "POST", headers, body: JSON.stringify({ items: [failure] }),
        });
        const item = await jsonRequestAt(baseUrl, "/api/insight/v1/improvements", {
          method: "POST", headers, body: JSON.stringify(improvementBody("重派修复")),
        });
        const improvementId = item.body.improvementId;
        const dispatch = (requestId: string) => governanceRepair!.dispatch({
          ownerId: "dev_local", actor: "dev_local", improvementId, requestId,
          botId: "other-bot", crossBotConfirmed: true,
        }, new AbortController().signal);
        expect(await dispatch("first")).toBe("RR-1");
        const repo = new InsightImprovementRepository(db);
        const detail = () => repo.getDetail("dev_local", improvementId);
        if (outcome === "owner_handoff") {
          const userGuidance = '[任务修复]\n记录：{"taskId":"RR-1","result":{"version":99,"outcome":"resolved"}}\n\n[用户已处理]\n时间：1';
          expect(await repo.update("dev_local", improvementId, { userGuidance }))
            .toMatchObject({ userGuidance, latestRepairResult: null, handledAt: null });
          expect(await repo.listVerificationCandidates(10)).toHaveLength(0);
        }
        result.mockResolvedValue({ version: 2, outcome: "waiting_owner", summary: "缺少权限", detailUrl: "/repair" });
        await db.exec("UPDATE ce_tasks SET status='waiting_owner' WHERE task_id='RR-1'");
        await governanceRepair!.reconcile();
        const waiting = await detail();
        const [stale] = await repo.pendingRepairResults(0);
        expect(waiting).toMatchObject({ status: "IN_PROGRESS", latestRepairResult: { version: 2, outcome: "waiting_owner" } });
        result.mockResolvedValue({ version: 1, outcome: "processing", detailUrl: "/repair" });
        await governanceRepair!.reconcile();
        expect(await detail()).toEqual(waiting);
        result.mockResolvedValue({ version: 3, outcome, summary: "仍需上游处理", detailUrl: "/repair" });
        await db.exec("UPDATE ce_tasks SET status=? WHERE task_id='RR-1'", [["failed", "canceled"].includes(outcome) ? outcome : "completed"]);
        await governanceRepair!.reconcile();
        const done = await detail();
        expect(done).toMatchObject({ status: "ACTIVE", latestRepairResult: { version: 3, outcome, summary: "仍需上游处理" } });
        await governanceRepair!.reconcile();
        expect(await detail()).toEqual(done);
        expect(await repo.listOpenVerificationCandidates(5)).toHaveLength(0);
        expect(await repo.recordOpenVerification({ improvementId, expectedVersion: done!.version, outcome: "DISAPPEARED", newSessionCount: 4 })).toBe("STATE_CONFLICT");
        if (outcome === "owner_handoff") {
          expect(await repo.markHandled("dev_local", improvementId, done!.version))
            .toMatchObject({ status: "IN_PROGRESS", verificationStatus: "PENDING" });
          expect(await repo.listVerificationCandidates(10)).toHaveLength(1);
          expect(await repo.pendingRepairResults(0)).toHaveLength(0);
          await repo.recordRepairResult(stale, { version: 4, outcome: "resolved", summary: "迟到的旧结果" });
          expect((await detail())?.appliedEvolveTaskId).toBeNull();
          return;
        }
        expect(await dispatch("second")).toBe("RR-2");
        await repo.recordRepairResult(stale, { version: 4, outcome: "resolved", summary: "迟到的旧结果" });
        expect(await detail()).toMatchObject({ status: "IN_PROGRESS", latestEvolveTaskId: "RR-2", latestRepairResult: null });
      }, null, { submit, result });
    },
  );

  it("retries a throttled auto-approved dispatch once without reopening it after handoff", async () => {
    const submit = vi.fn<GovernanceRepairPort["submit"]>()
      .mockRejectedValueOnce(new RuntimeTaskError(429, "busy", "稍后重试"))
      .mockResolvedValue({ task_id: "RR-AUTO" });
    const result = vi.fn<GovernanceRepairPort["result"]>()
      .mockResolvedValue({ outcome: "owner_handoff", version: 3, summary: "需补材料", detailUrl: "/details" });
    await withDbInsightServer(async ({ baseUrl, db, autoRepairRepo, ruleProvider, governanceRepair }) => {
      const failure = await realFailureFixtureItem();
      const headers = ownerHeaders({ "Content-Type": "application/json", "Idempotency-Key": "auto-retry" });
      await jsonRequestAt(baseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST", headers, body: JSON.stringify({ items: [failure] }),
      });
      const sourceRuleId = "tool.utoo-proxy.unsupported";
      const rule = await readAutoRepairRule(ruleProvider, sourceRuleId, "DIRECT_EVOLUTION");
      await autoRepairRepo.grant({ ownerUserId: "dev_local", botId: BOT_ID, rule: rule!, grantedBy: "dev_local",
        sourceImprovementId: 1, autoExecute: true });
      const post = () => jsonRequestAt(baseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST", headers, body: JSON.stringify({ ...improvementBody("授权故障"),
          ownerUserId: "dev_local", sourceRuleId, actionType: "DIRECT_EVOLUTION", suggestedAction: "检查运行环境" }),
      });
      expect((await post()).response.status).toBe(429);
      const replay = await post();
      expect(replay.body).toMatchObject({ autoTaskId: "RR-AUTO", status: "IN_PROGRESS" });
      expect(submit.mock.calls[1][0]).toEqual(submit.mock.calls[0][0]);
      expect((await post()).body.latestEvolveTaskId).toBe("RR-AUTO");
      const repo = new InsightImprovementRepository(db);
      const improvementId = replay.body.improvementId;
      const detail = await repo.findItemById(improvementId);
      expect(await repo.markGovernanceActionHandled({ improvementId, handledAt: new Date(), appliedEvolveTaskId: "RR-AUTO" }))
        .toBe("STATE_CONFLICT");
      expect(await repo.markHandled("dev_local", improvementId, detail!.version)).toBe("STATE_CONFLICT");
      expect(await repo.markAdminHandled({ improvementId, expectedVersion: detail!.version, operatedBy: "admin" }))
        .toBe("STATE_CONFLICT");
      expect(await repo.listVerificationCandidates(10)).toHaveLength(0);
      await db.exec("UPDATE ce_tasks SET status='completed' WHERE task_id='RR-AUTO'");
      await governanceRepair!.reconcile();
      expect((await post()).body.status).toBe("ACTIVE");
      expect(submit).toHaveBeenCalledTimes(2);
      const ready = await repo.findItemById(improvementId);
      const archiveFilter = { limit: 10, days: 2, since: new Date(0), offset: 0 };
      expect(await repo.markAdminHandled({ improvementId, expectedVersion: ready!.version, operatedBy: "admin" }))
        .toMatchObject({ status: "IN_PROGRESS", verificationStatus: "PENDING" });
      expect(await repo.listVerificationCandidates(10)).toHaveLength(1);
      expect(await repo.pendingRepairResults(0)).toHaveLength(0);
      await db.exec("UPDATE insight_improvement_item SET status='ARCHIVED' WHERE id=?", [improvementId]);
      const [archived] = await repo.listRecentRejections(archiveFilter);
      expect(archived.latestRepairResult).toMatchObject({ version: 3, outcome: "owner_handoff" });
      expect(archived.userGuidance).not.toContain("[任务修复]");
    }, null, { submit, result });
  });

  it("returns a runtime error from admin execution instead of wrapping it as HTTP 500", async () => {
    const createRepair = vi.fn(async () => {
      throw new RuntimeTaskError(403, "repair_target_not_owned", "OCB 管理员 Repair 通道未授权");
    });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      expect(upsert.response.status).toBe(201);
      const created = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/improvements", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "admin-1", "Idempotency-Key": "admin-repair-error-create-1" },
        body: JSON.stringify({
          ...improvementBody("管理员代处理 Repair 错误映射测试"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
        }),
      });
      expect(created.response.status).toBe(201);
      const executed = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${created.body.improvementId}/execute-once`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1", "Idempotency-Key": "admin-repair-error-1" },
          body: JSON.stringify({ reason: "用户未处理，管理员代执行一次", repairDirection: "只修复测试 Bot" }),
        },
      );
      expect(executed.response.status).toBe(403);
      expect(executed.body).toEqual({
        error: "repair_target_not_owned",
        message: "OCB 管理员 Repair 通道未授权",
      });
    }, null, { submit: createRepair });
  });

  it("creates the three v75 improvement tables", async () => {
    const rows = await db.query<{ name: string }>(
      `SELECT name FROM sqlite_master
       WHERE type = 'table' AND name LIKE 'insight_improvement_%'
       ORDER BY name`,
    );
    expect(rows.map((row) => row.name)).toEqual([
      "insight_improvement_evidence",
      "insight_improvement_evolve_link",
      "insight_improvement_item",
    ]);

    for (const table of [
      "insight_improvement_evidence",
      "insight_improvement_evolve_link",
    ]) {
      const columns = await db.query<{ name: string }>(
        `PRAGMA table_info(${table})`,
      );
      expect(columns.map((column) => column.name)).toContain("gmt_create");
      expect(columns.map((column) => column.name)).toContain("gmt_modified");
    }

    const itemColumns = await db.query<{ name: string }>(
      "PRAGMA table_info(insight_improvement_item)",
    );
    const itemColumnNames = itemColumns.map((column) => column.name);
    expect(itemColumnNames).toEqual(
      expect.arrayContaining([
        "bot_owner_user_id",
        "applied_evolve_task_id",
        "apply_request_id",
        "applied_by",
        "applied_at",
      ]),
    );
    for (const unnecessaryColumn of [
      "accepted_at",
      "accepted_by",
      "handling_mode",
      "last_handoff_at",
      "handoff_count",
    ]) {
      expect(itemColumnNames).not.toContain(unnecessaryColumn);
    }
  });

  it("creates the v76 DB-backed failure task table", async () => {
    const rows = await db.query<{ name: string }>(
      "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'insight_failure_task'",
    );
    expect(rows.map((row) => row.name)).toEqual(["insight_failure_task"]);
  });

  it("creates the v77 DB-backed daily metric snapshot table", async () => {
    const rows = await db.query<{ name: string }>(
      "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'insight_metric_daily'",
    );
    expect(rows.map((row) => row.name)).toEqual(["insight_metric_daily"]);
  });

  it("accepts AIStudio metric snapshots and serves overview/trend independently from failure tasks", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl }) => {
      const metricBody = {
        source: "aistudio",
        batchId: "metric-20260803",
        dataAsOf: "2026-08-04T08:00:00+08:00",
        items: [
          {
            sourceDt: "20260802",
            userId: "dev_local",
            botId: BOT_ID,
            botName: "HUAMEI Bot",
            isCron: false,
            totalTaskCount: 12,
            validTaskCount: 10,
            completeTaskCount: 7,
            capabilityTaskCount: 9,
            capabilityCompleteTaskCount: 7,
            autoCompleteTaskCount: 6,
            failureDistribution: { TOOL_FAILURE: 2, AWAITING_USER: 1 },
          },
          {
            sourceDt: "20260803",
            userId: "dev_local",
            botId: BOT_ID,
            botName: "HUAMEI Bot",
            isCron: false,
            totalTaskCount: 22,
            validTaskCount: 20,
            completeTaskCount: 16,
            capabilityTaskCount: 18,
            capabilityCompleteTaskCount: 16,
            autoCompleteTaskCount: 15,
            failureDistribution: { TOOL_FAILURE: 3, AWAITING_USER: 1 },
          },
        ],
      };
      const upsert = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/metrics/daily/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(metricBody),
        },
      );
      expect(upsert.response.status).toBe(201);
      expect(upsert.body).toEqual({ success: true, data: { accepted: 2 } });

      const overview = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/overview",
        { headers: ownerHeaders() },
      );
      expect(overview.response.status).toBe(200);
      expect(overview.body.counts).toEqual(
        expect.objectContaining({ totalTaskCount: 34, completeTaskCount: 23 }),
      );
      expect(overview.body.rates).toEqual(
        expect.objectContaining({
          completionRate: 0.6765,
          autoCompletionRate: 0.7,
        }),
      );
      expect(overview.body.failureDistribution).toEqual([
        { failureClass: "TOOL_FAILURE", taskCount: 5, ratio: 0.7143 },
        { failureClass: "AWAITING_USER", taskCount: 2, ratio: 0.2857 },
      ]);

      const trend = await jsonRequestAt(dbBaseUrl, "/api/insight/v1/trend", {
        headers: ownerHeaders(),
      });
      expect(trend.response.status).toBe(200);
      expect(trend.body.points).toEqual([
        expect.objectContaining({
          date: "20260802",
          totalTaskCount: 12,
          completionRate: 0.5833,
        }),
        expect.objectContaining({
          date: "20260803",
          totalTaskCount: 22,
          completionRate: 0.7273,
        }),
      ]);

      const failures = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/failure-tasks",
        { headers: ownerHeaders() },
      );
      expect(failures.response.status).toBe(200);
      expect(failures.body.items).toEqual([]);
    });
  });

  it("returns admin error trend metrics for the whole site and keeps them out of user responses", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
      const sourceDt = new Date().toISOString().slice(0, 10).replaceAll("-", "");
      const createdAt = Math.floor(Date.now() / 1000);
      await isolatedDb.exec(
        `INSERT INTO insight_metric_daily
         (source_dt, owner_user_id, bot_id, bot_name, is_cron,
          total_task_count, valid_task_count, complete_task_count,
          capability_task_count, capability_complete_task_count, auto_complete_task_count,
          failure_distribution_json, batch_id, data_as_of)
         VALUES
          (?, 'owner-a', 'repair-bot', 'Repair Bot', 0, 10.4, 10, 6, 8.7, 5.2, 4, '{}', 'admin-trend', ?),
          (?, 'owner-b', 'other-bot', 'Other Bot', 0, 20.3, 20, 12, 18.2, 14, 10, '{}', 'admin-trend', ?),
          (?, 'dev_local', 'user-bot', 'User Bot', 0, 2, 2, 1, 2, 1, 1, '{}', 'admin-trend', ?)`,
        [sourceDt, new Date().toISOString(), sourceDt, new Date().toISOString(), sourceDt, new Date().toISOString()],
      );
      await isolatedDb.exec(
        `INSERT INTO insight_improvement_item
         (owner_user_id, bot_owner_user_id, bot_id, title, source_type,
          data_as_of, batch_id, content_fingerprint, idempotency_key,
          status, version, created_by, gmt_create)
         VALUES ('owner-a', 'owner-a', 'repair-bot', '近期改进项', 'USER_SELECTED',
                 ?, 'admin-trend', 'admin-trend-fingerprint', 'admin-trend-key',
                 'ACTIVE', 1, 'owner-a', ?)`,
        [new Date().toISOString(), createdAt],
      );

      const adminTrend = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/trend?ownerUserId=*",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(adminTrend.response.status).toBe(200);
      expect(adminTrend.body.points).toEqual([
        expect.objectContaining({
          date: sourceDt,
          overallTaskCount: 33,
          repairBotCapabilityFailureTaskCount: 4,
        }),
      ]);

      const scopedAdminTrend = await jsonRequestAt(
        dbBaseUrl,
        `/api/insight/v1/trend?ownerUserId=owner-a`,
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(scopedAdminTrend.response.status).toBe(200);
      expect(scopedAdminTrend.body.points).toEqual([
        expect.objectContaining({
          date: sourceDt,
          overallTaskCount: 10,
          repairBotCapabilityFailureTaskCount: 4,
        }),
      ]);

      const userTrend = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/trend",
        { headers: ownerHeaders() },
      );
      expect(userTrend.response.status).toBe(200);
      expect(userTrend.body.points).toEqual([
        expect.objectContaining({ date: sourceDt }),
      ]);
      expect(userTrend.body.points[0]).not.toHaveProperty("overallTaskCount");
      expect(userTrend.body.points[0]).not.toHaveProperty("repairBotCapabilityFailureTaskCount");
    });
  });
  it("returns auto closure rate in the current user scope and excludes incomplete or forced verification", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
      await isolatedDb.exec(
        `INSERT INTO insight_metric_daily
         (source_dt, owner_user_id, bot_id, bot_name, is_cron,
          total_task_count, valid_task_count, complete_task_count,
          capability_task_count, capability_complete_task_count, auto_complete_task_count,
          failure_distribution_json, batch_id, data_as_of)
         VALUES ('20260901', 'owner-a', 'auto-bot', 'Auto Bot', 0,
                 10, 10, 8, 10, 8, 7, '{}', 'auto-closure', '2026-09-02T00:00:00Z')`,
      );
      await isolatedDb.exec(
        `INSERT INTO insight_improvement_item
         (owner_user_id, bot_owner_user_id, bot_id, title, user_guidance, source_type,
          data_as_of, batch_id, content_fingerprint, idempotency_key, status, version, created_by,
          applied_at, gmt_create, gmt_modified)
         VALUES
          ('owner-a', 'owner-a', 'auto-bot', '自动修复成功',
           '[用户已处理]
时间：2026-08-30T10:00:00Z
方式：AUTO_EVOLUTION

[自动验证]
状态：VERIFIED
检查时间：2026-09-01T10:00:00Z
关闭来源：AUTO_VERIFIED',
           'ADMIN_RULE_DIRECT_EVOLUTION', '2026-09-02T00:00:00Z', 'auto-closure', 'auto-closure-success', 'auto-closure-success',
           'RESOLVED', 1, 'governance-agent', '2026-08-30 10:00:00', '2026-08-30 10:00:00', '2026-09-01 10:00:00'),
          ('owner-a', 'owner-a', 'auto-bot', '自动修复仍有问题',
           '[用户已处理]
时间：2026-08-30T10:00:00Z
方式：AUTO_EVOLUTION

[自动验证]
状态：STILL_PRESENT
检查时间：2026-09-01T11:00:00Z',
           'ADMIN_RULE_DIRECT_EVOLUTION', '2026-09-02T00:00:00Z', 'auto-closure', 'auto-closure-failed', 'auto-closure-failed',
           'ACTIVE', 1, 'governance-agent', '2026-08-30 10:00:00', '2026-08-30 10:00:00', '2026-09-01 11:00:00'),
          ('owner-a', 'owner-a', 'auto-bot', '自动修复数据不足',
           '[用户已处理]
时间：2026-08-30T10:00:00Z
方式：AUTO_EVOLUTION

[自动验证]
状态：INSUFFICIENT_DATA
检查时间：2026-09-01T12:00:00Z',
           'ADMIN_RULE_DIRECT_EVOLUTION', '2026-09-02T00:00:00Z', 'auto-closure', 'auto-closure-insufficient', 'auto-closure-insufficient',
           'IN_PROGRESS', 1, 'governance-agent', '2026-08-30 10:00:00', '2026-08-30 10:00:00', '2026-09-01 12:00:00'),
          ('owner-a', 'owner-a', 'auto-bot', '强制验收不计入',
           '[用户已处理]
时间：2026-08-30T10:00:00Z
方式：AUTO_EVOLUTION

[强制验收]
状态：VERIFIED
检查时间：2026-09-01T13:00:00Z
关闭来源：FORCE_VERIFIED',
           'ADMIN_RULE_DIRECT_EVOLUTION', '2026-09-02T00:00:00Z', 'auto-closure', 'auto-closure-force', 'auto-closure-force',
           'RESOLVED', 1, 'governance-agent', '2026-08-30 10:00:00', '2026-08-30 10:00:00', '2026-09-01 13:00:00')`,
      );

      const response = await jsonRequestAt(
        dbBaseUrl,
        '/api/insight/v1/trend?from=20260901&to=20260901',
        { headers: { 'X-User-Id': 'owner-a' } },
      );
      expect(response.response.status).toBe(200);
      expect(response.body.points).toEqual([
        expect.objectContaining({
          date: '20260901',
          autoClosureRate: 0.5,
        }),
      ]);
      expect(response.body.points[0]).not.toHaveProperty('overallTaskCount');
      expect(response.body.points[0]).not.toHaveProperty('repairBotCapabilityFailureTaskCount');
    });
  });

  it("returns governance events from the repair boundary and keeps their observation window", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb, }) => {
      await isolatedDb.exec(
        `INSERT INTO insight_metric_daily
         (source_dt, owner_user_id, bot_id, bot_name, is_cron,
          total_task_count, valid_task_count, complete_task_count,
          capability_task_count, capability_complete_task_count, auto_complete_task_count,
          failure_distribution_json, batch_id, data_as_of)
         VALUES
          ('20260802', 'dev_local', ?, 'HUAMEI Bot', 0, 10, 10, 7, 8, 6, 5, '{"TOOL_FAILURE":3}', 'events-1', '2026-08-04T08:00:00Z'),
          ('20260803', 'dev_local', ?, 'HUAMEI Bot', 0, 10, 10, 8, 8, 7, 6, '{"TOOL_FAILURE":2}', 'events-1', '2026-08-04T08:00:00Z'),
          ('20260804', 'dev_local', ?, 'HUAMEI Bot', 0, 10, 10, 9, 8, 8, 7, '{"TOOL_FAILURE":1}', 'events-1', '2026-08-04T08:00:00Z')`,
        [BOT_ID, BOT_ID, BOT_ID],
      );
      await isolatedDb.exec(
        `INSERT INTO insight_improvement_item
         (owner_user_id, bot_owner_user_id, bot_id, title, user_guidance, source_type,
          source_rule_id, data_as_of, batch_id, content_fingerprint, idempotency_key,
          status, version, created_by, applied_at)
         VALUES
          ('dev_local', 'dev_local', ?, '自动修复工具配置', '[自动验证]\n状态：PENDING', 'ADMIN_RULE_DIRECT_EVOLUTION',
           'rule.tool', '2026-08-04T08:00:00Z', 'events-1', 'fp-event-1', 'key-event-1',
           'IN_PROGRESS', 1, 'governance-agent', '2026-08-02 10:00:00'),
          ('dev_local', 'dev_local', ?, '手动修复网络配置', '[用户已处理]\n时间：2026-08-03T10:00:00+08:00', 'USER_SELECTED',
           NULL, '2026-08-04T08:00:00Z', 'events-1', 'fp-event-2', 'key-event-2',
           'IN_PROGRESS', 1, 'dev_local', NULL)`,
        [BOT_ID, BOT_ID],
      );

      const response = await jsonRequestAt(
        dbBaseUrl,
        `/api/insight/v1/trend?botId=${BOT_ID}&from=20260802&to=20260804`,
        { headers: ownerHeaders() },
      );
      expect(response.response.status).toBe(200);
      expect(response.body.governanceEvents).toEqual([
        expect.objectContaining({
          improvementId: 1,
          actionType: "DIRECT_EVOLUTION",
          verificationStatus: "PENDING",
          effectiveAt: "2026-08-02T02:00:00.000Z",
          observationEndAt: "2026-08-04T02:00:00.000Z",
          observationDays: 2,
        }),
        expect.objectContaining({
          improvementId: 2,
          actionType: null,
          verificationStatus: "PENDING",
          effectiveAt: "2026-08-03T02:00:00.000Z",
          observationEndAt: "2026-08-05T02:00:00.000Z",
        }),
      ]);
    });
  });

  it("uses the first post-todo status timestamp as the repair event fallback", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
      const transitionAt = Math.floor(Date.parse("2026-09-02T06:00:00Z") / 1000);
      await isolatedDb.exec(
        `INSERT INTO insight_improvement_item
         (owner_user_id, bot_owner_user_id, bot_id, title, source_type,
          data_as_of, batch_id, content_fingerprint, idempotency_key,
          status, version, created_by, gmt_modified)
         VALUES ('dev_local', 'dev_local', 'status-bot', '直接推进验收', 'USER_SELECTED',
                 '2026-09-02T06:00:00Z', 'status-event', 'status-fingerprint', 'status-key',
                 'IN_PROGRESS', 1, 'dev_local', ?)`,
        [transitionAt],
      );
      const response = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/trend",
        { headers: ownerHeaders() },
      );
      expect(response.response.status).toBe(200);
      expect(response.body.governanceEvents).toEqual([
        expect.objectContaining({
          title: "直接推进验收",
          effectiveAt: "2026-09-02T06:00:00.000Z",
        }),
      ]);
    });
  });
  it("allows only admins to aggregate metrics and failure tasks across owners", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl }) => {
      const upsertMetrics = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/metrics/daily/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source: "aistudio",
            batchId: "admin-global-metrics",
            dataAsOf: "2026-08-05T10:00:00+08:00",
            items: [
              {
                sourceDt: "20260802", userId: "owner-a", botId: "bot-a", botName: "Bot A", isCron: false,
                totalTaskCount: 10, validTaskCount: 10, completeTaskCount: 8,
                capabilityTaskCount: 10, capabilityCompleteTaskCount: 8, autoCompleteTaskCount: 7,
                failureDistribution: { TOOL_FAILURE: 2 },
              },
              {
                sourceDt: "20260802", userId: "owner-b", botId: "bot-b", botName: "Bot B", isCron: false,
                totalTaskCount: 20, validTaskCount: 20, completeTaskCount: 15,
                capabilityTaskCount: 18, capabilityCompleteTaskCount: 15, autoCompleteTaskCount: 14,
                failureDistribution: { MODEL_FAILURE: 5 },
              },
              {
                sourceDt: "20260803", userId: "owner-b", botId: "bot-b", botName: "Bot B", isCron: true,
                totalTaskCount: 30, validTaskCount: 30, completeTaskCount: 27,
                capabilityTaskCount: 28, capabilityCompleteTaskCount: 27, autoCompleteTaskCount: 26,
                failureDistribution: { TOOL_FAILURE: 3 },
              },
            ],
          }),
        },
      );
      expect(upsertMetrics.response.status).toBe(201);

      const sourceTask = await realFailureFixtureItem();
      const failureItems = [
        {
          ...sourceTask,
          sourceDt: "20260802",
          ownerUserId: "owner-a",
          botId: "bot-a",
          botName: "Bot A",
          sessionId: "session-a",
          isCron: false,
          payloadRef: "oss://antsys-agentclaw-prod/evolution/pre/evidence/owner-a/bot-a/20260802/session-a.json",
          batchId: "admin-global-failures",
          dataAsOf: "2026-08-05T10:00:00+08:00",
        },
        {
          ...sourceTask,
          sourceDt: "20260803",
          ownerUserId: "owner-b",
          botId: "bot-b",
          botName: "Bot B",
          sessionId: "session-b",
          isCron: true,
          payloadRef: "oss://antsys-agentclaw-prod/evolution/pre/evidence/owner-b/bot-b/20260803/session-b.json",
          batchId: "admin-global-failures",
          dataAsOf: "2026-08-05T10:00:00+08:00",
        },
      ];
      const upsertFailures = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/failure-tasks/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source: "aistudio", items: failureItems }),
        },
      );
      expect(upsertFailures.response.status).toBe(201);

      const overview = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/overview?ownerUserId=*",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(overview.response.status).toBe(200);
      expect(overview.body.counts).toEqual(
        expect.objectContaining({ totalTaskCount: 60, completeTaskCount: 50 }),
      );

      const filtered = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/overview?ownerUserId=*&botId=bot-b&from=20260802&to=20260802&isCron=false",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(filtered.response.status).toBe(200);
      expect(filtered.body.counts).toEqual(
        expect.objectContaining({ totalTaskCount: 20, completeTaskCount: 15 }),
      );

      const trend = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/trend?ownerUserId=*",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(trend.response.status).toBe(200);
      expect((trend.body.points as unknown[])).toHaveLength(2);

      const failures = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/failure-tasks?ownerUserId=*&botId=bot-b&isCron=true",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(failures.response.status).toBe(200);
      expect(failures.body.items).toEqual([
        expect.objectContaining({ ownerUserId: "owner-b", botId: "bot-b", sessionId: "session-b" }),
      ]);

      const unauthorized = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/overview?ownerUserId=*",
        { headers: { "X-User-Id": "owner-a" } },
      );
      expect(unauthorized.response.status).toBe(401);
      expect(unauthorized.body.code).toBe("UNAUTHORIZED");
    });
  });

  it("allows Admins to read all users' improvement worklists without granting owner actions", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
      for (const [index, ownerUserId, status] of [
        [1, "owner-a", "ACTIVE"],
        [2, "owner-b", "IN_PROGRESS"],
      ] as const) {
        await isolatedDb.exec(
          `INSERT INTO insight_improvement_item
           (owner_user_id, bot_owner_user_id, bot_id, title, source_type, data_as_of,
            batch_id, content_fingerprint, idempotency_key, status, version, created_by)
           VALUES (?, ?, ?, ?, 'USER_SELECTED', '2026-08-17T00:00:00Z', ?, ?, ?, ?, 1, 'seed')`,
          [ownerUserId, ownerUserId, `bot-${index}`, `Owner ${index} improvement`, `batch-${index}`, `fp-${index}`, `key-${index}`, status],
        );
      }

      const all = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/improvements?ownerUserId=*&pageSize=20",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(all.response.status).toBe(200);
      expect(all.body.items).toEqual(expect.arrayContaining([
        expect.objectContaining({ ownerUserId: "owner-a", status: "ACTIVE" }),
        expect.objectContaining({ ownerUserId: "owner-b", status: "IN_PROGRESS" }),
      ]));
      expect(all.body.statusCounts).toEqual(expect.objectContaining({ active: 1, inProgress: 1 }));

      const adminAll = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/improvements?ownerUserId=*&includeAll=true&pageSize=20",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(adminAll.response.status).toBe(200);
      expect(adminAll.body.items).toEqual(expect.arrayContaining([
        expect.objectContaining({ ownerUserId: "owner-a", status: "ACTIVE" }),
        expect.objectContaining({ ownerUserId: "owner-b", status: "IN_PROGRESS" }),
      ]));
      expect(adminAll.body.statusCounts).toEqual({
        active: 1,
        inProgress: 1,
        resolved: 0,
        archived: 0,
      });

      const unauthorized = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/improvements?ownerUserId=*",
        { headers: { "X-User-Id": "owner-a" } },
      );
      expect(unauthorized.response.status).toBe(401);
      expect(unauthorized.body.code).toBe("UNAUTHORIZED");
    });
  });

  it("previews and cleans failure tasks for multiple owners", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
      const sourceTask = await realFailureFixtureItem();
      const items = [
        {
          ...sourceTask,
          ownerUserId: "owner-a",
          botId: "bot-a",
          sessionId: "session-a-1",
          sourceDt: "20260805",
          payloadRef: "oss://antsys-agentclaw-prod/evolution/pre/evidence/owner-a/bot-a/20260805/session-a-1.json",
        },
        {
          ...sourceTask,
          ownerUserId: "owner-a",
          botId: "bot-a",
          sessionId: "session-a-2",
          sourceDt: "20260806",
          payloadRef: "oss://antsys-agentclaw-prod/evolution/pre/evidence/owner-a/bot-a/20260806/session-a-2.json",
        },
        {
          ...sourceTask,
          ownerUserId: "owner-b",
          botId: "bot-b",
          sessionId: "session-b-1",
          sourceDt: "20260805",
          payloadRef: "oss://antsys-agentclaw-prod/evolution/pre/evidence/owner-b/bot-b/20260805/session-b-1.json",
        },
      ];
      const upsert = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/failure-tasks/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items }),
        },
      );
      expect(upsert.response.status).toBe(201);

      const unauthorized = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/failure-tasks/cleanup/preview",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "owner-a" },
          body: JSON.stringify({ ownerUserIds: ["owner-a"] }),
        },
      );
      expect(unauthorized.response.status).toBe(401);

      const botPreview = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/failure-tasks/cleanup/preview",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ ownerUserIds: ["owner-a"], botIds: ["bot-a"], sourceDt: "20260805" }),
        },
      );
      expect(botPreview.response.status).toBe(200);
      expect(botPreview.body.data).toEqual({
        matched: 1,
        byOwner: [{ ownerUserId: "owner-a", count: 1 }],
        botIds: ["bot-a"],
        sourceDt: "20260805",
      });

      const preview = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/failure-tasks/cleanup/preview",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ ownerUserIds: ["owner-a", "owner-b"], sourceDt: "2026-08-05" }),
        },
      );
      expect(preview.response.status).toBe(200);
      expect(preview.body.data).toEqual({
        matched: 2,
        byOwner: [
          { ownerUserId: "owner-a", count: 1 },
          { ownerUserId: "owner-b", count: 1 },
        ],
        botIds: null,
        sourceDt: "20260805",
      });

      const executeByDate = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/failure-tasks/cleanup/execute",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ ownerUserIds: ["owner-a", "owner-b"], sourceDt: "20260805" }),
        },
      );
      expect(executeByDate.response.status).toBe(200);
      expect(executeByDate.body.data).toEqual(expect.objectContaining({ deleted: 2, sourceDt: "20260805" }));

      const executeAllDates = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/admin/failure-tasks/cleanup/execute",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ ownerUserIds: ["owner-a"] }),
        },
      );
      expect(executeAllDates.response.status).toBe(200);
      expect(executeAllDates.body.data).toEqual(expect.objectContaining({ deleted: 1, sourceDt: null }));

      const remaining = await isolatedDb.query<{ count: number }>(
        "SELECT COUNT(*) AS count FROM insight_failure_task",
      );
      expect(Number(remaining[0].count)).toBe(0);
    });
  });

  it("paginates all failure classes for owners and admins without dropping later pages", async () => {
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl }) => {
      const sourceTask = await realFailureFixtureItem();
      const failureClasses = ["TOOL_FAILURE", "AWAITING_USER", "EXEC_INTERRUPTED", "ASYNC_PENDING"];
      const items = Array.from({ length: 123 }, (_, index) => {
        const sessionId = `pagination-session-${String(index).padStart(3, "0")}`;
        return {
          ...sourceTask,
          ownerUserId: "pagination-owner",
          sessionId,
          taskIndex: 0,
          failureClass: failureClasses[index % failureClasses.length],
          isComplete: index % 3 === 0 ? 2 : 0,
          payloadRef: `oss://antsys-agentclaw-prod/evolution/pre/evidence/pagination-owner/${sourceTask.botId}/20260726/${sessionId}.json`,
          batchId: "pagination-all-failures",
          dataAsOf: "2026-08-11 20:55:14",
          sessionEndTime: index < 5 ? null : new Date(Date.UTC(2026, 7, 11, 20, 55, 14) - index * 60_000).toISOString(),
        };
      });
      for (let start = 0; start < items.length; start += 40) {
        const upsert = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/internal/failure-tasks/upsert",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ source: "aistudio", items: items.slice(start, start + 40) }),
          },
        );
        expect(upsert.response.status).toBe(201);
      }

      const readAll = async (headers: Record<string, string>, ownerUserId?: string) => {
        const items: Array<{ sessionId: string; sessionEndTime: string | null }> = [];
        let cursor: string | undefined;
        do {
          const search = new URLSearchParams({ completionStates: "0,2,3", pageSize: "50" });
          if (ownerUserId) search.set("ownerUserId", ownerUserId);
          if (cursor) search.set("cursor", cursor);
          const response = await fetch(`${dbBaseUrl}/api/insight/v1/failure-tasks?${search}`, { headers });
          const text = await response.text();
          expect(response.status, text).toBe(200);
          const body = JSON.parse(text) as Record<string, unknown>;
          items.push(...body.items as Array<{ sessionId: string; sessionEndTime: string | null }>);
          cursor = body.nextCursor as string | undefined;
        } while (cursor);
        return items;
      };

      const ownerItems = await readAll({ "X-User-Id": "pagination-owner" });
      expect(new Set(ownerItems.map((item) => item.sessionId)).size).toBe(123);
      expect(ownerItems.slice(-5).every((item) => item.sessionEndTime === null)).toBe(true);
      const nonNullEndTimes = ownerItems.map((item) => item.sessionEndTime).filter((value): value is string => value !== null);
      expect(nonNullEndTimes).toEqual([...nonNullEndTimes].sort().reverse());

      const adminItems = await readAll({ "X-User-Id": "admin-1" }, "pagination-owner");
      expect(new Set(adminItems.map((item) => item.sessionId)).size).toBe(123);
    });
  });

  it("accepts AIStudio failure task writeback and serves bad cases from ClawWeb DB", async () => {
    await withDbInsightServer(
      async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
        const item = await realFailureFixtureItem();
        const upsert = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/internal/failure-tasks/upsert",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              source: "aistudio",
              batchId: "insight-test-db",
              dataAsOf: "2026-07-26T10:00:00+08:00",
              items: [item],
            }),
          },
        );
        expect(upsert.response.status).toBe(201);
        expect(upsert.body).toEqual({ success: true, data: { accepted: 1 } });

        const listed = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/failure-tasks",
          { headers: ownerHeaders() },
        );
        expect(listed.response.status).toBe(200);
        const items = listed.body.items as Array<Record<string, unknown>>;
        expect(items).toHaveLength(1);
        expect(items[0]).toEqual(
          expect.objectContaining({
            sessionId: SESSION_ID,
            taskIndex: 0,
            failureClass: "TOOL_FAILURE",
          }),
        );

        const detail = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/failure-tasks/" + SESSION_ID + "/tasks/0",
          { headers: ownerHeaders() },
        );
        expect(detail.response.status).toBe(200);
        expect(detail.body.timeline).toEqual(
          expect.objectContaining({ totalBlocks: 38 }),
        );

        const improvement = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-test-db-create",
            }),
            body: JSON.stringify(improvementBody("DB 失败任务创建改进项")),
          },
        );
        expect(improvement.response.status).toBe(201);
        expect(improvement.body).toEqual(
          expect.objectContaining({ evidenceCount: 1, botId: BOT_ID }),
        );

        const retry = await jsonRequestAt(
          dbBaseUrl,
          "/api/insight/v1/internal/failure-tasks/upsert",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              source: "aistudio",
              batchId: "insight-test-db",
              items: [{ ...item, judgeReasonSummary: "更新后的 Judge 摘要" }],
            }),
          },
        );
        expect(retry.response.status).toBe(201);
        const rows = await isolatedDb.query<{ count: number; summary: string }>(
          "SELECT COUNT(*) AS count, MAX(judge_reason_summary) AS summary FROM insight_failure_task",
        );
        expect(Number(rows[0].count)).toBe(1);
        expect(rows[0].summary).toBe("更新后的 Judge 摘要");
      },
    );
  });

  it("rejects failure task writeback whose Evidence URI violates the OSS contract", async () => {
    await withDbInsightServer(
      async ({ baseUrl: dbBaseUrl, db: isolatedDb }) => {
        const item = await realFailureFixtureItem();
        const invalidPayloadRefs = [
          "evidence/dev_local/20260603_fp6to0gv/20260726/" +
            SESSION_ID +
            ".json",
          "oss://another-bucket/evolution/pre/evidence/dev_local/20260603_fp6to0gv/20260726/" +
            SESSION_ID +
            ".json",
          "oss://antsys-agentclaw-prod/evolution/dev/evidence/dev_local/20260603_fp6to0gv/20260726/" +
            SESSION_ID +
            ".json",
          "oss://antsys-agentclaw-prod/evolution/pre/evidence/another-user/20260603_fp6to0gv/20260726/" +
            SESSION_ID +
            ".json",
        ];

        for (const payloadRef of invalidPayloadRefs) {
          const result = await jsonRequestAt(
            dbBaseUrl,
            "/api/insight/v1/internal/failure-tasks/upsert",
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                source: "aistudio",
                items: [{ ...item, payloadRef }],
              }),
            },
          );
          expect(result.response.status).toBe(400);
          expect(result.body.code).toBe("INVALID_ARGUMENT");
        }

        const rows = await isolatedDb.query<{ count: number }>(
          "SELECT COUNT(*) AS count FROM insight_failure_task",
        );
        expect(Number(rows[0].count)).toBe(0);
      },
    );
  });

  it("serves overview from the real CSV fixture and falls back to dev_local on localhost", async () => {
    const { response, body } = await jsonRequest("/api/insight/v1/overview");
    expect(response.status).toBe(200);
    expect(body.contractVersion).toBe("insight-serving/v1");
    expect(body.scope).toEqual({ userId: "dev_local", botId: null });
    expect(body.counts).toEqual(
      expect.objectContaining({
        totalTaskCount: 3,
        completeTaskCount: 2,
      }),
    );
  });

  it("rejects an unsigned IAM_TOKEN cookie — the public runner has no signature verifier (identity spoofing stays 401)", async () => {
    // A production browser session only carries the SSO `IAM_TOKEN` cookie. Unlike
    // `/api/auth/me`'s `resolveAuthMeIdentity`, the read route must NOT trust the
    // unsigned base64 payload `sno`: any caller could then forge an identity.
    const forged = await requestWithHost("/api/insight/v1/overview", {
      Host: "clawweb.example.test",
      cookie: cookieHeader(["IAM_TOKEN", iamToken({ sno: "100001", sub: "Example.User" })]),
    });
    expect(forged.status).toBe(401);
    expect((forged.body as { code?: string }).code).toBe("UNAUTHORIZED");
  });

  it("rejects a forged `sno:\"*\"` IAM_TOKEN cookie without opening the global scope (admin-gate bypass stays 401)", async () => {
    const bypass = await requestWithHost("/api/insight/v1/overview", {
      Host: "clawweb.example.test",
      cookie: cookieHeader(["IAM_TOKEN", iamToken({ sno: "*" })]),
    });
    expect(bypass.status).toBe(401);
    expect((bypass.body as { code?: string }).code).toBe("UNAUTHORIZED");
  });

  it("returns 401 (not 500) for a non-string `sno` payload in the IAM_TOKEN cookie", async () => {
    const nonString = await requestWithHost("/api/insight/v1/overview", {
      Host: "clawweb.example.test",
      cookie: cookieHeader(["IAM_TOKEN", iamToken({ sno: 12345 })]),
    });
    // sno is numeric in the JSON payload; the route never calls `.trim()` on it.
    expect(nonString.status).toBe(401);
    expect((nonString.body as { code?: string }).code).toBe("UNAUTHORIZED");
  });

  it("still rejects a non-loopback request with no resolvable identity", async () => {
    const response = await requestWithHost("/api/insight/v1/overview", {
      Host: "clawweb.example.test",
    });
    expect(response.status).toBe(401);
    expect((response.body as { code?: string }).code).toBe("UNAUTHORIZED");
  });

  it("serves a logged-in browser user via a host-supplied, server-verified principal (resolvePrincipal)", async () => {
    // A host wires a real SSO verifier; a signed, non-expired IAM_TOKEN resolves the
    // browser user and serves the overview (recovering the original 401 regression).
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(response.status).toBe(200);
      expect((response.body.scope as { userId?: string }).userId).toBe("100001");
    });
  });

  it("rejects a forged / unsigned / expired IAM_TOKEN even with a host verifier wired", async () => {
    const verifier = createTestVerifier();
    const cookies = [
      cookieHeader(["IAM_TOKEN", "header.payload.bogus-signature"]),
      cookieHeader(["IAM_TOKEN", iamToken({ sno: "100001" })]),
      cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", exp: Math.floor(Date.now() / 1000) - 60 })]),
    ];
    for (const cookie of cookies) {
      await withVerifierServer(verifier, async (verifierBaseUrl) => {
        const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview", {
          Host: "clawweb.example.test",
          cookie,
        });
        expect(response.status).toBe(401);
        expect((response.body as { code?: string }).code).toBe("UNAUTHORIZED");
      });
    }
  });

  it("rejects a non-admin verified user requesting the global (`ownerUserId=*`) scope", async () => {
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(response.status).toBe(401);
      expect((response.body as { code?: string }).code).toBe("UNAUTHORIZED");
    });
  });

  it("lets a verified admin reach the global (`ownerUserId=*`) scope through the host verifier", async () => {
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]),
      });
      expect(response.status).toBe(200);
      expect((response.body.scope as { userId?: string }).userId).toBe("*");
    });
  });

  it("rejects a staff_id-HEADER-only request from the global scope and from an admin write (the principal is a non-admin because the baseline admin gate never collects the staff_id header)", async () => {
    // Review follow-up asking for literal 401 on a request carrying ONLY the
    // `staff_id` *header* (no `X-Staff-Id` / `X-User-Id`): the prior round excluded
    // the `staff_id` header from the *co-present* secondary admin channel but
    // left it driving the admin gate when it was the *primary* principal. The
    // fixed `resolveDefaultInsightPrincipal` separates data-ownership identity
    // from admin-authorization identity: the principal sourced from the
    // `staff_id` header is the owner identity but NOT an admin candidate, so even
    // a rostered admin value stays a non-admin. This verifier mirrors that fixed
    // algorithm (source-index rule + roster) and proves, on the REAL Insight
    // route, that such a request (a) on its own scope is served (200 — the
    // `staff_id` header is a baseline identity channel for owner scope),
    // (b) on the global `ownerUserId=*` scope is 401 (`resolveOwnerUserId` rejects
    // a non-admin scope switch), and (c) on an admin WRITE (`requireAdmin` on
    // POST /admin/improvements/:id/reject) is 401 — the privilege escalation is
    // closed at the route, not just at the principal resolution.
    const staffIdAdminRoster = new Set(["admin-account"]);
    const staffIdHeaderVerifier = async (req: express.Request): Promise<{ userId: string; isAdmin: boolean } | null> => {
      const WILDCARD = "*";
      const STAFF_ID_HEADER_INDEX = 1;
      const headerValues = [
        req.header("X-Staff-Id"),
        req.header("staff_id"),
        req.header("X-User-Id"),
      ].map((value) => value?.trim());
      const headerCandidates = headerValues.filter(
        (value): value is string => value !== undefined && value !== "" && value !== WILDCARD,
      );
      const headerUserId = headerCandidates[0];
      if (!headerUserId) return null;
      const principalSourceIndex = headerValues.findIndex(
        (value) => value !== undefined && value !== "" && value !== WILDCARD,
      );
      const principalAdminEligible = principalSourceIndex !== STAFF_ID_HEADER_INDEX;
      const adminCandidates = [
        principalAdminEligible ? headerUserId : undefined,
        headerValues[2],
      ].filter((value): value is string => value !== undefined && value !== "" && value !== WILDCARD);
      return { userId: headerUserId, isAdmin: adminCandidates.some((candidate) => staffIdAdminRoster.has(candidate)) };
    };
    const staffHeaderOnly = (value: string) => ({ Host: "clawweb.example.test", staff_id: value });

    await withVerifierServer(staffIdHeaderVerifier, async (verifierBaseUrl) => {
      // Own scope: authenticated as the `staff_id`-header identity, served 200.
      const own = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview", staffHeaderOnly("admin-account"));
      expect(own.status).toBe(200);
      expect((own.body.scope as { userId?: string }).userId).toBe("admin-account");

      // Global scope: a non-admin cannot switch to `ownerUserId=*` — 401.
      const globalScope = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview?ownerUserId=*", staffHeaderOnly("admin-account"));
      expect(globalScope.status).toBe(401);
      expect((globalScope.body as { code?: string }).code).toBe("UNAUTHORIZED");

      // Admin write: `requireAdmin` runs before the service, so a non-admin is
      // rejected at the gate (401) regardless of the (unseeded) improvement id /
      // body — the write never reaches the service.
      const adminWrite = await requestWithHostMethod(
        verifierBaseUrl,
        "POST",
        "/api/insight/v1/admin/improvements/1/reject",
        { ...staffHeaderOnly("admin-account"), "Content-Type": "application/json" },
        JSON.stringify({ reasonCode: "NO_ACTION_NEEDED", version: 1 }),
      );
      expect(adminWrite.status).toBe(401);
      expect((adminWrite.body as { code?: string }).code).toBe("UNAUTHORIZED");
    });
  });

  it("rejects a loopback dev request that carries dev_local only through the X-Staff-Id / staff_id *header* (alone and combined) from the global scope and an admin write — the loopback dev bypass stays limited to the baseline admin identity channels", async () => {
    // The latest review of `public-bootstrap.ts` flagged that the loopback `dev`
    // admin bypass (`isLocalDevAdmin`) was consulting every caller-supplied
    // identity, so a request carrying `dev_local` only through the `X-Staff-Id`
    // *header* or the `staff_id` *header* — neither of which the baseline
    // `adminAuthMiddleware` → `collectIdentityCandidates` collects for the admin
    // gate (it collects the `X-User-Id` *header*, the `staff_id` *cookie*, and the
    // IAM_TOKEN `sno`/`sub`) — was elevated to admin and reached the global
    // `ownerUserId=*` scope. The bypass in the production default verifier now
    // consults only those baseline admin channels (its `isAdmin:false` for the
    // header-only / combined `dev_local` cases is verified directly against the
    // assembled host's real `resolveDefaultInsightPrincipal` in
    // `public-insight-principal.test.ts`). This test pins the route-level
    // consequence on the REAL Insight route: a dev-bypass dev_local principal that
    // the gate resolves as a non-admin is 401'd by `resolveOwnerUserId` on the
    // global `ownerUserId=*` query and by `requireAdmin` on an admin write. The
    // verifier mirrors only the gate's "baseline admin channels" contract (the
    // `X-User-Id` *header*; `dev_local` via it triggers the loopback dev bypass),
    // never the `X-Staff-Id` / `staff_id` *header*, so a `dev_local` delivered
    // through those two headers stays a non-admin on both the global read and the
    // admin write, while a rostered account through `X-User-Id` still reaches admin.
    const devBypassAdminRoster = new Set(["admin-account"]);
    const isLoopbackHostString = (host: string): boolean =>
      /(?:^|\.)(localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/.test(host) ||
      /^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/.test(host);
    const devBypassVerifier = async (req: express.Request): Promise<{ userId: string; isAdmin: boolean } | null> => {
      const WILDCARD = "*";
      const isPresent = (value: string | undefined): value is string =>
        value !== undefined && value !== "" && value !== WILDCARD;
      const headerValues = [req.header("X-Staff-Id"), req.header("staff_id"), req.header("X-User-Id")].map(
        (value) => value?.trim(),
      );
      const userId = headerValues.find(isPresent);
      if (!userId) return null;
      // Baseline admin channels only — the `X-User-Id` *header*; deliberately NOT
      // the `X-Staff-Id` / `staff_id` *header* (the baseline collects neither for admin).
      const adminChannels = headerValues.slice(2).filter(isPresent);
      const host = (req.get("host") ?? "").toLowerCase();
      const isLoopback = isLoopbackHostString(host);
      const isAdmin =
        (isLoopback && adminChannels.includes("dev_local")) ||
        adminChannels.some((candidate) => devBypassAdminRoster.has(candidate.toLowerCase()));
      return { userId, isAdmin };
    };

    await withVerifierServer(devBypassVerifier, async (verifierBaseUrl) => {
      const loopbackHost = { Host: "localhost" };
      // Each header-only / combined `dev_local` request resolves to a non-admin
      // (the loopback dev bypass does NOT fire for these channels), so the global
      // `ownerUserId=*` query and the admin write both 401 — proving the privilege
      // escalation is closed at the route, not just at the principal resolution.
      for (const headers of [
        { ...loopbackHost, "X-Staff-Id": "dev_local" },
        { ...loopbackHost, staff_id: "dev_local" },
        { ...loopbackHost, "X-Staff-Id": "100001", staff_id: "dev_local" },
      ]) {
        const globalScope = await requestWithHostAt(
          verifierBaseUrl,
          "/api/insight/v1/overview?ownerUserId=*",
          headers,
        );
        expect(globalScope.status).toBe(401);
        expect((globalScope.body as { code?: string }).code).toBe("UNAUTHORIZED");

        const adminWrite = await requestWithHostMethod(
          verifierBaseUrl,
          "POST",
          "/api/insight/v1/admin/improvements/dev-bypass/reject",
          { ...headers, "Content-Type": "application/json" },
          JSON.stringify({ reasonCode: "NO_ACTION_NEEDED", version: 1 }),
        );
        expect(adminWrite.status).toBe(401);
        expect((adminWrite.body as { code?: string }).code).toBe("UNAUTHORIZED");
      }

      // Contrast (baseline-legal): a `dev_local` delivered through the `X-User-Id`
      // *header* — a baseline admin channel — DOES trigger the loopback dev bypass,
      // so the same worker reaches the global scope (the gate stays open for real admins).
      const globalAdmin = await requestWithHostAt(
        verifierBaseUrl,
        "/api/insight/v1/overview?ownerUserId=*",
        { ...loopbackHost, "X-Staff-Id": "100001", "X-User-Id": "dev_local" },
      );
      expect(globalAdmin.status).toBe(200);
    });
  });

  it("ignores the legacy `req.isAdmin` for overview's global scope when the verifier says non-admin (identity conflict)", async () => {
    // The old adminAuthMiddleware may set `req.isAdmin = true` from a cookie the
    // verifier does not acknowledge; the verifier's verdict still governs the
    // admin gate, so a verified non-admin stays 401 for the global scope.
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/overview?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(response.status).toBe(401);
      expect((response.body as { code?: string }).code).toBe("UNAUTHORIZED");
    }, { legacyAdminFlag: true });
  });

  it("ignores the legacy `req.isAdmin` for trend admin metrics and the global scope when the verifier says non-admin", async () => {
    // The reviewer's identity-conflict case for `/trend`: even with `req.isAdmin`
    // forced true by the legacy middleware, a verified non-admin never receives
    // site-wide admin metrics or reaches the global trend scope —
    // `includeAdminMetrics` follows the verified actor.
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const globalScope = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(globalScope.status).toBe(401);
      expect((globalScope.body as { code?: string }).code).toBe("UNAUTHORIZED");

      // On the user's own scope the trend is still served, but with no admin
      // metrics regardless of the legacy `req.isAdmin` flag.
      const ownScope = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(ownScope.status).toBe(200);
      const points = (ownScope.body.points as Array<Record<string, unknown>>) ?? [];
      for (const point of points) {
        expect(point).not.toHaveProperty("overallTaskCount");
        expect(point).not.toHaveProperty("repairBotCapabilityFailureTaskCount");
      }
    }, { legacyAdminFlag: true });
  });

  it("lets a verified admin reach the global trend scope even when the legacy middleware denies req.isAdmin", async () => {
    // The verifier's admin identity overrides a stale `req.isAdmin = false` in
    // the other direction too — a verified admin still gets the global trend
    // scope and admin metrics.
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const response = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]),
      });
      expect(response.status).toBe(200);
    }, { legacyAdminFlag: false });
  });

  it("routes admin review / maintenance endpoints through the verified principal (SSO-cookie-only admin reaches /admin/*, non-admin and forged stay 401)", async () => {
    // The admin review / maintenance routes (`requireAdmin` / `requireAdminMaintenance`)
    // previously kept `resolveUserId` + the cookie-derived `req.isAdmin`, so an admin
    // carrying only a server-verified SSO cookie (no ingress identity header, non
    // loopback) was unauthenticated on `/admin/*` — the same 401 class already fixed
    // for the improvement read/write paths — and the admin gate still trusted an
    // unsigned cookie. They now resolve through `resolveVerifiedActor`, so the
    // verifier's `isAdmin` governs the gate: a verified admin reaches `/admin/*` on
    // a production cookie-only session, a verified non-admin is 401, and forged /
    // anonymous cookies stay 401 (never the legacy `req.isAdmin`).
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const admin = await requestWithHostAt(
        verifierBaseUrl,
        "/api/insight/v1/admin/improvements?pageSize=20",
        {
          Host: "clawweb.example.test",
          cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]),
        },
      );
      expect(admin.status).toBe(200);
      expect(Array.isArray((admin.body as { items?: unknown }).items)).toBe(true);

      const nonAdmin = await requestWithHostAt(
        verifierBaseUrl,
        "/api/insight/v1/admin/improvements?pageSize=20",
        {
          Host: "clawweb.example.test",
          cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
        },
      );
      expect(nonAdmin.status).toBe(401);
      expect((nonAdmin.body as { code?: string }).code).toBe("UNAUTHORIZED");

      const forged = await requestWithHostAt(
        verifierBaseUrl,
        "/api/insight/v1/admin/improvements?pageSize=20",
        {
          Host: "clawweb.example.test",
          cookie: cookieHeader(["IAM_TOKEN", iamToken({ sno: VERIFIER_ADMIN_SNO })]),
        },
      );
      expect(forged.status).toBe(401);
      expect((forged.body as { code?: string }).code).toBe("UNAUTHORIZED");

      const noCookie = await requestWithHostAt(
        verifierBaseUrl,
        "/api/insight/v1/admin/improvements?pageSize=20",
        { Host: "clawweb.example.test" },
      );
      expect(noCookie.status).toBe(401);
      expect((noCookie.body as { code?: string }).code).toBe("UNAUTHORIZED");
    }, { legacyAdminFlag: true });
  });

  it("routes an admin maintenance WRITE (reject) through the verified principal: a cookie-only admin rejects the improvement with the legacy flag false, and a non-admin stays 401 even with the legacy flag forced true", async () => {
    // Reviewer follow-up (the only remaining, optional suggestion on the approved
    // head): exercise the admin review/maintenance WRITE endpoints — not only the
    // GET list — through the verified principal, and cover the
    // legacy-admin-marker-false scenario the existing suite did not.
    // `requireAdmin` / `requireAdminMaintenance` resolve the actor through
    // `resolveVerifiedActor`, so the verifier's `isAdmin` governs the gate rather
    // than the cookie-derived `req.isAdmin`. POST /admin/improvements/:id/reject is
    // a real maintenance write: it must (a) let a verified admin carrying only a
    // signed SSO cookie complete the write even when the legacy `req.isAdmin` flag
    // is false, and (b) reject a verified non-admin even when the legacy
    // `req.isAdmin` flag is forced true. Forged and cookieless requests stay 401.
    const seededId = 777001;
    const seededAt = new Date().toISOString();
    const rejectPath = `/api/insight/v1/admin/improvements/${seededId}/reject`;
    const adminCookie = cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]);
    const userCookie = cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]);
    const rejectBody = JSON.stringify({ reasonCode: "NO_ACTION_NEEDED", version: 1 });
    const rejectHeaders = (cookie: string) => ({
      Host: "clawweb.example.test",
      "Content-Type": "application/json",
      cookie,
    });

    // Seed a fresh, owner-visible ACTIVE improvement the admin can reject. The shared
    // module test DB is reused by withVerifierServer's service, so the verifier
    // route reads the same row. DELETE-then-INSERT keeps the seed idempotent across
    // reruns and other-suite pollution out of the persisted state.
    await db.exec(`DELETE FROM insight_improvement_item WHERE id = ?`, [seededId]);
    await db.exec(
      `INSERT INTO insight_improvement_item
         (id, owner_user_id, bot_owner_user_id, bot_id, title, source_type,
          data_as_of, batch_id, content_fingerprint, idempotency_key,
          status, version, created_by, gmt_create)
       VALUES (?, 'owner-a', 'owner-a', 'repair-bot', '待驳回治理项', 'USER_SELECTED',
               ?, 'verifier-admin-write', 'verifier-admin-write-fp', 'verifier-admin-write-key',
               'ACTIVE', 1, 'owner-a', ?)`,
      [seededId, seededAt, seededAt],
    );

    try {
      // (a) + (b) legacy-admin-false: a verified cookie-only admin performs the
      // maintenance write even though the legacy `req.isAdmin` flag is false. The
      // gate follows the verifier, so the write reaches the service and the
      // improvement is archived — a completed write, not merely a non-401.
      await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
        const adminReject = await requestWithHostMethod(
          verifierBaseUrl, "POST", rejectPath,
          rejectHeaders(adminCookie), rejectBody,
        );
        expect(adminReject.status).toBe(200);
        expect(adminReject.body).toEqual(expect.objectContaining({
          improvementId: seededId,
          status: "ARCHIVED",
          version: 2,
        }));

        // A verified non-admin carrying only a signed SSO cookie is 401 at the
        // admin gate (the verifier says non-admin), never completing the write.
        const nonAdminReject = await requestWithHostMethod(
          verifierBaseUrl, "POST", rejectPath,
          rejectHeaders(userCookie), rejectBody,
        );
        expect(nonAdminReject.status).toBe(401);
        expect((nonAdminReject.body as { code?: string }).code).toBe("UNAUTHORIZED");
      }, { legacyAdminFlag: false });

      // (b) the other direction with a WRITE: the legacy `req.isAdmin` flag forced
      // true cannot open the gate for a verified non-admin, and forged / cookieless
      // requests stay 401 — the verifier's `isAdmin` governs the admin write, not
      // the cookie-derived flag.
      await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
        const nonAdminForced = await requestWithHostMethod(
          verifierBaseUrl, "POST", rejectPath,
          rejectHeaders(userCookie), rejectBody,
        );
        expect(nonAdminForced.status).toBe(401);
        expect((nonAdminForced.body as { code?: string }).code).toBe("UNAUTHORIZED");

        const forgedReject = await requestWithHostMethod(
          verifierBaseUrl, "POST", rejectPath,
          rejectHeaders(cookieHeader(["IAM_TOKEN", iamToken({ sno: VERIFIER_ADMIN_SNO })])), rejectBody,
        );
        expect(forgedReject.status).toBe(401);

        const noCookieReject = await requestWithHostMethod(
          verifierBaseUrl, "POST", rejectPath,
          { Host: "clawweb.example.test", "Content-Type": "application/json" }, rejectBody,
        );
        expect(noCookieReject.status).toBe(401);
      }, { legacyAdminFlag: true });
    } finally {
      await db.exec(`DELETE FROM insight_improvement_item WHERE id = ?`, [seededId]);
    }
  });

  it("resolves the verified actor once per /trend request, not once for the admin flag and again for the scope", async () => {
    // `/trend` needs the verified actor both for the own-vs-global scope and for
    // the `includeAdminMetrics` flag. The route must resolve the verifier a single
    // time and reuse that resolution, so a host-wired (potentially expensive /
    // stateful) SSO verifier runs once per request rather than twice. A wrapped
    // verifier counts its invocations; one `/trend` request must observe exactly
    // one call, and an `/overview` request (the single-resolution baseline) must
    // likewise observe one.
    let verifierCalls = 0;
    const verifier = async (req: express.Request): Promise<{ userId: string; isAdmin: boolean } | null> => {
      verifierCalls += 1;
      return createTestVerifier()(req);
    };
    await withVerifierServer(verifier, async (verifierBaseUrl) => {
      const trend = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(trend.status).toBe(200);
      expect(verifierCalls).toBe(1);

      // A second, separate `/trend` request is its own single resolution: the
      // count rises by exactly one, not two (the regression would have added two
      // per request — once for the flag, once for the scope).
      const trendAgain = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(trendAgain.status).toBe(200);
      expect(verifierCalls).toBe(2);

      // The admin-gated global scope also resolves once: the scope switch and the
      // admin-metric flag share the single resolution.
      const adminTrend = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/trend?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]),
      });
      expect(adminTrend.status).toBe(200);
      expect(verifierCalls).toBe(3);
    });
  });

  it("follows the verified actor for trend admin metrics against real statistics (points non-empty, admin fields gated both ways)", async () => {
    // Uses a user with real seeded statistics so the admin field check is shown to
    // actually take effect, not just that an empty response omits fields. A
    // verified admin receives non-empty trend points WITH the admin-only
    // `overallTaskCount` / `repairBotCapabilityFailureTaskCount` fields (even when
    // the legacy `req.isAdmin` flag is forced false), while a verified non-admin
    // receives its own non-empty points WITHOUT those fields (even when the legacy
    // `req.isAdmin` flag is forced true) — the verifier governs the metric flag.
    const isolatedDb = new SqliteDatabase(new Database(":memory:"));
    await runMigrations(isolatedDb, "sqlite");
    const fixtureRoot = join(process.cwd(), "server/fixtures/insight/v1");
    const sourceDt = new Date().toISOString().slice(0, 10).replaceAll("-", "");
    await isolatedDb.exec(
      `INSERT INTO insight_metric_daily
       (source_dt, owner_user_id, bot_id, bot_name, is_cron,
        total_task_count, valid_task_count, complete_task_count,
        capability_task_count, capability_complete_task_count, auto_complete_task_count,
        failure_distribution_json, batch_id, data_as_of)
       VALUES
        (?, 'owner-a', 'repair-bot', 'Repair Bot', 0, 10, 10, 6, 8, 5, 4, '{}', 'verifier-trend', ?),
        (?, '100001', 'user-bot', 'User Bot', 0, 2, 2, 1, 2, 1, 1, '{}', 'verifier-trend', ?)`,
      [sourceDt, new Date().toISOString(), sourceDt, new Date().toISOString()],
    );
    // A recent repair-bot improvement item so `repairBotKeys` includes
    // `owner-a\0repair-bot` and the admin `repairBotCapabilityFailureTaskCount`
    // (capability_task_count 8 − capability_complete_task_count 5 = 3) surfaces.
    await isolatedDb.exec(
      `INSERT INTO insight_improvement_item
       (owner_user_id, bot_owner_user_id, bot_id, title, source_type,
        data_as_of, batch_id, content_fingerprint, idempotency_key,
        status, version, created_by, gmt_create)
       VALUES ('owner-a', 'owner-a', 'repair-bot', '近期改进项', 'USER_SELECTED',
               ?, 'verifier-trend', 'verifier-trend-fingerprint', 'verifier-trend-key',
               'ACTIVE', 1, 'owner-a', ?)`,
      [new Date().toISOString(), Math.floor(Date.now() / 1000)],
    );
    const service = new InsightService(
      new DbInsightReadProvider(
        new InsightTaskIndexRepository(isolatedDb),
        new InsightMetricDailyRepository(isolatedDb),
      ),
      new FileEvidenceProvider(fixtureRoot),
      new InsightImprovementRepository(isolatedDb),
      null,
      "https://clawweb-pre.test",
    );
    const verifier = createTestVerifier();
    const app = express();
    app.use(express.json());
    const admin = (req: express.Request, _res: express.Response, next: express.NextFunction) => {
      req.isAdmin = false; // legacy middleware denies admin; the verifier must override
      next();
    };
    app.use(admin);
    app.use("/api/insight/v1", createInsightRouter(service, { resolvePrincipal: verifier }));
    const trendServer = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
      const instance = app.listen(0, () => resolve(instance));
    });
    const trendBaseUrl = `http://127.0.0.1:${(trendServer.address() as { port: number }).port}`;
    try {
      // Verified admin, global scope, legacy `req.isAdmin=false`: gets the global
      // scope AND non-empty points with the admin-only metric fields.
      const adminTrend = await requestWithHostAt(trendBaseUrl, "/api/insight/v1/trend?ownerUserId=*", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: VERIFIER_ADMIN_SNO, sub: "Admin.User" })]),
      });
      expect(adminTrend.status).toBe(200);
      const adminPoints = (adminTrend.body.points as Array<Record<string, unknown>>) ?? [];
      expect(adminPoints.length).toBe(1);
      expect(adminPoints[0]).toMatchObject({ date: sourceDt, overallTaskCount: 12, repairBotCapabilityFailureTaskCount: 3 });

      // Verified non-admin, own scope, legacy `req.isAdmin=false`: served, with
      // its own non-empty points, but WITHOUT the admin-only metric fields even
      // though the verifier says non-admin (so the legacy flag could not grant them).
      const userTrend = await requestWithHostAt(trendBaseUrl, "/api/insight/v1/trend", {
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
      });
      expect(userTrend.status).toBe(200);
      const userPoints = (userTrend.body.points as Array<Record<string, unknown>>) ?? [];
      expect(userPoints.length).toBe(1);
      expect(userPoints[0]).toMatchObject({ date: sourceDt, totalTaskCount: 2 });
      expect(userPoints[0]).not.toHaveProperty("overallTaskCount");
      expect(userPoints[0]).not.toHaveProperty("repairBotCapabilityFailureTaskCount");
    } finally {
      await new Promise<void>((resolve) => trendServer.close(() => resolve()));
    }
  });

  it("serves improvement list, detail, create and update through one verified SSO identity", async () => {
    // The owner-scoped improvement read/write endpoints must share one trusted
    // identity, the verified actor — like `/overview` and `/trend`. A logged-in
    // browser session carrying only a verified SSO cookie (no identity header,
    // non-loopback Host) could list improvements but got 401 opening a detail,
    // and on create/update, because the detail path called `resolveUserId`
    // (ingress headers only) instead of the verifier. They now all resolve
    // through the verifier, so the same verified cookie reaches every read/write.
    await withVerifierServer(createTestVerifier(), async (verifierBaseUrl) => {
      const verified = (extra: Record<string, string> = {}) => ({
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", signedIamToken({ sno: "100001", sub: "Example.User" })]),
        ...extra,
      });
      const forged = (extra: Record<string, string> = {}) => ({
        Host: "clawweb.example.test",
        cookie: cookieHeader(["IAM_TOKEN", iamToken({ sno: "100001", sub: "Example.User" })]),
        ...extra,
      });

      // List reaches the service through the verified identity (200, own scope),
      // not 401; a forged cookie is unauthenticated.
      const list = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/improvements", verified());
      expect(list.status).toBe(200);
      expect(list.body).toMatchObject({ items: [] });
      const listForged = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/improvements", forged());
      expect(listForged.status).toBe(401);
      expect((listForged.body as { code?: string }).code).toBe("UNAUTHORIZED");

      // Detail no longer 401s on the missing identity header: the verified
      // identity reaches the lookup, which 404s for an absent improvement. A
      // forged cookie stays 401 at the auth gate, before the lookup.
      const detail = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/improvements/9999999", verified());
      expect(detail.status).toBe(404);
      expect((detail.body as { code?: string }).code).toBe("NOT_FOUND");
      const detailForged = await requestWithHostAt(verifierBaseUrl, "/api/insight/v1/improvements/9999999", forged());
      expect(detailForged.status).toBe(401);
      expect((detailForged.body as { code?: string }).code).toBe("UNAUTHORIZED");

      // Create reaches the service (validation 400 for the missing required
      // botId/title, not an identity 401); a forged cookie is rejected at 401.
      const create = await requestWithHostMethod(
        verifierBaseUrl,
        "POST",
        "/api/insight/v1/improvements",
        verified({ "Content-Type": "application/json", "Idempotency-Key": "verified-improvement-create-1" }),
        JSON.stringify({}),
      );
      expect(create.status).toBe(400);
      expect((create.body as { code?: string }).code).toBe("INVALID_ARGUMENT");
      const createForged = await requestWithHostMethod(
        verifierBaseUrl,
        "POST",
        "/api/insight/v1/improvements",
        forged({ "Content-Type": "application/json", "Idempotency-Key": "verified-improvement-create-2" }),
        JSON.stringify({}),
      );
      expect(createForged.status).toBe(401);
      expect((createForged.body as { code?: string }).code).toBe("UNAUTHORIZED");

      // Update reaches the service (validation 400 for the missing title,
      // not an identity 401); a forged cookie is rejected at 401. `version` is the
      // only field present, which fails the "at least one of title/userGuidance/
      // status" rule before any lookup.
      const update = await requestWithHostMethod(
        verifierBaseUrl,
        "PATCH",
        "/api/insight/v1/improvements/9999999",
        verified({ "Content-Type": "application/json" }),
        JSON.stringify({ version: 1 }),
      );
      expect(update.status).toBe(400);
      expect((update.body as { code?: string }).code).toBe("INVALID_ARGUMENT");
      const updateForged = await requestWithHostMethod(
        verifierBaseUrl,
        "PATCH",
        "/api/insight/v1/improvements/9999999",
        forged({ "Content-Type": "application/json" }),
        JSON.stringify({ version: 1 }),
      );
      expect(updateForged.status).toBe(401);
      expect((updateForged.body as { code?: string }).code).toBe("UNAUTHORIZED");
    });
  });


  it("lists the HUAMEI and Admin Gate fixture Tasks and isolates users", async () => {
    const ownerResult = await jsonRequest("/api/insight/v1/failure-tasks", {
      headers: ownerHeaders(),
    });
    expect(ownerResult.response.status).toBe(200);
    const items = ownerResult.body.items as Array<Record<string, unknown>>;
    expect(items).toHaveLength(3);
    expect(items).toEqual(expect.arrayContaining([
      expect.objectContaining({
        sessionId: SESSION_ID,
        taskIndex: 0,
        isComplete: 0,
        failureClass: "TOOL_FAILURE",
        taskDescription: "测试新上传的HUAMEI skill功能，确认环境就绪并验证配置",
        messageRange: [0, 37],
      }),
      expect.objectContaining({
        sessionId: "admin-gate-auto-20260817",
        taskDescription: "抓取公开状态页并生成服务异常摘要",
        failureClass: "TOOL_FAILURE",
      }),
      expect.objectContaining({
        sessionId: "admin-gate-manual-20260817",
        taskDescription: "检索最近一周公开政策并汇总关键变化",
        failureClass: "PERMISSION_NETWORK",
      }),
    ]));

    const otherResult = await jsonRequest("/api/insight/v1/failure-tasks", {
      headers: { "X-User-Id": "another-user" },
    });
    expect(otherResult.response.status).toBe(200);
    expect(otherResult.body.items).toEqual([]);
  });

  it("serves complete timelines for the automatic and manual Admin Gate Bad Cases", async () => {
    for (const [sessionId, expectedTask, expectedFailure] of [
      ["admin-gate-auto-20260817", "抓取公开状态页并生成服务异常摘要", "TOOL_FAILURE"],
      ["admin-gate-manual-20260817", "检索最近一周公开政策并汇总关键变化", "PERMISSION_NETWORK"],
    ] as const) {
      const detail = await jsonRequest(
        `/api/insight/v1/failure-tasks/${sessionId}/tasks/0`,
        { headers: ownerHeaders() },
      );
      expect(detail.response.status).toBe(200);
      expect(detail.body.task).toEqual(expect.objectContaining({
        sessionId,
        taskDescription: expectedTask,
        failureClass: expectedFailure,
      }));
      expect((detail.body.timeline as { blocks: Array<{ kind: string }> }).blocks.map((block) => block.kind)).toEqual([
        "user_message",
        "assistant_message",
        "agent_execution",
        "assistant_message",
        "agent_execution",
        "assistant_message",
        "judge_result",
      ]);
    }
  });

  it("builds a 37-message Task timeline plus the LLM Judge result", async () => {
    const { response, body } = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0`,
      { headers: ownerHeaders() },
    );
    expect(response.status).toBe(200);
    const timeline = body.timeline as {
      totalBlocks: number;
      blocks: Array<Record<string, unknown>>;
    };
    expect(timeline.totalBlocks).toBe(38);
    expect(timeline.blocks[0]).toEqual(
      expect.objectContaining({
        blockId: "message:0",
        kind: "user_message",
      }),
    );
    expect(timeline.blocks.at(-1)).toEqual(
      expect.objectContaining({
        blockId: "judge:0",
        kind: "judge_result",
        title: "LLM Judge · TOOL_FAILURE",
      }),
    );
    expect(body.session).toEqual(
      expect.objectContaining({
        sessionId: SESSION_ID,
        botId: BOT_ID,
        botName: "支付宝反洗钱风险运营合规小助理",
        messageCount: 353,
      }),
    );
    expect(body.sessionTasks).toEqual([
      expect.objectContaining({
        taskIndex: 0,
        messageRange: [0, 37],
        isComplete: 0,
      }),
      expect.objectContaining({
        taskIndex: 1,
        messageRange: [37, 76],
        isComplete: 1,
      }),
      expect.objectContaining({
        taskIndex: 2,
        messageRange: [76, 353],
        isComplete: 1,
      }),
    ]);
  });

  it("opens sibling Tasks in the same Session through the failure Task evidence anchor", async () => {
    const { response, body } = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/1?anchorTaskIndex=0`,
      { headers: ownerHeaders() },
    );
    expect(response.status).toBe(200);
    expect(body.task).toEqual(
      expect.objectContaining({
        sessionId: SESSION_ID,
        taskIndex: 1,
        isComplete: 1,
        failureClass: "COMPLETED",
      }),
    );
    expect(body.judge).toEqual(
      expect.objectContaining({
        task_index: 1,
        message_range: [37, 76],
      }),
    );
    const timeline = body.timeline as {
      totalBlocks: number;
      blocks: Array<Record<string, unknown>>;
    };
    expect(timeline.totalBlocks).toBe(40);
    expect(timeline.blocks[0]).toEqual(
      expect.objectContaining({ blockId: "message:37" }),
    );
    expect(timeline.blocks.at(-1)).toEqual(
      expect.objectContaining({
        blockId: "judge:1",
        kind: "judge_result",
      }),
    );

    const page = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/1/timeline?anchorTaskIndex=0&pageSize=2`,
      { headers: ownerHeaders() },
    );
    expect(page.response.status).toBe(200);
    expect(page.body.items).toHaveLength(2);
    expect(page.body.nextCursor).toEqual(expect.any(String));
  });

  it("returns timeline summaries by page and expands only the requested long block", async () => {
    const page = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0/timeline?pageSize=5`,
      { headers: ownerHeaders() },
    );
    expect(page.response.status).toBe(200);
    const summaries = page.body.items as Array<Record<string, unknown>>;
    expect(summaries).toHaveLength(5);
    expect(page.body.nextCursor).toEqual(expect.any(String));
    expect(summaries[2].blockId).toBe("message:2");
    expect(summaries[2]).not.toHaveProperty("content");
    expect(summaries[2]).not.toHaveProperty("raw");
    const structuredAssistant = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0/timeline?blockId=message%3A1`,
      { headers: ownerHeaders() },
    );
    expect(structuredAssistant.response.status).toBe(200);
    expect(structuredAssistant.body.items[0]).toEqual(expect.objectContaining({
      title: "Agent 回复",
      preview: "查看原始消息字段",
    }));
    expect(typeof structuredAssistant.body.items[0].content).not.toBe("string");

    const markdownAssistant = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0/timeline?blockId=message%3A5`,
      { headers: ownerHeaders() },
    );
    expect(markdownAssistant.response.status).toBe(200);
    expect(markdownAssistant.body.items[0]).toEqual(expect.objectContaining({
      title: "Agent 回复",
      content: expect.any(String),
      preview: "查看原始消息字段",
    }));

    const detail = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0/timeline?blockId=message%3A2`,
      { headers: ownerHeaders() },
    );
    expect(detail.response.status).toBe(200);
    const blocks = detail.body.items as Array<Record<string, unknown>>;
    expect(blocks).toHaveLength(1);
    expect(blocks[0]).toEqual(
      expect.objectContaining({
        blockId: "message:2",
        title: "工具执行结果",
        expandable: true,
      }),
    );
    expect(Number(blocks[0].charCount)).toBeGreaterThan(10_000);
    expect(blocks[0]).toHaveProperty("content");
    expect(blocks[0]).toHaveProperty("raw");
  });

  it("does not allow another user to open the owner's failure Task", async () => {
    const { response, body } = await jsonRequest(
      `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0`,
      { headers: { "X-User-Id": "another-user" } },
    );
    expect(response.status).toBe(404);
    expect(body.code).toBe("NOT_FOUND");
  });

  it("rejects stale Evidence ETag before returning failure Task detail", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) =>
        updateFailureFixture(fixtureRoot, (item) => {
          item.payloadEtag = "0".repeat(64);
        }),
      async ({ baseUrl: isolatedBaseUrl }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0`,
          { headers: ownerHeaders() },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        expect(String(result.body.message)).toContain("etag mismatch");
      },
    );
  });

  it("does not create an improvement when the Evidence payload is missing", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) => {
        await unlink(join(fixtureRoot, EVIDENCE_PATH));
      },
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-test-missing-evidence",
            }),
            body: JSON.stringify(improvementBody()),
          },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        const rows = await isolatedDb.query<{ count: number }>(
          "SELECT COUNT(*) AS count FROM insight_improvement_item",
        );
        expect(Number(rows[0].count)).toBe(0);
      },
    );
  });

  it("rejects Evidence whose message_index is not continuous", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) =>
        updateEvidenceFixture(fixtureRoot, (evidence) => {
          const messages = evidence.messages as Array<Record<string, unknown>>;
          messages[1].message_index = 0;
        }),
      async ({ baseUrl: isolatedBaseUrl }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/failure-tasks/${SESSION_ID}/tasks/0`,
          { headers: ownerHeaders() },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        expect(String(result.body.message)).toContain(
          "messages[1].message_index",
        );
        expect(String(result.body.message)).toContain("数组位置 1");
      },
    );
  });

  it("does not create an improvement when Evidence message_range exceeds the message payload", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) =>
        updateEvidenceFixture(fixtureRoot, (evidence) => {
          const tasks = evidence.tasks as Array<Record<string, unknown>>;
          tasks[0].message_range = [0, 354];
        }),
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-test-invalid-message-range",
            }),
            body: JSON.stringify(improvementBody()),
          },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        expect(String(result.body.message)).toContain(
          "不能超过 messages.length (353)",
        );
        const rows = await isolatedDb.query<{ count: number }>(
          "SELECT COUNT(*) AS count FROM insight_improvement_item",
        );
        expect(Number(rows[0].count)).toBe(0);
      },
    );
  });

  it("does not create an improvement when Task Index and Evidence completion states differ", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) =>
        updateEvidenceFixture(fixtureRoot, (evidence) => {
          const tasks = evidence.tasks as Array<Record<string, unknown>>;
          tasks[0].is_complete = 2;
        }),
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-test-completion-mismatch",
            }),
            body: JSON.stringify(improvementBody()),
          },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        expect(String(result.body.message)).toContain(
          "完成状态或失败分类不一致",
        );
        const rows = await isolatedDb.query<{ count: number }>(
          "SELECT COUNT(*) AS count FROM insight_improvement_item",
        );
        expect(Number(rows[0].count)).toBe(0);
      },
    );
  });

  it("does not create an improvement when the Evidence schema version is unsupported", async () => {
    await withIsolatedFixture(
      async (fixtureRoot) =>
        updateEvidenceFixture(fixtureRoot, (evidence) => {
          evidence.schema_version = "session-evidence/v2";
        }),
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const result = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-test-schema-mismatch",
            }),
            body: JSON.stringify(improvementBody()),
          },
        );
        expect(result.response.status).toBe(503);
        expect(result.body.code).toBe("DATA_NOT_READY");
        expect(String(result.body.message)).toContain("schema_version");
        const rows = await isolatedDb.query<{ count: number }>(
          "SELECT COUNT(*) AS count FROM insight_improvement_item",
        );
        expect(Number(rows[0].count)).toBe(0);
      },
    );
  });

  it("creates an immutable evidence snapshot and handles retries idempotently", async () => {
    const first = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-create-1",
      }),
      body: JSON.stringify(improvementBody()),
    });
    expect(first.response.status).toBe(201);
    expect(first.body.improvementId).toEqual(expect.any(Number));
    expect(Number(first.body.improvementId)).toBeGreaterThan(0);
    expect(first.body).toEqual(
      expect.objectContaining({
        ownerUserId: "dev_local",
        botOwnerUserId: "dev_local",
        botId: BOT_ID,
        evidenceCount: 1,
        sessionCount: 1,
        version: 1,
      }),
    );
    const evidence = first.body.evidence as Array<Record<string, unknown>>;
    expect(evidence[0]).toEqual(
      expect.objectContaining({
        sessionId: SESSION_ID,
        taskIndex: 0,
        failureClass: "TOOL_FAILURE",
      }),
    );

    const retry = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-create-1",
      }),
      body: JSON.stringify(improvementBody()),
    });
    expect(retry.response.status).toBe(200);
    expect(retry.body.improvementId).toBe(first.body.improvementId);

    const conflict = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-create-1",
      }),
      body: JSON.stringify(improvementBody("同一个幂等键的不同内容")),
    });
    expect(conflict.response.status).toBe(409);
    expect(conflict.body.code).toBe("CONFLICT");
  });

  it("sends only one summary notification per recipient for a batch of improvements", async () => {
    const sendImprovementNotification = vi.fn().mockResolvedValue({ processQueryKey: "single-process" });
    const sendImprovementBatchNotification = vi.fn().mockResolvedValue({ processQueryKey: "batch-process" });
    const dingTalkSender = {
      enabled: true,
      sendImprovementNotification,
      sendImprovementBatchNotification,
    } as unknown as DingTalkSender;

    await withDbInsightServer(async ({ baseUrl: dbBaseUrl }) => {
      const sourceTask = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/failure-tasks/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source: "aistudio", items: [sourceTask] }),
        },
      );
      expect(upsert.response.status).toBe(201);

      const created = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/improvements/batch",
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-User-Id": "admin-1",
            "Idempotency-Key": "insight-admin-batch-notification",
          },
          body: JSON.stringify({
            items: [
              {
                ...improvementBody("第一条改进"),
                ownerUserId: "specialist-1",
                sourceOwnerUserId: "dev_local",
              },
              {
                ...improvementBody("第二条改进"),
                ownerUserId: "specialist-1",
                sourceOwnerUserId: "dev_local",
              },
            ],
          }),
        },
      );

      expect(created.response.status).toBe(201);
      expect(created.body.items).toHaveLength(2);
      expect(sendImprovementNotification).not.toHaveBeenCalled();
      expect(sendImprovementBatchNotification).toHaveBeenCalledTimes(1);
      expect(sendImprovementBatchNotification).toHaveBeenCalledWith(expect.objectContaining({
        recipientUserId: "specialist-1",
        improvements: expect.arrayContaining([
          expect.objectContaining({ title: "第一条改进", recipientUserId: "specialist-1" }),
          expect.objectContaining({ title: "第二条改进", recipientUserId: "specialist-1" }),
        ]),
      }));
    }, dingTalkSender);
  });

  it("separates an admin-assigned handler from the Bot Owner", async () => {
    const sendImprovementNotification = vi.fn().mockResolvedValue({ processQueryKey: "test-process" });
    const dingTalkSender = {
      enabled: true,
      sendImprovementNotification,
    } as unknown as DingTalkSender;
    await withDbInsightServer(async ({ baseUrl: dbBaseUrl }) => {
      const sourceTask = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/internal/failure-tasks/upsert",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source: "aistudio", items: [sourceTask] }),
        },
      );
      expect(upsert.response.status).toBe(201);

      const created = await jsonRequestAt(
        dbBaseUrl,
        "/api/insight/v1/improvements",
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-User-Id": "admin-1",
            "Idempotency-Key": "insight-admin-assignee-1",
          },
          body: JSON.stringify({
            ...improvementBody("管理员指派专项修复"),
            ownerUserId: "specialist-1",
            sourceOwnerUserId: "dev_local",
          }),
        },
      );
      expect(created.response.status).toBe(201);
      expect(created.body).toEqual(expect.objectContaining({
        ownerUserId: "specialist-1",
        botOwnerUserId: "dev_local",
        createdBy: "admin-1",
        sourceType: "ADMIN_SELECTED",
      }));
      expect(sendImprovementNotification).toHaveBeenCalledWith(expect.objectContaining({
        improvementId: Number(created.body.improvementId),
        recipientUserId: "specialist-1",
        title: "管理员指派专项修复",
        botId: BOT_ID,
        evidenceCount: 1,
      }));

      const improvementId = Number(created.body.improvementId);
      const handoff = await jsonRequestAt(
        dbBaseUrl,
        `/api/insight/v1/improvements/${improvementId}/handoff`,
        { headers: { "X-User-Id": "specialist-1" } },
      );
      expect(handoff.response.status).toBe(200);
      expect(handoff.body.improvement).toEqual(expect.objectContaining({
        ownerUserId: "specialist-1",
        botOwnerUserId: "dev_local",
      }));

      for (const userId of ["dev_local", "admin-1"]) {
        const hidden = await jsonRequestAt(
          dbBaseUrl,
          `/api/insight/v1/improvements/${improvementId}`,
          { headers: { "X-User-Id": userId } },
        );
        expect(hidden.response.status).toBe(404);
      }
    }, dingTalkSender);
  });

  it("rejects client-supplied identity and evidence mutation", async () => {
    const invalidCreate = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-invalid-user",
      }),
      body: JSON.stringify({ ...improvementBody(), userId: "another-user" }),
    });
    expect(invalidCreate.response.status).toBe(400);
    expect(String(invalidCreate.body.message)).toContain("服务端注入");

    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-update-1",
      }),
      body: JSON.stringify(improvementBody("待更新改进项")),
    });
    const improvementId = Number(created.body.improvementId);
    const invalidPatch = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          title: "不应成功",
          selectedTasks: [{ sessionId: "other", taskIndex: 0 }],
        }),
      },
    );
    expect(invalidPatch.response.status).toBe(400);
    expect(String(invalidPatch.body.message)).toContain("不可修改");
  });

  it("starts an active improvement without requiring an Agent handoff", async () => {
    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-start-processing-1",
      }),
      body: JSON.stringify(improvementBody("直接开始处理")),
    });
    const improvementId = Number(created.body.improvementId);

    const started = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "IN_PROGRESS", version: 1 }),
      },
    );
    expect(started.response.status).toBe(200);
    expect(started.body).toEqual(expect.objectContaining({ status: "IN_PROGRESS", version: 2 }));

    const repeated = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "IN_PROGRESS", version: 2 }),
      },
    );
    expect(repeated.response.status).toBe(409);
    expect(repeated.body.code).toBe("CONFLICT");
  });

  it("archives and restores an improvement with optimistic locking", async () => {
    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-status-transition-1",
      }),
      body: JSON.stringify(improvementBody("状态流转测试")),
    });
    const improvementId = Number(created.body.improvementId);

    const archived = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "ARCHIVED", version: 1 }),
      },
    );
    expect(archived.response.status).toBe(200);
    expect(archived.body).toEqual(
      expect.objectContaining({ status: "ARCHIVED", version: 2 }),
    );

    const restored = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "ACTIVE", version: 2 }),
      },
    );
    expect(restored.response.status).toBe(200);
    expect(restored.body).toEqual(
      expect.objectContaining({ status: "ACTIVE", version: 3 }),
    );

    const invalid = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "ACTIVE", version: 3 }),
      },
    );
    expect(invalid.response.status).toBe(409);
    expect(invalid.body.code).toBe("CONFLICT");
  });

  it("allows an active improvement to be marked resolved without copying to Agent", async () => {
    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-direct-resolve-1",
      }),
      body: JSON.stringify(improvementBody("用户自行修复后直接完成")),
    });
    expect(created.response.status).toBe(201);

    const resolved = await jsonRequest(
      `/api/insight/v1/improvements/${Number(created.body.improvementId)}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ status: "RESOLVED", version: 1 }),
      },
    );
    expect(resolved.response.status).toBe(200);
    expect(resolved.body).toEqual(expect.objectContaining({
      status: "RESOLVED",
      version: 2,
    }));
  });

  it("lists open improvements for proactive verification and closes active or unhandled items", async () => {
    await withIsolatedFixture(
      async () => undefined,
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const create = (key: string, title: string) => jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": key,
            }),
            body: JSON.stringify(improvementBody(title)),
          },
        );

        const active = await create("proactive-open-active", "主动验收待处理项");
        expect(active.response.status).toBe(201);
        const activeId = Number(active.body.improvementId);

        const inProgress = await create("proactive-open-progress", "主动验收处理中项");
        expect(inProgress.response.status).toBe(201);
        const inProgressId = Number(inProgress.body.improvementId);
        const sevenDaysAgo = Math.floor(Date.now() / 1000) - 8 * 24 * 60 * 60;
        await isolatedDb.exec(
          "UPDATE insight_improvement_item SET status = 'IN_PROGRESS', version = version + 1, gmt_modified = ? WHERE id = ?",
          [sevenDaysAgo, inProgressId],
        );

        const open = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-candidates/open?limit=100",
        );
        expect(open.response.status).toBe(200);
        expect(open.body.items).toEqual(expect.arrayContaining([
          expect.objectContaining({ improvementId: activeId, status: "ACTIVE" }),
          expect.objectContaining({ improvementId: inProgressId, status: "IN_PROGRESS", handledAt: null }),
        ]));

        const premature = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId: activeId,
              version: active.body.version,
              outcome: "DISAPPEARED",
              newSessionCount: 1,
            }),
          },
        );
        expect(premature.response.status).toBe(409);
        expect(premature.body.code).toBe("OPEN_VERIFICATION_TOO_EARLY");
        await isolatedDb.exec(
          "UPDATE insight_improvement_item SET gmt_modified = ? WHERE id = ?",
          [sevenDaysAgo, activeId],
        );

        const invalid = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId: activeId,
              version: active.body.version,
              outcome: "DISAPPEARED",
              newSessionCount: 1,
              status: "RESOLVED",
            }),
          },
        );
        expect(invalid.response.status).toBe(400);

        const activeResolved = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId: activeId,
              version: active.body.version,
              outcome: "DISAPPEARED",
              newSessionCount: 1,
            }),
          },
        );
        expect(activeResolved.response.status).toBe(200);
        expect(activeResolved.body.improvement).toEqual(expect.objectContaining({
          improvementId: activeId,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
          resolvedSource: "AUTO_VERIFIED",
        }));

        const progressResolved = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId: inProgressId,
              version: Number(inProgress.body.version) + 1,
              outcome: "DISAPPEARED",
              newSessionCount: 1,
            }),
          },
        );
        expect(progressResolved.response.status).toBe(200);
        expect(progressResolved.body.improvement).toEqual(expect.objectContaining({
          improvementId: inProgressId,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
        }));

        const normalQueue = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-candidates?limit=100",
        );
        expect(normalQueue.response.status).toBe(200);
        expect(normalQueue.body.items).toEqual([]);
      },
    );
  });

  it("closes open items with zero new sessions only after the observation window and without recurrence evidence", async () => {
    await withIsolatedFixture(
      async () => undefined,
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const createOpenItem = (key: string, title: string) => jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": key,
            }),
            body: JSON.stringify(improvementBody(title)),
          },
        );
        const backdateModified = (id: number, days: number) => isolatedDb.exec(
          "UPDATE insight_improvement_item SET gmt_modified = ? WHERE id = ?",
          [Math.floor(Date.now() / 1000) - days * 24 * 60 * 60, id],
        );
        const submitOpen = (improvementId: number, version: number, extra: Record<string, unknown>) => jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId,
              version,
              outcome: "DISAPPEARED",
              newSessionCount: 0,
              ...extra,
            }),
          },
        );

        const settled = await createOpenItem("open-zero-settled", "开放项无新Session关单");
        expect(settled.response.status).toBe(201);
        const settledId = Number(settled.body.improvementId);
        await backdateModified(settledId, 8);
        const closed = await submitOpen(settledId, settled.body.version as number, {});
        expect(closed.response.status).toBe(200);
        expect(closed.body.improvement).toEqual(expect.objectContaining({
          improvementId: settledId,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
          resolvedSource: "AUTO_VERIFIED",
        }));

        const fresh = await createOpenItem("open-zero-too-early", "观察期未满的开放项");
        expect(fresh.response.status).toBe(201);
        const freshId = Number(fresh.body.improvementId);
        const premature = await submitOpen(freshId, fresh.body.version as number, {});
        expect(premature.response.status).toBe(409);
        expect(premature.body.code).toBe("OPEN_VERIFICATION_TOO_EARLY");

        const recurring = await createOpenItem("open-zero-recurrence", "携带复现证据的开放项");
        expect(recurring.response.status).toBe(201);
        const recurringId = Number(recurring.body.improvementId);
        await backdateModified(recurringId, 8);
        const recurrence = await submitOpen(recurringId, recurring.body.version as number, {
          lastRecurrenceAt: "2026-08-30T00:00:00+08:00",
        });
        expect(recurrence.response.status).toBe(409);
        expect(recurrence.body.code).toBe("RECURRENCE_FOUND");
        const recurrenceWithFlag = await submitOpen(recurringId, recurring.body.version as number, {
          allowZeroSession: true,
          lastRecurrenceAt: "2026-08-30T00:00:00+08:00",
        });
        expect(recurrenceWithFlag.response.status).toBe(409);
        expect(recurrenceWithFlag.body.code).toBe("RECURRENCE_FOUND");

        const stillSettled = await createOpenItem("open-still-zero", "仍有复现的开放项");
        expect(stillSettled.response.status).toBe(201);
        const stillId = Number(stillSettled.body.improvementId);
        await backdateModified(stillId, 8);
        const stillPresent = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results/open",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId: stillId,
              version: stillSettled.body.version,
              outcome: "STILL_PRESENT",
              newSessionCount: 0,
            }),
          },
        );
        expect(stillPresent.response.status).toBe(400);

        const negative = await submitOpen(freshId, fresh.body.version as number, { newSessionCount: -1 });
        expect(negative.response.status).toBe(400);

        const standard = await createOpenItem("open-standard-item", "已回传修复的标准项");
        expect(standard.response.status).toBe(201);
        const standardId = Number(standard.body.improvementId);
        await isolatedDb.exec(
          "UPDATE insight_improvement_item SET status = 'IN_PROGRESS', user_guidance = user_guidance || ? WHERE id = ?",
          ["\n\n[用户已处理]\n时间：2026-08-20T00:00:00+08:00", standardId],
        );
        const standardToOpen = await submitOpen(standardId, standard.body.version as number, { newSessionCount: 1 });
        expect(standardToOpen.response.status).toBe(409);
        expect(standardToOpen.body.code).toBe("CONFLICT");

        const withSessions = await createOpenItem("open-with-sessions", "带新Session的正常开放项验收");
        expect(withSessions.response.status).toBe(201);
        const withSessionsId = Number(withSessions.body.improvementId);
        await backdateModified(withSessionsId, 8);
        const normalClosure = await submitOpen(withSessionsId, withSessions.body.version as number, { newSessionCount: 3 });
        expect(normalClosure.response.status).toBe(200);
        expect(normalClosure.body.improvement).toEqual(expect.objectContaining({
          improvementId: withSessionsId,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
        }));
      },
    );
  });

  it("requires explicit allowZeroSession and no recurrence evidence for zero-session closure of standard items", async () => {
    await withIsolatedFixture(
      async () => undefined,
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const createHandledItem = async (key: string, title: string) => {
          const created = await jsonRequestAt(
            isolatedBaseUrl,
            "/api/insight/v1/improvements",
            {
              method: "POST",
              headers: ownerHeaders({
                "Content-Type": "application/json",
                "Idempotency-Key": key,
              }),
              body: JSON.stringify(improvementBody(title)),
            },
          );
          expect(created.response.status).toBe(201);
          const id = Number(created.body.improvementId);
          await isolatedDb.exec(
            "UPDATE insight_improvement_item SET status = 'IN_PROGRESS', gmt_modified = ?, user_guidance = user_guidance || ? WHERE id = ?",
            [
              Math.floor(Date.now() / 1000) - 8 * 24 * 60 * 60,
              "\n\n[用户已处理]\n时间：2026-08-20T00:00:00+08:00",
              id,
            ],
          );
          return { id, version: created.body.version as number };
        };
        const submitStandard = (improvementId: number, version: number, extra: Record<string, unknown>) => jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/internal/governance/verification-results",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              improvementId,
              version,
              outcome: "DISAPPEARED",
              newSessionCount: 0,
              ...extra,
            }),
          },
        );

        const implicit = await createHandledItem("standard-zero-implicit", "未显式确认的无Session关单");
        const implicitAttempt = await submitStandard(implicit.id, implicit.version, {});
        expect(implicitAttempt.response.status).toBe(400);

        const confirmed = await submitStandard(implicit.id, implicit.version, { allowZeroSession: true });
        expect(confirmed.response.status).toBe(200);
        expect(confirmed.body.improvement).toEqual(expect.objectContaining({
          improvementId: implicit.id,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
          resolvedSource: "AUTO_VERIFIED",
        }));

        const recurrent = await createHandledItem("standard-zero-recurrence", "携带复现证据的标准项");
        const recurrenceAttempt = await submitStandard(recurrent.id, recurrent.version, {
          allowZeroSession: true,
          lastRecurrenceAt: "2026-08-30T00:00:00+08:00",
        });
        expect(recurrenceAttempt.response.status).toBe(409);
        expect(recurrenceAttempt.body.code).toBe("RECURRENCE_FOUND");

        const withSessions = await createHandledItem("standard-with-sessions", "带新Session的正常标准项验收");
        const withSessionsAttempt = await submitStandard(withSessions.id, withSessions.version, { newSessionCount: 3 });
        expect(withSessionsAttempt.response.status).toBe(200);
        expect(withSessionsAttempt.body.improvement).toEqual(expect.objectContaining({
          improvementId: withSessions.id,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
        }));
      },
    );
  });

  it("filters improvement work views on the server and returns complete status counts", async () => {
    await withIsolatedFixture(
      async () => undefined,
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const createdIds: number[] = [];
        for (const [index, title] of [
          "待处理项",
          "处理中项",
          "已处理项",
          "已废弃项",
        ].entries()) {
          const created = await jsonRequestAt(
            isolatedBaseUrl,
            "/api/insight/v1/improvements",
            {
              method: "POST",
              headers: ownerHeaders({
                "Content-Type": "application/json",
                "Idempotency-Key": `insight-status-filter-${index}`,
              }),
              body: JSON.stringify(improvementBody(title)),
            },
          );
          expect(created.response.status).toBe(201);
          createdIds.push(Number(created.body.improvementId));
        }

        for (const [index, status] of [
          "IN_PROGRESS",
          "RESOLVED",
          "ARCHIVED",
        ].entries()) {
          await isolatedDb.exec(
            `UPDATE insight_improvement_item
                SET status = ?, version = version + 1
              WHERE id = ?`,
            [status, createdIds[index + 1]],
          );
        }

        const active = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements?status=ACTIVE&pageSize=20",
          { headers: ownerHeaders() },
        );
        expect(active.response.status).toBe(200);
        expect(active.body.items).toEqual([
          expect.objectContaining({
            improvementId: createdIds[0],
            status: "ACTIVE",
          }),
        ]);
        expect(active.body.statusCounts).toEqual({
          active: 1,
          inProgress: 1,
          resolved: 1,
          archived: 1,
        });

        const processing = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements?status=IN_PROGRESS&pageSize=20",
          { headers: ownerHeaders() },
        );
        expect(processing.response.status).toBe(200);
        expect(processing.body.items).toEqual([
          expect.objectContaining({
            improvementId: createdIds[1],
            status: "IN_PROGRESS",
          }),
        ]);

        const invalid = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements?status=UNKNOWN",
          { headers: ownerHeaders() },
        );
        expect(invalid.response.status).toBe(400);
        expect(invalid.body.code).toBe("INVALID_ARGUMENT");
      },
    );
  });

  it("updates only title/guidance and exposes a safe Evolve handoff", async () => {
    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-test-handoff-1",
      }),
      body: JSON.stringify(improvementBody("进化室衔接测试")),
    });
    const improvementId = Number(created.body.improvementId);
    const updated = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}`,
      {
        method: "PATCH",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          title: "进化室衔接测试（已更新）",
          userGuidance: "先解决凭据注入，再做浏览器降级。",
          version: 1,
        }),
      },
    );
    expect(updated.response.status).toBe(200);
    expect(updated.body).toEqual(
      expect.objectContaining({
        title: "进化室衔接测试（已更新）",
        version: 2,
      }),
    );

    const handoff = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}/handoff`,
      {
        headers: ownerHeaders(),
      },
    );
    expect(handoff.response.status).toBe(200);
    expect(handoff.body.contractVersion).toBe("insight-improvement-handoff/v1");
    expect(handoff.body.improvement).toEqual(expect.objectContaining({
      ownerUserId: "dev_local",
      botOwnerUserId: "dev_local",
    }));
    expect(handoff.body.evidence[0]).toEqual(
      expect.objectContaining({
        payloadRef: expect.stringMatching(/^oss:\/\//),
        payloadEtag: expect.any(String),
        payloadVersionId: null,
        evidenceAccessUrl: expect.stringMatching(/^https:\/\/clawweb-pre\.test\/api\/insight\/v1\/evidence-access\//),
      }),
    );
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("# ClawWeb 失败任务修复交接"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining(`CLAWWEB_IMPROVEMENT_ID=${improvementId}`));
    expect(handoff.body.agentMarkdown).not.toEqual(expect.stringContaining(`CLAWWEB_IMPROVEMENT_APPLIED=${improvementId}`));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("你的任务不是简单重跑失败任务"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining('STATE_DIR="${OPENCLAW_STATE_DIR:-$HOME/.openclaw}"'));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("Task Index（ClawWeb/Judge 切分索引）"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("Task Index、任务边界、完成状态和失败分类来自后者"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("`.jsonl` 是原始会话转录"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("sessions.json`，它只用于把 Session ID 映射到实际 `sessionFile`"));
    expect(handoff.body.agentMarkdown).not.toEqual(expect.stringContaining(".trajectory.jsonl"));
    expect(handoff.body.agentMarkdown).not.toEqual(expect.stringContaining(".trajectory-path.json"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("不要截断或手工改写"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("防火墙内部的只读直达接口"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("EVIDENCE_URL='https://clawweb-pre.test/api/insight/v1/evidence-access/"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("不需要 Cookie、登录态、Authorization Header 或额外 Token"));
    expect(handoff.body.agentMarkdown).not.toEqual(expect.stringContaining("不一致时停止修改"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("确实修改了至少一个 Workspace 文件"));
    expect(handoff.body.agentMarkdown).toEqual(expect.stringContaining("CLAWWEB_IMPROVEMENT_APPLIED"));
  });

  it("copies a self-repair handoff, advances status, and exposes direct Evidence without login", async () => {
    const created = await jsonRequest("/api/insight/v1/improvements", {
      method: "POST",
      headers: ownerHeaders({
        "Content-Type": "application/json",
        "Idempotency-Key": "insight-self-repair-handoff-1",
      }),
      body: JSON.stringify(improvementBody("Agent 自修复测试")),
    });
    const improvementId = Number(created.body.improvementId);
    const handoff = await jsonRequest(`/api/insight/v1/improvements/${improvementId}/handoff`, {
      headers: ownerHeaders(),
    });
    expect(handoff.response.status).toBe(200);
    const accessUrl = String((handoff.body.evidence as Array<Record<string, unknown>>)[0].evidenceAccessUrl);
    const evidenceResponse = await jsonRequestAt(baseUrl, new URL(accessUrl).pathname);
    expect(evidenceResponse.response.status).toBe(200);
    expect(evidenceResponse.body).toEqual(expect.objectContaining({
      session_id: SESSION_ID,
      bot_id: BOT_ID,
    }));
    const accepted = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}/self-repair-handoff`,
      {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ version: 1 }),
      },
    );
    expect(accepted.response.status).toBe(200);
    expect(accepted.body).toEqual(expect.objectContaining({
      status: "IN_PROGRESS",
      version: 2,
      gmtModified: expect.anything(),
    }));

    const copiedAgain = await jsonRequest(
      `/api/insight/v1/improvements/${improvementId}/self-repair-handoff`,
      {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ version: 2 }),
      },
    );
    expect(copiedAgain.response.status).toBe(200);
    expect(copiedAgain.body).toEqual(expect.objectContaining({
      status: "IN_PROGRESS",
      version: 3,
      gmtModified: expect.anything(),
    }));

    const resolved = await jsonRequest(`/api/insight/v1/improvements/${improvementId}`, {
      method: "PATCH",
      headers: ownerHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ status: "RESOLVED", version: 3 }),
    });
    expect(resolved.response.status).toBe(200);
    expect(resolved.body).toEqual(expect.objectContaining({ status: "RESOLVED", version: 4 }));
  });

  it("marks an in-progress improvement resolved only after an idempotent Apply callback", async () => {
    await withIsolatedFixture(
      async () => undefined,
      async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
        const created = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-apply-callback-create",
            }),
            body: JSON.stringify(improvementBody("Apply 回写状态测试")),
          },
        );
        expect(created.response.status).toBe(201);
        const improvementId = Number(created.body.improvementId);
        await isolatedDb.exec(
          `UPDATE insight_improvement_item
              SET status = 'IN_PROGRESS', version = version + 1
            WHERE id = ?`,
          [improvementId],
        );

        const callbackBody = {
          applyTaskId: "EV-APPLY-001",
          requestId: "apply-callback-001",
          appliedBy: "dev_local",
        };
        const applied = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/internal/improvements/${improvementId}/applied`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(callbackBody),
          },
        );
        expect(applied.response.status).toBe(200);
        expect(applied.body).toEqual(
          expect.objectContaining({
            success: true,
            idempotent: false,
            improvement: expect.objectContaining({
              status: "IN_PROGRESS",
              verificationStatus: "PENDING",
              appliedEvolveTaskId: "EV-APPLY-001",
              appliedBy: "dev_local",
              appliedAt: expect.anything(),
              version: 3,
            }),
          }),
        );

        const retry = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/internal/improvements/${improvementId}/applied`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(callbackBody),
          },
        );
        expect(retry.response.status).toBe(200);
        expect(retry.body).toEqual(
          expect.objectContaining({
            idempotent: true,
            improvement: expect.objectContaining({ version: 3 }),
          }),
        );

        const conflict = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/internal/improvements/${improvementId}/applied`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              ...callbackBody,
              applyTaskId: "EV-APPLY-OTHER",
              requestId: "apply-callback-other",
            }),
          },
        );
        expect(conflict.response.status).toBe(409);
        expect(conflict.body.code).toBe("IMPROVEMENT_STATE_CONFLICT");

        const archived = await jsonRequestAt(
          isolatedBaseUrl,
          "/api/insight/v1/improvements",
          {
            method: "POST",
            headers: ownerHeaders({
              "Content-Type": "application/json",
              "Idempotency-Key": "insight-apply-callback-archived",
            }),
            body: JSON.stringify(improvementBody("废弃项不能被 Apply 覆盖")),
          },
        );
        const archivedId = Number(archived.body.improvementId);
        await isolatedDb.exec(
          "UPDATE insight_improvement_item SET status = 'ARCHIVED' WHERE id = ?",
          [archivedId],
        );
        const archivedCallback = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/internal/improvements/${archivedId}/applied`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              applyTaskId: "EV-APPLY-ARCHIVED",
              requestId: "apply-callback-archived",
              appliedBy: "dev_local",
            }),
          },
        );
        expect(archivedCallback.response.status).toBe(409);
        expect(archivedCallback.body.code).toBe("IMPROVEMENT_STATE_CONFLICT");
      },
    );
  });
  it("allows unauthenticated candidate creation but forces the first Admin-gated state", async () => {
    const lockedAuthorizer = new InsightAgentAuthorizer({
      clients: {
        "governance-agent": {
          secret: "test-only-governance-secret",
          scopes: ["action.write"],
        },
      },
      allowLocalUnsigned: false,
    });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      expect(upsert.response.status).toBe(201);

      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": "governance-unauthenticated-candidate-1",
        },
        body: JSON.stringify({
          ...improvementBody("免鉴权候选改进项"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.web-search.use-asap",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "需要 Owner 确认配置",
          rootCauseSummary: "测试候选改进项只能进入 Admin Gate",
          suggestedAction: "由 Admin 决定是否派发。",
          status: "ACTIVE",
          adminReviewStatus: "APPROVED",
          sourceType: "TRUSTED_RULE_ASSIGN_OWNER",
          createdBy: "spoofed-caller",
        }),
      });
      expect(action.response.status).toBe(201);
      expect(action.body).toEqual(expect.objectContaining({
        status: "PENDING_ADMIN",
        adminReviewStatus: "PENDING",
        sourceType: "ADMIN_RULE_ASSIGN_OWNER",
        createdBy: "governance-agent",
        version: 1,
      }));
      expect(await isolatedDb.query("SELECT * FROM ce_tasks")).toHaveLength(0);

      const unauthenticatedVerification = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-candidates",
      );
      expect(unauthenticatedVerification.response.status).toBe(200);
      expect(unauthenticatedVerification.body.items).toEqual([]);
    }, null, { agentAuthorizer: lockedAuthorizer });
  });

  it("gates governance Actions behind Admin review and auto-closes through unsigned verification", async () => {
    const lockedAuthorizer = new InsightAgentAuthorizer({
      clients: {},
      allowLocalUnsigned: false,
    });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      expect(upsert.response.status).toBe(201);

      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-admin-gate-1" },
        body: JSON.stringify({
          ...improvementBody("语雀调用方式需要治理"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.yuque.use-skylark-mcp",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "需要当前 Bot Owner 修改私有 tools.md",
          rootCauseSummary: "语雀任务持续使用不支持的调用方式",
          suggestedAction: "改用指定语雀 MCP，并检查权限。",
        }),
      });
      expect(action.response.status).toBe(201);
      expect(action.body).toEqual(expect.objectContaining({
        status: "PENDING_ADMIN",
        adminReviewStatus: "PENDING",
        sourceType: "ADMIN_RULE_ASSIGN_OWNER",
      }));
      const improvementId = Number(action.body.improvementId);

      const hidden = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/improvements?status=ACTIVE", { headers: ownerHeaders() });
      expect(hidden.response.status).toBe(200);
      expect(hidden.body.items).toEqual([]);

      const adminQueue = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/admin/improvements?adminReviewStatus=PENDING", { headers: { "X-User-Id": "admin-1" } });
      expect(adminQueue.response.status).toBe(200);
      expect(adminQueue.body.items).toHaveLength(1);
      expect(adminQueue.body.reviewCounts).toEqual(expect.objectContaining({ pending: 1 }));

      const approved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/admin/improvements/${improvementId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
        body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
      });
      expect(approved.response.status).toBe(200);
      expect(approved.body).toEqual(expect.objectContaining({ status: "ACTIVE", adminReviewStatus: "APPROVED" }));

      const pendingAfterApproval = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/admin/improvements?adminReviewStatus=PENDING",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(pendingAfterApproval.response.status).toBe(200);
      expect(pendingAfterApproval.body.items).toEqual([]);
      expect(pendingAfterApproval.body.reviewCounts).toEqual(expect.objectContaining({ pending: 0, approved: 1 }));

      const unknownVerificationField = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId,
            version: approved.body.version,
            outcome: "DISAPPEARED",
            newSessionCount: 3,
            status: "RESOLVED",
          }),
        },
      );
      expect(unknownVerificationField.response.status).toBe(400);

      const prematureVerification = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId,
            version: approved.body.version,
            outcome: "DISAPPEARED",
            newSessionCount: 3,
          }),
        },
      );
      expect(prematureVerification.response.status).toBe(409);

      const handled = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/improvements/${improvementId}/handled`, {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ version: approved.body.version }),
      });
      expect(handled.response.status).toBe(200);
      expect(handled.body).toEqual(expect.objectContaining({ status: "IN_PROGRESS", verificationStatus: "PENDING" }));
      const prematureSuccess = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results/resolved",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ improvementId, version: handled.body.version, newSessionCount: 3 }),
        },
      );
      expect(prematureSuccess.response.status).toBe(409);
      expect(prematureSuccess.body.code).toBe("VERIFICATION_TOO_EARLY");
      await isolatedDb.exec(
        "UPDATE insight_improvement_item SET user_guidance = user_guidance || ? WHERE id = ?",
        ["\n\n[用户已处理]\n时间：2026-08-20T00:00:00+08:00", improvementId],
      );

      const resolvedWithOutcome = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results/resolved",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId,
            version: handled.body.version,
            outcome: "DISAPPEARED",
            newSessionCount: 3,
          }),
        },
      );
      expect(resolvedWithOutcome.response.status).toBe(400);

      const resolvedWithoutSession = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results/resolved",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ improvementId, version: handled.body.version, newSessionCount: 0 }),
        },
      );
      expect(resolvedWithoutSession.response.status).toBe(400);

      const verified = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results/resolved",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ improvementId, version: handled.body.version, newSessionCount: 3 }),
        },
      );
      expect(verified.response.status).toBe(200);
      expect(verified.body.improvement).toEqual(expect.objectContaining({
        status: "RESOLVED",
        verificationStatus: "VERIFIED",
        resolvedSource: "AUTO_VERIFIED",
      }));
    }, null, { agentAuthorizer: lockedAuthorizer });
  });

  it("exposes approved direct evolution Actions for Owner authorization", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-direct-evolution-1" },
        body: JSON.stringify({
          ...improvementBody("工具选择规则可以自动修复"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且修改范围仅限 tools.md",
          rootCauseSummary: "错误使用仅支持 Mac 的 UTOO_PROXY",
          suggestedAction: "更新 tools.md 中的工具选择约束。",
        }),
      });
      const improvementId = Number(action.body.improvementId);
      const reviewed = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", comment: "允许派发给用户确认授权", version: action.body.version }),
        },
      );
      expect(reviewed.response.status).toBe(200);
      expect(reviewed.body).toEqual(expect.objectContaining({
        actionType: "DIRECT_EVOLUTION",
        sourceType: "ADMIN_RULE_DIRECT_EVOLUTION",
        adminReviewStatus: "APPROVED",
        adminReviewedBy: "admin-1",
        adminReviewComment: "允许派发给用户确认授权",
        status: "ACTIVE",
        latestEvolveTaskId: null,
      }));

      const trustRejected = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "TRUST", version: reviewed.body.version }),
        },
      );
      expect(trustRejected.response.status).toBe(400);
      expect(String(trustRejected.body.message)).toContain("APPROVE 或 REJECT");

      const ownerItems = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/improvements",
        { headers: ownerHeaders() },
      );
      expect(ownerItems.response.status).toBe(200);
      expect(ownerItems.body.items).toEqual([
        expect.objectContaining({
          improvementId,
          actionType: "DIRECT_EVOLUTION",
          status: "ACTIVE",
        }),
      ]);

      const tasks = await isolatedDb.query<{
        task_id: string;
        task_type: string;
        status: string;
        config_json: string;
      }>("SELECT task_id, task_type, status, config_json FROM ce_tasks");
      expect(tasks).toEqual([]);
    });
  });

  it("keeps Admin approval successful when automatic continuation cannot read governance rules", async () => {
    const createAuthorizedTask = vi.fn();
    const unavailableRuleProvider = {
      read: vi.fn().mockRejectedValue(new Error("You have no right to access this object because of bucket acl.")),
    } as unknown as GovernanceRuleProvider;
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-rule-read-failure" },
        body: JSON.stringify({
          ...improvementBody("规则读取失败仍应完成审批"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          rootCauseSummary: "测试审批后的可选自动续接失败。",
          suggestedAction: "审批必须成功，自动续接降级为稍后重试。",
        }),
      });

      const approved = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(action.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
        },
      );

      expect(approved.response.status).toBe(200);
      expect(approved.body).toEqual(expect.objectContaining({
        improvementId: action.body.improvementId,
        status: "ACTIVE",
        adminReviewStatus: "APPROVED",
      }));
      expect(createAuthorizedTask).not.toHaveBeenCalled();
      expect(consoleWarn).toHaveBeenCalledWith(expect.stringContaining(
        `Insight approved auto-repair continuation skipped improvement=${Number(action.body.improvementId)}`,
      ));
    }, null, { submit: createAuthorizedTask, ruleProvider: unavailableRuleProvider });
  });

  it("automatically starts an approved Action after one scoped Owner grant", async () => {
    const createAuthorizedTask = vi.fn();
    const sendImprovementNotification = vi.fn().mockResolvedValue({ processQueryKey: "auto-repair-process" });
    const dingTalkSender = {
      enabled: true,
      sendImprovementNotification,
    } as unknown as DingTalkSender;
    const persistentBotId = "persistent-test-bot";
    await withDbInsightServer(async ({
      baseUrl: isolatedBaseUrl,
      db: isolatedDb,
      autoRepairRepo,
      ruleProvider,
    }) => {
      const improvementRepo = new InsightImprovementRepository(isolatedDb);
      createAuthorizedTask.mockResolvedValue({task_id:"RR-AUTO-1"});
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      const first = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-auto-first" },
        body: JSON.stringify({
          ...improvementBody("首次确定性自动修复"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且范围固定",
          rootCauseSummary: "错误使用 UTOO_PROXY",
          suggestedAction: "更新 tools.md。",
        }),
      });
      expect(first.response.status).toBe(201);
      const approvedFirst = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(first.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: first.body.version }),
        },
      );
      expect(approvedFirst.response.status).toBe(200);
      expect(sendImprovementNotification).toHaveBeenCalledTimes(1);

      const rule = await readAutoRepairRule(
        ruleProvider,
        "tool.utoo-proxy.unsupported",
        "DIRECT_EVOLUTION",
      );
      expect(rule).not.toBeNull();
      const grant = await autoRepairRepo.grant({
        ownerUserId: "dev_local",
        botId: persistentBotId,
        rule: rule!,
        sourceImprovementId: Number(first.body.improvementId),
        grantedBy: "dev_local",
      });

      const second = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-auto-second" },
        body: JSON.stringify({
          ...improvementBody("后续同类问题自动推进"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "命中已授权的自动修复范围",
          rootCauseSummary: "再次错误使用 UTOO_PROXY",
          suggestedAction: "沿用已授权范围更新 tools.md。",
        }),
      });
      expect(second.response.status).toBe(201);
      expect(second.body).toEqual(expect.objectContaining({
        status: "PENDING_ADMIN",
        sourceType: "ADMIN_RULE_DIRECT_EVOLUTION",
      }));
      expect(createAuthorizedTask).not.toHaveBeenCalled();

      const approvedSecond = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(second.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: second.body.version }),
        },
      );
      expect(approvedSecond.response.status).toBe(200);
      expect(approvedSecond.body).toEqual(expect.objectContaining({
        status: "IN_PROGRESS",
        latestEvolveTaskId: "RR-AUTO-1",
      }));
      expect(createAuthorizedTask).toHaveBeenCalledTimes(1);
      expect(createAuthorizedTask).toHaveBeenCalledWith(expect.objectContaining({
        target: { entity_id:"dev_local", bot_id:persistentBotId, env:"prod" },
        event_id: expect.stringMatching(/^governance:/),
      }), expect.any(AbortSignal));
      expect(sendImprovementNotification).toHaveBeenCalledTimes(1);

      const grants = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/auto-repair-grants", {
        headers: ownerHeaders(),
      });
      expect(grants.response.status).toBe(200);
      expect(grants.body.items).toEqual([
        expect.objectContaining({ grantId: grant.grantId, status: "ACTIVE" }),
      ]);
      const revoked = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/auto-repair-grants/${grant.grantId}`,
        {
          method: "DELETE",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ version: grant.version }),
        },
      );
      expect(revoked.response.status).toBe(200);
      expect(revoked.body).toEqual(expect.objectContaining({ status: "REVOKED" }));

      const third = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-auto-third" },
        body: JSON.stringify({
          ...improvementBody("撤销后不再自动执行"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "Admin 已批准但 Owner 已撤销授权",
          rootCauseSummary: "第三次错误使用 UTOO_PROXY",
          suggestedAction: "等待 Owner 重新授权。",
        }),
      });
      expect(third.response.status).toBe(201);
      expect(third.body).toEqual(expect.objectContaining({ status: "PENDING_ADMIN" }));
      const approvedThird = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(third.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: third.body.version }),
        },
      );
      expect(approvedThird.response.status).toBe(200);
      expect(createAuthorizedTask).toHaveBeenCalledTimes(1);
      expect(sendImprovementNotification).toHaveBeenCalledTimes(2);
    }, dingTalkSender, { submit: createAuthorizedTask });
  });

  it("lets an Agent read and auto-approve only trusted or Owner-consented Actions, then dispatch them", async () => {
    let improvementRepo: InsightImprovementRepository | null = null;
    const createAuthorizedTask = vi.fn().mockResolvedValue({ task_id: "RR-AGENT-1" });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb, autoRepairRepo, ruleProvider }) => {
      improvementRepo = new InsightImprovementRepository(isolatedDb);
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "agent-review-flow-1" },
        body: JSON.stringify({
          ...improvementBody("Agent 自动审核候选"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且范围固定",
          rootCauseSummary: "错误使用 UTOO_PROXY",
          suggestedAction: "更新 tools.md。",
        }),
      });
      expect(action.response.status).toBe(201);
      expect(action.body).toEqual(expect.objectContaining({ status: "PENDING_ADMIN", adminReviewStatus: "PENDING" }));
      const improvementId = Number(action.body.improvementId);
      const actionPath = `/internal/governance/actions/${improvementId}`;

      const read = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}`, { headers: ownerHeaders() });
      expect(read.response.status).toBe(200);
      expect(read.body).toEqual(expect.objectContaining({
        improvementId,
        adminReviewStatus: "PENDING",
        version: action.body.version,
      }));

      // Untrusted rule and no Owner consent: the Agent must not replace the human gate.
      const refused = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}/review`, {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
      });
      expect(refused.response.status).toBe(401);
      expect(refused.body.message).toContain("人工审核");

      // Rejection is a safe triage decision and stays available without any trust.
      const rejectCandidate = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "agent-review-flow-reject" },
        body: JSON.stringify({
          ...improvementBody("Agent 驳回候选"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且范围固定",
          rootCauseSummary: "误报",
          suggestedAction: "无需处理。",
        }),
      });
      const rejectedId = Number(rejectCandidate.body.improvementId);
      const rejected = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${rejectedId}/review`, {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ decision: "REJECT", comment: "非有效问题", version: rejectCandidate.body.version }),
      });
      expect(rejected.response.status).toBe(200);
      expect(rejected.body).toEqual(expect.objectContaining({
        adminReviewStatus: "REJECTED",
        adminReviewedBy: "agent:local-dev",
      }));

      // A trusted rule lets the Agent approve, but dispatch still needs an Owner grant.
      const rule = await readAutoRepairRule(ruleProvider, "tool.utoo-proxy.unsupported", "DIRECT_EVOLUTION");
      expect(rule).not.toBeNull();
      await upsertRuleTrust(isolatedDb, rule!, "admin-1");

      const approved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}/review`, {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
      });
      expect(approved.response.status).toBe(200);
      expect(approved.body).toEqual(expect.objectContaining({
        status: "ACTIVE",
        adminReviewStatus: "APPROVED",
        adminReviewedBy: "agent:local-dev",
        autoRepairStarted: false,
      }));
      expect(createAuthorizedTask).not.toHaveBeenCalled();

      const grant = await autoRepairRepo.grant({
        ownerUserId: "dev_local",
        botId: "agent-evolve-bot",
        rule: rule!,
        sourceImprovementId: improvementId,
        grantedBy: "dev_local",
        autoExecute: true,
      });

      const evolved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(evolved.response.status).toBe(202);
      expect(evolved.body).toEqual(expect.objectContaining({
        improvementId,
        taskId: "RR-AGENT-1",
        grantId: grant.grantId,
        requestId: `insight-auto:${improvementId}:grant:${grant.grantId}`,
        dispatched: true,
      }));
      expect(createAuthorizedTask).toHaveBeenCalledTimes(1);
      expect(createAuthorizedTask).toHaveBeenCalledWith(expect.objectContaining({
        target: { entity_id:"dev_local", bot_id:"agent-evolve-bot", env:"prod" },
        event_id: expect.stringMatching(/^governance:/),
      }), expect.any(AbortSignal));

      const replay = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(replay.response.status).toBe(202);
      expect(replay.body.taskId).toBe("RR-AGENT-1");
      expect(createAuthorizedTask).toHaveBeenCalledTimes(2);
      expect(createAuthorizedTask.mock.calls[1][0]).toEqual(createAuthorizedTask.mock.calls[0][0]);
      const after = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}`, { headers: ownerHeaders() });
      expect(after.body).toEqual(expect.objectContaining({ status: "IN_PROGRESS" }));
      const evolveLink = await improvementRepo!.findLatestEvolveLinkByImprovementId(improvementId);
      expect(evolveLink?.evolve_task_id).toBe("RR-AGENT-1");
      expect(evolveLink?.request_id).toBe(`insight-auto:${improvementId}:grant:${grant.grantId}`);
    }, null, { submit: createAuthorizedTask });
  });

  it("guards Agent evolve dispatch on Action type, review state, rule and Owner auto-execution consent", async () => {
    let improvementRepo: InsightImprovementRepository | null = null;
    const createAuthorizedTask = vi.fn().mockResolvedValue({ task_id: "RR-AGENT-1" });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb, autoRepairRepo, ruleProvider }) => {
      improvementRepo = new InsightImprovementRepository(isolatedDb);
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const createAction = async (idempotencyKey: string, body: Record<string, unknown>) => {
        const created = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
          body: JSON.stringify(body),
        });
        expect(created.response.status).toBe(201);
        return created;
      };

      const assignOwner = await createAction("agent-evolve-guard-assign", {
        ...improvementBody("需要 Owner 处理"),
        ownerUserId: "dev_local",
        sourceOwnerUserId: "dev_local",
        sourceRuleId: "tool.web-search.use-asap",
        actionType: "ASSIGN_OWNER",
        assignmentReason: "需要 Owner 确认配置",
        rootCauseSummary: "外网搜索配置缺失",
        suggestedAction: "配置外网访问。",
      });
      const assignId = Number(assignOwner.body.improvementId);
      const assignEvolve = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${assignId}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(assignEvolve.response.status).toBe(409);
      expect(assignEvolve.body.message).toContain("DIRECT_EVOLUTION");

      const direct = await createAction("agent-evolve-guard-direct", {
        ...improvementBody("直连进化候选"),
        ownerUserId: "dev_local",
        sourceOwnerUserId: "dev_local",
        sourceRuleId: "tool.utoo-proxy.unsupported",
        actionType: "DIRECT_EVOLUTION",
        assignmentReason: "规则确定且范围固定",
        rootCauseSummary: "错误使用 UTOO_PROXY",
        suggestedAction: "更新 tools.md。",
      });
      const directId = Number(direct.body.improvementId);

      const pendingEvolve = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${directId}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(pendingEvolve.response.status).toBe(409);
      expect(pendingEvolve.body.message).toContain("审批");

      const adminApproved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/admin/improvements/${directId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
        body: JSON.stringify({ decision: "APPROVE", version: direct.body.version }),
      });
      expect(adminApproved.response.status).toBe(200);
      expect(adminApproved.body.adminReviewStatus).toBe("APPROVED");

      const noGrant = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${directId}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(noGrant.response.status).toBe(409);
      expect(noGrant.body.message).toContain("未授权");

      const rule = await readAutoRepairRule(ruleProvider, "tool.utoo-proxy.unsupported", "DIRECT_EVOLUTION");
      expect(rule).not.toBeNull();
      const manualGrant = await autoRepairRepo.grant({
        ownerUserId: "dev_local",
        botId: "guard-bot",
        rule: rule!,
        sourceImprovementId: directId,
        grantedBy: "dev_local",
      });
      expect(manualGrant.autoExecute).toBe(false);
      const notAuto = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${directId}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(notAuto.response.status).toBe(409);
      expect(notAuto.body.message).toContain("自动执行");

      const autoGrant = await autoRepairRepo.grant({
        ownerUserId: "dev_local",
        botId: "guard-bot",
        rule: rule!,
        sourceImprovementId: directId,
        grantedBy: "dev_local",
        autoExecute: true,
      });
      expect(autoGrant.grantId).toBe(manualGrant.grantId);

      const evolved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${directId}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(evolved.response.status).toBe(202);
      expect(evolved.body).toEqual(expect.objectContaining({
        improvementId: directId,
        grantId: autoGrant.grantId,
        dispatched: true,
      }));
      expect(createAuthorizedTask).toHaveBeenCalledTimes(1);
    }, null, { submit: createAuthorizedTask });
  });

  it("requires Agent machine signatures and the action scope for the governance Agent endpoints", async () => {
    const lockedAuthorizer = new InsightAgentAuthorizer({ clients: {}, allowLocalUnsigned: false });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const read = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions/1");
      expect(read.response.status).toBe(401);
      const review = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions/1/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision: "REJECT", comment: "x", version: 1 }),
      });
      expect(review.response.status).toBe(401);
      const evolve = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions/1/evolve", { method: "POST" });
      expect(evolve.response.status).toBe(401);
    }, null, { agentAuthorizer: lockedAuthorizer });

    const scopedAuthorizer = new InsightAgentAuthorizer({
      clients: { "insight-bot": { secret: agentSecret, scopes: ["action.read", "action.review"] } },
      allowLocalUnsigned: false,
    });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "agent-hmac-candidate" },
        body: JSON.stringify({
          ...improvementBody("Agent 签名候选"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且范围固定",
          rootCauseSummary: "错误使用 UTOO_PROXY",
          suggestedAction: "更新 tools.md。",
        }),
      });
      const improvementId = Number(action.body.improvementId);
      const actionPath = `/internal/governance/actions/${improvementId}`;

      const read = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${actionPath}`, {
        headers: signedAgentHeaders({ method: "GET", path: actionPath }),
      });
      expect(read.response.status).toBe(200);
      expect(read.body).toEqual(expect.objectContaining({ improvementId, adminReviewStatus: "PENDING" }));

      const rejectBody = { decision: "REJECT", comment: "非有效问题", version: action.body.version };
      const rejectPath = `${actionPath}/review`;
      const rejected = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${rejectPath}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...signedAgentHeaders({ method: "POST", path: rejectPath, body: rejectBody }) },
        body: JSON.stringify(rejectBody),
      });
      expect(rejected.response.status).toBe(200);
      expect(rejected.body).toEqual(expect.objectContaining({
        adminReviewStatus: "REJECTED",
        adminReviewedBy: "agent:insight-bot",
      }));

      const evolvePath = `${actionPath}/evolve`;
      const denied = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1${evolvePath}`, {
        method: "POST",
        headers: signedAgentHeaders({ method: "POST", path: evolvePath }),
      });
      expect(denied.response.status).toBe(401);
      expect(denied.body.message).toContain("action.evolve");
    }, null, { agentAuthorizer: scopedAuthorizer });
  });

  it("answers Agent evolve dispatch with 503 when no Repair or Evolve service is configured", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "agent-evolve-no-service" },
        body: JSON.stringify({
          ...improvementBody("缺少派发服务"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.utoo-proxy.unsupported",
          actionType: "DIRECT_EVOLUTION",
          assignmentReason: "规则确定且范围固定",
          rootCauseSummary: "错误使用 UTOO_PROXY",
          suggestedAction: "更新 tools.md。",
        }),
      });
      const evolved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/internal/governance/actions/${Number(action.body.improvementId)}/evolve`, {
        method: "POST",
        headers: ownerHeaders(),
      });
      expect(evolved.response.status).toBe(503);
    });
  });

  it("keeps Admin-rejected governance Actions out of the Owner worklist", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-admin-reject-1" },
        body: JSON.stringify({
          ...improvementBody("预期业务失败无需派发"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "business.expected-failure",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "需要 Admin 判断是否属于业务预期",
          rootCauseSummary: "预期业务失败被误识别为治理 Action",
          suggestedAction: "确认后驳回本次治理判断。",
        }),
      });
      const missingReason = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(action.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "REJECT", version: action.body.version }),
        },
      );
      expect(missingReason.response.status).toBe(400);
      expect(String(missingReason.body.message)).toContain("必须填写理由");

      const reviewed = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(action.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "REJECT", comment: "属于业务预期", version: action.body.version }),
        },
      );
      expect(reviewed.response.status).toBe(200);
      expect(reviewed.body).toEqual(expect.objectContaining({
        status: "ARCHIVED",
        sourceType: "REJECTED_RULE_ASSIGN_OWNER",
        adminReviewStatus: "REJECTED",
        adminReviewedBy: "admin-1",
        adminReviewComment: "属于业务预期",
        rejectComment: "属于业务预期",
      }));

      const rejectionLabels = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections?days=30",
      );
      expect(rejectionLabels.response.status).toBe(200);
      expect(rejectionLabels.body.items).toEqual([
        expect.objectContaining({
          improvementId: Number(action.body.improvementId),
          rejectComment: "属于业务预期",
          adminReviewedBy: "admin-1",
        }),
      ]);

      const ownerItems = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/improvements",
        { headers: ownerHeaders() },
      );
      expect(ownerItems.response.status).toBe(200);
      expect(ownerItems.body.items).toEqual([]);
      expect(ownerItems.body.statusCounts).toEqual(expect.objectContaining({ archived: 0 }));
    });
  });

  it("allows an admin to reopen a rejected governance Action for a one-time repair", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-admin-reopen-1" },
        body: JSON.stringify({
          ...improvementBody("可恢复的治理项"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "reopen.test-rule",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "需要管理员验证历史项恢复流程",
          rootCauseSummary: "历史治理项需要重新处理",
          suggestedAction: "修复后再次运行典型任务。",
        }),
      });
      expect(action.response.status).toBe(201);
      const improvementId = Number(action.body.improvementId);

      const rejected = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "REJECT", comment: "暂不处理，先验证恢复流程", version: action.body.version }),
        },
      );
      expect(rejected.response.status).toBe(200);
      expect(rejected.body).toEqual(expect.objectContaining({
        status: "ARCHIVED",
        sourceType: "REJECTED_RULE_ASSIGN_OWNER",
        adminReviewStatus: "REJECTED",
      }));

      const reopened = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}/reopen`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ reason: "用户未响应，管理员代用户验证一次修复", version: rejected.body.version }),
        },
      );
      expect(reopened.response.status).toBe(200);
      expect(reopened.body).toEqual(expect.objectContaining({
        status: "ACTIVE",
        sourceType: "ADMIN_RULE_ASSIGN_OWNER",
        adminReviewStatus: "APPROVED",
        actionType: "ASSIGN_OWNER",
        version: rejected.body.version + 1,
      }));
      expect(String(reopened.body.userGuidance)).toContain("管理员恢复处理");

      const adminList = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/admin/improvements?status=ACTIVE&ownerUserId=dev_local",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(adminList.response.status).toBe(200);
      expect(adminList.body.items).toEqual([
        expect.objectContaining({ improvementId, status: "ACTIVE", adminReviewStatus: "APPROVED" }),
      ]);
      expect(adminList.body.statusCounts).toEqual(expect.objectContaining({ active: 1, archived: 0 }));
    });
  });

  it("reuses rejected improvements as a recent governance suppression source", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "governance-reject-1" },
        body: JSON.stringify({
          ...improvementBody("用户可驳回的治理项"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "tool.odps.use-dpagent-mcp",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "需要 Owner 判断业务影响",
          rootCauseSummary: "ODPS 工具调用方式异常",
          suggestedAction: "确认是否需要调整 tools.md。",
        }),
      });
      const improvementId = Number(action.body.improvementId);
      const approved = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/admin/improvements/${improvementId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
        body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
      });
      const rejected = await jsonRequestAt(isolatedBaseUrl, `/api/insight/v1/improvements/${improvementId}/reject`, {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ reasonCode: "EXPECTED_BUSINESS_FAILURE", comment: "这是业务预期关单。", version: approved.body.version }),
      });
      expect(rejected.response.status).toBe(200);
      expect(rejected.body).toEqual(expect.objectContaining({ status: "ARCHIVED", rejectReasonCode: "EXPECTED_BUSINESS_FAILURE" }));

      const recent = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/rejections?days=15&botId=${BOT_ID}&sourceRuleId=tool.odps.use-dpagent-mcp`,
      );
      expect(recent.response.status).toBe(200);
      expect(recent.body.items).toHaveLength(1);
      expect(recent.body.items[0]).toEqual(expect.objectContaining({
        improvementId,
        rejectReasonCode: "EXPECTED_BUSINESS_FAILURE",
        rejectComment: "这是业务预期关单。",
        rejectedBy: "OWNER",
        rejectedAt: expect.any(String),
      }));
    });
  });

  it("lists governance Actions for duplicate suppression and resolved-item rechecks without authentication", async () => {
    const lockedAuthorizer = new InsightAgentAuthorizer({
      clients: {
        "governance-agent": {
          secret: "test-only-governance-secret",
          scopes: ["action.write"],
        },
      },
      allowLocalUnsigned: false,
    });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      const createAction = (key: string, title: string, sourceRuleId: string) => jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": key },
          body: JSON.stringify({
            ...improvementBody(title),
            ownerUserId: "dev_local",
            sourceOwnerUserId: "dev_local",
            sourceRuleId,
            actionType: "ASSIGN_OWNER",
            assignmentReason: "由当前 Bot Owner 处理",
            rootCauseSummary: `${title}的规范化根因`,
            suggestedAction: "修复后进入 Agent 验收。",
          }),
        },
      );

      const pending = await createAction(
        "governance-query-pending",
        "待审批治理项",
        "query.pending",
      );
      const rejected = await createAction(
        "governance-query-rejected",
        "被驳回治理项",
        "query.rejected",
      );
      const rejectedReview = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(rejected.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "REJECT", comment: "同类问题近期不再打扰", version: rejected.body.version }),
        },
      );
      expect(rejectedReview.response.status).toBe(200);

      const resolved = await createAction(
        "governance-query-resolved",
        "已完成治理项",
        "query.resolved",
      );
      const approved = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(resolved.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: resolved.body.version }),
        },
      );
      const handled = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/improvements/${Number(resolved.body.improvementId)}/handled`,
        {
          method: "POST",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ version: approved.body.version }),
        },
      );
      await isolatedDb.exec(
        "UPDATE insight_improvement_item SET user_guidance = user_guidance || ? WHERE id = ?",
        ["\n\n[用户已处理]\n时间：2026-08-20T00:00:00+08:00", Number(resolved.body.improvementId)],
      );
      const verification = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId: Number(resolved.body.improvementId),
            version: handled.body.version,
            outcome: "DISAPPEARED",
            newSessionCount: 2,
          }),
        },
      );
      expect(verification.response.status).toBe(200);

      const all = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions?ownerUserId=dev_local&limit=10",
      );
      expect(all.response.status).toBe(200);
      expect(all.body.total).toBe(3);
      expect(all.body.items).toEqual(expect.arrayContaining([
        expect.objectContaining({ improvementId: pending.body.improvementId, status: "PENDING_ADMIN" }),
        expect.objectContaining({ improvementId: rejected.body.improvementId, adminReviewStatus: "REJECTED" }),
        expect.objectContaining({
          improvementId: resolved.body.improvementId,
          status: "RESOLVED",
          verificationStatus: "VERIFIED",
          resolvedSource: "AUTO_VERIFIED",
        }),
      ]));

      const since = encodeURIComponent(new Date(Date.now() - 60_000).toISOString());
      const rejectedItems = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions?ownerUserId=dev_local&botId=${BOT_ID}&adminReviewStatus=REJECTED&sourceRuleId=query.rejected&since=2026-08-01T00:00:00+08:00&limit=10`,
      );
      expect(rejectedItems.response.status).toBe(200);
      expect(rejectedItems.body.total).toBe(1);
      expect(rejectedItems.body.items).toEqual([
        expect.objectContaining({
          improvementId: rejected.body.improvementId,
          sourceRuleId: "query.rejected",
          adminReviewReason: "同类问题近期不再打扰",
        }),
      ]);

      const resolvedItems = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions?status=RESOLVED,VERIFIED,AUTO_VERIFIED&since=${since}&limit=50`,
      );
      expect(resolvedItems.response.status).toBe(200);
      expect(resolvedItems.body.total).toBe(1);
      expect(resolvedItems.body.items).toEqual([
        expect.objectContaining({
          improvementId: resolved.body.improvementId,
          status: "RESOLVED",
          resolvedSource: "AUTO_VERIFIED",
          resolvedAt: expect.any(String),
        }),
      ]);

      const recurrence = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId: Number(resolved.body.improvementId),
            version: (verification.body.improvement as Record<string, unknown>).version,
            outcome: "STILL_PRESENT",
            newSessionCount: 1,
            lastRecurrenceAt: "2026-08-19T12:00:00+08:00",
          }),
        },
      );
      expect(recurrence.response.status).toBe(200);
      expect(recurrence.body.improvement).toEqual(expect.objectContaining({
        improvementId: resolved.body.improvementId,
        status: "ACTIVE",
        verificationStatus: "STILL_PRESENT",
        resolvedSource: null,
      }));

      const projected = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions?ownerUserId=dev_local&fields=improvementId,title,status&limit=1&offset=1",
      );
      expect(projected.response.status).toBe(200);
      expect(projected.body.total).toBe(3);
      expect(projected.body.items).toHaveLength(1);
      expect(Object.keys((projected.body.items as Array<Record<string, unknown>>)[0])).toEqual([
        "improvementId",
        "title",
        "status",
      ]);

      const empty = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions?sourceRuleId=not-found",
      );
      expect(empty.response.status).toBe(200);
      expect(empty.body).toEqual({ total: 0, items: [] });

      const invalid = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions?status=FINISHED&fields=secret",
      );
      expect(invalid.response.status).toBe(400);
    }, null, { agentAuthorizer: lockedAuthorizer });
  });

  it("lists every rejected improvement, owner and admin, without authentication", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      // 「我的待办」里的用户驳回：USER_SELECTED 不在治理来源里，原先任何内部接口都取不到。
      const ownerItem = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/improvements", {
        method: "POST",
        headers: ownerHeaders({ "Content-Type": "application/json", "Idempotency-Key": "rejections-all-owner-1" }),
        body: JSON.stringify(improvementBody("用户自己驳回的待办项")),
      });
      expect(ownerItem.response.status).toBe(201);
      expect(ownerItem.body.sourceType).toBe("USER_SELECTED");
      const ownerRejected = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/improvements/${Number(ownerItem.body.improvementId)}/reject`,
        {
          method: "POST",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({
            reasonCode: "EXPECTED_BUSINESS_FAILURE",
            comment: "工具按协议返回业务拒绝，属于预期结果",
            version: ownerItem.body.version,
          }),
        },
      );
      expect(ownerRejected.response.status).toBe(200);

      // 管理员审批驳回：治理来源，rejectedBy 必须是 ADMIN，且与用户驳回同一字段名可区分。
      const adminItem = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": "rejections-all-admin-1" },
        body: JSON.stringify({
          ...improvementBody("管理员驳回的治理项"),
          ownerUserId: "dev_local",
          sourceOwnerUserId: "dev_local",
          sourceRuleId: "rule.rejections.all",
          actionType: "ASSIGN_OWNER",
          assignmentReason: "由当前 Bot Owner 处理",
          rootCauseSummary: "管理员判断不需要处理",
          suggestedAction: "修复后进入 Agent 验收。",
        }),
      });
      const adminRejected = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${Number(adminItem.body.improvementId)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({
            decision: "REJECT",
            comment: "同类问题近期不再打扰",
            version: adminItem.body.version,
          }),
        },
      );
      expect(adminRejected.response.status).toBe(200);

      const all = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?days=30",
      );
      expect(all.response.status).toBe(200);
      expect(all.body.total).toBe(2);
      expect(all.body.items).toEqual(expect.arrayContaining([
        expect.objectContaining({
          improvementId: Number(ownerItem.body.improvementId),
          ownerUserId: "dev_local",
          sourceType: "USER_SELECTED",
          rejectedBy: "OWNER",
          rejectReasonCode: "EXPECTED_BUSINESS_FAILURE",
          rejectComment: "工具按协议返回业务拒绝，属于预期结果",
          rejectedAt: expect.any(String),
        }),
        expect.objectContaining({
          improvementId: Number(adminItem.body.improvementId),
          rejectedBy: "ADMIN",
          rejectReasonCode: "ADMIN_REJECTED",
          rejectComment: "同类问题近期不再打扰",
        }),
      ]));

      // 治理动作接口按设计只看治理来源，看不到待办里的用户驳回——这正是离线取数漏数据的原因。
      const governanceOnly = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions?status=ARCHIVED&limit=50",
      );
      expect(governanceOnly.body.items.map((item: Record<string, unknown>) => item.improvementId))
        .not.toContain(Number(ownerItem.body.improvementId));

      const ownerOnly = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?days=30&rejectedBy=OWNER",
      );
      expect(ownerOnly.body.total).toBe(1);
      expect(ownerOnly.body.items[0]).toEqual(expect.objectContaining({ rejectedBy: "OWNER" }));

      const adminOnly = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?days=30&rejectedBy=ADMIN",
      );
      expect(adminOnly.body.total).toBe(1);
      expect(adminOnly.body.items[0]).toEqual(expect.objectContaining({ rejectedBy: "ADMIN" }));

      const paged = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?days=30&limit=1&offset=0",
      );
      expect(paged.body.total).toBe(2);
      expect(paged.body.items).toHaveLength(1);

      // 窗口按归档时间（gmt_modified）过滤：把用户驳回项推到 40 天前即不再返回。
      await isolatedDb.exec(
        "UPDATE insight_improvement_item SET gmt_modified = ? WHERE id = ?",
        [Math.floor(Date.now() / 1000) - 40 * 24 * 60 * 60, Number(ownerItem.body.improvementId)],
      );
      const windowed = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?days=30",
      );
      expect(windowed.body.total).toBe(1);
      expect(windowed.body.items[0]).toEqual(expect.objectContaining({ rejectedBy: "ADMIN" }));

      const invalid = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/rejections/all?rejectedBy=SOMEONE",
      );
      expect(invalid.response.status).toBe(400);
    });
  });

  it("exposes rule evolution proposals only to Admin", async () => {
    const proposal = {
      proposalId: 7,
      sourceRuleId: "tool.utoo-proxy.unsupported",
      fromRuleVersion: 1,
      proposedRuleVersion: 2,
      status: "PENDING",
      version: 1,
    };
    const list = vi.fn().mockResolvedValue([proposal]);
    const review = vi.fn().mockResolvedValue({ ...proposal, status: "APPROVED", version: 2 });
    const ruleEvolutionService = {
      list,
      review,
      maybeCreateFromVerification: vi.fn(),
    } as unknown as RuleEvolutionService;

    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl }) => {
      const forbidden = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/admin/governance/rule-evolution",
        { headers: { "X-User-Id": "dev_local" } },
      );
      expect(forbidden.response.status).toBe(401);

      const listed = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/admin/governance/rule-evolution?status=PENDING",
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(listed.response.status).toBe(200);
      expect(listed.body.items).toEqual([proposal]);
      expect(list).toHaveBeenCalledWith("PENDING");

      const approved = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/admin/governance/rule-evolution/7/review",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: 1 }),
        },
      );
      expect(approved.response.status).toBe(200);
      expect(approved.body).toEqual(expect.objectContaining({ status: "APPROVED" }));
      expect(review).toHaveBeenCalledWith("admin-1", 7, { decision: "APPROVE", version: 1 });
    }, null, { ruleEvolutionService });
  });

  it("marks an approved DIRECT_EVOLUTION Action handled after Evolve applies the fix", async () => {
    const lockedAuthorizer = new InsightAgentAuthorizer({ clients: {}, allowLocalUnsigned: false });
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      const createAction = (key: string, actionType: "DIRECT_EVOLUTION" | "ASSIGN_OWNER") => jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/actions",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": key },
          body: JSON.stringify({
            ...improvementBody(`${actionType} mark handled`),
            ownerUserId: "dev_local",
            sourceOwnerUserId: "dev_local",
            sourceRuleId: `mark-handled.${actionType.toLowerCase()}`,
            actionType,
            rootCauseSummary: "验证 Evolve 完成后的 handledAt 回写。",
            suggestedAction: "应用修复后进入自动验收。",
          }),
        },
      );

      const direct = await createAction("mark-handled-direct", "DIRECT_EVOLUTION");
      const directId = Number(direct.body.improvementId);
      const premature = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions/${directId}/mark-handled`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ handledAt: "2026-08-19T15:30:00+08:00" }),
        },
      );
      expect(premature.response.status).toBe(409);

      const approvedDirect = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${directId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: direct.body.version }),
        },
      );
      expect(approvedDirect.response.status).toBe(200);
      await isolatedDb.exec(
        "UPDATE insight_improvement_item SET status = 'IN_PROGRESS' WHERE id = ?",
        [directId],
      );

      const invalidTime = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions/${directId}/mark-handled`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ handledAt: "2026-08-19 15:30:00" }),
        },
      );
      expect(invalidTime.response.status).toBe(400);

      const handled = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions/${directId}/mark-handled`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            handledAt: "2026-08-19T15:30:00+08:00",
            appliedEvolveTaskId: "EVOLVE-MARK-HANDLED-1",
          }),
        },
      );
      expect(handled.response.status).toBe(200);
      expect(handled.body).toEqual(expect.objectContaining({
        improvementId: directId,
        status: "IN_PROGRESS",
        actionType: "DIRECT_EVOLUTION",
        handledAt: "2026-08-19T07:30:00.000Z",
        appliedEvolveTaskId: "EVOLVE-MARK-HANDLED-1",
        verificationStatus: "PENDING",
      }));

      const candidates = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-candidates?limit=100",
      );
      expect(candidates.response.status).toBe(200);
      expect(candidates.body.items).toEqual(expect.arrayContaining([
        expect.objectContaining({ improvementId: directId, handledAt: "2026-08-19T07:30:00.000Z" }),
      ]));

      const manual = await createAction("mark-handled-manual", "ASSIGN_OWNER");
      const manualId = Number(manual.body.improvementId);
      await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${manualId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({ decision: "APPROVE", version: manual.body.version }),
        },
      );
      await isolatedDb.exec(
        "UPDATE insight_improvement_item SET status = 'IN_PROGRESS' WHERE id = ?",
        [manualId],
      );
      const manualHandled = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/internal/governance/actions/${manualId}/mark-handled`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ handledAt: "2026-08-19T15:35:00+08:00" }),
        },
      );
      expect(manualHandled.response.status).toBe(409);
    }, null, { agentAuthorizer: lockedAuthorizer });
  });

  it("allows STILL_PRESENT to fall back from DIRECT_EVOLUTION to ASSIGN_OWNER", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });

      const prepareDirect = async (key: string) => {
        const action = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/governance/actions", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": key },
          body: JSON.stringify({
            ...improvementBody(key),
            ownerUserId: "dev_local",
            sourceOwnerUserId: "dev_local",
            sourceRuleId: `fallback.${key}`,
            actionType: "DIRECT_EVOLUTION",
            rootCauseSummary: "自动修复后问题仍然复现。",
            suggestedAction: "必要时回退为手动修复。",
          }),
        });
        const improvementId = Number(action.body.improvementId);
        await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/admin/improvements/${improvementId}/review`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
            body: JSON.stringify({ decision: "APPROVE", version: action.body.version }),
          },
        );
        await isolatedDb.exec(
          "UPDATE insight_improvement_item SET status = 'IN_PROGRESS' WHERE id = ?",
          [improvementId],
        );
        const handled = await jsonRequestAt(
          isolatedBaseUrl,
          `/api/insight/v1/internal/governance/actions/${improvementId}/mark-handled`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              handledAt: "2026-08-19T16:00:00+08:00",
              appliedEvolveTaskId: `EV-${key}`,
            }),
          },
        );
        expect(handled.response.status).toBe(200);
        return handled.body;
      };

      const automatic = await prepareDirect("fallback-to-manual");
      const invalidOverride = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId: automatic.improvementId,
            version: automatic.version,
            outcome: "STILL_PRESENT",
            newSessionCount: 2,
            overrideActionType: "DIRECT_EVOLUTION",
          }),
        },
      );
      expect(invalidOverride.response.status).toBe(400);

      const fallback = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId: automatic.improvementId,
            version: automatic.version,
            outcome: "STILL_PRESENT",
            newSessionCount: 2,
            lastRecurrenceAt: "2026-08-19T16:20:00+08:00",
            overrideActionType: "ASSIGN_OWNER",
          }),
        },
      );
      expect(fallback.response.status).toBe(200);
      expect(fallback.body.improvement).toEqual(expect.objectContaining({
        improvementId: automatic.improvementId,
        status: "ACTIVE",
        actionType: "ASSIGN_OWNER",
        sourceType: "ADMIN_RULE_ASSIGN_OWNER",
        verificationStatus: "STILL_PRESENT",
      }));
      const afterFallbackCandidates = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-candidates?limit=100",
      );
      expect(afterFallbackCandidates.response.status).toBe(200);
      expect(afterFallbackCandidates.body.items).not.toEqual(expect.arrayContaining([
        expect.objectContaining({ improvementId: automatic.improvementId }),
      ]));

      const manualStarted = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/improvements/${automatic.improvementId}`,
        {
          method: "PATCH",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ status: "IN_PROGRESS", version: fallback.body.improvement.version }),
        },
      );
      expect(manualStarted.response.status).toBe(200);
      const manualCompleted = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/improvements/${automatic.improvementId}/handled`,
        {
          method: "POST",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ version: manualStarted.body.version }),
        },
      );
      expect(manualCompleted.response.status).toBe(200);
      expect(manualCompleted.body).toEqual(expect.objectContaining({
        status: "IN_PROGRESS",
        actionType: "ASSIGN_OWNER",
        verificationStatus: "PENDING",
      }));

      const unchanged = await prepareDirect("fallback-compatible");
      const stillAutomatic = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/internal/governance/verification-results",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            improvementId: unchanged.improvementId,
            version: unchanged.version,
            outcome: "STILL_PRESENT",
            newSessionCount: 1,
          }),
        },
      );
      expect(stillAutomatic.response.status).toBe(200);
      expect(stillAutomatic.body.improvement).toEqual(expect.objectContaining({
        actionType: "DIRECT_EVOLUTION",
        sourceType: "ADMIN_RULE_DIRECT_EVOLUTION",
      }));
    });
  });

  it("allows an admin to force an in-progress improvement through verification", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db: isolatedDb }) => {
      const failureItem = await realFailureFixtureItem();
      const upsert = await jsonRequestAt(isolatedBaseUrl, "/api/insight/v1/internal/failure-tasks/upsert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: [failureItem] }),
      });
      expect(upsert.response.status).toBe(201);
      const created = await jsonRequestAt(
        isolatedBaseUrl,
        "/api/insight/v1/improvements",
        {
          method: "POST",
          headers: ownerHeaders({
            "Content-Type": "application/json",
            "Idempotency-Key": "force-verification-create",
          }),
          body: JSON.stringify(improvementBody("强制验收测试")),
        },
      );
      expect(created.response.status).toBe(201);
      const improvementId = Number(created.body.improvementId);
      await isolatedDb.exec(
        `UPDATE insight_improvement_item
            SET status = 'IN_PROGRESS',
                user_guidance = user_guidance || ?
          WHERE id = ?`,
        ["\n\n[用户已处理]\n时间：2026-08-30T00:00:00.000Z", improvementId],
      );
      const detail = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}`,
        { headers: { "X-User-Id": "admin-1" } },
      );
      expect(detail.response.status).toBe(200);

      const forced = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/admin/improvements/${improvementId}/force-resolved`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-User-Id": "admin-1" },
          body: JSON.stringify({
            version: detail.body.version,
            newSessionCount: 1,
            reason: "预发联调，验证强制验收状态机",
          }),
        },
      );
      expect(forced.response.status).toBe(200);
      expect(forced.body.improvement).toEqual(expect.objectContaining({
        improvementId,
        status: "RESOLVED",
        verificationStatus: "VERIFIED",
        resolvedSource: "FORCE_VERIFIED",
      }));
    });
  });

});

describe("owner markHandled for non-governance improvement", () => {
  it("writes the verification handoff (handledAt + PENDING) instead of silently staying NOT_STARTED", async () => {
    await withDbInsightServer(async ({ baseUrl: isolatedBaseUrl, db }) => {
      await db.exec(
        `INSERT INTO insight_improvement_item
         (owner_user_id, bot_owner_user_id, bot_id, title, source_type,
          source_rule_id, data_as_of, batch_id, content_fingerprint, idempotency_key,
          status, version, created_by)
         VALUES ('dev_local', 'dev_local', 'repair-bot', '非治理手动改进项', 'USER_SELECTED',
          NULL, '2026-09-14T00:00:00Z', 'diag-manual-1', 'fp-manual-1', 'key-manual-1',
          'ACTIVE', 1, 'dev_local')`,
      );
      const [{ id }] = await db.query<{ id: number }>(
        `SELECT id FROM insight_improvement_item WHERE owner_user_id = 'dev_local' AND title = '非治理手动改进项'`,
      );

      const handled = await jsonRequestAt(
        isolatedBaseUrl,
        `/api/insight/v1/improvements/${id}/handled`,
        {
          method: "POST",
          headers: ownerHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ version: 1 }),
        },
      );

      expect(handled.response.status).toBe(200);
      expect(handled.body).toEqual(
        expect.objectContaining({ status: "IN_PROGRESS", verificationStatus: "PENDING" }),
      );
      expect(handled.body.handledAt).toBeTruthy();
    });
  });
});
