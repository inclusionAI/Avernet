import { Button } from '@/components/ui';

interface CallerModeNoticeProps {
  /** 首次会话的容器部署 / 会话创建在途。 */
  pending: boolean;
  /** 最近一次会话创建失败原因；有值时显示失败态与重试入口。 */
  error?: string;
  onRetry?: () => void;
}

/**
 * Caller 模式会话区提示：常驻说明只显示本人发起的会话；首次会话显示容器部署等待，
 * 失败时给出原因并可重试。运行时没有逐阶段进度接口，等待态不伪造进度百分比。
 */
export function CallerModeNotice({ pending, error, onRetry }: CallerModeNoticeProps) {
  if (pending) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="mb-2 rounded-md border border-divider bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
      >
        正在为你的首次会话准备独立运行容器，通常需要 2–3 分钟，完成后即可开始对话。
      </div>
    );
  }
  if (error) {
    return (
      <div
        role="alert"
        className="mb-2 flex items-center justify-between gap-2 rounded-md border border-divider bg-muted/40 px-3 py-2 text-xs text-foreground"
      >
        <span className="min-w-0 truncate">会话创建未完成：{error}</span>
        {onRetry && (
          <Button variant="ghost" size="sm" onClick={onRetry}>
            重试
          </Button>
        )}
      </div>
    );
  }
  return (
    <div className="mb-2 rounded-md border border-divider bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
      Caller 模式：这里只显示你本人发起的会话。
    </div>
  );
}
