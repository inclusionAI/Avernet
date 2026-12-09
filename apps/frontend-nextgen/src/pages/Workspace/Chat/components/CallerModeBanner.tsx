// 会话顶部 Caller 模式引导条：常驻说明 Caller 会话的可见范围；首次会话触发
// 409113 时切换为「部署前引导」——等待原因、已等待时长与实例状态进度；失败时
// 保留明确错误并提供重试入口。实例状态仅只读观测，不创建/重启实例。
//
// 分层：本组件只做展示，数据获取经 useCallerRuntimeProgress（Hook）→
// callerRuntimeService（Service）→ botController（API Controller），不得直接
// import backendApi（Open Core frontend checks TC-G002）。
import { Button } from '@/components/ui';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { Loader2, ShieldCheck } from 'lucide-react';
import { useCallerRuntimeProgress, type CallerRuntimePhase } from '../hooks/useCallerRuntimeProgress';

const PHASE_COPY: Record<CallerRuntimePhase, string> = {
  allocating: '正在为你准备专属实例，首次进入需要稍等片刻…',
  starting: '专属实例已分配，正在启动运行环境…',
  ready: '专属实例已就绪，正在进入会话…',
};

export function CallerModeBanner({
  bot,
  userId,
  onRetry,
}: {
  bot: ChatBotView | null;
  userId?: string | null;
  onRetry?: () => void;
}) {
  const { isCaller, state, error, elapsedSec, phase } = useCallerRuntimeProgress(bot, userId);

  if (!isCaller) return null;

  const failed = state === 'failed';
  const preparing = state === 'preparing';
  const progressWidth = `${Math.min(90, 8 + elapsedSec * 3)}%`;

  return (
    <div
      data-testid="caller-mode-banner"
      data-state={failed ? 'failed' : preparing ? 'preparing' : 'idle'}
      className="mx-4 mt-2 flex items-start gap-2 rounded-lg border border-primary/20 bg-primary/5 px-3 py-2 text-xs text-content-strong"
    >
      <span className="mt-0.5 shrink-0 text-primary" aria-hidden="true">
        {preparing ? <Loader2 className="size-4 animate-spin" /> : <ShieldCheck className="size-4" />}
      </span>
      <div className="min-w-0 flex-1">
        <p className="m-0 font-medium">
          {failed
            ? '专属实例准备失败'
            : preparing
            ? '正在准备你的专属运行环境'
            : 'Caller 模式'}
        </p>
        <p className="m-0 mt-0.5 text-content-soft">
          {failed
            ? error || '实例部署未完成，请重试或稍后再试。'
            : preparing
            ? `${PHASE_COPY[phase]}（已等待 ${elapsedSec}s）`
            : '会话仅对你可见，Bot 将以你的身份执行；首次进入会为你准备专属实例。'}
        </p>
        {preparing ? (
          <div
            className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-primary/10"
            role="progressbar"
            aria-label="专属实例部署进度"
            aria-valuetext={PHASE_COPY[phase]}
          >
            <div className="h-full rounded-full bg-primary transition-[width] duration-700" style={{ width: progressWidth }} />
          </div>
        ) : null}
      </div>
      {failed && onRetry ? (
        <Button size="sm" variant="outline" className="shrink-0" onClick={onRetry}>
          重试
        </Button>
      ) : null}
    </div>
  );
}
