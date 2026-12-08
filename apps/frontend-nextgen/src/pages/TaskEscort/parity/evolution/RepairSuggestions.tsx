import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Textarea } from '@/components/ui/Textarea';
import { snapshotLabel, statusLabels } from '@/domain/taskEscortParity/evolution';
import type { VersionScope } from '@/domain/taskEscortParity/evolutionTypes';
import type { RepairGenerationInput, RepairItem } from '@/domain/taskEscortParity/repairTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useTaskEscortEvolutionRead } from '@/hooks/taskEscortParity/useTaskEscortEvolution';
import { useTaskEscortRepairCandidates } from '@/hooks/taskEscortParity/useTaskEscortRepair';
import { repairService } from '@/services/taskEscortParity/repairService';
import { useCallback, useEffect, useState } from 'react';
import { JsonDetails, NoData, ReadPager, ReadSelect, ReadState } from './ReadPrimitives';
import {
  canSelectRepair,
  generationBlocker,
  GenerationRecovery,
  generationTarget,
  type RepairGeneration,
  type SelectableRepairItem,
} from './RepairGeneration';

const MAX_INSTRUCTIONS_CHARS = 20_000; // Existing workflow-repair/v2 selection contract.
const summaryOf = (item: RepairItem) =>
  typeof item.proposal?.summary === 'string' ? item.proposal.summary : item.instruction || item.itemId;

