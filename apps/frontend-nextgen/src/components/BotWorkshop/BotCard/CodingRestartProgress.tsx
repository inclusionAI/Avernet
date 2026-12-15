import { Button } from '@/components/ui/Button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/Popover';
import type { BotRestartTracking } from '@/domain/botWorkshop';
import { usePopoverHover } from '@/hooks/usePopoverHover';
import { Check, LoaderCircle } from 'lucide-react';
import { useEffect, useState } from 'react';

const steps = [
  ['QUEUED', '等待重启'],
  ['BACKING_UP', '准备数据'],
  ['RESTARTING', '发起重启'],
  ['WAITING_READY', '等待就绪'],
] as const;

export function CodingRestartProgress({ progress }: { progress: BotRestartTracking }) {
  const hover = usePopoverHover({ enabled: true });
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!hover.popoverOpen) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [hover.popoverOpen]);
  const current = steps.findIndex(([phase]) => phase === progress.phase);
  const waiting = progress.status === 'RUNNING' || progress.status === 'SUCCEEDED';
  const slow = waiting && progress.phaseStartedAt !== undefined && now - progress.phaseStartedAt > 60_000;
  const hint =
    progress.status === 'FAILED'
      ? progress.message || '本次重启失败，请查看日志或重试。'
      : progress.status === 'UNKNOWN'
      ? progress.message || '正在确认重启进度，请稍候。'
      : slow && progress.phase === 'BACKING_UP'
      ? 'Bot 工作空间数据过多，备份还需要一段时间。'
      : slow && progress.phase === 'WAITING_READY'
      ? 'Bot 工作空间数据过多，恢复还需要一段时间。'
      : undefined;
  return (
    <Popover open={hover.popoverOpen} onOpenChange={hover.setPopoverOpen}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          className="h-auto cursor-pointer whitespace-nowrap rounded-sm border-0 p-0 text-xs font-normal text-muted-foreground underline-offset-4 hover:bg-transparent hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onMouseEnter={hover.handleMouseEnterTrigger}
          onMouseLeave={hover.handleMouseLeaveTrigger}
          onClick={(event) => event.stopPropagation()}
        >
          重启进度
        </Button>
      </PopoverTrigger>
      <PopoverContent
        aria-label="Bot 重启进度"
        align="start"
        className="w-[336px] max-w-[calc(100vw-24px)] p-4"
        onMouseEnter={hover.handleMouseEnterContent}
        onMouseLeave={hover.handleMouseLeaveContent}
        onOpenAutoFocus={(event) => event.preventDefault()}
        onClick={(event) => event.stopPropagation()}
      >
        {current >= 0 && progress.status !== 'UNKNOWN' ? (
          <ol aria-label="Bot 重启流程" className="grid grid-cols-4">
            {steps.map(([phase, label], index) => {
              const done = index < current || progress.status === 'SUCCEEDED';
              const active = index === current && progress.status === 'RUNNING';
              return (
                <li
                  key={phase}
                  aria-current={active ? 'step' : undefined}
                  className="relative flex min-w-0 flex-col items-center gap-2"
                >
                  {index < steps.length - 1 && (
                    <span
                      aria-hidden
                      className={`absolute left-[calc(50%+12px)] right-[calc(-50%+12px)] top-2.5 h-px ${
                        done ? 'bg-primary' : 'bg-border'
                      }`}
                    />
                  )}
                  <span
                    aria-label={`${label}：${done ? '已完成' : active ? '进行中' : '未完成'}`}
                    className={`z-10 flex size-5 items-center justify-center rounded-full ${
                      done
                        ? 'bg-primary text-primary-foreground'
                        : active
                        ? 'text-primary'
                        : 'border border-border bg-popover text-muted-foreground'
                    }`}
                  >
                    {done ? (
                      <Check aria-hidden className="size-3.5" strokeWidth={2.5} />
                    ) : active ? (
                      <LoaderCircle aria-hidden className="size-5 animate-spin motion-reduce:animate-none" />
                    ) : (
                      <span aria-hidden className="size-1 rounded-full bg-current" />
                    )}
                  </span>
                  <span
                    className={`whitespace-nowrap text-[11px] leading-4 ${
                      active ? 'font-medium text-primary' : 'text-muted-foreground'
                    }`}
                  >
                    {label}
                  </span>
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="text-xs text-muted-foreground">{hint || '正在确认重启进度，请稍候。'}</p>
        )}
        {current >= 0 && hint && (
          <p
            role="status"
            className={`mt-3 border-t border-border pt-3 text-xs leading-5 ${
              progress.status === 'FAILED' ? 'text-destructive' : 'text-muted-foreground'
            }`}
          >
            {hint}
          </p>
        )}
        {progress.warning && <p className="mt-2 text-xs leading-5 text-muted-foreground">{progress.warning}</p>}
      </PopoverContent>
    </Popover>
  );
}
