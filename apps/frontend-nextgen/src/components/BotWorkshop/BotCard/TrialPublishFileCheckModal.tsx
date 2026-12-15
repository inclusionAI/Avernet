/**
 * TrialPublishFileCheckModal — 服务 Bot「提交试运行」发布文件数预检弹窗
 *
 * 打开即对目标 Bot 发起 file-count 预检（effective/draft/workspace），按归一结局分流：
 *  - direct-publish：数量合理确认弹窗（2026-12-11 交互拍板）——只提示数量正常，
 *    出口「取消 / 确认提交试运行」，用户点击确认才提交（不再静默直发）；
 *  - not-deployed：环境未升级（双支线）静默自动 onProceed + console.warn，
 *    不向用户展示失败视图；
 *  - remind：超阈值逐实例分行（partial 行「已统计 N 个」，不暴露部分结果语义），出口
 *    「取消 / 忽略，提交试运行（secondary）/ 排除发布文件（primary，2026-12-14 接老版
 *    open-claw 对齐）」——排除弹窗保存成功后回到本弹窗自动重查 effective 数量，数量
 *    回落可翻为 direct-publish 确认态；规则下次构建生效，不动草稿与已发布实例；
 *  - failed：取消/重试，并提供「忽略，继续提交试运行」出口（预检接口报错不阻断
 *    发布，需求 2026121100121480672）；同弹窗会话连续第 2 次失败起提供「重启」出口
 *    （可见性沿 bot.actions/canRestartFailedServiceBot 门控）；重启受理后立即用
 *    响应修正列表内该 Bot 的状态展示（applyRestartOutcome——与操作菜单重启
 *    同一收敛机制，coding 引擎建 pendingRestart 钉、同步引擎采信响应状态）。
 *
 * 提交出口统一走 onProceed（= 菜单既有 run('publish_staging')，评测门/最新性守卫
 * 自动继承）；提交由 submitting 属性防重入。
 */
