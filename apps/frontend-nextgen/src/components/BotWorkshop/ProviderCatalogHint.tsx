import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { ReactElement } from 'react';

/** Show complete provider/model details on hover and keyboard focus without changing layout. */
export function ProviderCatalogHint({ label, children }: { label: string; children: ReactElement }) {
  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
        <TooltipContent className="break-all">{label}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
