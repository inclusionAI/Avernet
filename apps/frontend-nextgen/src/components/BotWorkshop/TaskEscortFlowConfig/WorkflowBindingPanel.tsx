import type { TaskEscortWorkflowItem } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import type { BotServiceMode } from '@/domain/botWorkshop';
import { resolveWorkflowBindingTarget } from '@/domain/taskEscortWorkflowBinding';
import { loadingWorkflowBinding, useTaskEscortWorkflowBindings } from '@/hooks/useTaskEscortWorkflowBindings';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { RefreshCw } from 'lucide-react';
import { type ReactNode, useId } from 'react';
import WorkflowBindingCard from './WorkflowBindingCard';

interface WorkflowBindingPanelProps {
  workflows: TaskEscortWorkflowItem[];
  selectedWorkflowId: string | null;
  botId?: string;
  botOwnerId?: string;
  serviceMode: BotServiceMode;
  editable: boolean;
  selectionDisabled?: boolean;
  toolbar?: ReactNode;
  onSelectWorkflow: (workflowId: string) => void;
  runBindingSave?: (submit: () => Promise<boolean>) => Promise<boolean>;
}

function WorkflowBindingList({
  workflows,
  botId,
  botOwnerId,
  serviceMode,
  editable,
  selectedWorkflowId,
  selectionDisabled,
  toolbar,
  onSelectWorkflow,
  runBindingSave,
}: WorkflowBindingPanelProps) {
  const headingId = useId();
  const target = resolveWorkflowBindingTarget(botId, botOwnerId);
  const unique = new Map(workflows.map((workflow) => [workflow.workflowId, workflow]));
  const { scopeKey, values, reload, save } = useTaskEscortWorkflowBindings(
    [...unique.keys()],
    target,
    serviceMode,
    editable,
  );
  const cards = [...unique.values()].map((workflow) => ({
    workflow,
    state: values?.get(workflow.workflowId) ?? loadingWorkflowBinding,
  }));
  const enabledCount = cards.filter(
    ({ state }) =>
      state.permission.kind === 'ready' &&
      state.permission.value?.bindingEnabled === 1 &&
      !state.permission.value.lockUnavailable,
  ).length;
  const unreadCount = target
    ? cards.filter(({ state }) => state.permission.kind !== 'ready' || state.saveError).length
    : cards.length;

  return (
    <section aria-labelledby={headingId} className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={headingId} className="text-base font-semibold">
          工作流
        </h2>
        <div className="flex items-center gap-1.5">
          <Badge tone="primary" role="status">
            已启用 {enabledCount} / {cards.length} 个流程{unreadCount > 0 ? ` · ${unreadCount} 个待确认` : ''}
          </Badge>
          {cards.length > 0 && (
            <Button
              variant="ghost"
              size="icon"
              aria-label="刷新绑定"
              onClick={reload}
              disabled={cards.some(({ state }) => state.saving)}
            >
              <RefreshCw aria-hidden className="size-3.5" />
            </Button>
          )}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        {!editable && '当前为只读模式。'}
        停用绑定后，此 Bot 不能启动该工作流的新任务。保存绑定不会发布工作流或 Bot，也不会改变已启动的任务。这里不单独设置灰度。
      </p>
      {toolbar}
      {cards.map(({ workflow, state }) => (
        <WorkflowBindingCard
          key={JSON.stringify([scopeKey, workflow.workflowId])}
          workflow={workflow}
          selected={selectedWorkflowId === workflow.workflowId}
          selectionDisabled={selectionDisabled}
          hasExactTarget={Boolean(target)}
          serviceMode={serviceMode}
          editable={editable}
          state={state}
          onSelect={() => onSelectWorkflow(workflow.workflowId)}
          onSave={(config) => {
            if (!editable) return Promise.resolve(false);
            const submit = () => save(workflow.workflowId, config);
            return runBindingSave ? runBindingSave(submit) : submit();
          }}
        />
      ))}
    </section>
  );
}

export default function WorkflowBindingPanel(props: WorkflowBindingPanelProps) {
  const authEpoch = useExternalAuthStore((state) => state.authEpoch);
  const authStatus = useExternalAuthStore((state) => state.status);
  // Changing Bot type or losing the edit lock invalidates drafts and queued writes, just like changing identity.
  const key = JSON.stringify([props.botId, props.botOwnerId, props.serviceMode, props.editable, authEpoch, authStatus]);
  return <WorkflowBindingList key={key} {...props} />;
}
