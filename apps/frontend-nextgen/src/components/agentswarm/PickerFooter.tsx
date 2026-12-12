/**
 * The add dialog's footer: 取消, and 添加 with the reason it may be unavailable.
 *
 * A disabled button takes no hover, so the explanation hangs off a span the
 * tooltip can anchor to; without it the user saw a dead control and no reason.
 */
import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';

export function PickerFooter({
  count,
  disabled,
  blockedReason,
  onCancel,
  onConfirm,
}: {
  /** How many entries the add would carry. */
  count: number;
  disabled: boolean;
  /** Why the add is unavailable; the tooltip says so when it is. */
  blockedReason?: string;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div className="mt-4 flex justify-end gap-2">
      <Button type="button" variant="outline" onClick={onCancel}>
        取消
      </Button>
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          {/* Both branches end in a real DOM element: the trigger's
              asChild passes a ref, which a wrapper component would swallow. */}
          <TooltipTrigger asChild>
            {blockedReason ? (
              <span tabIndex={0} className="inline-flex cursor-not-allowed">
                <Button type="button" disabled>
                  添加 ({count})
                </Button>
              </span>
            ) : (
              <Button type="button" disabled={disabled} onClick={onConfirm}>
                添加 {count ? `(${count})` : ''}
              </Button>
            )}
          </TooltipTrigger>
          <TooltipContent>{blockedReason || '选择要添加的项'}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  );
}