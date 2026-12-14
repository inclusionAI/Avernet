import { Button } from '@/components/ui/Button';
import { useDesktopStartProgress } from '@/hooks/useDesktopStartProgress';
import { DESKTOP_START_STEP_LABELS, DESKTOP_START_WAITING_LABELS } from '@/services/botWorkshop/desktopStartProgress';
import { Check, Circle, LoaderCircle, X } from 'lucide-react';

export function DesktopStartProgress({ botId }: { botId: string }) {
  const { state, error, retry } = useDesktopStartProgress(botId);
  const failed = Boolean(error) || state.outcome === 'failed';
  const waitingLabel = state.waitingState ? DESKTOP_START_WAITING_LABELS[state.waitingState] : undefined;
  return (
    <div id={`desktop-progress-${botId}`} className="space-y-4 px-6 py-4 text-xs" aria-live="polite">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="m-0 text-sm font-medium">桌面环境初始化</p>
          <p className="m-0 mt-1 text-muted-foreground">
            {state.outcome === 'success'
              ? '环境已就绪，等待 Bot 状态更新'
              : waitingLabel || DESKTOP_START_STEP_LABELS[state.stepIndex]}
          </p>
        </div>
        {failed ? (
          <Button variant="outline" size="sm" onClick={retry}>
            重新查询
          </Button>
        ) : null}
      </div>
      <ol className="grid grid-cols-1 gap-2 sm:grid-cols-4" aria-label="桌面 Bot 初始化步骤">
        {DESKTOP_START_STEP_LABELS.map((label, index) => {
          const complete = index < state.stepIndex || state.outcome === 'success';
          const current = index === state.stepIndex && state.outcome !== 'success';
          const stepFailed = current && failed;
          return (
            <li
              key={label}
              className={`flex items-center gap-2 rounded-md border px-3 py-2 ${
                stepFailed ? 'border-destructive/40 bg-destructive/5 text-destructive' : 'border-border bg-card'
              }`}
            >
              {complete ? (
                <Check className="size-4 shrink-0 text-primary" />
              ) : stepFailed ? (
                <X className="size-4 shrink-0" />
              ) : current ? (
                <LoaderCircle className="size-4 shrink-0 animate-spin text-primary" />
              ) : (
                <Circle className="size-4 shrink-0 text-muted-foreground" />
              )}
              <span>{label}</span>
            </li>
          );
        })}
      </ol>
      {state.percent !== undefined ? (
        <div className="space-y-1">
          <div className="flex justify-between text-muted-foreground">
            <span>{state.waitingState ? '启动进度' : '运行环境下载'}</span>
            <span>{state.percent}%</span>
          </div>
          <progress className="h-2 w-full" max={100} value={state.percent} aria-label="下载进度" />
        </div>
      ) : null}
      {state.detail ? <p className="m-0 text-muted-foreground">{state.detail}</p> : null}
      {failed ? (
        <p role="alert" className="m-0 text-destructive">
          {error || state.message || '启动失败'}
        </p>
      ) : state.message ? (
        <p className="m-0 text-muted-foreground">{state.message}</p>
      ) : null}
    </div>
  );
}

/** 离线状态不查询初始化进度，避免把「打开客户端」和状态徽章挤在同一单元格中。 */
export function DesktopOfflineNotice({ botId }: { botId: string }) {
  return (
    <div
      id={`desktop-progress-${botId}`}
      className="flex flex-wrap items-center justify-between gap-3 px-6 py-4 text-xs"
    >
      <div>
        <p className="m-0 text-sm font-medium">设备离线</p>
        <p className="m-0 mt-1 text-muted-foreground">打开桌面客户端并保持在线后，即可继续使用此 Bot。</p>
      </div>
      {/* 协议唤起用原生锚点:JS 导航(window.location.href)到自定义 scheme 在浮层/表格
          上下文会被部分浏览器策略静默拦截(与 DesktopDeviceFields 同款病灶),交给浏览器协议层更可靠。 */}
      <Button variant="outline" size="sm" asChild>
        <a href="teamclaw://open">打开客户端</a>
      </Button>
    </div>
  );
}
