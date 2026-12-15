import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Spin } from '@/components/ui/Spin';
import type { useWorkflowCreation } from '@/hooks/taskEscortParity/useWorkflowCreation';
import { useId } from 'react';

type Props = Pick<ReturnType<typeof useWorkflowCreation>, 'form' | 'update' | 'formLocked' | 'bots' | 'botSelectionInvalid'>;

/** Shared grant target row for all creation modes; identity and membership are owned by the hook. */
export function WorkflowCreationPermissions({ form, update, formLocked, bots, botSelectionInvalid }: Props) {
  const ownerId = useId();
  const botId = useId();
  const hintId = useId();
  const unavailableId = useId();
  const selected = bots.options.find((bot) => bot.id === form.botId);
  return (
    <section aria-label="新工作流默认权限" className="space-y-2 border-t border-input pt-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <label htmlFor={ownerId} className="text-xs font-medium">
            工号 <span aria-hidden className="text-destructive">*</span>
          </label>
          <Input
            id={ownerId}
            value={form.botOwnerId}
            required
            disabled={formLocked}
            aria-describedby={hintId}
            placeholder="请输入授权工号"
            onChange={(event) => update({ botOwnerId: event.target.value })}
          />
        </div>
        <div className="space-y-1.5">
          <label htmlFor={botId} className="text-xs font-medium">
            当前空间 Bot <span aria-hidden className="text-destructive">*</span>
          </label>
          <Select
            value={botSelectionInvalid && !formLocked ? '' : form.botId}
            required
            disabled={formLocked || bots.loading || !bots.ready || !!bots.error || !bots.options.length}
            onValueChange={(value) => update({ botId: value })}
          >
            <SelectTrigger
              id={botId}
              aria-required="true"
              aria-invalid={botSelectionInvalid && !formLocked}
              aria-describedby={`${hintId}${botSelectionInvalid ? ` ${unavailableId}` : ''}`}
            >
              <SelectValue placeholder="请选择当前空间 Bot">
                {formLocked && form.botId ? (selected ? `${selected.name} · ${form.botId}` : form.botId) : undefined}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {bots.options.map((bot) => (
                <SelectItem key={bot.id} value={bot.id}>{bot.name} · {bot.id}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <p id={hintId} className="text-xs text-muted-foreground">默认授予查看、执行、编辑权限</p>
      {bots.loading ? (
        <div role="status"><Spin tip="正在加载当前空间 Bot" className="py-3" /></div>
      ) : bots.error ? (
        <div className="space-y-2">
          <p role="alert" className="text-xs text-destructive">{bots.error}</p>
          <Button size="sm" variant="outline" disabled={formLocked} onClick={bots.retry}>重试加载 Bot</Button>
        </div>
      ) : !bots.ready ? (
        <p className="text-xs text-muted-foreground">请先加载当前空间及用户身份。</p>
      ) : !bots.options.length ? (
        <Empty title="当前空间暂无可选 Bot" description="请先在当前空间添加可用 Bot，再返回选择。" compact size="sm" />
      ) : null}
      {botSelectionInvalid && !formLocked && (
        <p id={unavailableId} role="alert" className="text-xs text-destructive">所选 Bot 已不在当前空间列表中，请重新选择。</p>
      )}
    </section>
  );
}
