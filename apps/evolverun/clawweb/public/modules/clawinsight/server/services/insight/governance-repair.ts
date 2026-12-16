import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { createHash } from "node:crypto";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { ImprovementEvolveLinkConflictError, type InsightImprovementRepository } from "../../repositories/insight-improvement-repository.js";
import { type AutoRepairGrantView, InsightAutoRepairRepository } from "../../repositories/insight-auto-repair-repository.js";
import { validateInsightEvidence, type TaskSourceService } from "../evolve/task-source-service.js";
import type { GovernanceRuleProvider } from "./governance-rule-provider.js";
import { parseGovernanceGuidance } from "./governance-item.js";
import type { ImprovementDetail } from "./contracts.js";
import { verifyAdminConsentToken } from "./admin-consent.js";
import { readAutoRepairRule } from "./auto-repair-policy.js";
import { InsightConflictError, InsightNotFoundError, InsightUnauthorizedError, InsightValidationError } from "./insight-service.js";
import { InsightDataNotReadyError } from "./providers/insight-read-provider.js";

export interface GovernanceRepairPort {
  submit(body: {
    event_id: string;
    target: { entity_id: string; bot_id: string; env: "pre" | "prod" };
    description: string;
  }, signal: AbortSignal, onCreate?: (tx: IDatabase, taskId: string) => Promise<void>): Promise<{ task_id: string }>;
  result(taskId: string, ownerId: string): Promise<{
    version: number; outcome: string; summary?: string; detailUrl: string;
  } | null>;
}

type Dependencies = {
  port: GovernanceRepairPort;
  items: InsightImprovementRepository;
  source: Pick<TaskSourceService, "freezeInsight" | "frozenInsight">;
  bots: Pick<EvolveRepository, "listEvolveBots"> & {
    resolveEvolveBotRuntimeForOwner(ownerId: string, botId: string, env?: string): Promise<{
      ownerId?: string; accessType?: string; botType: string | null; env: string | null;
    } | null>;
  };
  grants?: InsightAutoRepairRepository | null;
  rules?: GovernanceRuleProvider | null;
};
type Dispatch = {
  improvementId: number;
  ownerId: string;
  botId: string;
  actor: string;
  requestId: string;
  env?: string;
  direction?: string | null;
  crossBotConfirmed: boolean;
  adminReason?: string;
  grant?: Pick<AutoRepairGrantView, "grantId" | "autoExecute">;
  persistent?: boolean;
  consent?: string;
};

function describe(item: Pick<ImprovementDetail, "title" | "evidence" | "rootCauseSummary">, direction: string | null) {
  const evidence = item.evidence.map(e => e.reasoningSummary || e.failureClass).filter(Boolean).join("；");
  const text = [
    "问题：" + item.title,
    "验收要求：核实所选 Bot 的上述问题已解决，提供验证依据。",
    "修复方向：" + (direction || "根据已确认的故障处理"),
    item.rootCauseSummary && "原因线索：" + item.rootCauseSummary,
    evidence && "证据摘要：" + evidence,
  ].filter(Boolean).join("\n");
  return redactPersistableText(text, 4000);
}

export class GovernanceRepair {
  private cursor = 0;
  constructor(private readonly deps: Dependencies) {}

  async listBots(ownerId: string) {
    const bots = await this.deps.bots.listEvolveBots(ownerId);
    return bots.filter(bot => bot.botType?.toLowerCase() === "personal" && (bot.env === "prod" || bot.env === "pre"))
      .map(bot => ({ ...bot, ownerId }));
  }

  private async authorize(input: Dispatch, item: ImprovementDetail) {
    if (!input.grant && !input.persistent && !input.consent) return;
    const { grants, rules } = this.deps;
    const { ownerId, actor, botId, improvementId, consent } = input;
    if (input.adminReason || actor !== ownerId || item.actionType !== "DIRECT_EVOLUTION" || !item.sourceRuleId)
      throw new InsightUnauthorizedError("只有改进项 Owner 能持续授权该规则");
    if (!grants || !rules) throw new InsightDataNotReadyError("自动修复授权服务不可用");
    const rule = await readAutoRepairRule(rules, item.sourceRuleId, "DIRECT_EVOLUTION");
    if (!rule) throw new InsightConflictError("治理规则已停用或不再允许自动修复");
    if (consent) {
      try {
        verifyAdminConsentToken(consent, { improvementId, ownerUserId: ownerId, botId,
          sourceRuleId: rule.sourceRuleId, ruleVersion: rule.ruleVersion });
      } catch {
        throw new InsightUnauthorizedError("授权链接已失效或与当前修复范围不符");
      }
    }
    return async (tx: IDatabase) => {
      const scoped = new InsightAutoRepairRepository(tx);
      if (input.grant) {
        const current = await scoped.findActiveGrant(ownerId, botId, rule, true);
        if (!current || current.grantId !== input.grant.grantId || (input.grant.autoExecute && !current.autoExecute))
          throw new InsightConflictError("当前规则与 Bot 没有匹配的有效自动执行授权");
      } else if (input.persistent) {
        await scoped.grant({ ownerUserId: ownerId, botId, rule, sourceImprovementId: improvementId,
          grantedBy: actor, autoExecute: true });
      }
    };
  }

