import { useState } from 'react';
import { Button } from '@/components/ui/Button';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { CodeBlock } from '@/components/agentswarm/CodeBlock';

/**
 * A collapsed block of payload, shown verbatim once opened.
 *
 * The run log holds one of these per dispatch. Showing them expanded turns ten
 * agents into a wall of payloads, so each starts closed and the log reads as a
 * sequence; opening one shows the text as it was written.
 *
 * Both payloads render the same way — a monospaced block with a copy action —
 * because both are data a reader takes elsewhere: an instruction is text, an
 * output is JSON, and neither should have its punctuation reinterpreted as
 * formatting.
 */
export interface QuoteDisclosureProps {
  label: string;
  /** Shown next to the label while closed, e.g. a one-line preview. */
  preview?: string;
  value: string;
  tone?: 'default' | 'muted';
}

export function QuoteDisclosure({
  label,
  preview,
  value,
  tone = 'default',
}: QuoteDisclosureProps) {
  const [open, setOpen] = useState(false);

  return (
    <div className="flex min-w-0 flex-col">
      {/* The trigger is a fixed single row: chevron and label keep their width,
          and only the preview may shrink. Before this, `flex-wrap` plus
          `self-start` let a long instruction grow the button past the card and
          push the chevron out of place — the row then read as a mangled line
          instead of "◁ 指令 <first line>". `min-w-0` on the preview is what
          actually permits truncation: without it a flex item refuses to go
          below its content width. */}
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
        className="h-auto w-full min-w-0 max-w-full items-center justify-start gap-1 px-1 py-0.5 text-left text-[11px] text-muted-foreground hover:text-foreground"
      >
        {open ? (
          <ChevronDown className="size-3 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="size-3 shrink-0" aria-hidden />
        )}
        <span className="shrink-0 font-medium">{label}</span>
        {!open && preview ? (
          <span className="min-w-0 flex-1 truncate text-muted-foreground/80">{preview}</span>
        ) : null}
      </Button>
      {/* One block for both payloads. An instruction and an output are both data
          on this page — one is text, the other JSON — and both are things a
          reader takes elsewhere. Rendering each as a monospaced block keeps their
          whitespace exact and gives each the same copy action; a Markdown render
          of the instruction turned its own punctuation into formatting, which
          made the two kinds of row look like different features. */}
      {open ? (
        <div
          className={[
            // `min-w-0` lets the block shrink inside the card and scroll its own
            // overflow; the left rule stands in for the quote marker the row had
            // before, so an expanded row still reads as quoted payload.
            'mt-1 flex w-full min-w-0 flex-col border-l-[3px] border-border py-1 pl-4 pr-1',
            tone === 'muted' ? 'text-muted-foreground' : '',
          ].join(' ')}
        >
          <CodeBlock value={value} maxHeight="16rem" />
        </div>
      ) : null}
    </div>
  );
}