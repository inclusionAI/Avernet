import type { TaskEscortWorkflowItem } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { resolveWorkflowBindingTarget } from '@/domain/taskEscortWorkflowBinding';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { RefreshCw } from 'lucide-react';
import { useId } from 'react';
import WorkflowBindingCard from './WorkflowBindingCard';
import { loadingWorkflowBinding, useTaskEscortWorkflowBindings } from '@/hooks/useTaskEscortWorkflowBindings';

interface WorkflowBindingPanelProps {
  workflows: TaskEscortWorkflowItem[];
  selectedWorkflowId: string | null;
  botId?: string;
  botOwnerId?: string;
  selectionDisabled?: boolean;
  onSelectWorkflow: (workflowId: string) => void;
  runBindingSave?: (submit: () => Promise<boolean>) => Promise<boolean>;
}

function WorkflowBindingList({
  workflows,
  botId,
  botOwnerId,
  selectedWorkflowId,
  selectionDisabled,
  onSelectWorkflow,
  runBindingSave,
}: WorkflowBindingPanelProps) {
  const headingId = useId();
  const target = resolveWorkflowBindingTarget(botId, botOwnerId);
  const unique = new Map(workflows.map((workflow) => [workflow.workflowId, workflow]));
  const { scopeKey, values, reload, save } = useTaskEscortWorkflowBindings([...unique.keys()], target);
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
      <p className="text-xs text-muted-foreground">仅保存绑定配置，运行时尚未接入；暂不支持灰度。</p>
      {cards.map(({ workflow, state }) => (
        <WorkflowBindingCard
          key={JSON.stringify([scopeKey, workflow.workflowId])}
          workflow={workflow}
          selected={selectedWorkflowId === workflow.workflowId}
          selectionDisabled={selectionDisabled}
          hasExactTarget={Boolean(target)}
          state={state}
          onSelect={() => onSelectWorkflow(workflow.workflowId)}
          onSave={(config) => {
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
  return (
    <WorkflowBindingList key={JSON.stringify([props.botId, props.botOwnerId, authEpoch, authStatus])} {...props} />
  );
}