function SuggestionItem({
  context,
  item,
  preview,
  onOpen,
  checked,
  disabled,
  onToggle,
}: {
  context: TaskEscortParityContext;
  item: RepairItem;
  preview: boolean;
  onOpen?: () => void;
  checked: boolean;
  disabled: boolean;
  onToggle?: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const read = useCallback(
    (signal: AbortSignal) => repairService.item(context.workflowId, item.itemId, context.userId!, signal),
    [context.workflowId, context.userId, item.itemId],
  );
  const detail = useTaskEscortEvolutionRead(context, `repair-original:${item.itemId}`, read, expanded);
  return (
    <article className="space-y-2 rounded-lg border border-border bg-card p-3">
      <div className="flex items-start gap-2">
        {onToggle && (
          <Input
            type="checkbox"
            className="mt-1 h-4 w-4 shrink-0"
            aria-label={`选择建议 ${item.itemId}`}
            checked={checked}
            disabled={disabled}
            onChange={onToggle}
          />
        )}
        <div className="min-w-0 flex-1">
          <p className="whitespace-pre-wrap break-words text-sm">{summaryOf(item)}</p>
          <p className="mt-1 break-all text-xs text-muted-foreground">
            {statusLabels[item.state ?? ''] ?? item.state ?? '状态未知'} · {item.itemId}
            {item.sourceAvailable === false ? ' · 来源不可用' : ''}
            {onToggle && !/^[a-f0-9]{64}$/.test(item.selectionDigest ?? '') ? ' · 无可核对的原始建议版本' : ''}
          </p>
        </div>
      </div>
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">建议来源（与聚合摘要独立）</summary>
        <pre className="mt-2 whitespace-pre-wrap break-all">{JSON.stringify(item.sources, null, 2)}</pre>
        {item.readSummary && <JsonDetails label="有界来源范围" value={item.readSummary} />}
      </details>
      <Button size="sm" variant="outline" onClick={() => (preview ? onOpen?.() : setExpanded(!expanded))}>
        查看修改与依据
      </Button>
      {expanded && (
        <>
          <ReadState {...detail} />
          {detail.data && (
            <>
              <JsonDetails
                label="原始修改内容"
                value={{ proposal: detail.data.proposal, instruction: detail.data.instruction }}
                open
              />
              <JsonDetails
                label="完整判断依据与来源"
                value={{ sources: detail.data.sources, context: detail.data.context }}
                open
              />
            </>
          )}
        </>
      )}
    </article>
  );
}

export function RepairSuggestions({
  context,
  signature,
  includeHistorical,
  versionScope = 'current',
  snapshotKey,
  preview = false,
  onOpen,
  generation,
  canEdit = false,
  initialState = 'all',
}: {
  context: TaskEscortParityContext;
  signature?: string;
  includeHistorical: boolean;
  versionScope?: VersionScope;
  snapshotKey?: string;
  preview?: boolean;
  onOpen?: () => void;
  generation?: RepairGeneration;
  canEdit?: boolean;
  initialState?: 'pending' | 'all';
}) {
  const [page, setPage] = useState(1),
    [state, setState] = useState<string>(initialState);
  const [instructions, setInstructions] = useState('');
  const [selection, setSelection] = useState<{ key: string; items: SelectableRepairItem[] } | null>(null);
  const [validation, setValidation] = useState('');
  const [selectionCleared, setSelectionCleared] = useState(false);
  const result = useTaskEscortRepairCandidates(context, {
    versionScope,
    ...(snapshotKey !== undefined ? { snapshotKey } : {}),
    state,
    page,
    pageSize: 20,
    includeHistorical,
    includeTasks: false,
    ...(signature ? { signature } : {}),
  });
  const data = result.data;
  const target = generationTarget(data);
  const blocker = generationBlocker(data, canEdit);
  const selectionKey = data && JSON.stringify([data.inputDigest, target, data.includeHistorical]);
  const selectionChanged = !!selection && !!selectionKey && selection.key !== selectionKey;
  const selected = selection && selection.key === selectionKey ? selection.items : [];
  const selectable = !!generation && !!data && !blocker && generation.canCreate(target);
  const maxItems = data?.limits?.maxItems ?? 0;
  // Candidate cards can fold duplicate proposals; only explicit original IDs may be submitted.
  const cards = data?.items ?? [];
  const originals = generation
    ? [
        ...new Map(
          cards.flatMap((card) =>
            (card.aggregation?.originals ?? [card])
              .filter((item) => !signature || !card.aggregation || item.context?.signature === signature)
              .map((item) => [item.itemId, item] as const),
          ),
        ).values(),
      ]
    : cards;
  const unavailableSelection =
    !!data &&
    selected.some((item) => {
      const current = originals.find((row) => row.itemId === item.itemId);
      return current && (!canSelectRepair(current) || current.selectionDigest !== item.selectionDigest);
    });

  useEffect(() => {
    if (!selectionChanged) return;
    setSelection(null);
    setSelectionCleared(true);
  }, [selectionChanged]);

  function toggle(item: RepairItem) {
    if (!selectable || !selectionKey || !canSelectRepair(item)) return;
    setValidation('');
    setSelectionCleared(false);
    generation?.clearMessage();
    setSelection((old) => {
      const items = old?.key === selectionKey ? old.items : [];
      const checked = items.some((row) => row.itemId === item.itemId);
      return {
        key: selectionKey,
        items: checked
          ? items.filter((row) => row.itemId !== item.itemId)
          : items.length < maxItems
          ? [...items, item]
          : items,
      };
    });
  }

  function submit() {
    if (
      !generation ||
      !selectable ||
      !data ||
      !target ||
      !selected.length ||
      unavailableSelection ||
      selected.length > maxItems
    )
      return;
    const input: RepairGenerationInput = {
      workflowId: context.workflowId,
      itemIds: selected.map((item) => item.itemId),
      inputDigest: data.inputDigest,
      instructions,
      requestId:
        globalThis.crypto.randomUUID?.() ??
        Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (byte) =>
          byte.toString(16).padStart(2, '0'),
        ).join(''),
      includeHistorical: data.includeHistorical,
      ...target,
      selection: Object.fromEntries(selected.map((item) => [item.itemId, item.selectionDigest])),
    };
    if (new Blob([JSON.stringify(input)]).size > data.limits.maxRequestBytes) {
      setValidation('请求内容过大，请缩短修复要求或减少所选建议。');
      return;
    }
    setValidation('');
    generation.create(
      input,
      `${context.workflow?.title || context.workflowId} · ${snapshotLabel(data.activeSnapshot)}`,
    );
  }

  return (
    <section aria-label={preview ? '本问题修复建议预览' : '选择修复建议'} className="space-y-3">
      <ReadState {...result} />
      {result.data && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-sm font-medium">
              {preview ? '修复建议' : signature ? '此问题的修复建议' : '全部修复建议'} · 共 {result.data.page.total} 条
              {generation && originals.length !== cards.length ? '（本页按原始建议展开）' : ''}
            </h4>
            {!preview && (
              <ReadSelect
                label="建议状态"
                value={state}
                onChange={(v) => {
                  setState(v);
                  setPage(1);
                }}
                options={['all', 'pending', 'processing', 'awaiting_verification', 'closed', 'no_action'].map((v) => ({
                  value: v,
                  label: v === 'all' ? '全部状态' : statusLabels[v] ?? v,
                }))}
              />
            )}
          </div>
          {!originals.length && (
            <NoData
              text={
                target &&
                !signature &&
                versionScope === 'current' &&
                state === 'pending' &&
                result.data.page.total === 0
                  ? '当前生效部署暂无待处理的修复建议'
                  : '暂无修复建议，等待更多证据或人工判断'
              }
            />
          )}
          {(preview ? originals.slice(0, 3) : originals).map((item) => (
            <SuggestionItem
              key={`${result.data!.inputDigest}:${item.itemId}:${item.contentRevision}:${item.stateVersion}`}
              context={context}
              item={item}
              preview={preview}
              onOpen={onOpen}
              checked={selected.some((row) => row.itemId === item.itemId)}
              disabled={
                !selectable ||
                !canSelectRepair(item) ||
                (selected.length >= maxItems && !selected.some((row) => row.itemId === item.itemId))
              }
              onToggle={generation ? () => toggle(item) : undefined}
            />
          ))}
          {preview ? (
            <Button variant="outline" size="sm" onClick={onOpen}>
              查看此问题全部建议
            </Button>
          ) : (
            <ReadPager
              label="建议"
              page={page}
              totalPages={result.data.page.totalPages}
              total={result.data.page.total}
              onChange={setPage}
            />
          )}
        </>
      )}
      {generation && (
        <section aria-label="生成优化任务" className="space-y-3 rounded-lg border border-border bg-muted/40 p-3">
          <p className="text-xs text-muted-foreground">
            当前目标：{snapshotLabel(data?.activeSnapshot)}。仅生成可审阅草稿，不会应用、发布或启动试运行。
          </p>
          {(selectionChanged || selectionCleared) && (
            <p role="status" className="text-xs">
              建议来源或目标已变化，请重新选择。
            </p>
          )}
          {unavailableSelection && (
            <p role="alert" className="text-xs">
              部分已选建议已不可用，请移除后再提交。
            </p>
          )}
          <details className="space-y-1 text-xs">
            <summary className="cursor-pointer">已选 {selected.length} 条建议</summary>
            <ul className="max-h-40 space-y-2 overflow-y-auto">
              {selected.map((item) => (
                <li key={item.itemId} className="flex items-center justify-between gap-2">
                  <span className="break-all">
                    {summaryOf(item)} · {item.itemId}
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`移除建议 ${item.itemId}`}
                    disabled={!selectable}
                    onClick={() =>
                      setSelection({ key: selectionKey!, items: selected.filter((v) => v.itemId !== item.itemId) })
                    }
                  >
                    移除
                  </Button>
                </li>
              ))}
            </ul>
          </details>
          <label className="grid gap-1 text-xs">
            修复要求（选填）
            <Textarea
              value={instructions}
              maxLength={MAX_INSTRUCTIONS_CHARS}
              disabled={!selectable}
              onChange={(event) => {
                setInstructions(event.target.value);
                setValidation('');
              }}
            />
          </label>
          {blocker && <p className="text-xs text-muted-foreground">{blocker}</p>}
          {validation && (
            <p role="alert" className="text-xs text-destructive">
              {validation}
            </p>
          )}
          <GenerationRecovery generation={generation} canEdit={canEdit} retryTarget={blocker ? null : target} />
          <div className="flex flex-wrap gap-2">
            {!generation.busy && generation.message && (
              <Button variant="outline" size="sm" onClick={result.refresh}>
                刷新建议
              </Button>
            )}
            <Button
              size="sm"
              onClick={submit}
              disabled={!selectable || !selected.length || unavailableSelection || selected.length > maxItems}
            >
              确认生成优化任务
            </Button>
          </div>
        </section>
      )}
    </section>
  );
}
