import { Badge } from '@/components/ui';
import type { TodoRecord } from '@/domain/todos/models';
import { TODO_STATUS_CLASS, TODO_STATUS_LABEL } from '@/domain/todos/status';
import { cn } from '@/utils/cn';
import { ExternalLink } from 'lucide-react';
import { TodoDetailItem } from './TodoDetailPrimitives';

interface TodoDetailSidebarProps {
  todo: TodoRecord;
  currentSpaceName?: string;
}

function formatDateTime(value?: string): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

function sourceName(todo: TodoRecord): string {
  if (todo.sourceType !== 'dima') return '手动创建';
  return todo.sourceImportMode === 'automatic' ? 'Dima 自动导入' : 'Dima 手动导入';
}

/** Only http(s) links are rendered; historical rows without a usable URL stay hidden. */
function dimaSourceUrl(todo: TodoRecord): string | undefined {
  if (todo.sourceType !== 'dima') return undefined;
  const url = todo.sourceUrl?.trim();
  return url && /^https?:\/\//i.test(url) ? url : undefined;
}

function sourceParticipantNames(todo: TodoRecord): string[] {
  if (todo.sourceType !== 'dima') return [];
  const raw = todo.sourceMetadata?.participants_json;
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .map((participant) => {
        if (!participant || typeof participant !== 'object') return '';
        const record = participant as Record<string, unknown>;
        const name = typeof record.user_name === 'string' ? record.user_name.trim() : '';
        if (name) return name;
        return typeof record.user_id === 'string' ? record.user_id : '';
      })
      .filter(Boolean);
  } catch {
    return [];
  }
}

export function TodoDetailSidebar({ todo, currentSpaceName }: TodoDetailSidebarProps) {
  const executorName = todo.mode === 'platform_auto' ? '平台代理' : todo.templateId
    ? todo.templateName || todo.templateId
    : todo.botName || todo.botId;
  const participantNames = sourceParticipantNames(todo);
  const dimaSource = dimaSourceUrl(todo);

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
          {participantNames.length > 0 ? (
            <TodoDetailItem label="参与人" value={participantNames.join('、')} />
          ) : null}
          <TodoDetailItem label="当前空间" value={currentSpaceName || `空间 ${todo.spaceId}`} />
          <TodoDetailItem label="创建方式" value={sourceName(todo)} />
          {dimaSource ? (
            <TodoDetailItem
              label="Dima 来源"
              value={
                <a
                  href={dimaSource}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-primary underline underline-offset-2 hover:no-underline"
                >
                  查看 Dima 工作项
                  <ExternalLink className="size-3" aria-hidden />
                </a>
              }
            />
          ) : null}
          <TodoDetailItem label="创建时间" value={formatDateTime(todo.createdAt)} />
          <TodoDetailItem label="完成时间" value={formatDateTime(todo.completedAt)} />
          <TodoDetailItem label="更新时间" value={formatDateTime(todo.updatedAt)} />
        </div>
      </div>
    </aside>
  );
}
