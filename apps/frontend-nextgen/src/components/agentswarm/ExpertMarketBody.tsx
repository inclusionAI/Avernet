/**
 * 专家市场: the experts in the caller's catalogue, as the add dialog lists them.
 *
 * The counterpart of `MyBotsBody`. An expert contributes no body of its own — it
 * is exported at submit — so a row carries what decides the pick (name, category)
 * and the state of the export taken when it was ticked.
 *
 * Unlike a Bot, an expert has no owner and no lifecycle state to filter on: the
 * catalogue is already scoped to what this caller may see, so a row that reaches
 * here is selectable and the only thing that can block the add is its export.
 */
import { useEffect, useState } from 'react';

import { Badge } from '@/components/ui/Badge';
import { Checkbox } from '@/components/ui/Checkbox';
import { Empty } from '@/components/ui/Empty';
import { Pagination } from '@/components/ui/Pagination';
import type { ExpertSummary } from '@/domain/expertMarket';
import type { BotExportMap } from '@/domain/agentswarm/botExport';
import { listExperts } from '@/services/expertMarketService';

import { TruncatedText } from './TruncatedText';

export const EXPERTS_PER_PAGE = 10;

export function ExpertMarketBody({
  exports,
  selected,
  page,
  onPageChange,
  onToggle,
  onLoaded,
}: {
  exports: BotExportMap;
  selected: string[];
  page: number;
  onPageChange: (page: number) => void;
  /** Tick or untick a row; the caller starts its export on the tick. */
  onToggle: (expertId: string, checking: boolean) => void;
  /**
   * The rows now on screen. The caller keeps this because a tick only carries an
   * id, and building the roster entry needs the expert's own name — which lives
   * here, not in the id.
   */
  onLoaded?: (experts: ExpertSummary[]) => void;
}) {
  const [experts, setExperts] = useState<ExpertSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    listExperts(
      { keyword: '', category: '', sort: 'hot', page_num: page, page_size: EXPERTS_PER_PAGE },
      controller.signal,
    )
      .then((result) => {
        if (cancelled) return;
        setExperts(result.items);
        setTotal(result.total);
        onLoaded?.(result.items);
      })
      .catch((failure: unknown) => {
        if (cancelled) return;
        setError(failure instanceof Error ? failure.message : String(failure));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [page, onLoaded]);

  if (error) {
    return (
      <p role="alert" className="m-0 text-xs text-destructive">
        {error}
      </p>
    );
  }

  if (!loading && !experts.length) {
    return (
      <div className="flex h-96 items-center justify-center">
        <Empty
          title="没有可选的专家"
          description="专家市场是平台维护的专家模板集合。选择一位专家，本次运行会用它的身份定义创建一个 Agent。"
        />
      </div>
    );
  }

  return (
    <>
      <ul className="m-0 grid max-h-96 list-none grid-cols-1 content-start gap-2 overflow-y-auto p-0 sm:grid-cols-2">
        {experts.map((expert) => {
          const checked = selected.includes(expert.expert_id);
          const exported = exports[expert.expert_id];
          return (
            <li key={expert.expert_id} className="rounded-lg border p-3">
              <label className="flex items-start gap-2">
                <Checkbox
                  checked={checked}
                  onCheckedChange={(next) => onToggle(expert.expert_id, next)}
                  aria-label={`选择专家 ${expert.name}`}
                />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2">
                    <TruncatedText text={expert.name} />
                    {expert.category ? <Badge tone="neutral">{expert.category}</Badge> : null}
                  </span>
                  <span className="mt-1 block text-xs text-muted-foreground">
                    <TruncatedText text={expert.description} empty="—" />
                  </span>
                  {checked && exported?.status === 'loading' ? (
                    <span className="mt-1 block text-xs text-muted-foreground">正在导出配置…</span>
                  ) : null}
                  {checked && exported?.status === 'error' ? (
                    <span role="alert" className="mt-1 block text-xs text-destructive">
                      {exported.message}
                    </span>
                  ) : null}
                </span>
              </label>
            </li>
          );
        })}
      </ul>
      <Pagination
        current={page}
        pageSize={EXPERTS_PER_PAGE}
        total={total}
        onChange={onPageChange}
      />
    </>
  );
}