import { Badge } from '@/components/ui';
import type { TodoRecord, TodoStatusHistory } from '@/domain/todos/models';
import { TODO_STATUS_CLASS, TODO_STATUS_LABEL } from '@/domain/todos/status';
import { cn } from '@/utils/cn';
import { TodoDetailItem } from './TodoDetailPrimitives';

interface TodoDetailSidebarProps {
  todo: TodoRecord;
  currentSpaceName?: string;
  statusHistory?: TodoStatusHistory[];
}

function formatDateTime(value?: string): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

function sourceName(todo: TodoRecord): string {
  return todo.sourceType === 'dima' ? 'Dima 导入' : '手动创建';
}

function completionSourceName(value?: string): string {
  if (value === 'product_event') return '低码完成事件';
  if (value === 'platform_received') return '平台接收时间兜底';
  if (value === 'manual') return '人工验收';
  return '—';
}

function triggerSourceName(value: string): string {
  if (value === 'product_state_sync') return '产品状态同步';
  if (value === 'manual_acceptance') return '人工验收';
  if (value === 'stage_outcome') return '阶段完成';
  if (value === 'resume') return '恢复执行';
  if (value === 'cancel') return '取消';
  return value;
}

export function TodoDetailSidebar({ todo, currentSpaceName, statusHistory = [] }: TodoDetailSidebarProps) {
  const executorName = todo.templateId
    ? todo.templateName || todo.templateId
    : todo.botName || todo.botId;

  return (
    <aside className="w-full shrink-0 lg:w-64" aria-label="待办详情">
      <div className="sticky top-6 rounded-xl border border-border bg-card p-4">
        <h2 className="m-0 mb-3 text-sm font-semibold text-foreground">详情</h2>
        <div className="space-y-2.5">
          <TodoDetailItem
            label="状态"
            value={
              <Badge className={cn('border-0 px-1.5 py-0.5 text-[10px]', TODO_STATUS_CLASS[todo.status])}>
                {TODO_STATUS_LABEL[todo.status]}
              </Badge>
            }
          />
          <TodoDetailItem label="执行方" value={executorName} />
          <TodoDetailItem label="负责人" value={todo.ownerName || todo.ownerId || '—'} />
          <TodoDetailItem label="当前空间" value={currentSpaceName || `空间 ${todo.spaceId}`} />
          <TodoDetailItem label="创建方式" value={sourceName(todo)} />
          <TodoDetailItem label="创建时间" value={formatDateTime(todo.createdAt)} />
          <TodoDetailItem label="完成时间" value={formatDateTime(todo.completedAt)} />
          <TodoDetailItem label="完成同步时间" value={formatDateTime(todo.completionSyncedAt)} />
          <TodoDetailItem label="完成时间来源" value={completionSourceName(todo.completionSource)} />
          <TodoDetailItem label="更新时间" value={formatDateTime(todo.updatedAt)} />
        </div>
        {statusHistory.length > 0 ? (
          <div className="mt-4 border-t border-border pt-3">
            <h3 className="m-0 mb-2 text-xs font-semibold text-foreground">状态历史</h3>
            <ol className="m-0 list-none space-y-2 p-0">
              {statusHistory
                .slice()
                .reverse()
                .slice(0, 6)
                .map((entry) => (
                  <li key={entry.historyId} className="text-[11px] leading-5 text-muted-foreground">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-foreground">
                        {TODO_STATUS_LABEL[entry.toStatus]}
                      </span>
                      <span>
                        {entry.occurredAt
                          ? `事件 ${formatDateTime(entry.occurredAt)}`
                          : '事件 —'}
                      </span>
                    </div>
                    <div>
                      {triggerSourceName(entry.triggerSource)}
                      {entry.completionSource ? ` · ${completionSourceName(entry.completionSource)}` : ''}
                    </div>
                    <div>同步：{formatDateTime(entry.syncedAt)}</div>
                    {entry.completedAt ? <div>完成：{formatDateTime(entry.completedAt)}</div> : null}
                  </li>
                ))}
            </ol>
          </div>
        ) : null}
      </div>
    </aside>
  );
}