import { canRestartFailedServiceBot } from './botManagementPolicy';
import { PublishExcludeModal } from './PublishExcludeModal';
import { useTrialPublishFileCheck } from '@/hooks/useTrialPublishFileCheck';
import type { BotDomain } from '@/services/botWorkshop';
import { applyRestartOutcome } from '@/services/botWorkshop/botRestartTracking';
import { botWorkshopService } from '@/services/botWorkshop/botWorkshopService';
import {
  TRIAL_FILE_WARNING_THRESHOLD,
  type TrialPreflightOutcome,
  type TrialPreflightRow,
} from '@/services/botWorkshop/trialPublishPreflight';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import { extractFriendlyErrorMessage } from '@/utils/requestErrorHandler';
import { Button } from '@/components/ui/Button';
import { Modal, ModalContent } from '@/components/ui/Modal';
import { Loader2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export interface TrialPublishFileCheckModalProps {
  open: boolean;
  bot: BotDomain;
  /** 父级提交流程进行中（menu.pending）；true 时忽略提交/重试按钮禁用防重入 */
  submitting: boolean;
  /** 直接/忽略提交出口；返回受理结果，success/blocked 由父级关闭弹窗 */
  onProceed: () => Promise<'success' | 'blocked' | 'failed'>;
  /** 取消/降级场景的关闭请求 */
  onClose: () => void;
}

const NOT_DEPLOYED_REASON: Record<string, string> = {
  'openapi-route-missing': 'file-count OpenAPI 入口不存在（后端 < REL20261210）',
  'legacy-engine-stat': '该 Bot 运行引擎统计形态未升级（success 实例缺 complete/timed_out）',
};

function rowLabel(row: TrialPreflightRow): string {
  // 文案拍板 2026-12-10：统一「已统计」口径，partial 以 + 号承载下界语义，
  // 不提超时 / 部分结果
  if (row.kind === 'complete') return `已统计 ${row.count} 个文件`;
  if (row.kind === 'partial') return `已统计 ${row.count}+ 个文件`;
  if (row.kind === 'invalid') return '统计数据不可用';
  return '统计失败';
}

function rowTitle(row: TrialPreflightRow): string {
  // instance 不透出给用户（草稿只有一个实例，需求 2026-12-10）：
  // title 只保留 Skills 子集说明
  const lines = [rowLabel(row)];
  if (row.count !== null && row.skillsLocalFileCount !== null) {
    lines.push(`其中本地 Skills ${row.skillsLocalFileCount} 个（已计入总数，不重复相加）`);
  }
  return lines.join('\n');
}

export function TrialPublishFileCheckModal({
  open,
  bot,
  submitting,
  onProceed,
  onClose,
}: TrialPublishFileCheckModalProps) {
  const { state, check } = useTrialPublishFileCheck();
  /** not-deployed 静默自动提交的一次性闩（每次打开重置，免疫 StrictMode 双执行） */
  const autoProceedRef = useRef(false);
  /** lastOutcome 引用判同防止同一次失败的重复渲染重复计次 */
  const lastOutcomeRef = useRef<TrialPreflightOutcome | null>(null);
  /** 同一弹窗会话内 failed 结局次数（state 驱动「重启」出口随第 2 次失败出现） */
  const [failureCount, setFailureCount] = useState(0);
  const [restartPending, setRestartPending] = useState(false);
  /** remind 态「排除发布文件」叠层弹窗（发布排除配置，保存成功后重查） */
  const [excludeOpen, setExcludeOpen] = useState(false);
  const outcome = state.status === 'resolved' ? state.outcome : null;
  const remindRows = outcome?.kind === 'remind' || outcome?.kind === 'direct-publish' ? outcome.rows : [];

  // 打开即对该 Bot 发起预检；StrictMode 双执行时后一次 check 以会话序号判废前一次
  useEffect(() => {
    if (open) {
      autoProceedRef.current = false;
      lastOutcomeRef.current = null;
      setFailureCount(0);
      check(bot);
    }
    // bot 按引用传入，但预检身份只受 id/ownerId 影响
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, bot.id, bot.ownerId]);

  // 结局驱动：not-deployed 静默自动提交（环境未升级不能卡发布）；
  // direct-publish 已改为「数量合理」确认弹窗（交互拍板 2026-12-11），不再自动提交；
  // remind 曝光埋点；failed 计次
  useEffect(() => {
    if (!open || !outcome) return;
    if (outcome.kind === 'not-deployed') {
      if (autoProceedRef.current) return;
      autoProceedRef.current = true;
      console.warn(`[TrialPublishFileCheck] 预检未生效：${NOT_DEPLOYED_REASON[outcome.reason]}`);
      void onProceed();
      return;
    }
    if (outcome.kind === 'remind') {
      Tracert.click(Points.botWorkshop.publishFileCheckReveal, { bot_id: bot.id });
      return;
    }
    // failed：同一 outcome 对象重复渲染不重复计次
    if (lastOutcomeRef.current !== outcome) {
      lastOutcomeRef.current = outcome;
      setFailureCount((count) => count + 1);
    }
    // onProceed 身份随父级渲染变化，不计入依赖（一次性闩语义由 ref 保证）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, outcome]);

  const handleIgnore = async () => {
    if (submitting) return;
    Tracert.click(Points.botWorkshop.publishFileCheckIgnore, { bot_id: bot.id });
    await onProceed();
  };

  /** 数量合理态确认提交（区别于提醒态忽略提交的埋点位） */
  const handleConfirmPublish = async () => {
    if (submitting) return;
    Tracert.click(Points.botWorkshop.publishFileCheckConfirm, { bot_id: bot.id });
    await onProceed();
  };

  /** 提醒态打开发布文件排除弹窗（老版对齐主出口）：entity_id 为内部读接口契约必填，
   *  缺失阻断不猜值（口径同 botEditorService.resetToDraft） */
  const handleOpenExclude = () => {
    if (submitting) return;
    Tracert.click(Points.botWorkshop.publishFileCheckExclude, { bot_id: bot.id });
    if (!bot.entityId) {
      toast.error('Bot 数据缺少 entity_id，请刷新列表后重试。');
      return;
    }
    setExcludeOpen(true);
  };

  /** 数量合理态文案（文案拍板 2026-12-10）：统一「已统计」口径——均一数量展示
   *  单值、partial 以 + 号承载下界语义（不提超时 / 部分结果），多实例不一致
   *  合行展示（不铺实例明细行） */
  const passText = (() => {
    const rows = outcome?.kind === 'direct-publish' ? outcome.rows : [];
    if (rows.length === 0) return '发布目录文件数量在正常范围内';
    const formatRow = (row: TrialPreflightRow) =>
      `${(row.count ?? 0).toLocaleString()}${row.kind === 'partial' ? '+' : ''}`;
    const counts = rows.map((row) => row.count ?? 0);
    if (counts.every((c) => c === counts[0])) {
      return `已统计 ${formatRow(rows[0])} 个文件`;
    }
    return `各实例文件数：${rows.map(formatRow).join(' / ')}`;
  })();

  const canRestart = bot.actions.includes('restart') || canRestartFailedServiceBot(bot);
  const handleRestart = async () => {
    if (restartPending || submitting) return;
    setRestartPending(true);
    try {
      const result = await botWorkshopService.restart(bot);
      // 重启响应已落库：立即修正列表内该 Bot 的状态展示（需求 2026-12-10：
      // 弹窗重启后列表状态需及时更新；与操作菜单 restart 同一收敛机制，
      // 后续库存轮询经 reconcileRestartPins 自动收敛）
      applyRestartOutcome(bot, result);
      toast.success('重启请求已提交');
      onClose();
    } catch (error) {
      toast.error(extractFriendlyErrorMessage(error, '重启失败，请重试'));
    } finally {
      setRestartPending(false);
    }
  };

  if (!open) return null;
  return (
    <>
      <PublishExcludeModal
        open={excludeOpen}
        bot={bot}
        onClose={() => setExcludeOpen(false)}
        onRulesSaved={() => {
          // 排除规则已保存（弹窗自行关闭）：重查 effective 数量，多退回提醒态展示，
          // 数量回落至阈值内则翻为「数量合理」确认态
          check(bot);
        }}
      />
      <Modal open onOpenChange={(next) => (!next ? onClose() : undefined)}>
      <ModalContent size="md" className="gap-4">
        <div className="space-y-1.5">
          <h2 className="text-base font-semibold">发布文件数检查</h2>
          {/* 统计中不渲染副标题：统计提示只保留加载图标旁那一条（需求 2026121100121480672） */}
          {state.status !== 'checking' ? (
            <p className="text-sm text-muted-foreground">
              {outcome?.kind === 'direct-publish'
                ? '文件数量检查通过'
                : `统计目标：${bot.name} 的工作区（workspace）目录`}
            </p>
          ) : null}
        </div>

        {state.status === 'checking' ? (
          <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-label="正在统计" />
            正在统计「{bot.name}」工作区（workspace）目录的文件数量…
          </div>
        ) : null}

        {outcome?.kind === 'direct-publish' ? (
          <div className="rounded-md border border-input bg-background p-2.5 text-sm text-foreground">
            {passText}，数量合理，可直接提交试运行。
            统计范围：「{bot.name}」的工作区（workspace）目录。
          </div>
        ) : null}

        {outcome?.kind === 'remind' ? (
          <div className="space-y-3">
            <div className="rounded-md border border-input bg-background p-2.5 text-xs text-amber-600 dark:text-amber-400">
              发布目录文件数量较多（统计范围为该 Bot 的工作区（workspace）目录，超过 {TRIAL_FILE_WARNING_THRESHOLD} 个或存在统计失败的实例），提交后发布耗时可能较长。建议先减少发布目录文件后再重试。
            </div>
            <ul className="max-h-40 space-y-1 overflow-auto text-sm">
              {remindRows.map((row) => (
                <li
                  key={row.instanceId}
                  className="whitespace-pre-line rounded-md bg-muted/60 px-2.5 py-1.5 text-foreground"
                  title={rowTitle(row)}
                >
                  {rowLabel(row)}
                </li>
              ))}
            </ul>
            <div className="rounded-md border border-input bg-muted/40 p-2.5 text-xs text-muted-foreground">
              排除的文件和文件夹不会进入本次及后续的构建发布（草稿中仍会保留），可减少发布耗时。
            </div>
          </div>
        ) : null}

        {outcome?.kind === 'failed' ? (
          <div className="space-y-2 py-2">
            <div className="rounded-md border border-input bg-background p-2.5 text-xs text-destructive">
              {outcome.errorText}
            </div>
            {failureCount >= 2 ? (
              <p className="text-xs text-muted-foreground">
                多次重试仍失败时，可重启BOT后再试。
              </p>
            ) : null}
          </div>
        ) : null}

        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" size="default" onClick={onClose} disabled={submitting || restartPending}>
            取消
          </Button>
          {outcome?.kind === 'direct-publish' ? (
            <Button variant="primary" size="default" onClick={() => void handleConfirmPublish()} disabled={submitting}>
              {submitting ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
              确认提交试运行
            </Button>
          ) : null}
          {outcome?.kind === 'remind' ? (
            <Button variant="secondary" size="default" onClick={() => void handleIgnore()} disabled={submitting}>
              {submitting ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
              忽略，提交试运行发布
            </Button>
          ) : null}
          {outcome?.kind === 'remind' ? (
            <Button variant="primary" size="default" onClick={handleOpenExclude} disabled={submitting}>
              排除发布文件
            </Button>
          ) : null}
          {outcome?.kind === 'failed' && canRestart && failureCount >= 2 ? (
            <Button variant="secondary" size="default" onClick={() => void handleRestart()} disabled={restartPending}>
              {restartPending ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
              重启 Bot
            </Button>
          ) : null}
          {outcome?.kind === 'failed' ? (
            <Button
              variant="secondary"
              size="default"
              onClick={() => check(bot)}
              disabled={submitting || restartPending}
            >
              重试
            </Button>
          ) : null}
          {outcome?.kind === 'failed' ? (
            <Button variant="primary" size="default" onClick={() => void handleIgnore()} disabled={submitting}>
              {submitting ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
              忽略，继续提交试运行
            </Button>
          ) : null}
        </div>
      </ModalContent>
      </Modal>
    </>
  );
}

export default TrialPublishFileCheckModal;
