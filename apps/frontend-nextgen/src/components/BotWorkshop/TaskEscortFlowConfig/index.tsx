import type { TaskEscortWorkflowSpec } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card, CardContent } from '@/components/ui/Card';
import { Empty } from '@/components/ui/Empty';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/Select';
import { Spin } from '@/components/ui/Spin';
import type { BotServiceMode } from '@/domain/botWorkshop';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { dump as yamlDump } from 'js-yaml';
import { toast } from 'sonner';
import { Plus, RefreshCw, Save } from 'lucide-react';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import CreateWorkflowFromYamlModal from './CreateWorkflowFromYamlModal';
import { NodeEditorPanel } from './node-editor/NodeEditorPanel';
import WorkflowDagView from './WorkflowDagView';
import WorkflowBindingPanel from './WorkflowBindingPanel';

interface FlowConfigProps {
  botOwnerId?: string;
  bindingOwnerId?: string;
  botId?: string;
  serviceMode: BotServiceMode;
  editable: boolean;
  enabled: boolean;
}

type ViewMode = 'dag' | 'yaml';

function specToYaml(spec: TaskEscortWorkflowSpec): string {
  try {
    return yamlDump(spec, { indent: 2, lineWidth: 120 });
  } catch {
    return '# 无法序列化，可能包含循环引用';
  }
}

/** 安全提取字符串值，防止对象/数组被直接渲染导致 React error #31 */
function toText(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return String(value);
  return fallback;
}

