import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';

/**
 * Text that truncates, whose full value is shown on hover.
 *
 * `title` does the same job in a browser but the project's guardrails forbid it:
 * it is invisible to keyboard and touch users, ignores the design system, and
 * cannot be read by anything that composes the page. This renders the text it is
 * given and wraps it in the project's Tooltip, which does none of those.
 *
 * The tooltip is skipped when there is nothing to reveal, so rows that fit do
 * not get an empty popup.
 */
export function TruncatedText({
  text,
  className = '',
  empty,
  as = 'span',
}: {
  text: string;
  className?: string;
  /** Shown when `text` is blank; the tooltip is skipped then too. */
  empty?: string;
  as?: 'span' | 'div' | 'p';
}) {
  const value = text.trim();
  const Element = as;
  const body = (
    <Element className={className}>{value || empty || ''}</Element>
  );
  if (!value) return body;
  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>{body}</TooltipTrigger>
        <TooltipContent className="max-w-sm whitespace-pre-wrap break-words">{value}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}