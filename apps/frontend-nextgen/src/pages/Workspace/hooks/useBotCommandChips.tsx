import type { ConversationComposerValue } from '@/capabilities/conversationComposer';
import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { X } from 'lucide-react';
import { useCallback, useLayoutEffect, useRef, useState } from 'react';

export type CommandKind = 'skill' | 'mcp' | 'cli';
type Composer = Pick<ConversationComposerValue, 'header' | 'onSend'>;
interface Chip {
  kind: CommandKind;
  id: string;
  name: string;
}

export function useBotCommandChips(scope: string) {
  const [selected, setSelected] = useState<Chip[]>([]);
  const currentScope = useRef(scope);
  useLayoutEffect(() => {
    currentScope.current = scope;
    setSelected([]);
  }, [scope]);
  const select = useCallback((chip: Chip) => {
    // Sender defers selection to the next tick, possibly after a session switch.
    if (!scope || currentScope.current !== scope) return;
    setSelected((prev) => prev.some((item) => item.id === chip.id) ? prev : [...prev, chip]);
  }, [scope]);

  const decorate = ({ header, onSend }: Composer): Composer => {
    if (!selected.length) return { header, onSend };
    return {
      header: (
        <>
          {header}
          <div className="flex flex-wrap gap-1.5 px-2 py-1" aria-label="本条消息使用的命令">
            <TooltipProvider delayDuration={300}>
              {selected.map(({ kind, id, name }) => (
                <span key={id} className="inline-flex max-w-full items-center gap-1 rounded-md border border-primary/20 bg-primary/5 px-2 py-0.5 text-xs text-primary">
                  <span className="opacity-60">/{kind}</span>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <span className="truncate">{name}</span>
                    </TooltipTrigger>
                    <TooltipContent>{name}</TooltipContent>
                  </Tooltip>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`移除 /${kind} ${name}`}
                    className="size-3 shrink-0 rounded p-0 hover:bg-primary/10 hover:text-current"
                    onClick={() => setSelected((prev) => prev.filter((item) => item.id !== id))}
                  >
                    <X className="size-3" />
                  </Button>
                </span>
              ))}
            </TooltipProvider>
          </div>
        </>
      ),
      onSend: (content, context) => {
        const prefix = selected.map(({ kind, name }) =>
          kind === 'skill' ? `/${name}` : `请使用 ${name} ${kind.toUpperCase()} 进行：`,
        ).join(' ') + ' ';
        onSend(prefix + content, context?.resolvedContent !== undefined
          ? { ...context, resolvedContent: prefix + context.resolvedContent } : context);
        setSelected([]);
      },
    };
  };
  return { select, decorate };
}
