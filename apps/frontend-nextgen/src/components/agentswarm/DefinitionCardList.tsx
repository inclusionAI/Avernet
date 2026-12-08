/**
 * The library as cards: one per stored definition.
 *
 * A card is the only place a saved agent is described, so it carries what a
 * reader needs to decide whether to use it — name, role, instruction, model and
 * whether the YAML is custom or synthesized.
 */
import type { RefObject } from 'react';
import { Pencil, Trash2 } from 'lucide-react';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card } from '@/components/ui/Card';
import { formatRunTimeOrDash } from '@/components/agentswarm/formatRunTime';
import { TruncatedText } from './TruncatedText';
import type { DefinitionDTO } from '@/services/agentswarm/types';

export interface DefinitionCardListProps {
  definitions: DefinitionDTO[];
  highlighted: string;
  highlightedRef: RefObject<HTMLLIElement>;
  onEdit: (definition: DefinitionDTO) => void;
  onDelete: (definition: DefinitionDTO) => void;
}

export function DefinitionCardList({
  definitions,
  highlighted,
  highlightedRef,
  onEdit,
  onDelete,
}: DefinitionCardListProps) {
  return (
        <ul className="m-0 grid list-none grid-cols-1 gap-3 p-0 sm:grid-cols-2 xl:grid-cols-3">
          {definitions.map((definition) => (
            <li
              key={definition.definition_id}
              ref={
                definition.definition_id === highlighted ? highlightedRef : undefined
              }
            >
              <Card
                className={[
                  'flex h-full flex-col',
                  definition.definition_id === highlighted
                    ? 'ring-2 ring-primary ring-offset-2 ring-offset-background'
                    : '',
                ].join(' ')}
              >
                <div className="flex items-start gap-2 px-4 pb-0 pt-3.5">
                  {/* A span, not CardTitle: that one is an <h3>, whose UA heading
                      weight and tracking sat oddly against the 12px field text. */}
                  <TruncatedText
                    text={definition.name}
                    className="min-w-0 flex-1 truncate text-sm font-medium leading-5 text-foreground"
                  />
                  <div className="flex shrink-0 gap-1">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      aria-label={`编辑定义 ${definition.name}`}
                      onClick={() => onEdit(definition)}
                    >
                      <Pencil className="size-3.5" aria-hidden />
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      aria-label={`删除定义 ${definition.name}`}
                      onClick={() => onDelete(definition)}
                    >
                      <Trash2 className="size-3.5 text-destructive" aria-hidden />
                    </Button>
                  </div>
                </div>
                <dl className="m-0 flex flex-col gap-1 px-4 py-3">
                  <div className="flex items-baseline gap-2">
                    <dt className="w-8 shrink-0 text-[11px] font-semibold text-foreground">职责</dt>
                    <dd
                      className="m-0 min-w-0 flex-1 truncate text-xs leading-5 text-foreground"
                      title={definition.role.trim() || undefined}
                    >
                      {definition.role.trim() || '未填写'}
                    </dd>
                  </div>
                  <div className="flex items-baseline gap-2">
                    <dt className="w-8 shrink-0 text-[11px] font-semibold text-foreground">指令</dt>
                    <dd
                      className="m-0 min-w-0 flex-1 truncate text-xs leading-5 text-muted-foreground"
                      title={definition.instructions.trim() || undefined}
                    >
                      {definition.instructions.trim() ||
                        '未填写指令：该 Agent 的人设来自能力配置 YAML。'}
                    </dd>
                  </div>
                </dl>
                <div className="flex flex-wrap items-center gap-1.5 border-t border-divider px-4 py-2.5">
                  <Badge tone={definition.model ? 'primary' : 'outline'}>
                    {definition.model || '跟随默认 Bot'}
                  </Badge>
                  <Badge tone="neutral">{definition.kind === 'bot' ? 'Bot' : definition.kind}</Badge>
                  {definition.manifest_document.trim() ? (
                    <Badge tone="purple">自定义 YAML</Badge>
                  ) : (
                    <Badge tone="outline">合成 SOUL.md</Badge>
                  )}
                  <span className="ml-auto text-[11px] text-muted-foreground">
                    {formatRunTimeOrDash(definition.created_at)}
                  </span>
                </div>
              </Card>
            </li>
          ))}
        </ul>
  );
}
