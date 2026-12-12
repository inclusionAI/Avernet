import { Button, Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui';
import { cn } from '@/utils/cn';
import { Link as LinkIcon } from 'lucide-react';
import type { Ref } from 'react';

interface GroupShareButtonProps {
  anchorRef: Ref<HTMLButtonElement>;
  disabledReason?: string;
  onClick: () => void;
}

export function GroupShareButton({ anchorRef, disabledReason, onClick }: GroupShareButtonProps) {
  const button = (
    <Button
      ref={anchorRef}
      variant="ghost"
      disabled={Boolean(disabledReason)}
      onClick={onClick}
      className={cn(
        'h-auto w-full justify-start px-2 py-2 text-left text-xs',
        disabledReason
          ? 'pointer-events-none text-muted-foreground'
          : 'text-primary hover:bg-primary/10 hover:text-primary',
      )}
    >
      <LinkIcon className="h-4 w-4 shrink-0" />
      <span className="flex flex-col items-start">
        <span>分享协作群</span>
        <span className="text-xs font-normal text-muted-foreground">人类角色可以通过链接加入协作群</span>
      </span>
    </Button>
  );

  if (!disabledReason) return button;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span tabIndex={0} className="block cursor-not-allowed">{button}</span>
        </TooltipTrigger>
        <TooltipContent>{disabledReason}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
