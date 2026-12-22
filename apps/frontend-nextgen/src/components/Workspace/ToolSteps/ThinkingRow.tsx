import { Button } from '@/components/ui';
import { cn } from '@/utils/cn';
import { Brain, ChevronRight } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

/** Same delay as the tool-steps view so the whole process folds together. */
const COLLAPSE_DELAY_MS = 800;

interface ThinkingBlockLike {
  content?: string;
  isLoading?: boolean;
}

interface ThinkingRowProps {
  block: ThinkingBlockLike;
}

/**
 * Thinking row shown as one line of the reply process: expanded while the answer streams,
 * folded once streaming ends unless the reader toggled it. History starts folded.
 */
export function ThinkingRow({ block }: ThinkingRowProps) {
  const streaming = Boolean(block.isLoading);
  const userToggled = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const [expanded, setExpanded] = useState(streaming);

  useEffect(() => {
    if (streaming) {
      if (!userToggled.current) setExpanded(true);
      return;
    }
    if (userToggled.current) return;
    timer.current = window.setTimeout(() => {
      if (!userToggled.current) setExpanded(false);
    }, COLLAPSE_DELAY_MS);
    return () => {
      if (timer.current !== undefined) window.clearTimeout(timer.current);
    };
  }, [streaming]);

  useEffect(() => () => {
    if (timer.current !== undefined) window.clearTimeout(timer.current);
  }, []);

  return (
    <div className="my-1" data-testid="thinking-row">
      <Button
        type="button"
        variant="ghost"
        className="h-auto gap-2 rounded-md px-1.5 py-0.5 text-[13px] font-normal text-muted-foreground"
        onClick={() => {
          userToggled.current = true;
          setExpanded((value) => !value);
        }}
        aria-expanded={expanded}
      >
        <span aria-hidden="true" className="flex w-4 shrink-0 justify-center text-muted-foreground">
          {streaming ? (
            <span className="inline-block size-3 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-primary" />
          ) : (
            <Brain size={14} strokeWidth={1.75} />
          )}
        </span>
        <span>{streaming ? '深度思考中…' : '深度思考'}</span>
        <ChevronRight size={14} strokeWidth={1.75} aria-hidden="true" className={cn('shrink-0 text-muted-foreground transition-transform', expanded && 'rotate-90')} />
      </Button>
      {expanded && Boolean(block.content) && (
        <div className="my-1 ml-6 whitespace-pre-wrap border-l border-border pl-3 text-xs leading-relaxed text-muted-foreground">
          {block.content}
        </div>
      )}
    </div>
  );
}