  async dispatch(input: Dispatch, signal: AbortSignal) {
    const { ownerId, actor, botId, improvementId, requestId, crossBotConfirmed, adminReason } = input;
    const { items, bots, port, source } = this.deps;
    if (actor !== ownerId && !adminReason) throw new InsightUnauthorizedError("无权代办");
    const detail = await items.getDetail(ownerId, improvementId);
    if (!detail || detail.ownerUserId !== ownerId) throw new InsightNotFoundError("改进项不存在或无权操作");
    if (["PENDING", "REJECTED"].includes(detail.adminReviewStatus))
      throw new InsightConflictError("当前治理项尚未通过审批");
    const crossBot = detail.botOwnerUserId !== ownerId || detail.botId !== botId;
    if (crossBot && !crossBotConfirmed)
      throw new InsightValidationError("必须明确确认跨 Bot 修复");
    const runtime = await bots.resolveEvolveBotRuntimeForOwner(ownerId, botId, input.env);
    if (runtime?.accessType !== "owner" || runtime.ownerId !== ownerId || runtime.botType?.toLowerCase() !== "personal")
      throw new InsightUnauthorizedError("只能在改进项 Owner 的测试 Bot 上修复");
    const env = runtime.env;
    if ((env !== "pre" && env !== "prod") || (input.env && input.env !== env))
      throw new InsightConflictError("目标 Bot 的运行环境不匹配");

    const linked = await items.findEvolveLinkByRequest(improvementId, requestId);
    if (linked) {
      if (linked.created_by !== actor || linked.task_type !== "runtime_repair")
        throw new InsightConflictError("请求标识已被其他任务使用");
    } else {
      const latest = detail.latestEvolveTaskStatus?.toLowerCase();
      const retry = detail.status === "IN_PROGRESS" && (
        (detail.latestEvolveTaskType !== "runtime_repair" && ["failed", "canceled", "cancelled"].includes(latest ?? ""))
        || (detail.appliedAt && (detail.appliedEvolveTaskId === detail.latestEvolveTaskId || !detail.appliedEvolveTaskId) && ["STILL_PRESENT", "INSUFFICIENT_DATA"].includes(detail.verificationStatus)));
      if ((detail.status !== "ACTIVE" && !retry) ||
        (latest && !["failed", "canceled", "cancelled", "completed"].includes(latest)))
        throw new InsightConflictError("当前改进项不能重复发起修复");
      try {
        validateInsightEvidence(detail);
      } catch {
        throw new InsightConflictError("改进项证据不完整，无法发起修复");
      }
    }
    const authorize = linked ? undefined : await this.authorize(input, detail);
    // Verification and review append to userGuidance. Redelivery must keep the original assignment digest.
    const frozen = linked ? await source.frozenInsight(linked.evolve_task_id) : null;
    const assignment = frozen
      ? { ...frozen.improvement, evidence: frozen.evidence, ...parseGovernanceGuidance(frozen.improvement.userGuidance) }
      : detail;
    const direction = input.direction || assignment.suggestedAction || assignment.userGuidance;
    const digest = createHash("sha256").update(JSON.stringify([ownerId, improvementId, requestId])).digest("hex");
    const body = { event_id: "governance:" + digest,
      target: { entity_id: ownerId, bot_id: botId, env }, description: describe(assignment, direction) } as const;
    let created = false;
    const task = await port.submit(body, signal, async (tx, taskId) => {
      if (linked) throw new InsightConflictError("原任务不可用，请核对关联记录");
      try {
        await items.linkEvolveTask({ improvementId, ownerUserId: ownerId, evolveTaskId: taskId, requestId, createdBy: actor },
          { tx, version: detail.version, status: detail.status, guidance: detail.userGuidance });
      } catch (error) {
        if (error instanceof ImprovementEvolveLinkConflictError) throw new InsightConflictError(error.message);
        throw error;
      }
      await authorize?.(tx);
      await source.freezeInsight(taskId, detail, {
        ownerUserId: ownerId, botId, selectedBy: actor, crossBotConfirmed: crossBot,
      }, adminReason ? { mode: "ADMIN_ONCE", operatorUserId: actor, reason: adminReason, repairDirection: direction } : undefined,
      direction, tx);
      created = true;
    });
    if (!created) {
      const existing = linked ?? await items.findEvolveLinkByRequest(improvementId, requestId);
      if (existing?.evolve_task_id !== task.task_id || existing.created_by !== actor || existing.task_type !== "runtime_repair")
        throw new InsightConflictError("派单结果与已关联任务不一致");
    }
    return task.task_id;
  }

  /** The host invokes this under its existing maintenance lease. Never advance an unrelated or superseded item. */
  async reconcile(assertHeld?: () => void) {
    const { items, port } = this.deps;
    try {
      const rows = await items.pendingRepairResults(this.cursor);
      for (const row of rows) {
        assertHeld?.();
        this.cursor = Number(row.link_id);
        try {
          const result = await port.result(row.task_id, row.owner_id);
          if (!result || !Number.isSafeInteger(result.version) || result.version <= 0) continue;
          assertHeld?.();
          await items.recordRepairResult(row, {
            version: result.version, outcome: result.outcome,
            summary: result.summary ? redactPersistableText(result.summary, 4000) : null,
          });
        } catch { console.warn("[governance] repair result unavailable", row.task_id); }
      }
      if (rows.length < 20) this.cursor = 0;
    } catch { console.warn("[governance] repair results unavailable"); }
  }
}
