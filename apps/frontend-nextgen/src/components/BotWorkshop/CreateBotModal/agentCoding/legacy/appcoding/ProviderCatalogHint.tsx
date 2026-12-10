import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { ReactElement } from 'react';

/** Keep complete creation-catalog labels available on hover and keyboard focus. */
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
