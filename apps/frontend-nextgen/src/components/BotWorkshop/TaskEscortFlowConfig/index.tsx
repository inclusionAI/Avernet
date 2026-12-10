import type { TaskEscortWorkflowSpec } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card, CardContent } from '@/components/ui/Card';
import { Empty } from '@/components/ui/Empty';
import { Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/Select';
import { Spin } from '@/components/ui/Spin';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { dump as yamlDump } from 'js-yaml';
import { Plus, RefreshCw, Save } from 'lucide-react';
import React, { useCallback, useEffect, useMemo, useState } from 'react';

import CreateWorkflowFromYamlModal from './CreateWorkflowFromYamlModal';
import { NodeEditorPanel } from './node-editor/NodeEditorPanel';
import WorkflowDagView from './WorkflowDagView';

interface FlowConfigProps {
  botOwnerId?: string;
  botId?: string;
  enabled: boolean;
  /** 供父级页签在离开「流程配置」前提示未保存修改。 */
  onDirtyChange?: (dirty: boolean) => void;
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

const TaskEscortFlowConfig: React.FC<FlowConfigProps> = ({ botOwnerId, botId, enabled, onDirtyChange }) => {
  const {
    workflows,
    selectedWorkflowId,
    spec,
    isLoadingList,
    isLoadingSpec,
    isCreatingWorkflow,
    isSaving,
    error,
    dirty,
    selectWorkflow,
    refreshList,
    createWorkflowFromYaml,
    updateSpec,
    saveSpec,
  } = useTaskEscortFlowConfig({ botOwnerId, botId, enabled });

  const [viewMode, setViewMode] = useState<ViewMode>('dag');
  const [createOpen, setCreateOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [pendingSwitch, setPendingSwitch] = useState<string | null>(null);

  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);

  const requestWorkflow = (workflowId: string) => {
    if (workflowId === selectedWorkflowId) return;
    if (dirty) {
      setPendingSwitch(workflowId);
      return;
    }
    selectWorkflow(workflowId);
  };

  // 从配置文本创建工作流会替换当前编辑内容，必须与切换工作流共用同一脏确认口径。
  const requestCreateWorkflow = () => {
    if (dirty && !window.confirm('当前工作流有未保存的修改，创建工作流将丢弃这些修改。是否继续？')) return;
    setCreateOpen(true);
  };

  const handleNodeClick = useCallback((nodeId: string) => {
    setSelectedNodeId((prev) => (prev === nodeId ? null : nodeId));
  }, []);

  const handleSpecChange = useCallback(
    (nextSpec: TaskEscortWorkflowSpec) => {
      updateSpec(nextSpec);
    },
    [updateSpec],
  );

  const yamlText = useMemo(() => {
    if (!spec) return '';
    return specToYaml(spec);
  }, [spec]);

  const selectedWorkflow = useMemo(
    () => workflows.find((w) => w.workflowId === selectedWorkflowId),
    [workflows, selectedWorkflowId],
  );

  return (
    <div className="flex flex-col gap-3">
      {/* Toolbar */}
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <Select value={selectedWorkflowId || undefined} onValueChange={requestWorkflow}>
            <SelectTrigger className="h-8 text-xs">
              {selectedWorkflowId ? (
                <span className="truncate">{selectedWorkflow?.title || selectedWorkflowId}</span>
              ) : (
                <span className="text-[var(--color-muted)]">选择工作流…</span>
              )}
            </SelectTrigger>
            <SelectContent>
              {workflows.length === 0 ? (
                <div className="py-2 text-center text-xs text-[var(--color-muted)]">暂无工作流</div>
              ) : (
                workflows.map((wf) => (
                  <SelectItem key={wf.workflowId} value={wf.workflowId}>
                    <span className="truncate">{wf.title || wf.workflowId}</span>
                  </SelectItem>
                ))
              )}
            </SelectContent>
          </Select>
        </div>
        <Button
          variant="secondary"
          size="icon"
          aria-label="从工作流配置文本创建工作流"
          onClick={requestCreateWorkflow}
        >
          <Plus aria-hidden className="h-4 w-4" />
        </Button>
        <Button
          variant="secondary"
          size="sm"
          loading={isLoadingList}
          onClick={refreshList}
          leftIcon={<RefreshCw className="h-3.5 w-3.5" />}
        >
          刷新
        </Button>
      </div>

      {/* Error */}
      {error && (
        <Card className="border-[var(--color-error-soft)] bg-[var(--color-error-soft)] px-3 py-2 text-xs text-[var(--color-error)] shadow-none">
          {error}
        </Card>
      )}

      {/* Loading */}
      {isLoadingList && workflows.length === 0 && <Spin tip="加载工作流列表…" />}

      {/* Empty */}
      {!isLoadingList && workflows.length === 0 && !error && (
        <Empty compact title="暂无工作流" description="创建工作流后将在此显示。" />
      )}

      {/* Spec content */}
      {selectedWorkflowId && spec && (
        <div className="space-y-3">
          {/* View mode toggle */}
          <Card className="flex gap-1 rounded-lg bg-[var(--color-panel-muted)] p-1 shadow-none">
            <Button variant={viewMode === 'dag' ? 'secondary' : 'ghost'} size="sm" onClick={() => setViewMode('dag')}>
              DAG
            </Button>
            <Button variant={viewMode === 'yaml' ? 'secondary' : 'ghost'} size="sm" onClick={() => setViewMode('yaml')}>
              配置文本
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
                <Button size="sm" loading={isSaving} onClick={saveSpec} leftIcon={<Save className="h-3.5 w-3.5" />}>
                  保存
                </Button>
              </div>
            </CardContent>
          </Card>

          {/* DAG view */}
          {viewMode === 'dag' && (
            <div className="flex gap-3">
              <div className="min-w-0 flex-1">
                <WorkflowDagView spec={spec} selectedNodeId={selectedNodeId} onNodeClick={handleNodeClick} />
              </div>
              {selectedNodeId && (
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
                工作流配置文本（YAML）
              </div>
              <pre className="max-h-[400px] overflow-auto bg-[var(--color-panel-muted)] p-3 text-[11px] leading-relaxed">
                <code className="font-mono">{yamlText || '# 无内容'}</code>
              </pre>
            </Card>
          )}
        </div>
      )}

      {/* Spec loading */}
      {selectedWorkflowId && isLoadingSpec && !spec && <Spin tip="加载工作流定义…" />}

      <CreateWorkflowFromYamlModal
        open={createOpen}
        loading={isCreatingWorkflow}
        onOpenChange={setCreateOpen}
        onCreate={createWorkflowFromYaml}
      />

      <Modal open={!!pendingSwitch} onOpenChange={(open) => !open && setPendingSwitch(null)}>
        <ModalContent size="sm">
          <ModalHeader>
            <ModalTitle>有未保存的修改</ModalTitle>
          </ModalHeader>
          <p className="text-sm text-[var(--color-muted)]">
            切换工作流会丢弃当前未保存的节点修改。是否继续？
          </p>
          <ModalFooter>
            <Button variant="secondary" onClick={() => setPendingSwitch(null)}>
              继续编辑
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                const next = pendingSwitch;
                setPendingSwitch(null);
                if (next) selectWorkflow(next);
              }}
            >
              放弃修改并切换
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </div>
  );
};

export default TaskEscortFlowConfig;
