/**
 * 我的 Agent 库: the stored definitions offered as roster entries.
 *
 * Two columns, matching the library page's cards: a name and a role alone said
 * nothing about what an agent would do, so the model and whether the YAML is
 * custom decide the pick right here.
 */
import { Badge } from '@/components/ui/Badge';
import { Checkbox } from '@/components/ui/Checkbox';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Pagination } from '@/components/ui/Pagination';
import type { DefinitionDTO } from '@/services/agentswarm/types';

import { TruncatedText } from './TruncatedText';

export function LibraryBody({
  definitions,
  total,
  loading,
  error,
  keyword,
  page,
  onKeywordChange,
  onPageChange,
  selected,
  onToggle,
}: {
  definitions: DefinitionDTO[];
  total: number;
  loading: boolean;
  error: string | null;
  keyword: string;
  page: number;
  onKeywordChange: (keyword: string) => void;
  onPageChange: (page: number) => void;
  selected: string[];
  /** Tick or untick a definition by its id. */
  onToggle: (definitionId: string) => void;
}) {
  return (
    <>
      <Input
        aria-label="搜索定义"
        placeholder="按名称搜索定义"
        value={keyword}
        onChange={(event) => onKeywordChange(event.target.value)}
      />
      {error ? (
        <p role="alert" className="m-0 text-xs text-destructive">
          {error}
        </p>
      ) : null}
      {!loading && !definitions.length ? (
        <div className="flex h-96 items-center justify-center">
          <Empty title="定义库是空的" description="先在「我的 Agent 库」新建 Agent 定义，或直接空白创建 Agent。" />
        </div>
      ) : (
        <ul className="m-0 grid h-96 list-none grid-cols-1 content-start gap-2 overflow-y-auto p-0 sm:grid-cols-2">
          {definitions.map((definition) => {
            const checked = selected.includes(definition.definition_id);
            return (
              <li key={definition.definition_id}>
                <label
                  className={[
                    'flex h-full cursor-pointer items-center gap-2.5 rounded-lg border px-3 py-2.5 transition-colors',
                    // Selection is carried by the border and a tint, not by a
                    // ring: the ring added a second outline that fought the
                    // card's own border at this size.
                    checked
                      ? 'border-primary bg-primary/5'
                      : 'border-divider hover:border-border hover:bg-accent',
                  ].join(' ')}
                >
                  <Checkbox
                    className="shrink-0"
                    checked={checked}
                    onCheckedChange={() => onToggle(definition.definition_id)}
                    aria-label={`选择定义 ${definition.name}`}
                  />
                  <span className="flex min-w-0 flex-1 flex-col gap-1">
                    <TruncatedText
                      text={definition.name}
                      className="truncate text-sm font-medium text-foreground"
                    />
                    <TruncatedText
                      text={definition.role}
                      empty="未填写职责"
                      className="line-clamp-2 text-xs leading-4 text-muted-foreground"
                    />
                    <span className="flex flex-wrap items-center gap-1">
                      <Badge tone={definition.model ? 'primary' : 'outline'}>
                        {definition.model || '跟随默认'}
                      </Badge>
                      <Badge tone={definition.manifest_document.trim() ? 'purple' : 'neutral'}>
                        {definition.manifest_document.trim() ? '自定义 YAML' : '合成 SOUL.md'}
                      </Badge>
                    </span>
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      )}
      {!loading && total > 0 ? (
        <Pagination current={page} pageSize={10} total={total} onChange={onPageChange} layout="between" />
      ) : null}
    </>
  );
}