const FlowEditor: React.FC<FlowConfigProps & { flow: ReturnType<typeof useTaskEscortFlowConfig> }> = ({
  flow,
  bindingOwnerId,
  botId,
  serviceMode,
  editable,
}) => {
  const {
    workflows,
    selectedWorkflowId,
    spec,
    isLoadingList,
    isLoadingSpec,
    isCreatingWorkflow,
    isSaving,
    error,
    selectWorkflow,
    refreshList,
    createWorkflowFromYaml,
    updateSpec,
    saveSpec,
  } = flow;

  const [viewMode, setViewMode] = useState<ViewMode>('dag');
  const [createOpen, setCreateOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  // Reloading the executable list unmounts the binding panel and aborts its queue.
  const bindingSaveCount = useRef(0);
  const [isSavingBinding, setIsSavingBinding] = useState(false);

  useEffect(() => {
    if (!editable) {
      setCreateOpen(false);
      setSelectedNodeId(null);
    }
  }, [editable]);

  async function runBindingSave(submit: () => Promise<boolean>) {
    if (!editable || createOpen || isCreatingWorkflow || isLoadingList) return false;
    bindingSaveCount.current++;
    setIsSavingBinding(true);
    try {
      return await submit();
    } finally {
      bindingSaveCount.current--;
      setIsSavingBinding(bindingSaveCount.current > 0);
    }
  }

  const handleNodeClick = useCallback((nodeId: string) => {
    setSelectedNodeId((prev) => (prev === nodeId ? null : nodeId));
  }, []);

  const handleSaveSpec = useCallback(async () => {
    if (!editable) return;
    const result = await saveSpec();
    if (result.ok) toast.success('工作流配置保存成功');
    else toast.error(`工作流配置保存失败：${result.message}`);
  }, [editable, saveSpec]);

  const handleSpecChange = useCallback(
    (nextSpec: TaskEscortWorkflowSpec) => {
      if (editable) updateSpec(nextSpec);
    },
    [editable, updateSpec],
  );

  const yamlText = useMemo(() => {
    if (!spec) return '';
    return specToYaml(spec);
  }, [spec]);

  const selectionDisabled = isLoadingList || isLoadingSpec || isCreatingWorkflow || isSaving;
  const showSpec = !isLoadingSpec && spec?.id === selectedWorkflowId;
  const selectedWorkflow = workflows.find((workflow) => workflow.workflowId === selectedWorkflowId);

  function handleSelectWorkflow(workflowId: string) {
    if (selectionDisabled || (workflowId === selectedWorkflowId && showSpec)) return;
    setSelectedNodeId(null);
    selectWorkflow(workflowId);
  }

  return (
    <div className="flex flex-col gap-3">
      {workflows.length > 0 && (
        <WorkflowBindingPanel
          workflows={workflows}
          selectedWorkflowId={selectedWorkflowId}
          botId={botId}
          botOwnerId={bindingOwnerId}
          serviceMode={serviceMode}
          editable={editable}
          selectionDisabled={selectionDisabled}
          onSelectWorkflow={handleSelectWorkflow}
          runBindingSave={runBindingSave}
        />
      )}

      {/* Toolbar */}
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <Select
            value={selectedWorkflowId ?? ''}
            disabled={selectionDisabled || workflows.length === 0}
            onValueChange={handleSelectWorkflow}
          >
            <SelectTrigger aria-label="选择工作流" className="h-8 text-xs">
              {selectedWorkflowId ? (
                <span className="truncate">{selectedWorkflow?.title || selectedWorkflowId}</span>
              ) : (
                <span className="text-[var(--color-muted)]">选择工作流…</span>
              )}
            </SelectTrigger>
            <SelectContent>
              {workflows.map((workflow) => (
                <SelectItem key={workflow.workflowId} value={workflow.workflowId}>
                  <span className="truncate">{workflow.title || workflow.workflowId}</span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <Button
          variant="secondary"
          size="icon"
          aria-label="从 YAML 创建工作流"
          disabled={!editable || selectionDisabled || isSavingBinding}
          onClick={() => {
            if (bindingSaveCount.current === 0) setCreateOpen(true);
          }}
        >
          <Plus aria-hidden className="h-4 w-4" />
        </Button>
        <Button
          variant="secondary"
          size="sm"
          loading={isLoadingList}
          disabled={isCreatingWorkflow || isSaving || isSavingBinding}
          onClick={() => {
            if (bindingSaveCount.current === 0) void refreshList();
          }}
          leftIcon={<RefreshCw className="h-3.5 w-3.5" />}
        >
          刷新
        </Button>
      </div>

      {/* Error */}
      {error && (
        <Card role="alert" className="border-[var(--color-error-soft)] bg-[var(--color-error-soft)] px-3 py-2 text-xs text-[var(--color-error)] shadow-none">
          {error}
        </Card>
      )}

      {/* Loading */}
      {isLoadingList && workflows.length === 0 && <Spin tip="加载工作流列表…" />}

      {/* Empty */}
      {!isLoadingList && workflows.length === 0 && !error && (
        <Empty compact title="暂无可执行工作流" description="仅显示你和当前 Bot 都有执行权限的工作流。" />
      )}

      {/* Spec content */}
      {showSpec && spec && (
        <div className="space-y-3">
          {/* View mode toggle */}
          <Card className="flex gap-1 rounded-lg bg-[var(--color-panel-muted)] p-1 shadow-none">
            <Button variant={viewMode === 'dag' ? 'secondary' : 'ghost'} size="sm" onClick={() => setViewMode('dag')}>
              DAG
            </Button>
            <Button variant={viewMode === 'yaml' ? 'secondary' : 'ghost'} size="sm" onClick={() => setViewMode('yaml')}>
              YAML
            </Button>
          </Card>

          {/* Spec header */}
          <Card>
            <CardContent className="space-y-1 py-3">
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold">{toText(spec.title)}</span>
                <Badge tone="neutral">v{toText(spec.version, '?')}</Badge>
              </div>
              <div className="flex items-center justify-between">
                <div className="text-[10px] text-[var(--color-muted)]">{toText(spec.id)}</div>
                <Button
                  size="sm"
                  disabled={!editable}
                  loading={isSaving}
                  onClick={() => void handleSaveSpec()}
                  leftIcon={<Save className="h-3.5 w-3.5" />}
                >
                  保存
                </Button>
              </div>
            </CardContent>
          </Card>

          {/* DAG view */}
          {viewMode === 'dag' && (
            <div className="flex gap-3">
              <div className="min-w-0 flex-1">
                <WorkflowDagView
                  spec={spec}
                  selectedNodeId={selectedNodeId}
                  onNodeClick={editable ? handleNodeClick : undefined}
                />
              </div>
              {editable && selectedNodeId && (
                <NodeEditorPanel
                  spec={spec}
                  selectedNodeId={selectedNodeId}
                  onChange={handleSpecChange}
                  onClose={() => setSelectedNodeId(null)}
                />
              )}
            </div>
          )}

          {/* YAML view */}
          {viewMode === 'yaml' && (
            <Card className="overflow-hidden shadow-none">
              <div className="border-b border-divider bg-[var(--color-panel-muted)] px-3 py-1.5 text-xs font-medium">
                WorkflowSpec YAML
              </div>
              <pre className="max-h-[400px] overflow-auto bg-[var(--color-panel-muted)] p-3 text-[11px] leading-relaxed">
                <code className="font-mono">{yamlText || '# 无内容'}</code>
              </pre>
            </Card>
          )}
        </div>
      )}

      {/* Spec loading */}
      {selectedWorkflowId && isLoadingSpec && <Spin tip="加载工作流定义…" />}

      {editable && (
        <CreateWorkflowFromYamlModal
          open={createOpen}
          loading={isCreatingWorkflow}
          onOpenChange={setCreateOpen}
          onCreate={createWorkflowFromYaml}
        />
      )}
    </div>
  );
};

const TaskEscortFlowConfig: React.FC<FlowConfigProps> = (props) => {
  const { botOwnerId, bindingOwnerId, botId, enabled, editable } = props;
  const flow = useTaskEscortFlowConfig({ botOwnerId, bindingOwnerId, botId, enabled, editable });
  // Discovery invalidates on every auth/identity transition, even batched A → B → A.
  // Remount the local YAML form and pending UI callbacks on that same boundary.
  return <FlowEditor key={flow.generation} {...props} flow={flow} />;
};

export default TaskEscortFlowConfig;
