import { Badge } from './primitives';
import { callbackCompensationRunStatusLabel } from '../../models/callbackCompensation';
import { Button } from './primitives';
import { callbackCompensationReason } from '../../models/callbackCompensationErrors';
import type { CallbackCompensationEligibility } from '../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';
import { useEffect, useRef, useState } from 'react';
import { CallbackCompensationTime } from './CallbackCompensationScope';

const labels: Record<CallbackCompensationEligibility, string> = {
  eligible: '可补偿',
  delivered: '已有回调记录',
  review: '需人工核实',
  ineligible: '不符合条件',
};
export function CallbackCompensationPreview({ state }: { state: CallbackCompensationState }) {
  const [filter, setFilter] = useState<CallbackCompensationEligibility | 'all'>('all');
  const preview = state.preview!;
  const eligible = preview.items.filter((item) => item.status === 'eligible');
  const all = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (all.current) all.current.indeterminate = state.selected.length > 0 && state.selected.length < eligible.length;
  }, [state.selected.length, eligible.length]);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-medium">对应数据已生成，请选择补偿记录</h3>
          <p className="mt-1 text-xs text-muted-foreground">
            当前批次 {preview.items.length} 条记录，不是范围总数，尚未发送任何回调。仅可勾选服务端判定为可补偿的终态运行；工作流失败或取消不等于通知发送失败。
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={state.modifyRange}>
          修改范围
        </Button>
      </div>
      {state.previewRange?.from && state.previewRange.to ? (
        <CallbackCompensationTime from={state.previewRange.from} to={state.previewRange.to} />
      ) : (
        <p className="rounded-lg bg-muted p-3 text-xs text-muted-foreground">
          运行 ID 范围：{state.previewRange?.flowIds?.length ?? 0} 个指定运行（不按时间范围筛选）
        </p>
      )}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {(Object.keys(labels) as CallbackCompensationEligibility[]).map((key) => (
          <div
            key={key}
            className={`flex items-center gap-3 rounded-lg border p-4 ${
              key === 'eligible' ? 'border-primary/20 bg-primary/5' : 'border-border bg-card'
            }`}
          >
            <strong className={`text-2xl tabular-nums ${key === 'eligible' ? 'text-primary' : 'text-foreground'}`}>
              {preview.summary[key]}
            </strong>
            <span className="text-xs text-muted-foreground">{labels[key]}</span>
          </div>
        ))}
      </div>
      <div className="overflow-hidden rounded-xl border border-border bg-card">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-3">
          <div className="flex flex-wrap gap-1" aria-label="预览状态筛选">
            {(['all', ...Object.keys(labels)] as const).map((value) => (
              <Button
                key={value}
                size="sm"
                variant={filter === value ? 'default' : 'ghost'}
                aria-pressed={filter === value}
                onClick={() => setFilter(value as typeof filter)}
              >
                {value === 'all' ? '全部' : labels[value as CallbackCompensationEligibility]}
              </Button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            <label className="flex items-center gap-2">
              <input ref={all} type="checkbox" aria-label="全选可补偿记录" className="accent-primary"
                checked={eligible.length > 0 && state.selected.length === eligible.length}
                disabled={!eligible.length || !state.executionReady || state.expired || !!state.busy}
                onChange={(event) => state.selectAll(event.target.checked)} />
              全选可补偿记录（{eligible.length} 条）
            </label>
            <p>已选择 {state.selected.length} 项</p>
          </div>
        </div>
        <div role="region" aria-label="补偿预览明细" tabIndex={0} className="overflow-x-auto focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
          <table className="w-full min-w-[650px] text-left text-xs">
            <thead className="bg-muted text-muted-foreground">
              <tr>
                <th className="p-3">
                  <span className="sr-only">选择</span>
                </th>
                <th className="p-3 font-medium">运行 ID</th>
                <th className="p-3 font-medium">工作流状态</th>
                <th className="p-3 font-medium">目标事件</th>
                <th className="p-3 font-medium">资格</th>
                <th className="p-3 font-medium">服务端判断原因</th>
              </tr>
            </thead>
            <tbody>
              {preview.items
                .filter((item) => filter === 'all' || item.status === filter)
                .map((item) => (
                  <tr
                    key={item.itemId}
                    className={`border-t border-border ${state.selected.includes(item.itemId) ? 'bg-primary/5' : ''}`}
                  >
                    <td className="p-3 align-top">
                      <input
                        type="checkbox"
                        aria-label={`选择 ${item.flowId}`}
                        className="accent-primary"
                        checked={state.selected.includes(item.itemId)}
                        disabled={item.status !== 'eligible' || !state.executionReady || state.expired || !!state.busy}
                        onChange={(event) => state.select(item.itemId, event.target.checked)}
                      />
                    </td>
                    <td className="max-w-64 break-all p-3 align-top font-mono">{item.flowId}</td>
                    <td className="p-3 align-top">{callbackCompensationRunStatusLabel(item.runStatus)}</td>
                    <td className="p-3 align-top font-mono">{item.notifyEvent ?? '服务端未提供'}</td>
                    <td className="p-3 align-top">
                      <Badge
                        tone={item.status === 'eligible' ? 'primary' : item.status === 'review' ? 'warning' : 'neutral'}
                      >
                        {labels[item.status]}
                      </Badge>
                    </td>
                    <td className="max-w-lg p-3 align-top">
                      <ul className="space-y-1 leading-5 text-muted-foreground">
                        {item.reasons.map((reason, index) => (
                          <li key={index}>{callbackCompensationReason(reason)}</li>
                        ))}
                      </ul>
                      {item.payload !== null && (
                        <details className="mt-2">
                          <summary className="cursor-pointer text-primary">查看脱敏 payload</summary>
                          <p className="my-2 text-[11px] text-muted-foreground">
                            仅展示服务端脱敏内容，不构造可投递请求。
                          </p>
                          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-muted p-3 font-mono text-[11px]">
                            {JSON.stringify(item.payload, null, 2)}
                          </pre>
                        </details>
                      )}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
        {!preview.items.length && <p className="p-10 text-center text-xs text-muted-foreground">所选范围没有预览项</p>}
      </div>
      <p className="text-xs text-muted-foreground">
        预览有效期至 {new Date(preview.expiresAt).toLocaleString()}；已有回调记录、需核实或不符合条件的项不可补发。
      </p>
      {state.expired && (
        <p role="alert" className="text-xs text-destructive">
          预览已过期，请修改范围后重新预览；结果未知项不会重发。
        </p>
      )}
      <p role="status" className="text-xs leading-6 text-muted-foreground">
        {state.busy === 'preview' ? '正在加载对应数据预览；不会发送回调。' : preview.nextCursor
          ? '后续仍有预览数据，可分批多次处理；下一批会清空当前选择，不会自动补偿。'
          : '当前范围的预览已到末批；执行后可按同一范围重新预览，以现有回调日志重新判断。'}
      </p>
      <div className="flex flex-wrap justify-end gap-2">
        {preview.nextCursor && <Button variant="outline" disabled={!state.canPreview || !!state.busy} onClick={state.nextPreview}>下一批</Button>}
        <Button
          disabled={!state.executionReady || state.expired || !state.selected.length || !!state.busy}
          onClick={state.confirm}
        >
          下一步：确认补偿
        </Button>
      </div>
    </div>
  );
}
